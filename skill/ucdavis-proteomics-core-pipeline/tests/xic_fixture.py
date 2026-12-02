#!/usr/bin/env python3
"""Writes made-up XIC files in the layouts of DIA-NN's --xic parquet and Spectronaut's .xic.db, for the XIC tests.

write_diann(path, traces) writes one run's <run>.xic.parquet (columns pr, feature, info, rt, value, plus
DIA-NN's one "index" row per precursor); write_spectronaut(path, raw_file, traces) writes one run's
SQLite database (tables Run, RTAxis, IonTraces; times and intensities as base64 text of little-endian
float32, a trace's times a slice of its axis). `traces` is {key: [(label, ms level, [rt], [value])]},
keyed by precursor id (DIA-NN) or FG.XICDBID (Spectronaut). make_traces() gives every key of a list one
MS1 trace (DIA-NN) or three isotope traces (Spectronaut) and four fragment traces, all made up.
The layouts are the ones read from real files on 2026-12-02 (DIA-NN 2.7.0, Spectronaut 21.3).
"""
import base64
import math
import os
import sqlite3
import struct


def f32(x):
    """x as float32, the precision both engines store."""
    return struct.unpack("<f", struct.pack("<f", x))[0]


def b64(values):
    return base64.b64encode(struct.pack("<%df" % len(values), *values)).decode("ascii")


def make_traces(keys, engine, n=9, scale=1000.0, seed=0):
    """{key: traces} of made-up peaks: a Gaussian with a few zero points, times in minutes."""
    out = {}
    for i, k in enumerate(keys):
        t0 = 10.0 + (i % 7) * 0.5
        rt2 = [f32(t0 + j * 0.0183) for j in range(n)]
        rt1 = [f32(t0 + 0.009 + j * 0.0183) for j in range(n)]

        def peak(h, ms=rt2):
            mid = ms[n // 2]
            return [f32(0.0 if j in (0, n - 1) else h * math.exp(-((t - mid) / 0.03) ** 2) + 0.37 * (j % 3))
                    for j, t in enumerate(ms)]
        frags = [("y5^1" if engine == "DIA-NN" else "y5+", 2, rt2, peak(scale * (2 + seed))),
                 ("b3^1" if engine == "DIA-NN" else "b3+", 2, rt2, peak(scale * 0.7)),
                 ("y4^1" if engine == "DIA-NN" else "y4+ -H2O", 2, rt2, peak(scale * 1.3)),
                 ("y7^2" if engine == "DIA-NN" else "y7++", 2, rt2, peak(scale * 0.2))]
        if engine == "DIA-NN":
            ms1 = [("ms1", 1, rt1, peak(scale * 5, rt1))]
        else:
            ms1 = [(lab, 1, rt1, peak(scale * h, rt1)) for lab, h in (("mono-isotopic", 5), ("M+1", 3), ("M+2", 1))]
        out[k] = ms1 + frags
    return out


def write_diann(path, traces, shuffle=False):
    """One run's DIA-NN .xic.parquet, with DIA-NN's trailing "index" rows (rt 0, value 0, info = block)."""
    import pyarrow as pa
    import pyarrow.parquet as pq
    rows = []
    for k in sorted(traces):
        for lab, _, rt, v in traces[k]:
            rows += [(k, lab, 0, t, y) for t, y in zip(rt, v)]
    if shuffle:                     # rows of one trace not consecutive: the reader must not rely on the order
        rows = rows[::2] + rows[1::2]
    rows += [(k, "index", i // 128, 0.0, 0.0) for i, k in enumerate(sorted(traces))]
    cols = list(zip(*rows)) if rows else [[], [], [], [], []]
    tbl = pa.table({"pr": pa.array(cols[0], pa.string()), "feature": pa.array(cols[1], pa.string()),
                    "info": pa.array(cols[2], pa.int32()), "rt": pa.array(cols[3], pa.float32()),
                    "value": pa.array(cols[4], pa.float32())})
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    pq.write_table(tbl, path)


def write_spectronaut(path, raw_file, traces):
    """One run's Spectronaut .xic.db. Each level's traces share one axis; each axis holds padding points
    before and after, so a trace is a slice of it (RTAxis_XOffset, RTAxis_Length)."""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE Run (ID INTEGER PRIMARY KEY, RawFileName VARCHAR)")
    con.execute("CREATE TABLE RTAxis (ID INTEGER PRIMARY KEY, RTDataBytes VARCHAR)")
    con.execute("CREATE TABLE IonTraces (Run_ID INTEGER NOT NULL, FGID INTEGER NOT NULL, IonRank INTEGER NOT NULL, "
                "MSLevel INTEGER, IonLabel VARCHAR, IntensityDataBytes VARCHAR, RTAxis_XOffset INTEGER, "
                "RTAxis_Length INTEGER, RTAxis_ID INTEGER NOT NULL, PRIMARY KEY (FGID, IonRank, MSLevel, Run_ID))")
    con.execute("INSERT INTO Run VALUES (1, ?)", (raw_file,))
    ax = 0
    for k in sorted(traces):
        by_level = {}
        for lab, lvl, rt, v in traces[k]:
            by_level.setdefault(lvl, []).append((lab, rt, v))
        for lvl, trs in sorted(by_level.items()):
            rt = trs[0][1]
            pad = 3
            step = rt[1] - rt[0]
            axis = [f32(rt[0] - (pad - j) * step) for j in range(pad)] + list(rt) + [f32(rt[-1] + (j + 1) * step)
                                                                                    for j in range(2)]
            con.execute("INSERT INTO RTAxis VALUES (?, ?)", (ax, b64(axis)))
            for rank, (lab, _, v) in enumerate(trs):
                con.execute("INSERT INTO IonTraces VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?)",
                            (int(k), rank, lvl, lab, b64(v), pad, len(v), ax))
            ax += 1
    con.commit()
    con.close()
