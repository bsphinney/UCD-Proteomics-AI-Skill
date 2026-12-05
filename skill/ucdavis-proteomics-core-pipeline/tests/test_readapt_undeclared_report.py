#!/usr/bin/env python3
"""An adapted report made before skill 2.9 declares no quantity; the skill re-adapts it before its
DE (SKILL_OPEN_DEFECTS "N2", Core director's decision 2026-12-04).

Such a report (Sage, FragPipe, AlphaDIA, Radiant) has no delimp.quantity.* parquet metadata, so a
DE re-run on it was described as DIA-NN's ("MaxLFQ + limma", "DIA-NN PG.MaxLFQ"). Now run_de.R asks
readapt_report.py first and refuses (exit 4, reason and exact command on stderr); the command
re-adapts with run_search.py --adapt-only built from search_provenance.json, keeps the old report,
and records the decision. A report DIA-NN wrote is untouched; a finalized session is never written to.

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


if __name__ == "__main__":
    unittest.main()
