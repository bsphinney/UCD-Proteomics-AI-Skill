#!/usr/bin/env python3
"""An adapted report made before skill 2.9 declares no quantity; the skill re-adapts it before its
DE (SKILL_OPEN_DEFECTS "N2", Core director's decision 2026-12-04).

Such a report (Sage, FragPipe, AlphaDIA, Radiant) has no delimp.quantity.* parquet metadata, so a
DE re-run on it was described as DIA-NN's ("MaxLFQ + limma", "DIA-NN PG.MaxLFQ"). Now run_de.R asks
readapt_report.py first and refuses (exit 4, reason and exact command on stderr); the command
re-adapts with run_search.py --adapt-only built from search_provenance.json, keeps the old report,
and records the decision. A report DIA-NN wrote is untouched; a finalized session is never written to.

A report copied on its own (no search record, no engine output beside it) runs: its DIA-NN-only
columns (readapt_report.DIANN_ONLY_COLUMNS) say DIA-NN wrote it, and without them the DE record
(de_provenance.json report_origin), methods.txt and the Methods say the engine is not recorded and
never name DIA-NN (SKILL_OPEN_DEFECTS, fixed 2026-12-07).

Synthetic Sage-shaped fixtures only (test_sage_de_describes_itself.write_sage_lfq). Needs pyarrow;
the DE cases also need R with limma/arrow. Hermetic.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")
sys.path.insert(0, SCRIPTS)
sys.path.insert(0, HERE)

from test_run_de_contaminants import SYNTH_R, r_has, rscript   # noqa: E402

try:
    import pyarrow as pa
    import pyarrow.parquet as pq
    from test_sage_de_describes_itself import GROUPS, NEEDS, RUNS, write_sage_lfq
    HAVE_ARROW = True
except ImportError:
    HAVE_ARROW = False
    NEEDS = ("limma", "arrow", "dplyr", "tidyr", "jsonlite")

READAPT = os.path.join(SCRIPTS, "readapt_report.py")
DIANN_BANNER = "DIA-NN 2.7.0 Academia  (Data-Independent Acquisition by Neural Networks)\n"


def declares(report):
    return any(k.startswith(b"delimp.quantity.") for k in (pq.read_schema(report).metadata or {}))


def sha(path):
    import readapt_report
    return readapt_report.sha256(path)


def readapt(*args):
    return subprocess.run([sys.executable, READAPT, *args], capture_output=True, text=True,
                          timeout=300)


class Session:
    """<tmp>/<session>/{session.json, output/search/...}: a Sage search whose report was adapted
    "before 2.9" (its declaration stripped), with the record run_search.py writes."""

    def __init__(self, record=True, finalized=False, adapt=True):
        self.tmp = tempfile.mkdtemp()
        self.sess = os.path.join(self.tmp, "2026-01-01_Synthetic")
        self.search = os.path.join(self.sess, "output", "search")
        os.makedirs(self.search)
        os.makedirs(os.path.join(self.sess, "input"))
        with open(os.path.join(self.sess, "session.json"), "w") as fh:
            json.dump({}, fh)
        with open(os.path.join(self.search, "results.json"), "w") as fh:
            json.dump({"version": "0.14.6", "quant": {"lfq": True}}, fh)
        write_sage_lfq(os.path.join(self.search, "lfq.parquet"))
        self.report = os.path.join(self.search, "report.parquet")
        if adapt:
            import run_search
            run_search.ENGINE_VERSION = None
            run_search.adapt_sage(self.search)
            tbl = pq.read_table(self.report)                     # as adapted before 2.9: no declaration
            pq.write_table(tbl.replace_schema_metadata({}), self.report)
        inp = os.path.join(self.sess, "input")
        self.paths = {k: os.path.join(inp, k) for k in ("tools.json", "workflow.manifest.json",
                                                         "sage_config.json", "search.fasta")}
        for p in self.paths.values():
            with open(p, "w") as fh:
                fh.write("{}" if p.endswith(".json") else ">sp|P00001|X_HUMAN\nMK\n")
        with open(self.paths["sage_config.json"], "w") as fh:
            json.dump({"quant": {"lfq": True}}, fh)
        if record:
            with open(os.path.join(self.search, "search_provenance.json"), "w") as fh:
                json.dump({"engine": "sage", "version": "v0.14.7", "tools": self.paths["tools.json"],
                           "bundle": self.paths["workflow.manifest.json"],
                           "params_file": self.paths["sage_config.json"],
                           "fasta": self.paths["search.fasta"],
                           "files": [f"/raw/{r}.mzML" for r in RUNS]}, fh)
        if finalized:
            with open(os.path.join(self.sess, "output", "FINALIZED.json"), "w") as fh:
                json.dump({"schema": "finalized"}, fh)

    def stale(self):
        return [f for f in os.listdir(self.search) if ".stale-" in f]

    def de(self, outdir):
        with open(os.path.join(self.tmp, "conditions.csv"), "w") as fh:
            fh.write("File.Name,Group\n" + "".join(f"{r},{g}\n" for r, g in zip(RUNS, GROUPS)))
        return subprocess.run(["Rscript", os.path.join(SCRIPTS, "run_de.R"), "--input", self.report,
                               "--metadata", "conditions.csv", "--method", "maxlfq",
                               "--outdir", outdir], capture_output=True, text=True, cwd=self.tmp,
                              timeout=600)


@unittest.skipUnless(HAVE_ARROW, "needs pyarrow")
class ReadaptUndeclaredReport(unittest.TestCase):
    def make(self, **kw):
        s = Session(**kw)
        self.addCleanup(shutil.rmtree, s.tmp, True)
        return s

    def test_check_asks_for_the_readapt(self):
        s = self.make()
        c = json.loads(readapt("check", "--report", s.report).stdout)
        self.assertEqual(c["action"], "readapt", c)
        self.assertIn("readapt_report.py run --report", c["command"])
        self.assertFalse(declares(s.report))

    def test_run_readapts_keeps_the_old_report_and_logs_the_decision(self):
        s = self.make()
        old = sha(s.report)
        r = readapt("run", "--report", s.report)
        self.assertEqual(r.returncode, 0, r.stderr[-1500:])
        self.assertTrue(declares(s.report))
        self.assertEqual(len(s.stale()), 1)
        kept = os.path.join(s.search, s.stale()[0])
        self.assertEqual(sha(kept), old)                         # the old file is kept, not deleted
        rec = json.load(open(os.path.join(s.search, "search_provenance.json")))["readapt"]
        self.assertEqual(rec["old_sha256"], old)
        self.assertEqual(rec["new_sha256"], sha(s.report))
        self.assertNotEqual(rec["old_sha256"], rec["new_sha256"])
        self.assertIn("--adapt-only", rec["ran"])
        log = open(os.path.join(s.sess, "logs", "decisions.md")).read()
        for needle in ("Re-adapted", old, rec["new_sha256"], "--adapt-only", rec["when"]):
            self.assertIn(needle, log)
        # asked again: nothing more to do
        self.assertEqual(json.loads(readapt("check", "--report", s.report).stdout)["action"], "proceed")

    def test_a_report_diann_wrote_is_left_alone(self):
        s = self.make(record=False, adapt=False)
        for f in ("lfq.parquet", "results.json"):
            os.remove(os.path.join(s.search, f))
        pq.write_table(pa.table({"Run": ["r1"], "Protein.Group": ["P1"], "PG.MaxLFQ": [1.0]}),
                       s.report)
        with open(os.path.join(s.search, "report.log.txt"), "w") as fh:
            fh.write(DIANN_BANNER)
        before = (sha(s.report), os.stat(s.report).st_mtime_ns)
        c = json.loads(readapt("check", "--report", s.report).stdout)
        self.assertEqual(c["action"], "proceed", c)
        self.assertIn("DIA-NN wrote", c["why"])
        r = readapt("run", "--report", s.report)
        self.assertEqual(r.returncode, 0)
        self.assertEqual((sha(s.report), os.stat(s.report).st_mtime_ns), before)
        self.assertEqual(s.stale(), [])
        self.assertFalse(os.path.exists(os.path.join(s.sess, "logs")))

    def assess_without_pyarrow(self, report):
        """check's decision on a Python that cannot import pyarrow (in-process, the import mocked)."""
        import readapt_report
        from unittest import mock
        with mock.patch.object(readapt_report, "declares_quantity",
                               side_effect=ImportError("No module named 'pyarrow'")):
            return readapt_report.assess(report)

    def test_without_pyarrow_a_diann_report_still_proceeds(self):
        s = self.make(record=False, adapt=False)
        for f in ("lfq.parquet", "results.json"):
            os.remove(os.path.join(s.search, f))
        pq.write_table(pa.table({"Run": ["r1"], "Protein.Group": ["P1"], "PG.MaxLFQ": [1.0]}),
                       s.report)
        with open(os.path.join(s.search, "report.log.txt"), "w") as fh:
            fh.write(DIANN_BANNER)
        c = self.assess_without_pyarrow(s.report)
        self.assertEqual(c["action"], "proceed", c)

    def test_without_pyarrow_an_adapters_report_stops_and_says_why(self):
        c = self.assess_without_pyarrow(self.make().report)
        self.assertEqual(c["action"], "stop", c)
        self.assertIn("pyarrow", c["why"])

    def test_no_search_record_stops_with_the_reason_and_the_command(self):
        s = self.make(record=False)
        before = sha(s.report)
        r = readapt("run", "--report", s.report)
        self.assertEqual(r.returncode, 4, r.stdout + r.stderr)
        self.assertIn("no search record", r.stderr)
        self.assertIn("run_search.py", r.stderr)
        self.assertIn("--adapt-only", r.stderr)
        self.assertEqual((sha(s.report), s.stale()), (before, []))

    def test_a_record_that_cannot_rebuild_the_command_stops(self):
        s = self.make()
        os.remove(s.paths["sage_config.json"])                    # the params file is gone
        before = sha(s.report)
        r = readapt("run", "--report", s.report)
        self.assertEqual(r.returncode, 4, r.stdout + r.stderr)
        self.assertIn("params_file", r.stderr)
        self.assertIn("--adapt-only", r.stderr)
        self.assertEqual((sha(s.report), s.stale()), (before, []))

    def test_a_failed_adapt_puts_the_old_report_back(self):
        s = self.make()
        os.remove(os.path.join(s.search, "lfq.parquet"))          # the engine's output is gone
        before = sha(s.report)
        r = readapt("run", "--report", s.report)
        self.assertEqual(r.returncode, 4, r.stdout + r.stderr)
        self.assertIn("failed", r.stderr)
        self.assertEqual((sha(s.report), s.stale()), (before, []))

    def alone(self, extra=()):
        """The adapted report on its own: no search record, no engine output, no log beside it
        (copied on its own), optionally with some DIA-NN-only columns added."""
        s = self.make(record=False)
        for f in ("lfq.parquet", "results.json"):
            os.remove(os.path.join(s.search, f))
        if extra:
            tbl = pq.read_table(s.report)
            for c in extra:
                tbl = tbl.append_column(c, pa.array([1.0] * tbl.num_rows))
            pq.write_table(tbl, s.report)
        return s

    def test_a_report_nothing_identifies_proceeds_as_unrecorded(self):
        s = self.alone()
        c = json.loads(readapt("check", "--report", s.report).stdout)
        self.assertEqual((c["action"], c["engine"]), ("proceed", "unrecorded"), c)
        self.assertNotIn("DIA-NN", c["why"])                     # the evidence the Methods quote

    def test_one_diann_only_column_is_not_enough(self):
        import readapt_report
        s = self.alone(extra=readapt_report.DIANN_ONLY_COLUMNS[:readapt_report.MIN_DIANN_COLUMNS - 1])
        c = json.loads(readapt("check", "--report", s.report).stdout)
        self.assertEqual(c["engine"], "unrecorded", c)

    def test_columns_only_diann_writes_identify_a_diann_report(self):
        import readapt_report
        cols = ("iRT", "Predicted.RT")
        self.assertTrue(set(cols) <= set(readapt_report.DIANN_ONLY_COLUMNS))
        s = self.alone(extra=cols)
        c = json.loads(readapt("check", "--report", s.report).stdout)
        self.assertEqual((c["action"], c["engine"]), ("proceed", "DIA-NN"), c)
        self.assertIn("iRT, Predicted.RT", c["why"])

    def test_columns_never_override_the_search_record(self):
        """Records first: a Sage search record still asks for the re-adapt, whatever the columns."""
        s = self.make()
        tbl = pq.read_table(s.report)
        for col in ("iRT", "Predicted.RT", "Ms1.Area"):
            tbl = tbl.append_column(col, pa.array([1.0] * tbl.num_rows))
        pq.write_table(tbl, s.report)
        self.assertEqual(json.loads(readapt("check", "--report", s.report).stdout)["action"],
                         "readapt")

    def test_every_proceed_answer_names_its_engine(self):
        s = self.make()
        self.assertEqual(readapt("run", "--report", s.report).returncode, 0)
        self.assertEqual(json.loads(readapt("check", "--report", s.report).stdout)["engine"],
                         "declared")
        tsv = os.path.join(s.tmp, "report.tsv")
        with open(tsv, "w") as fh:
            fh.write("Run\tProtein.Group\n")
        self.assertIsNone(json.loads(readapt("check", "--report", tsv).stdout)["engine"])

    def test_no_converter_writes_a_diann_only_column(self):
        """The evidence the column rule rests on: no converter in the skill names one of them --
        run_search.py's adapters, radiant_to_delimp.py and spectronaut_report.py, read as source."""
        import re
        import readapt_report
        for name in ("run_search.py", "radiant_to_delimp.py", "spectronaut_report.py"):
            src = open(os.path.join(SCRIPTS, name)).read()
            for col in readapt_report.DIANN_ONLY_COLUMNS:
                self.assertIsNone(re.search(r"[\"']%s[\"']" % re.escape(col), src),
                                  f"{name} names {col}: it can no longer identify DIA-NN")

    def test_a_finalized_session_is_not_modified(self):
        s = self.make(finalized=True)
        before = sha(s.report)
        prov = open(os.path.join(s.search, "search_provenance.json")).read()
        r = readapt("run", "--report", s.report)
        self.assertEqual(r.returncode, 4, r.stdout + r.stderr)
        self.assertIn("finalized", r.stderr)
        self.assertIn("--reanalysis-of", r.stderr)
        self.assertEqual((sha(s.report), s.stale()), (before, []))
        self.assertEqual(open(os.path.join(s.search, "search_provenance.json")).read(), prov)
        self.assertFalse(os.path.exists(os.path.join(s.sess, "logs")))


@unittest.skipUnless(HAVE_ARROW and r_has(*NEEDS), "needs pyarrow and R with " + "/".join(NEEDS))
class RunDeAsksFirst(unittest.TestCase):
    def test_run_de_refuses_then_runs_after_the_readapt_and_names_sage(self):
        s = Session()
        self.addCleanup(shutil.rmtree, s.tmp, True)
        out = os.path.join(s.tmp, "de")
        p = s.de(out)
        self.assertEqual(p.returncode, 4, p.stderr[-1500:])      # was 0, and a DIA-NN description
        self.assertIn("readapt_report.py run --report", p.stderr)
        self.assertFalse(os.path.exists(os.path.join(out, "de_provenance.json")))
        self.assertEqual(readapt("run", "--report", s.report).returncode, 0)
        p = s.de(out)
        self.assertEqual(p.returncode, 0, p.stderr[-2000:])
        prov = json.load(open(os.path.join(out, "de_provenance.json")))
        self.assertEqual(prov["declared_quantity"]["level"], "peptide")
        self.assertNotIn("DIA-NN", open(os.path.join(out, "methods.txt")).read())

    def test_a_diann_report_with_its_log_runs_as_before(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        rscript(f'OUT <- "{tmp}"\n' + SYNTH_R)
        with open(os.path.join(tmp, "report.log.txt"), "w") as fh:
            fh.write(DIANN_BANNER)
        p = subprocess.run(["Rscript", os.path.join(SCRIPTS, "run_de.R"), "--input",
                            os.path.join(tmp, "report.parquet"), "--metadata", "conditions.csv",
                            "--method", "maxlfq", "--outdir", os.path.join(tmp, "de")],
                           capture_output=True, text=True, cwd=tmp, timeout=600)
        if not os.path.isfile(os.path.join(tmp, "conditions.csv")):
            self.skipTest("SYNTH_R writes no conditions.csv here")
        self.assertEqual(p.returncode, 0, p.stderr[-2000:])

    def test_a_diann_report_without_its_log_is_still_diann_s(self):
        """(a) A DIA-NN-layout report copied without its log: its DIA-NN-only columns (SYNTH_R
        carries two) say who wrote it, and the DE is described as DIA-NN's, as before."""
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        rscript(f'OUT <- "{tmp}"\n' + SYNTH_R)
        out = os.path.join(tmp, "de")
        p = subprocess.run(["Rscript", os.path.join(SCRIPTS, "run_de.R"), "--input",
                            os.path.join(tmp, "report.parquet"), "--metadata", "conditions.csv",
                            "--method", "maxlfq", "--outdir", out],
                           capture_output=True, text=True, cwd=tmp, timeout=600)
        self.assertEqual(p.returncode, 0, p.stderr[-2000:])
        prov = json.load(open(os.path.join(out, "de_provenance.json")))
        self.assertEqual((prov["report_origin"]["engine"], prov["report_origin"]["recorded"]),
                         ("DIA-NN", True), prov["report_origin"])
        self.assertIn("iRT", prov["report_origin"]["evidence"])
        self.assertEqual((prov["display_label"], prov["rollup_method"]),
                         ("MaxLFQ + limma", "DIA-NN PG.MaxLFQ"))
        methods = open(os.path.join(out, "methods.txt")).read()
        self.assertIn("DIA-NN PG.MaxLFQ", methods)
        self.assertNotIn("NOT RECORDED [confirm] --", methods)
        import make_methods
        self.assertNotIn("not recorded", make_methods.de_paragraph(prov).split(".")[1])

    def test_a_report_nothing_identifies_runs_and_names_no_engine(self):
        """(b) An adapted report made before 2.9, copied on its own (no declaration, no search
        record, no engine output, no DIA-NN-only columns): the DE runs as before, but its record
        and both Methods say the engine is not recorded and never name DIA-NN."""
        s = Session(record=False)
        self.addCleanup(shutil.rmtree, s.tmp, True)
        for f in ("lfq.parquet", "results.json"):
            os.remove(os.path.join(s.search, f))
        out = os.path.join(s.tmp, "de")
        p = s.de(out)
        self.assertEqual(p.returncode, 0, p.stderr[-2000:])
        prov = json.load(open(os.path.join(out, "de_provenance.json")))
        self.assertEqual((prov["report_origin"]["engine"], prov["report_origin"]["recorded"]),
                         ("unrecorded", False), prov["report_origin"])
        self.assertIsNone(prov.get("declared_quantity"))
        for k in ("display_label", "rollup_method", "citation", "caveat", "plain_language"):
            self.assertNotIn("DIA-NN", prov[k], k)
            self.assertIn("not recorded", prov[k], k)
        methods = open(os.path.join(out, "methods.txt")).read()
        self.assertNotIn("DIA-NN", methods)
        self.assertIn("Report engine : NOT RECORDED [confirm]", methods)
        import make_methods
        para = make_methods.de_paragraph(prov)
        self.assertNotIn("DIA-NN", para)
        self.assertIn("Search engine that wrote the analysed report: " + make_methods.NOT_RECORDED,
                      para)
        self.assertIn(prov["report_origin"]["evidence"], para)       # worded from the record
        self.assertNotIn("DIA-NN", open(os.path.join(out, "reproducibility_log.R")).read()
                         if os.path.isfile(os.path.join(out, "reproducibility_log.R")) else "")

    @unittest.skipUnless(r_has("limpa"), "needs R with limpa")
    def test_a_precursor_report_nothing_identifies_is_not_named_diann_by_dpc(self):
        """(b, dpc) The same rule on the precursor route: SYNTH_R without its DIA-NN-only columns
        and without a log (radiant_to_delimp.py's output has this shape too)."""
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        rscript(f'OUT <- "{tmp}"\n' + SYNTH_R)
        rep = os.path.join(tmp, "report.parquet")
        pq.write_table(pq.read_table(rep).drop_columns(["iRT", "Predicted.RT"]), rep)
        out = os.path.join(tmp, "de")
        p = subprocess.run(["Rscript", os.path.join(SCRIPTS, "run_de.R"), "--input", rep,
                            "--metadata", "conditions.csv", "--method", "dpc", "--outdir", out],
                           capture_output=True, text=True, cwd=tmp, timeout=900)
        self.assertEqual(p.returncode, 0, p.stderr[-2000:])
        prov = json.load(open(os.path.join(out, "de_provenance.json")))
        self.assertIs(prov["report_origin"]["recorded"], False)
        import make_methods
        for text in (open(os.path.join(out, "methods.txt")).read(), make_methods.de_paragraph(prov),
                     open(os.path.join(out, "reproducibility_log.R")).read()):
            self.assertNotIn("DIA-NN", text)
        self.assertIn("not recorded", prov["rollup_method"])


if __name__ == "__main__":
    unittest.main()
