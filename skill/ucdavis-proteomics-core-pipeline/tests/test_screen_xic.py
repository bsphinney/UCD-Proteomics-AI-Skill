#!/usr/bin/env python3
"""The protein screen's XICs (design section 5.9): one reader, screen_xic.py, for DIA-NN's and Spectronaut's files.

Checked on made-up files in each engine's layout (xic_fixture.py): the right reader runs for the engine the
report's record names; intensities and times are the stored ones, unrounded, never smoothed and never
filled; the report's apex, peak window and predicted retention time ride with each cell; a run without a file and a precursor without a trace are left out and listed; DIA-NN's "index" rows
are not traces. Then end to end on the synthetic DIA-NN and Spectronaut sessions (make_screen_data.R ->
make_protein_screen.py -> headless Chrome): the manifest describes the block and hashes its parts, the page
draws one panel per sample, says which have no trace, and a Spectronaut page never says DIA-NN.
"""
import gzip
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")
sys.path.insert(0, SCRIPTS)
sys.path.insert(0, HERE)

import screen_xic as sx  # noqa: E402
import xic_fixture as xf  # noqa: E402

try:
    import pyarrow  # noqa: F401
    HAVE_ARROW = True
except ImportError:
    HAVE_ARROW = False


def job(samples, proteins):
    return {"samples": samples, "parts": [{"name": "part-0001.json.gz", "proteins": proteins}]}


def read_part(out, name="part-0001.json.gz"):
    with gzip.open(os.path.join(out, "xic", name), "rt") as fh:
        return json.load(fh)


def f32(x):
    """x as float32 (the type both engines store), back as a Python float."""
    import struct
    return struct.unpack("<f", struct.pack("<f", x))[0]


def same32(got, want):
    """Each written number reads back as the very float32 the file holds: nothing rounded."""
    return len(got) == len(want) and all(f32(g) == f32(w) for g, w in zip(got, want))


class Numbers(unittest.TestCase):
    def test_intensity_text_is_the_stored_value_unrounded(self):
        xs = [f32(x) for x in (0.0, 451.00876, 21015.0, 0.9892, 9876.0, 1234567.0, 3.2e-05, 10633.452, 463187.5)]
        self.assertEqual([sx.num(x) for x in xs],
                         ["0", "451.00876", "21015", "0.9892", "9876", "1234567", "3.2e-05", "10633.452", "463187.5"])
        for x in xs:
            self.assertEqual(f32(json.loads(sx.num(x))), x)               # reads back as the same float32
        self.assertEqual(sx.num(0.1 + 0.2, f32=False), "0.30000000000000004")   # a float64 column: written in full
        self.assertEqual(sx.num(float("nan")), "null")                      # not a number: no value made up

    def test_a_cell_carries_the_reports_predicted_retention_time(self):
        self.assertEqual(json.loads("{" + sx.cell_extra(True, [12.5, 12.4, 12.6, 12.43], (12.2, 12.8))[1:] + "}"),
                         {"found": 1, "apex": 12.5, "win": [12.4, 12.6], "pred": 12.43, "apex_in": 1})
        self.assertEqual(json.loads("{" + sx.cell_extra(True, [12.5, None, None, None])[1:] + "}"),
                         {"found": 1, "apex": 12.5})                         # not recorded: not made up

    def test_engine_names(self):
        self.assertEqual([sx.engine_of(e) for e in ("DIA-NN", "Spectronaut", "DIA-NN (FragPipe)", "Sage", None)],
                         ["DIA-NN", "Spectronaut", "DIA-NN", None, None])


@unittest.skipUnless(HAVE_ARROW, "pyarrow is needed to write DIA-NN's parquet files")
class DiannReader(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.search = os.path.join(self.tmp, "search")
        self.report = os.path.join(self.search, "report.parquet")
        os.makedirs(self.search)
        self.tr = {run: xf.make_traces(["AAAK2", "CCCK3", "EEEK2"], "DIA-NN", seed=i)
                   for i, run in enumerate(("R1", "R2", "R3"))}
        del self.tr["R2"]["CCCK3"]                       # no trace of CCCK3 in R2
        for t, run in enumerate(("R1", "R2", "R3")):     # the skill's parallel chain: xic/t<N>_xic/<run>.xic.parquet
            xf.write_diann(os.path.join(self.search, "xic", "t%d_xic" % t, run + ".xic.parquet"), self.tr[run],
                           shuffle=(run == "R3"))
        self.out = os.path.join(self.tmp, "screen_data")
        rt1 = self.tr["R1"]["AAAK2"][0][2]                # the report's rows: apex in R1's trace, and in R2
        self.apex = round(rt1[len(rt1) // 2], 4)        # one outside it; no row in R3 or R4
        self.job = job(["R1", "R2", "R3", "R4"],
                       {"P1": [["AAAK2", "AAAK2", {"R1": [self.apex, self.apex - 0.05, self.apex + 0.05],
                                                   "R2": [99.0, None, None]}], ["CCCK3", "CCCK3"]],
                        "P2": [["GGGK2", "GGGK2"]]})

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_reads_every_run_and_writes_the_stored_values(self):
        s = sx.extract("DIA-NN", self.report, None, self.job, self.out)
        self.assertTrue(s["built"])
        self.assertEqual((s["engine"], s["rt_unit"]), ("DIA-NN", "minutes"))
        self.assertIn("--xic", s["source"])
        self.assertEqual(s["runs_without_file"], ["R4"])
        self.assertEqual(sorted(s["files"]), ["R1", "R2", "R3"])
        self.assertEqual(s["files"]["R1"]["sha256"], sx.sha256_file(os.path.join(self.search, "xic", "t0_xic",
                                                                                   "R1.xic.parquet")))
        self.assertEqual(s["left_out"], {"index_rows": 8})       # one per precursor and file (3 + 2 + 3): not traces
        # 3 precursors x 4 runs: traced 5; CCCK3 in R2 and GGGK2 in R1-R3 not in their files; R4 has no file
        self.assertEqual((s["precursor_samples_traced"], s["precursor_samples_without_trace"]), (5, 7))
        self.assertEqual(s["cells"], {"found": {"traced": 2},
                                      "not found": {"traced": 3, "not in file": 4, "no file": 3}})
        self.assertEqual(s["parts"]["xic/part-0001.json.gz"],
                         sx.sha256_file(os.path.join(self.out, "xic", "part-0001.json.gz")))
        part = read_part(self.out)
        self.assertEqual(sorted(part), ["P1", "P2"])
        # a cell for every run, traced or not, and why not
        self.assertEqual(part["P2"]["GGGK2"], {"R1": {"none": "not in file", "found": 0},
                                               "R2": {"none": "not in file", "found": 0},
                                               "R3": {"none": "not in file", "found": 0},
                                               "R4": {"none": "no file", "found": 0}})
        self.assertEqual(sorted(part["P1"]["AAAK2"]), ["R1", "R2", "R3", "R4"])
        self.assertEqual(part["P1"]["CCCK3"]["R2"], {"none": "not in file", "found": 0})
        self.assertIn("tr", part["P1"]["CCCK3"]["R3"])
        a = part["P1"]["AAAK2"]                                  # the report's apex and window, as recorded
        self.assertEqual((a["R1"]["found"], a["R1"]["apex"], a["R1"]["apex_in"]), (1, self.apex, 1))
        self.assertEqual(a["R1"]["win"], [round(self.apex - 0.05, 4), round(self.apex + 0.05, 4)])
        self.assertEqual((a["R2"]["found"], a["R2"]["apex"], a["R2"]["apex_in"]), (1, 99, 0))
        self.assertNotIn("win", a["R2"])                         # not recorded: not made up
        self.assertEqual(a["R3"]["found"], 0)
        self.assertNotIn("apex", a["R3"])
        self.assertEqual(a["R4"], {"none": "no file", "found": 0})
        for run in ("R1", "R3"):                                 # R3's rows were written out of order
            cell = part["P1"]["AAAK2"][run]
            got = {lab: (lvl, cell["rt"][g], v) for lab, lvl, g, v in cell["tr"]}
            want = {lab: (lvl, rt, v) for lab, lvl, rt, v in self.tr[run]["AAAK2"]}
            self.assertEqual(sorted(got), sorted(want))
            for lab, (lvl, rt, v) in want.items():
                self.assertEqual(got[lab][0], lvl)
                self.assertEqual(len(got[lab][2]), len(v))       # not a point added or dropped
                self.assertTrue(same32(got[lab][2], v), lab)          # as stored, unrounded
                self.assertTrue(same32(got[lab][1], rt), lab)
            self.assertEqual(len(cell["rt"]), 2)                 # the fragments share one time axis, MS1 has its own
        self.assertNotIn("index", json.dumps(part))

    def test_a_single_shot_search_keeps_its_xics_in_report_xic(self):
        shutil.move(os.path.join(self.search, "xic", "t0_xic"), os.path.join(self.search, "report_xic"))
        shutil.rmtree(os.path.join(self.search, "xic"))
        s = sx.extract("DIA-NN", self.report, None, self.job, self.out)
        self.assertEqual(sorted(s["files"]), ["R1"])

    def test_xic_folder_given(self):
        other = os.path.join(self.tmp, "elsewhere")
        shutil.move(os.path.join(self.search, "xic"), other)
        with self.assertRaises(sx.Unbuilt) as cm:
            sx.extract("DIA-NN", self.report, None, self.job, self.out)
        self.assertIn("--xic", str(cm.exception))
        s = sx.extract("DIA-NN", self.report, other, self.job, self.out)
        self.assertEqual(sorted(s["files"]), ["R1", "R2", "R3"])

    def test_two_files_for_one_run_leave_that_run_out(self):
        xf.write_diann(os.path.join(self.search, "xic", "t9_xic", "R1.xic.parquet"), self.tr["R1"])
        s = sx.extract("DIA-NN", self.report, None, self.job, self.out)
        self.assertEqual(s["runs_in_two_files"], ["R1"])
        self.assertIn("R1", s["runs_without_file"])
        self.assertEqual(read_part(self.out)["P1"]["AAAK2"]["R1"]["none"], "two files")

    def test_an_unreadable_file_costs_its_run_only(self):
        with open(os.path.join(self.search, "xic", "t1_xic", "R2.xic.parquet"), "wb") as fh:
            fh.write(b"not parquet")
        s = sx.extract("DIA-NN", self.report, None, self.job, self.out)
        self.assertEqual(list(s["unreadable"]), ["R2.xic.parquet"])
        self.assertEqual(s["runs_without_file"], ["R2", "R4"])
        self.assertEqual(read_part(self.out)["P1"]["AAAK2"]["R2"]["none"], "unreadable")

    def test_the_reader_is_the_reports_engine_not_the_files(self):
        with self.assertRaises(sx.Unbuilt) as cm:        # Spectronaut's report: DIA-NN's files are not its XICs
            sx.extract("Spectronaut", self.report, os.path.join(self.search, "xic"), self.job, self.out)
        self.assertIn("XIC databases", str(cm.exception))
        with self.assertRaises(sx.Unbuilt) as cm:
            sx.extract("Sage", self.report, None, self.job, self.out)
        self.assertIn("DIA-NN and Spectronaut only", str(cm.exception))

    def test_no_run_of_the_analysis(self):
        with self.assertRaises(sx.Unbuilt) as cm:
            sx.extract("DIA-NN", self.report, None, job(["X1"], {"P1": [["AAAK2", "AAAK2"]]}), self.out)
        self.assertIn("matches a run of this analysis", str(cm.exception))

    def test_cli_prints_the_summary(self):
        jf = os.path.join(self.tmp, "job.json")
        with open(jf, "w") as fh:
            json.dump(self.job, fh)
        p = subprocess.run([sys.executable, os.path.join(SCRIPTS, "screen_xic.py"), "--engine", "DIA-NN", "--report",
                            self.report, "--job", jf, "--out-dir", self.out], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(json.loads(p.stdout)["built"])
        p = subprocess.run([sys.executable, os.path.join(SCRIPTS, "screen_xic.py"), "--engine", "DIA-NN", "--report",
                            self.report, "--job", jf, "--out-dir", self.out, "--xic", os.path.join(self.tmp, "none")],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 2)


class SpectronautReader(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.dbs = os.path.join(self.tmp, "results", "X_XIC-DBs")
        self.tr = {run: xf.make_traces(["144000001", "144000002"], "Spectronaut", seed=i)
                   for i, run in enumerate(("S-01.a", "S-02.a"))}
        for run in self.tr:          # Spectronaut names the raw file with its extension: the run is without it
            xf.write_spectronaut(os.path.join(self.dbs, run + "_1234.xic.db"), run + ".d", self.tr[run])
        self.out = os.path.join(self.tmp, "screen_data")
        self.job = job(["S-01.a", "S-02.a", "S-03.a"],
                       {"P1": [["_PEPC[Carbamidomethyl (C)]K_2", "144000002"], ["AAK2", ""]]})

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_joins_on_the_reports_xic_id_and_slices_each_axis(self):
        s = sx.extract("Spectronaut", os.path.join(self.tmp, "report.parquet"), self.dbs, self.job, self.out)
        self.assertTrue(s["built"])
        self.assertEqual(s["engine"], "Spectronaut")
        self.assertIn("XIC databases", s["source"])
        self.assertNotIn("DIA-NN", json.dumps(s))
        self.assertEqual(s["runs_without_file"], ["S-03.a"])
        self.assertEqual(s["precursors_without_key"], 1)        # a precursor without an FG.XICDBID: no trace
        part = read_part(self.out)
        cell = part["P1"]["_PEPC[Carbamidomethyl (C)]K_2"]["S-02.a"]
        want = self.tr["S-02.a"]["144000002"]
        got = [(lab, lvl, cell["rt"][g], v) for lab, lvl, g, v in cell["tr"]]
        self.assertEqual([(g[0], g[1]) for g in got], [(w[0], w[1]) for w in want])   # MS1 isotopes, then by rank
        for g, w in zip(got, want):
            self.assertTrue(same32(g[2], w[2]))                                       # the axis slice, not the padding
            self.assertTrue(same32(g[3], w[3]))                                       # as stored, unrounded
        self.assertEqual(len(cell["rt"]), 2)

    def test_found_beside_the_report(self):
        s = sx.extract("Spectronaut", os.path.join(self.tmp, "results", "report.parquet"), None, self.job, self.out)
        self.assertEqual(sorted(s["files"]), ["S-01.a", "S-02.a"])
        with self.assertRaises(sx.Unbuilt) as cm:
            sx.extract("Spectronaut", os.path.join(self.tmp, "report.parquet"), None, self.job, self.out)
        self.assertIn("give make_screen_data.R --xic", str(cm.exception))


# ---- end to end: make_screen_data.R and the page --------------------------------------------------------

def _r_ready():
    try:
        import screen_fixture as fx
        return HAVE_ARROW and fx.r_has(*fx.R_NEEDS)
    except Exception:
        return False


def visible_text(dom):
    import html
    t = re.sub(r"<script.*?</script>|<style.*?</style>", "", dom, flags=re.S)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", t)))


def report_rows(report, cols):
    import pyarrow.parquet as pq
    return pq.read_table(report, columns=cols).to_pylist()


@unittest.skipUnless(_r_ready(), "pyarrow and R with limpa, arrow, nanoparquet are needed")
class EndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import screen_fixture as fx
        import spectronaut_fixture as snf
        cls.tmp = tempfile.mkdtemp()
        # DIA-NN: the skill's layout (xic/t<N>_xic/ beside the report); no file for S-09.a
        cls.dn = fx.make_session(os.path.join(cls.tmp, "dn"))
        rep = os.path.join(cls.dn["output"], "search", "report.parquet")
        rows = report_rows(rep, ["Run", "Precursor.Id"])
        ids = sorted({r["Precursor.Id"] for r in rows})
        for t, run in enumerate("S-%02d.a" % i for i in range(1, 9)):
            xf.write_diann(os.path.join(cls.dn["output"], "search", "xic", "t%d_xic" % t, run + ".xic.parquet"),
                           xf.make_traces(ids, "DIA-NN", seed=t))
        cls.dn_p = subprocess.run(["Rscript", os.path.join(SCRIPTS, "make_screen_data.R"), "--session",
                                   cls.dn["session"]], capture_output=True, text=True)
        # Spectronaut: the databases in their own folder (--xic), keyed by FG.XICDBID; all 9 runs
        os.makedirs(os.path.join(cls.tmp, "sn"))
        cls.sn = snf.make_session(os.path.join(cls.tmp, "sn"), boundaries=True)     # with EG.StartRT / EG.EndRT
        rows = report_rows(cls.sn["report"], ["Run", "FG.XICDBID"])
        keys = sorted({r["FG.XICDBID"] for r in rows})
        cls.sn_dbs = os.path.join(cls.tmp, "sn", "results", "synthetic_XIC-DBs")
        for i, run in enumerate(snf.RUNS):
            xf.write_spectronaut(os.path.join(cls.sn_dbs, run + ".xic.db"), run + ".d",
                                 xf.make_traces(keys, "Spectronaut", seed=i))
        cls.sn_p = subprocess.run(["Rscript", os.path.join(SCRIPTS, "make_screen_data.R"), "--session",
                                   cls.sn["session"], "--xic", cls.sn_dbs], capture_output=True, text=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def manifest(self, s):
        with open(os.path.join(s["output"], "screen_data", "manifest.json")) as fh:
            return json.load(fh)

    def test_dia_nn_manifest_describes_and_hashes_the_xics(self):
        self.assertEqual(self.dn_p.returncode, 0, self.dn_p.stderr[-2000:])
        m = self.manifest(self.dn)
        self.assertNotIn("xic", {s["block"] for s in m["skipped"]})
        x = m["xic"]
        self.assertEqual((x["built"], x["engine"], x["runs_without_file"]), (True, "DIA-NN", ["S-09.a"]))
        self.assertIn("not smoothed and no point filled in here", x["values"])
        self.assertIn("unrounded", x["values"])
        self.assertEqual(x["format"], sx.FORMAT)
        self.assertEqual(x["marks"], {"apex": "RT"})            # this report has no RT.Start/RT.Stop and no Predicted.RT
        self.assertIn("xic/part-0001.json.gz", m["parts"])
        self.assertNotIn("parts", x)
        part = read_part(os.path.join(self.dn["output"], "screen_data"))
        self.assertEqual(sorted(part["P00006"]), sorted({p for p in part["P00006"]}))
        self.assertEqual(len(part["P00006"]), 4)                       # its 4 precursors
        cells = next(iter(part["P00006"].values()))                   # a cell per sample, traced or not
        self.assertEqual(sorted(cells), ["S-%02d.a" % i for i in range(1, 10)])
        self.assertEqual(cells["S-09.a"]["none"], "no file")
        self.assertTrue(all("tr" in cells["S-%02d.a" % i] for i in range(1, 9)))
        found = [c for c in cells.values() if c["found"] and "tr" in c]
        self.assertTrue(found and all("apex" in c and c["apex_in"] in (0, 1) for c in found),
                        "the report's apex rides with each found cell")
        self.assertFalse(any("win" in c for c in cells.values()))     # this report has no RT.Start/RT.Stop: none made up
        self.assertFalse(os.path.exists(os.path.join(self.dn["output"], "screen_data", "xic_job.json")))

    def test_spectronaut_manifest_names_spectronauts_databases(self):
        self.assertEqual(self.sn_p.returncode, 0, self.sn_p.stderr[-2000:])
        x = self.manifest(self.sn)["xic"]
        self.assertEqual((x["built"], x["engine"], x["runs_without_file"]), (True, "Spectronaut", []))
        self.assertNotIn("DIA-NN", json.dumps(x))
        part = read_part(os.path.join(self.sn["output"], "screen_data"))
        cell = next(iter(part["P00006"].values()))["S-01.a"]
        self.assertEqual([t[0] for t in cell["tr"] if t[1] == 1], ["mono-isotopic", "M+1", "M+2"])
        # the markers' columns under Spectronaut's own names, and its predicted retention time in each found cell
        self.assertEqual(x["marks"], {"apex": "EG.ApexRT", "predicted": "EG.RTPredicted",
                                      "window": ["EG.StartRT", "EG.EndRT"]})
        self.assertIn("flat at zero", x["observed"]["below_one"])
        found = [c for p in part["P00006"].values() for c in p.values() if c["found"]]
        self.assertTrue(found and all(abs(c["pred"] - (c["apex"] - 0.05)) < 1e-6 for c in found))
        self.assertTrue(all(abs(c["win"][0] - (c["apex"] - 0.06)) < 1e-6 and abs(c["win"][1] - (c["apex"] + 0.06)) < 1e-6
                            for c in found))
        self.assertFalse(any("pred" in c for p in part["P00006"].values() for c in p.values() if not c["found"]))

    def test_dia_nn_without_xic_files_is_skipped_with_the_reason(self):
        d = tempfile.mkdtemp(dir=self.tmp)
        out = os.path.join(d, "sd")
        p = subprocess.run(["Rscript", os.path.join(SCRIPTS, "make_screen_data.R"), "--session", self.dn["session"],
                            "--proteins", "P00006", "--out", out, "--xic", d], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr[-2000:])
        with open(os.path.join(out, "manifest.json")) as fh:
            m = json.load(fh)
        why = {s["block"]: s["reason"] for s in m["skipped"]}
        self.assertIn("looked for DIA-NN’s XIC files (--xic)", why["xic"])
        self.assertIsNone(m["xic"])
        self.assertFalse(any(k.startswith("xic/") for k in m["parts"]))

    def page(self, s, pg):
        import make_protein_screen as mps
        out = os.path.join(self.tmp, os.path.basename(s["session"]) + "_" + pg + ".html")
        dump = out + ".json"
        rc = mps.main(["--screen-data", os.path.join(s["output"], "screen_data"), "--protein", pg, "--offline",
                       "--out", out, "--dump-data", dump])
        self.assertEqual(rc, 0)
        with open(dump) as fh:
            return out, json.load(fh)

    def test_page_data_carries_the_proteins_traces(self):
        self.assertEqual(self.dn_p.returncode, 0, self.dn_p.stderr[-2000:])
        _, D = self.page(self.dn, "P00006")
        self.assertEqual(sorted(D["xic"]), sorted(D["proteins"]["P00006"]["prec_ids"]))
        self.assertEqual(D["xic_meta"]["engine"], "DIA-NN")
        self.assertNotIn("xic", D["missing"])

    def test_pages_draw_the_peaks_under_the_grid_and_name_the_engine(self):
        import urllib.parse
        import test_protein_screen_page as page
        if not page.BROWSER:
            self.skipTest("no Chrome, Chromium or Edge")
        self.assertEqual(self.dn_p.returncode, 0, self.dn_p.stderr[-2000:])
        self.assertEqual(self.sn_p.returncode, 0, self.sn_p.stderr[-2000:])

        def layout(D):
            con = D["contrast"]
            cmp_ = [x for x, g in zip(D["samples"], D["groups"]) if g in (con["num"], con["den"])]
            return cmp_, min(10, len(D["proteins"]["P00006"]["prec_ids"]))

        def opened(out, D, sample):
            pid = D["proteins"]["P00006"]["prec_ids"][0]
            return page.dump_dom(out, "#p=%s&s=%d&xc=1" % (urllib.parse.quote(pid, safe=""), D["samples"].index(sample)))

        out, D = self.page(self.dn, "P00006")
        cmp_, rows = layout(D)
        dom = page.dump_dom(out)
        self.assertIn('data-render="ok"', dom)
        r = page.rendered(dom)
        self.assertEqual(len(re.findall(r'<td class="qt-xth', r)), rows * len(cmp_))
        self.assertEqual(len(re.findall(r'<td class="qt-xth[^"]* none"', r)), rows * cmp_.count("S-09.a"))
        text = visible_text(dom)
        self.assertIn("DIA-NN’s XIC files (--xic)", text)
        self.assertIn("not smoothed and no point filled in here", text)
        text = visible_text(opened(out, D, "S-09.a"))                       # no file for S-09.a: said, not drawn
        self.assertIn("No XIC file was read for this run.", text)

        out, D = self.page(self.sn, "P00006")
        cmp_, rows = layout(D)
        dom = page.dump_dom(out)
        self.assertIn('data-render="ok"', dom)
        self.assertEqual(len(re.findall(r'<td class="qt-xth', page.rendered(dom))), rows * len(cmp_))
        traced = next(x for x in cmp_ if "tr" in D["xic"][D["proteins"]["P00006"]["prec_ids"][0]].get(x, {}))
        for view in ("", "#open=explain", None):
            d = opened(out, D, traced) if view is None else page.dump_dom(out, view)
            text = visible_text(d)
            self.assertEqual(re.findall(r".{0,60}(?:DIA-NN|QuantUMS|undefined|NaN|\[object).{0,40}", text), [], view)
            self.assertIn("Spectronaut’s XIC databases", text)
        self.assertIn("MS1 XIC", text)                                        # the opened view: MS1 under MS2
        self.assertIn("from EG.ApexRT in ", text)                             # each marker's column, Spectronaut's name
        self.assertIn("is peak start to stop", text)                          # the band, from EG.StartRT and EG.EndRT
        self.assertIn("from EG.StartRT and EG.EndRT in ", text)
        self.assertRegex(text, r"MS2 XIC · \d+\.\d{3} m/z")                     # titled with FG.PrecMz
        # the synthetic XIC databases' traces lie away from the report's times: said so, and the axis fits what is shown
        self.assertIn("from EG.StartRT and EG.EndRT in search/report.parquet; outside the time shown", text)
        self.assertIn("Nothing above zero is stored inside the peak’s span in the time shown", text)

if __name__ == "__main__":
    unittest.main()
