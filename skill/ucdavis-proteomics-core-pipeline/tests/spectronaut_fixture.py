#!/usr/bin/env python3
"""A finished limpa (DPC-Quant) analysis on a synthetic Spectronaut report, for the tests of the Spectronaut route.

make_session(tmp) writes <tmp>/sn_session/input/ (a made-up Spectronaut "Normal" report and its
ExperimentSetupOverview), converts it with spectronaut_report.py into output/search/report.parquet,
runs run_de.R --method dpc --contrasts B-A,C-A into output/tables/, and returns the paths.

The design is screen_fixture.py's: 3 groups x 3 runs (S-01.a ... S-09.a), P00001-P00005 up 1.5 log2
in B, P00051-P00055 in C only, a contaminant group, and fainter precursors missing more often. The first
peptide of P00006 is flagged not proteotypic (PEP.IsProteotypic False); every other peptide is proteotypic.
Peptides carry Spectronaut's modification names ("C[Carbamidomethyl (C)]").
"""
import math
import os
import random
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")
sys.path.insert(0, HERE)

from test_run_de_contaminants import r_has, rscript  # noqa: E402,F401

RUN_DE = os.path.join(SCRIPTS, "run_de.R")
READER = os.path.join(SCRIPTS, "spectronaut_report.py")
R_NEEDS = ("limpa", "limma", "arrow", "nanoparquet", "jsonlite", "statmod")
RUNS = ["S-%02d.a" % i for i in range(1, 10)]
GROUPS = ["A"] * 3 + ["B"] * 3 + ["C"] * 3
HEADER = ["E.LFQMethod", "R.FileName", "PG.LibraryQvalue", "PG.Qvalue", "PG.QValue (Run-Wise)", "PG.PEP (Run-Wise)",
          "PG.ProteinGroups", "PG.ProteinAccessions", "PG.Genes", "PG.ProteinNames", "PG.Quantity",
          "PEP.StrippedSequence", "PEP.IsProteotypic", "EG.GlobalPrecursorQvalue", "EG.LibraryQvalue",
          "EG.ModifiedSequence", "EG.IsDecoy", "EG.ApexRT", "EG.RTPredicted", "FG.PrecMz", "EG.Qvalue", "EG.PEP", "EG.Cscore", "EG.IsImputed",
          "FG.XICDBID", "FG.Charge", "FG.MS2Quantity", "FG.MS2RawQuantity", "FG.Quantity"]
SETUP = ("BGS Factory Settings\n"
         "   │  ├─ Precursor Qvalue Cutoff:\t0.01\n"
         "   │  ├─ Protein Qvalue Cutoff (Experiment):\t0.01\n"
         "   │  ├─ Protein Qvalue Cutoff (Run):\t0.05\n"
         "   │  │  ├─ Imputation Strategy:\tNone\n"
         "   │  ├─ Quantity MS Level:\tMS2\n"
         "   │  ├─ Cross-Run Normalization:\tTrue\n"
         "   │  │  ├─ Normalization Strategy:\tAutomatic\n"
         "INFO:    [01/01/2026 10:00:00] -> Current running version: 21.3.261130\n")
AA = "ADEFGHILNQSTVWY"


def _peptide(rng, tag):
    """A made-up tryptic peptide, one in three with a carbamidomethyl cysteine (Spectronaut's notation)."""
    body = "".join(rng.choice(AA) for _ in range(rng.randint(7, 12)))
    mod = body[:3] + "C[Carbamidomethyl (C)]" + body[3:] if tag % 3 == 0 else body
    return mod + "K", mod.replace("[Carbamidomethyl (C)]", "") + "K"


def write_report(path, precursors=4, seed=11, boundaries=False):
    """The synthetic Spectronaut report; -> the number of rows written. `boundaries`: also EG.StartRT and EG.EndRT
    (the apex -/+ 0.06 min), the columns a GUI-made report schema can add."""
    rng = random.Random(seed)
    rows, xic = [], 144000000

    def add(pg, base, only=None, eff_b=0.0, k=0, genes="", accs=None):
        nonlocal xic
        mod, stripped = _peptide(rng, k)
        xic += 1
        for r, run in enumerate(RUNS):
            if only and GROUPS[r] not in only:
                continue
            lv = base + rng.gauss(0, 0.2) + (eff_b if GROUPS[r] == "B" else 0.0)
            qty = 2 ** (lv + rng.gauss(0, 0.3))
            if base < 17 and rng.random() < 1 / (1 + math.exp((lv - 13) * 2)):
                continue
            rows.append({"E.LFQMethod": "MaxLFQ", "R.FileName": run, "PG.LibraryQvalue": "0", "PG.Qvalue": "0.001",
                         "PG.QValue (Run-Wise)": "0.001", "PG.PEP (Run-Wise)": "0.002", "PG.ProteinGroups": pg,
                         "PG.ProteinAccessions": accs or pg, "PG.Genes": genes, "PG.ProteinNames": pg.split(";")[0] + "_X",
                         "PG.Quantity": "%.4f" % (qty * 3), "PEP.StrippedSequence": stripped, "PEP.IsProteotypic": "True",
                         "EG.GlobalPrecursorQvalue": "0.001", "EG.LibraryQvalue": "0.001",
                         "EG.ModifiedSequence": "_%s_" % mod, "EG.IsDecoy": "False", "EG.ApexRT": "%.3f" % (10 + k % 7),
                         "EG.RTPredicted": "%.3f" % (9.95 + k % 7),
                         "FG.PrecMz": "%.4f" % (400.2 + 37.5 * k),
                         "EG.Qvalue": "0.001", "EG.PEP": "0.004", "EG.Cscore": "55.5", "EG.IsImputed": "False",
                         "FG.XICDBID": str(xic), "FG.Charge": "2", "FG.MS2Quantity": repr(qty),
                         "FG.MS2RawQuantity": repr(qty * 1.1), "FG.Quantity": repr(qty)})

    k = 0
    for i in range(1, 56):
        pg = "P%05d" % i
        base = 19 if i == 6 else rng.uniform(17, 20) if i > 50 else rng.uniform(14, 20)
        for _ in range(precursors):
            k += 1
            add(pg, base + rng.gauss(0, 0.5), only="C" if i > 50 else None, eff_b=1.5 if i <= 5 else 0.0, k=k,
                genes="G%d" % i)
    for _ in range(min(3, precursors)):
        k += 1
        add("P00090;Cont_P99999", 19, k=k, genes="G90")
    # one precursor of P00006 fails the run-wise precursor q-value in S-04.a (EG.Qvalue 0.02)
    hit = next(r for r in rows if r["PG.ProteinGroups"] == "P00006" and r["R.FileName"] == "S-04.a")
    hit["EG.Qvalue"] = "0.02"
    # the first peptide of P00006 is one Spectronaut flags as not proteotypic (PEP.IsProteotypic False)
    first = next(r for r in rows if r["PG.ProteinGroups"] == "P00006")["PEP.StrippedSequence"]
    for r in rows:
        if r["PG.ProteinGroups"] == "P00006" and r["PEP.StrippedSequence"] == first:
            r["PEP.IsProteotypic"] = "False"
    header = HEADER + (["EG.StartRT", "EG.EndRT"] if boundaries else [])
    for r in rows:
        r["EG.StartRT"] = "%.3f" % (float(r["EG.ApexRT"]) - 0.06)
        r["EG.EndRT"] = "%.3f" % (float(r["EG.ApexRT"]) + 0.06)
    with open(path, "w") as fh:
        fh.write("\t".join(header) + "\n")
        for r in rows:
            fh.write("\t".join(r[c] for c in header) + "\n")
    return len(rows)


def make_session(tmp, precursors=4, contrasts=None, de_args=(), boundaries=False):
    """Build the session in <tmp>/sn_session: report -> spectronaut_report.py -> run_de.R. Raises on failure."""
    root = os.path.join(tmp, "sn_session")
    inp, output = os.path.join(root, "input"), os.path.join(root, "output")
    os.makedirs(inp, exist_ok=True)
    tsv = os.path.join(inp, "synthetic_Report_BGS Factory Report (Normal).tsv")
    write_report(tsv, precursors, boundaries=boundaries)
    with open(os.path.join(inp, "synthetic_ExperimentSetupOverview_BGS Factory Settings.txt"), "w") as fh:
        fh.write(SETUP)
    with open(os.path.join(root, "conditions.csv"), "w") as fh:
        fh.write("File.Name,Group\n" + "".join("%s,%s\n" % rg for rg in zip(RUNS, GROUPS)))
    report = os.path.join(output, "search", "report.parquet")
    p = subprocess.run([sys.executable, READER, "--report", tsv, "--out", report], capture_output=True, text=True)
    if p.returncode != 0:
        raise AssertionError("spectronaut_report.py failed:\n" + p.stderr[-3000:])
    tables = os.path.join(output, "tables")
    contrasts = list(contrasts or ["B-A", "C-A"])
    p = subprocess.run(["Rscript", RUN_DE, "--input", report, "--metadata", os.path.join(root, "conditions.csv"),
                        "--method", "dpc", "--contrasts", ",".join(contrasts), "--outdir", tables, *de_args],
                       capture_output=True, text=True, cwd=tmp)
    if p.returncode != 0:
        raise AssertionError("run_de.R failed:\n" + p.stderr[-3000:])
    return dict(session=root, output=output, tables=tables, report=report, tsv=tsv, contrasts=contrasts,
                de_stderr=p.stderr)
