#!/usr/bin/env python3
"""screen_xic.py -- read the peak traces (XICs) of an analysis's precursors from the search engine's own XIC files and write them into the protein screen's data.

    python3 screen_xic.py --engine DIA-NN --report <report.parquet> [--xic <dir>] --job <job.json> --out-dir <screen_data>

The one XIC reader behind the protein screen's step 4 (design section 5.9), with one source per engine:

  DIA-NN       the --xic output: one <run>.xic.parquet per run, in <report stem>_xic/ beside the report
               (single-shot search) or in xic/t<N>_xic/ (the skill's parallel chain), or in --xic <dir>.
               Long format, columns pr (the report's Precursor.Id), feature ("ms1" or a fragment such as
               "y6^1"), info, rt (minutes), value. A feature named "index" (one row per precursor, rt 0,
               value 0) is not a trace and is left out (counted).
  Spectronaut  the XIC databases Spectronaut writes during a search (--setXICExportDirectory): one SQLite
               <run>.xic.db per run, in a *_XIC-DBs folder beside the report or in --xic <dir>. Tables Run
               (ID, RawFileName), RTAxis (ID, RTDataBytes) and IonTraces (Run_ID, FGID, IonRank, MSLevel,
               IonLabel, IntensityDataBytes, RTAxis_ID, RTAxis_XOffset, RTAxis_Length). RTDataBytes and
               IntensityDataBytes are base64 text of little-endian float32 arrays; a trace's times are
               RTAxis[XOffset : XOffset + Length] of its axis, in minutes. A precursor's traces are the rows
               whose FGID is the report's FG.XICDBID.

Which reader runs is the report's own record (--engine: make_screen_data.R passes manifest report_origin),
never a guess from the files. Intensities and times are written as the engine stored them: each number in the
fewest digits that read back as the same stored value (float32 for both engines' files today; a float64
column is written in full), never rounded further. This script never smooths them, never fills them, and
adds nothing where a point is absent (a stored value that is not a number is written as null). What the
engine did before storing them is its own.
A run with no XIC file, and a precursor with no trace in a run, are left out and the page says so.

--job (written by make_screen_data.R) names the runs and, per screen-data part, each protein group's
precursors: {"samples": [run, ...], "parts": [{"name": "part-0001.json.gz",
"proteins": {pg: [[precursor id, key, {run: [apex, start, stop, predicted]}], ...]}}], "marks": {...}}
(key: the precursor id for DIA-NN, FG.XICDBID for Spectronaut; the third item, the report's row in each run
where the precursor has one: its apex retention time and, when the report records them, its peak's start
and stop and its predicted retention time, null if not; "marks": the report column each of those came
from, under the engine's own name, copied into the summary so the page can say where each marker is from).
Writes <out-dir>/xic/<part name>: {pg: {precursor id: {run: cell}}}, one cell for EVERY run of the
analysis, so a page can lay the traces out as precursors x samples without reading anything else:
  traced:     {"rt": [[minutes, ...], ...], "tr": [[label, ms level, rt index, [intensity, ...]], ...],
               "found": 1|0, "apex": min, "win": [start, stop], "pred": min, "apex_in": 1|0}
  not traced: {"none": why, "found": 1|0, "apex": min, "win": [start, stop], "pred": min}
"found" is whether the report has a row for the precursor in that run (1) or not (0); "apex", "win" and
"pred" (the predicted retention time) are the report's own, present only when the report records them;
"apex_in" says whether the apex falls inside the trace's time range. "why" is one of: "no file" (no XIC
file for the run), "unreadable" (its file could not be read), "two files" (two files claim the run), "not
in file" (the run's file holds no trace of this precursor), "no key" (the report gives no single XIC key
for the precursor). The summary's "format" is FORMAT (2: values unrounded, "pred" carried); screen data
written before it has no "format", intensities rounded to 4 significant digits and no "pred".
Prints one JSON summary on stdout:
built (true, or false with `reason`), the engine and source, each run's file with its sha256, the
runs without a file, what was left out, the size per run, and the parts written with their sha256.
Exit 0 = summary printed (built or not); 2 = wrong arguments.

Observed, not documented: Spectronaut 21.3's own XIC window (its Windows GUI, 2026-12-02, one experiment of
18 runs) drew a fragment trace whose stored values are all below 1 as a flat line at zero. The values are
kept as stored here; the summary's "observed" lets the page say this in one line (OBSERVED).

Needs pyarrow for DIA-NN's files (sqlite3, base64 and struct, from the standard library, for
Spectronaut's). Must run on Python 3.9.
"""
import argparse
import base64
import glob
import gzip
import json
import os
import sqlite3
import struct
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from check_report_runs import run_name  # noqa: E402  (THE run name of a raw file: no folder, no extension)
from safe_write import sha256_file  # noqa: E402  (THE chunked sha256)

FORMAT = 2          # the xic/ layout: 2 = values as stored (unrounded) and "pred"; before it, 4 significant digits
RT_DECIMALS = 4     # decimals of a retention time the report gives (apex, start, stop, predicted), as make_screen_data.R
_F32 = struct.Struct("<f")
OBSERVED = {   # what an engine's own XIC display was seen to do, for the page to say (see the module notes)
    "Spectronaut": {"below_one": "Spectronaut 21.3’s own XIC window was seen to draw a trace whose stored values are "
                                 "all below 1 as flat at zero (observed 2026-12-02, recorded in screen_xic.py); here "
                                 "they are drawn as stored."},
}
ENGINES = {
    "DIA-NN": {"label": "DIA-NN’s XIC files (--xic), one .xic.parquet per run", "pattern": "*.xic.parquet",
               "suffix": ".xic.parquet"},
    "Spectronaut": {"label": "Spectronaut’s XIC databases (.xic.db, written during the search), one per run",
                    "pattern": "*.xic.db", "suffix": ".xic.db"},
}


class Unbuilt(Exception):
    """The XICs cannot be read for this analysis; the summary says why (built: false)."""


def engine_of(name):
    """The reader for a report_origin engine name, or None. FragPipe's DIA route names DIA-NN too."""
    n = str(name or "")
    if n == "Spectronaut":
        return "Spectronaut"
    if n == "DIA-NN" or n.startswith("DIA-NN"):
        return "DIA-NN"
    return None


# ---- numbers as the page gets them -----------------------------------------------------------

def num(x, f32=True):
    """A stored number as JSON text, unrounded: the fewest significant digits that read back as the same
    float32 (f32, the type both engines store) or float64 value; an integer when it is one; null when the
    stored value is not a finite number."""
    if x != x or x in (float("inf"), float("-inf")):
        return "null"
    if x == 0:
        return "0"
    s = None
    if f32:
        for p in range(6, 10):            # %g drops trailing zeros: 6 digits give the shortest form when it is <= 6
            t = "%.*g" % (p, x)
            if _F32.unpack(_F32.pack(float(t)))[0] == x:
                s = t
                break
    if s is None:
        s = repr(float(x))
    v = float(s)
    if v == int(v) and abs(v) < 1e15:
        return str(int(v))
    return repr(v) if "e" not in s else s


def rt_text(x):
    s = "%.*f" % (RT_DECIMALS, x)
    s = s.rstrip("0").rstrip(".")
    return s if s not in ("", "-0") else "0"


def arr(values, f):
    return "[" + ",".join(f(v) for v in values) + "]"


def trace_json(groups, traces, f32=True):
    """One precursor in one run: rt groups (tuples of minutes) and traces (label, level, group, values),
    every number as stored (num)."""
    f = (lambda x: num(x, f32))
    rts = ",".join(arr(g, f) for g in groups)
    trs = ",".join("[%s,%d,%d,%s]" % (json.dumps(lab), lvl, gi, arr(v, f)) for lab, lvl, gi, v in traces)
    return '{"rt":[%s],"tr":[%s]}' % (rts, trs)


def rt_range(groups):
    """(first, last) minute over a trace's rt groups."""
    lo = min((g[0] for g in groups if g), default=None)
    hi = max((g[-1] for g in groups if g), default=None)
    return lo, hi


def cell_extra(found, rec, rng=None):
    """The fields after the trace in a cell: found, the report's apex, window and predicted retention time, and
    whether the apex is in."""
    out = ',"found":%d' % (1 if found else 0)
    if rec:
        apex = rec[0] if len(rec) > 0 else None
        win = [rec[1], rec[2]] if len(rec) > 2 and rec[1] is not None and rec[2] is not None else None
        pred = rec[3] if len(rec) > 3 else None
        if apex is not None:
            out += ',"apex":%s' % rt_text(apex)
        if win:
            out += ',"win":[%s,%s]' % (rt_text(win[0]), rt_text(win[1]))
        if pred is not None:
            out += ',"pred":%s' % rt_text(pred)
        if rng is not None and apex is not None and rng[0] is not None:
            out += ',"apex_in":%d' % (1 if rng[0] <= apex <= rng[1] else 0)
    return out


def group_traces(items):
    """[(label, level, rt tuple, values)] -> (rt groups, [(label, level, group index, values)]):
    traces with the same times share one group."""
    groups, index, out = [], {}, []
    for lab, lvl, rt, v in items:
        if rt not in index:
            index[rt] = len(groups)
            groups.append(rt)
        out.append((lab, lvl, index[rt], v))
    return groups, out


# ---- finding the files ------------------------------------------------------------------------

def candidate_dirs(engine, report, xic_dir):
    """The folders where the engine's XIC files for this report are looked for, in order (two levels
    at most, never a walk): --xic itself and its direct subfolders; else the places beside the report
    where the engine (or the skill's search) writes them."""
    if xic_dir:
        return [xic_dir] + sorted(d for d in glob.glob(os.path.join(glob.escape(xic_dir), "*")) if os.path.isdir(d))
    rd = os.path.dirname(os.path.abspath(report))
    stem = os.path.splitext(os.path.basename(report))[0]
    if engine == "DIA-NN":
        return ([os.path.join(rd, stem + "_xic")]
                + sorted(glob.glob(os.path.join(glob.escape(rd), "xic", "*_xic"))))
    return sorted(glob.glob(os.path.join(glob.escape(rd), "*_XIC-DBs")))


def shown(d, report):
    """A folder as a page may name it: relative to the folder above the report's (output/), not absolute."""
    base = os.path.dirname(os.path.dirname(os.path.abspath(report)))
    r = os.path.relpath(os.path.abspath(d), base)
    return r if not r.startswith("..") else os.path.basename(os.path.normpath(d))


def find_files(engine, report, xic_dir):
    """-> (files, looked): every XIC file of the engine's kind in the candidate folders."""
    spec = ENGINES[engine]
    dirs = candidate_dirs(engine, report, xic_dir)
    files = []
    for d in dirs:
        files += sorted(glob.glob(os.path.join(glob.escape(d), spec["pattern"])))
    return files, dirs


# ---- the two readers ------------------------------------------------------------------------------

def read_diann(path, wanted):
    """One DIA-NN .xic.parquet -> ({run: {precursor id: (groups, traces)}}, left_out).

    `wanted`: precursor ids. The run is the file's own name (DIA-NN names it after the run)."""
    import pyarrow.compute as pc
    import pyarrow.parquet as pq
    import pyarrow as pa
    run = os.path.basename(path)[:-len(ENGINES["DIA-NN"]["suffix"])]
    t = pq.read_table(path, columns=["pr", "feature", "rt", "value"])
    f32 = all(pa.types.is_float32(t.schema.field(c).type) for c in ("rt", "value"))   # else written in full
    is_index = pc.equal(t["feature"], "index")
    n_index = int(pc.sum(pc.cast(is_index, pa.int64())).as_py() or 0)
    keep = pc.and_(pc.is_in(t["pr"], value_set=pa.array(sorted(wanted), type=pa.string())), pc.invert(is_index))
    t = t.filter(keep)
    pr, feat = t["pr"].to_pylist(), t["feature"].to_pylist()
    rt, val = t["rt"].to_pylist(), t["value"].to_pylist()
    per = {}                         # precursor -> feature -> (times, values), in the file's own order
    for k in range(len(pr)):
        tv = per.setdefault(pr[k], {}).setdefault(feat[k], ([], []))
        tv[0].append(rt[k])
        tv[1].append(val[k])
    def in_time_order(tv):           # a trace is its points in time order (DIA-NN writes them so; never re-valued)
        if all(a <= b for a, b in zip(tv[0], tv[0][1:])):
            return tuple(tv[0]), tv[1]
        o = sorted(range(len(tv[0])), key=lambda k: tv[0][k])
        return tuple(tv[0][k] for k in o), [tv[1][k] for k in o]
    return ({run: {p: group_traces([(f, 1 if f == "ms1" else 2) + in_time_order(tv) for f, tv in fs.items()])
                   for p, fs in per.items()}},
            {"index_rows": n_index}, f32)


def _floats(b64):
    b = base64.b64decode(b64)
    return struct.unpack("<%df" % (len(b) // 4), b[: len(b) // 4 * 4])


def read_spectronaut(path, wanted):
    """One Spectronaut .xic.db -> ({run: {FGID: (groups, traces)}}, left_out). `wanted`: FGIDs (int).

    The run is the database's own Run table (RawFileName, read as a run name: no folder, no extension)."""
    con = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
    try:
        runs = {i: run_name(f) for i, f in con.execute("SELECT ID, RawFileName FROM Run")}
        axes = {i: _floats(s) for i, s in con.execute("SELECT ID, RTDataBytes FROM RTAxis")}
        per = {r: {} for r in runs.values()}     # every run the database holds, traced or not
        short = 0
        q = ("SELECT Run_ID, FGID, MSLevel, IonLabel, IntensityDataBytes, RTAxis_ID, RTAxis_XOffset, RTAxis_Length "
             "FROM IonTraces ORDER BY Run_ID, FGID, MSLevel, IonRank")
        for run_id, fgid, lvl, lab, data, ax, off, ln in con.execute(q):
            if fgid not in wanted:
                continue
            v = _floats(data)
            rt = tuple(axes[ax][off:off + ln])
            if len(rt) != len(v):          # a trace whose times are not all on its axis: left out, counted
                short += 1
                continue
            per.setdefault(runs[run_id], {}).setdefault(fgid, []).append((lab, int(lvl), rt, v))
    finally:
        con.close()
    return ({run: {k: group_traces(items) for k, items in d.items()} for run, d in per.items()},
            {"traces_off_their_axis": short}, True)         # RTDataBytes and IntensityDataBytes are float32


# ---- the job ------------------------------------------------------------------------------------

def extract(engine, report, xic_dir, job, out_dir):
    """Read every run's file once, write one xic/ part per screen-data part. -> the summary."""
    t0 = time.time()
    engine_r = engine_of(engine)
    if engine_r is None:
        raise Unbuilt("the report was written by %s, and the screen has an XIC reader for DIA-NN and Spectronaut "
                      "only" % (engine or "an unrecorded program"))
    spec = ENGINES[engine_r]
    files, looked = find_files(engine_r, report, xic_dir)
    if not files:
        raise Unbuilt("no XIC files found: looked for %s in %s%s" % (
            spec["label"].split(",")[0], "; ".join(shown(d, report) for d in looked) if looked else
            ("a *_XIC-DBs folder beside the report" if engine_r == "Spectronaut" else "the folders beside the report"),
            "" if xic_dir else "; give make_screen_data.R --xic <folder>"))
    samples = list(job["samples"])
    # which file is which run: DIA-NN's file name; Spectronaut's own Run table (read with the traces)
    key_of = {}                                   # (pg, precursor id) -> key in the files
    wanted = set()
    for part in job["parts"]:
        for pg, precs in part["proteins"].items():
            for pid, key, *_ in precs:
                if key is None or key == "":
                    continue
                k = int(float(key)) if engine_r == "Spectronaut" else str(key)
                key_of[(pg, pid)] = k
                wanted.add(k)
    reader = read_diann if engine_r == "DIA-NN" else read_spectronaut
    traces = {}                                   # run -> {key: json text}
    file_of, unreadable, not_analysed, twice, left_out, per_run = {}, {}, [], [], {}, {}
    for f in files:
        try:
            got, lo, f32 = reader(f, wanted)
        except Exception as e:                    # one unreadable file costs its run, not the block
            unreadable[os.path.basename(f)] = "%s: %s" % (type(e).__name__, e)
            continue
        for k, v in lo.items():
            left_out[k] = left_out.get(k, 0) + v
        for run, d in got.items():
            if run not in samples:
                not_analysed.append(run)
            elif run in traces:
                twice.append(run)
            else:
                traces[run] = {k: (trace_json(gt[0], gt[1], f32)[:-1], rt_range(gt[0])) for k, gt in d.items()}
                file_of[run] = f
                per_run[run] = {"precursors_traced": len(d),
                                "json_bytes": sum(len(x[0]) for x in traces[run].values())}
    for run in set(twice):                        # two files for one run: which one is meant is not recorded
        traces.pop(run, None)
        file_of.pop(run, None)
        per_run.pop(run, None)
    if not traces:
        raise Unbuilt("none of the %d %s found matches a run of this analysis%s" % (
            len(files), spec["label"].split(",")[0],
            " (unreadable: %s)" % "; ".join("%s %s" % kv for kv in list(unreadable.items())[:3]) if unreadable else ""))
    os.makedirs(os.path.join(out_dir, "xic"), exist_ok=True)
    for old in glob.glob(os.path.join(glob.escape(os.path.join(out_dir, "xic")), "*")):
        os.remove(old)
    unread_runs = set()
    for f in unreadable:                          # a run whose only file was unreadable: named from the file
        nm = os.path.basename(f)
        unread_runs.add(run_name(nm[:-len(spec["suffix"])] if nm.endswith(spec["suffix"]) else nm))
    why_run = {}
    for run in samples:
        if run not in traces:
            why_run[run] = ("two files" if run in twice else "unreadable" if run in unread_runs else "no file")
    parts, n_ps, no_key = {}, 0, 0
    counts = {"found": {}, "not found": {}}       # traced / why not, split by whether the report has a row
    for part in job["parts"]:
        chunks = []
        for pg, precs in part["proteins"].items():
            pc = []
            for item in precs:
                pid = item[0]
                rows = item[2] if len(item) > 2 and isinstance(item[2], dict) else {}
                k = key_of.get((pg, pid))
                if k is None:
                    no_key += 1
                cells = []
                for run in samples:
                    rec = rows.get(run)
                    found = rec is not None
                    if k is not None and run in traces and k in traces[run]:
                        text, rng = traces[run][k]
                        cells.append("%s:%s%s}" % (json.dumps(run), text, cell_extra(found, rec, rng)))
                        what = "traced"
                        n_ps += 1
                    else:
                        what = "no key" if k is None else why_run.get(run, "not in file")
                        cells.append('%s:{"none":%s%s}' % (json.dumps(run), json.dumps(what),
                                                            cell_extra(found, rec)))
                    c = counts["found" if found else "not found"]
                    c[what] = c.get(what, 0) + 1
                pc.append("%s:{%s}" % (json.dumps(pid), ",".join(cells)))
            chunks.append("%s:{%s}" % (json.dumps(pg), ",".join(pc)))
        rel = "xic/" + part["name"]
        p = os.path.join(out_dir, rel)
        with gzip.open(p + ".tmp", "wt", encoding="utf-8") as fh:
            fh.write("{" + ",".join(chunks) + "}")
        os.replace(p + ".tmp", p)
        parts[rel] = sha256_file(p)
    files_rec = {}
    for run in samples:
        if run in file_of:
            f = file_of[run]
            files_rec[run] = {"file": os.path.abspath(f), "bytes": os.path.getsize(f), "sha256": sha256_file(f)}
    return {
        "built": True, "engine": engine_r, "source": spec["label"],
        "folders": [os.path.abspath(d) for d in looked if os.path.isdir(d)],
        "files": files_rec,
        "runs_without_file": [r for r in samples if r not in traces],
        "unreadable": unreadable, "runs_in_two_files": sorted(set(twice)),
        "files_of_runs_not_analysed": sorted(set(not_analysed)),
        "rt_unit": "minutes",
        "format": FORMAT,
        "values": ("intensities and times as %s stored them in its XIC files, unrounded; not smoothed and no point "
                   "filled in here" % engine_r),
        # the report columns the markers come from, under the engine's own names (make_screen_data.R); none: not recorded
        "marks": {k: v for k, v in (job.get("marks") or {}).items() if v},
        "observed": OBSERVED.get(engine_r, {}),
        "left_out": left_out, "precursor_samples_traced": n_ps,
        "precursor_samples_without_trace": sum(v for c in counts.values() for w, v in c.items() if w != "traced"),
        # precursor x sample cells by whether the report has a row there ("found") and what the files hold
        "cells": counts,
        "precursors_without_key": no_key, "per_run": per_run, "parts": parts,
        "bytes": sum(os.path.getsize(os.path.join(out_dir, r)) for r in parts),
        "elapsed_s": round(time.time() - t0, 1),
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0].split(" -- ", 1)[1])
    ap.add_argument("--engine", required=True, help="the program that wrote the report (manifest report_origin)")
    ap.add_argument("--report", required=True, help="the report the DE read (its folder is where XICs are looked for)")
    ap.add_argument("--xic", help="the folder holding the XIC files (default: beside the report)")
    ap.add_argument("--job", required=True, help="the runs and each part's precursors (make_screen_data.R)")
    ap.add_argument("--out-dir", required=True, help="the screen_data folder")
    a = ap.parse_args(argv)
    if a.xic and not os.path.isdir(a.xic):
        print("screen_xic: --xic %s is not a folder" % a.xic, file=sys.stderr)
        return 2
    try:
        with open(a.job) as fh:
            job = json.load(fh)
        summary = extract(a.engine, a.report, a.xic, job, a.out_dir)
    except Unbuilt as e:
        summary = {"built": False, "reason": str(e), "engine": engine_of(a.engine)}
    print(json.dumps(summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())
