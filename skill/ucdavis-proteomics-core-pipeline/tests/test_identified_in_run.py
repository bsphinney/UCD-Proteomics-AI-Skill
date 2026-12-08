#!/usr/bin/env python3
"""Identified.In.Run: a protein counts in a run only where the engine identified it there (#49).

Sage's lfq.parquet traces each identified peptide's MS1 signal into every run, with a global q
(0.0 on every report row); FragPipe's IonQuant match-between-runs writes a quantity in runs where a
protein was never identified. compare_searches.py counted every protein with a quantity > 0, so a
traced value read as a detection: on four DDA runs Sage fell from 82% of proteins in all runs to
20% when only per-run identifications were counted, which reversed the ranking against FragPipe.

Now the Sage and FragPipe DDA adapters write a boolean Identified.In.Run column from the engine's
own PSM table (results.sage.parquet; psm.tsv), readapt_report.py can add it to an older report, and
compare_searches.py counts from it and says which basis each search's counts rest on.

Synthetic fixtures only (public accessions). Needs pyarrow; skipped without it.
"""
import csv
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")
sys.path.insert(0, SCRIPTS)
sys.path.insert(0, HERE)

try:
    import pyarrow as pa
    import pyarrow.parquet as pq
    HAVE_ARROW = True
except ImportError:
    HAVE_ARROW = False

COL = "Identified.In.Run"
RUNS = ["r1", "r2", "r3"]


# ---- Sage -----------------------------------------------------------------------------------
# (peptide, proteins, runs MS/MS identified it in). Every peptide is traced into all three runs.
SAGE_PEPTIDES = [
    ("PEPTIDEAK", "sp|P11111|A_HUMAN", {"r1", "r2", "r3"}),
    ("TRACEDBK", "sp|P22222|B_HUMAN", {"r1"}),                 # traced into r2 and r3 only
]


def write_sage(d, peptides=SAGE_PEPTIDES, results=True, weak=()):
    """lfq.parquet (one row per peptide and run, target + decoy) and results.sage.parquet.
    `weak`: (peptide, run) PSMs written with spectrum_q 0.5 (not an identification)."""
    cols = {k: [] for k in ("peptide", "stripped_peptide", "charge", "proteins", "is_decoy",
                            "q_value", "filename", "intensity")}
    for pep, prot, _ids in peptides:
        for dec in (False, True):
            for r in RUNS:
                for k, v in (("peptide", pep), ("stripped_peptide", pep), ("charge", None),
                             ("proteins", prot), ("is_decoy", dec), ("q_value", 0.001),
                             ("filename", r + ".mzML"), ("intensity", 1000.0 * (0.1 if dec else 1))):
                    cols[k].append(v)
    pq.write_table(pa.table({**cols, "charge": pa.array(cols["charge"], pa.int32()),
                             "q_value": pa.array(cols["q_value"], pa.float32()),
                             "intensity": pa.array(cols["intensity"], pa.float32())}),
                   os.path.join(d, "lfq.parquet"))
    if not results:
        return
    rows = []
    for pep, prot, ids in peptides:
        for r in RUNS:
            if r in ids:
                rows.append((pep, r, 1, False, 0.5 if (pep, r) in weak else 0.001))
        rows.append((pep, "r1", 2, False, 0.001))                  # a rank-2 PSM never identifies
        rows.append((pep, "r2", 1, True, 0.001))                   # a decoy never identifies
    n = len(rows)
    pq.write_table(pa.table({
        "filename": [f"/data/{r[1]}.mzML" for r in rows], "peptide": [r[0] for r in rows],
        "rank": pa.array([r[2] for r in rows], pa.int32()), "is_decoy": [r[3] for r in rows],
        "spectrum_q": pa.array([r[4] for r in rows], pa.float32()),
        "peptide_q": pa.array([0.001] * n, pa.float32()),
        "precursor_ppm": pa.array([1.0] * n, pa.float32()),
        "expmass": [1000.0] * n, "calcmass": [1000.0] * n, "isotope_error": [0.0] * n}),
        os.path.join(d, "results.sage.parquet"))


@unittest.skipUnless(HAVE_ARROW, "pyarrow")
class SageAdapterFlagsWhatMsmsIdentified(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        import run_search
        self.rs = run_search

    def adapt(self, **kw):
        write_sage(self.d, **kw)
        report = self.rs.adapt_sage(self.d)
        t = pq.read_table(report)
        return t, {(r, p): f for r, p, f in zip(
            t["Run"].to_pylist(), t["Protein.Group"].to_pylist(),
            t[COL].to_pylist())} if COL in t.column_names else None

    def test_a_traced_peptide_is_not_identified_where_it_was_traced_to(self):
        t, flags = self.adapt()
        self.assertEqual(t.schema.field(COL).type, pa.bool_())
        self.assertEqual(flags[("r1", "P22222")], True)
        self.assertEqual(flags[("r2", "P22222")], False)       # a quantity, no identification
        self.assertEqual(flags[("r3", "P22222")], False)
        self.assertTrue(all(flags[(r, "P11111")] for r in RUNS))
        # the quantity is still there in every run: nothing about the numbers changed
        self.assertEqual(sorted(t["Run"].to_pylist()), sorted(RUNS * 2))
        self.assertTrue(all(v > 0 for v in t["PG.MaxLFQ"].to_pylist()))

    def test_a_weak_psm_is_not_an_identification(self):
        _t, flags = self.adapt(weak={("TRACEDBK", "r1")})
        self.assertFalse(flags[("r1", "P22222")])

    def test_without_results_there_is_no_column_and_the_report_is_otherwise_the_same(self):
        t, flags = self.adapt(results=False)
        self.assertIsNone(flags)
        self.assertIn("PG.MaxLFQ", t.column_names)
        self.assertIn("Lib.PG.Q.Value", t.column_names)

    def test_the_record_says_what_the_flag_is(self):
        self.adapt()
        with open(os.path.join(self.d, "sage_adapt.json")) as fh:
            rec = json.load(fh)["identified_in_run"]
        self.assertEqual(rec["column"], COL)
        self.assertIn("spectrum_q and peptide_q", rec["rule"])
        self.assertEqual(rec["rows_identified"], 4)            # 3 + 1 peptide x run rows


# ---- FragPipe DDA ---------------------------------------------------------------------------
def write_psm(path, rows):
    """rows: (spectrum, Protein, Protein ID, Mapped Proteins)."""
    with open(path, "w", newline="") as fh:
        w = csv.writer(fh, delimiter="\t")
        w.writerow(["Spectrum", "Peptide", "Protein", "Protein ID", "Mapped Proteins"])
        for spec, prot, pid, mapped in rows:
            w.writerow([spec, "PEPTIDEK", prot, pid, mapped])


@unittest.skipUnless(HAVE_ARROW, "pyarrow")
class FragPipeAdapterFlagsWhatPsmTsvIdentified(unittest.TestCase):
    def setUp(self):
        import fragpipe_quant as fq
        from test_fragpipe_dda_quantity import write_output
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        env = mock.patch.dict(os.environ, {fq.VENV_ENV: os.path.join(self.d, "no_venv")})
        env.start()
        self.addCleanup(env.stop)
        # combined_protein.tsv quantifies P02768, P60709 and Q99999 in every run (match between runs)
        write_output(self.d, RUNS, variants=False)

    def adapt(self):
        import run_search
        t = pq.read_table(run_search.adapt_fragpipe_dda(self.d))
        names = t.column_names
        return t, ({(r, p): f for r, p, f in zip(t["Run"].to_pylist(), t["Protein.Group"].to_pylist(),
                                                 t[COL].to_pylist())} if COL in names else None)

    def test_flags_come_from_psm_tsv_per_run(self):
        write_psm(os.path.join(self.d, "psm.tsv"), [
            ("r1.00001.00001.2", "sp|P02768|ALBU_HUMAN", "P02768", ""),
            ("r2.00001.00001.2", "sp|P02768|ALBU_HUMAN", "P02768", "sp|P60709|ACTB_HUMAN"),
        ])
        t, flags = self.adapt()
        self.assertTrue(flags[("r1", "P02768")])
        self.assertTrue(flags[("r2", "P02768")])
        self.assertFalse(flags[("r3", "P02768")])              # a quantity, never identified
        self.assertTrue(flags[("r2", "P60709")])               # named by a mapped protein
        self.assertFalse(flags[("r1", "P60709")])
        self.assertFalse(any(flags[(r, "Q99999")] for r in RUNS))
        self.assertTrue(all(v > 0 for v in t["PG.MaxLFQ"].to_pylist()))   # quantities untouched

    def test_per_experiment_folders_are_read_too(self):
        os.makedirs(os.path.join(self.d, "r3"))
        write_psm(os.path.join(self.d, "r3", "psm.tsv"),
                  [("anything", "sp|Q99999|ONLYFP_HUMAN", "Q99999", "")])
        _t, flags = self.adapt()
        self.assertTrue(flags[("r3", "Q99999")])
        self.assertFalse(flags[("r1", "Q99999")])

    def test_without_psm_tsv_there_is_no_column(self):
        _t, flags = self.adapt()
        self.assertIsNone(flags)


# ---- compare_searches.py --------------------------------------------------------------------
def write_report(path, rows, flag=True, diann_columns=False):
    """rows: (run, protein group, intensity, identified)."""
    t = {"Run": [r[0] for r in rows], "Protein.Group": [r[1] for r in rows],
         "PG.MaxLFQ": [float(r[2]) for r in rows], "Lib.PG.Q.Value": [0.0] * len(rows)}
    if flag:
        t[COL] = [bool(r[3]) for r in rows]
    if diann_columns:
        t["Ms1.Area"] = [1.0] * len(rows)
        t["RT.Start"] = [1.0] * len(rows)
    pq.write_table(pa.table(t), path)


def compare(out, *searches):
    args = [a for lab, path in searches for a in ("--search", f"{lab}:{path}")]
    r = subprocess.run([sys.executable, os.path.join(SCRIPTS, "compare_searches.py"),
                        "--out", out, *args], capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise AssertionError(r.stderr)
    with open(os.path.join(out, "SEARCH_COMPARISON.md")) as fh:
        return json.loads(r.stdout), fh.read()


def by_label(res):
    return {s["label"]: s for s in res["searches"]}


@unittest.skipUnless(HAVE_ARROW, "pyarrow")
class CompareCountsIdentificationsNotTracedQuantities(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        # P1 identified in every run; P2 identified in r1 only and traced into r2 and r3
        rows = [(r, "P11111", 100.0, True) for r in RUNS] + [
            ("r1", "P22222", 50.0, True), ("r2", "P22222", 48.0, False), ("r3", "P22222", 52.0, False)]
        self.flagged = os.path.join(self.d, "flagged.parquet")
        self.old = os.path.join(self.d, "old.parquet")
        self.diann = os.path.join(self.d, "diann.parquet")
        write_report(self.flagged, rows)
        write_report(self.old, rows, flag=False)
        write_report(self.diann, [r for r in rows if r[3]], flag=False, diann_columns=True)

    def test_a_protein_traced_into_a_run_is_not_counted_there(self):
        res, md = compare(os.path.join(self.d, "o"), ("Flagged", self.flagged), ("Old", self.old))
        f, o = by_label(res)["Flagged"], by_label(res)["Old"]
        self.assertEqual(f["per_run_counts"], {"r1": 2, "r2": 1, "r3": 1})
        self.assertEqual(f["complete_in_all_runs"], 1)                 # only P11111
        self.assertEqual(f["completeness_pct"], 50.0)
        self.assertEqual(o["per_run_counts"], {"r1": 2, "r2": 2, "r3": 2})   # as before
        self.assertEqual(o["completeness_pct"], 100.0)

    def test_the_quantities_are_not_changed(self):
        res, _md = compare(os.path.join(self.d, "o"), ("Flagged", self.flagged), ("Old", self.old))
        f, o = by_label(res)["Flagged"], by_label(res)["Old"]
        self.assertEqual(f["median_cv_pct"], o["median_cv_pct"])
        self.assertEqual(f["quantified_protein_groups"], 2)

    def test_the_basis_of_each_search_is_said(self):
        res, md = compare(os.path.join(self.d, "o"), ("Flagged", self.flagged), ("Old", self.old),
                          ("DIANN", self.diann))
        s = by_label(res)
        self.assertEqual(s["Flagged"]["count_basis"], "identified")
        self.assertEqual(s["Old"]["count_basis"], "quantity")
        self.assertEqual(s["DIANN"]["count_basis"], "run_level_rows")
        self.assertIn("identified in the run", md)
        self.assertIn("traced or transferred from other runs", md)
        self.assertIn("run-level identification", md)
        self.assertIn("not like for like", md)

    def test_searches_on_one_basis_get_no_like_for_like_warning(self):
        _res, md = compare(os.path.join(self.d, "o"), ("A", self.flagged), ("B", self.flagged))
        self.assertNotIn("not like for like", md)


# ---- readapt_report.py ----------------------------------------------------------------------
@unittest.skipUnless(HAVE_ARROW, "pyarrow")
class ReadaptAddsTheColumn(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.sess = os.path.join(self.tmp, "2026-01-01_Synthetic")
        self.search = os.path.join(self.sess, "output", "search")
        os.makedirs(self.search)
        with open(os.path.join(self.sess, "session.json"), "w") as fh:
            json.dump({}, fh)
        self.report = os.path.join(self.search, "report.parquet")

    def make_old_report(self, results=True):
        """A Sage report written before the column existed: declares its quantity, no flag."""
        with open(os.path.join(self.search, "results.json"), "w") as fh:
            json.dump({"version": "0.14.6", "quant": {"lfq": True}}, fh)
        write_sage(self.search, results=results)
        import run_search
        run_search.ENGINE_VERSION = None
        run_search.adapt_sage(self.search)
        t = pq.read_table(self.report)
        pq.write_table(t.drop_columns([COL]) if COL in t.column_names else t, self.report)

    def record(self, **kw):
        files = [os.path.join(self.tmp, f"{r}.mzML") for r in RUNS]
        paths = {}
        for k in ("tools", "bundle", "params"):
            paths[k] = os.path.join(self.tmp, k + ".json")
            with open(paths[k], "w") as fh:
                fh.write("{}")
        rec = {"engine": "sage", "tools": paths["tools"], "bundle": paths["bundle"],
               "params_file": paths["params"], "fasta": "x.fasta", "files": files, **kw}
        with open(os.path.join(self.search, "search_provenance.json"), "w") as fh:
            json.dump(rec, fh)

    def test_an_old_sage_report_with_its_psm_table_is_readapted(self):
        import readapt_report
        self.make_old_report()
        self.record()
        a = readapt_report.assess_identified(self.report)
        self.assertEqual(a["action"], "readapt")
        self.assertIn("--add-identified-column", a["command"])
        self.assertIn("--adapt-only", a["argv"])

    def test_the_run_adds_the_column_and_keeps_the_old_report(self):
        import readapt_report
        self.make_old_report()
        self.record()

        def fake_adapt(argv, **_kw):                 # run_search.py --adapt-only, in process
            import run_search
            run_search.adapt_sage(self.search)
            return subprocess.CompletedProcess(argv, 0, "", "")
        with mock.patch.object(readapt_report.subprocess, "run", fake_adapt):
            code, res = readapt_report.run(self.report, add_identified=True)
        self.assertEqual(code, 0)
        self.assertEqual(res["action"], "readapted")
        self.assertIn(COL, pq.read_schema(self.report).names)
        self.assertTrue(os.path.isfile(res["old_report"]))
        self.assertNotIn(COL, pq.read_schema(res["old_report"]).names)

    def test_no_psm_table_is_a_proceed(self):
        import readapt_report
        self.make_old_report(results=False)
        self.record()
        a = readapt_report.assess_identified(self.report)
        self.assertEqual(a["action"], "proceed")
        self.assertIn("no PSM table", a["why"])

    def test_a_report_with_the_column_and_a_diann_report_are_left_alone(self):
        import readapt_report
        write_report(self.report, [("r1", "P11111", 1.0, True)])
        self.assertEqual(readapt_report.assess_identified(self.report)["action"], "proceed")
        write_report(self.report, [("r1", "P11111", 1.0, False)], flag=False)
        self.record(engine="diann")
        self.assertEqual(readapt_report.assess_identified(self.report)["action"], "proceed")

    def test_a_finalized_session_is_never_written_to(self):
        import readapt_report
        import report_files
        self.make_old_report()
        self.record()
        with open(os.path.join(self.sess, report_files.FINALIZED_RECORD), "w") as fh:
            fh.write("{}")
        self.assertEqual(readapt_report.assess_identified(self.report)["action"], "proceed")


if __name__ == "__main__":
    unittest.main()
