#!/usr/bin/env python3
"""The protein screen on a Spectronaut analysis shows Spectronaut's rows as Spectronaut's.

2026-12-02: a Spectronaut report converted outside the skill went through the screen as a DIA-NN report, and
its pages said "DIA-NN's raw quantity, which QuantUMS builds", "DIA-NN's quality scores", "DIA-NN's
Protein.Ids". Now the report declares itself (spectronaut_report.py), the screen data records which program
wrote it and that engine's own columns, and the page words itself from that record. Checked on the synthetic
session of spectronaut_fixture.py: the screen data, the page data, and the rendered page (headless Chrome).
"""
import gzip
import html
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

import make_protein_screen as mps  # noqa: E402
import spectronaut_fixture as snf  # noqa: E402
import test_protein_screen_page as page  # noqa: E402

try:
    import pyarrow  # noqa: F401
    HAVE_ARROW = True
except ImportError:
    HAVE_ARROW = False
FIXTURE = os.path.join(HERE, "fixtures", "screen_data_mini")


def visible_text(dom):
    """What a reader sees: the DOM without its scripts and styles, tags dropped, spaces collapsed."""
    t = re.sub(r"<script.*?</script>|<style.*?</style>", "", dom, flags=re.S)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", t)))


@unittest.skipUnless(HAVE_ARROW and snf.r_has(*snf.R_NEEDS), "pyarrow and R with limpa, arrow, nanoparquet are needed")
class SpectronautScreen(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.s = snf.make_session(cls.tmp)
        cls.out = os.path.join(cls.s["output"], "screen_data")
        cls.p = subprocess.run(["Rscript", os.path.join(SCRIPTS, "make_screen_data.R"), "--session", cls.s["session"]],
                               capture_output=True, text=True)
        if cls.p.returncode == 0:
            with open(os.path.join(cls.out, "manifest.json")) as fh:
                cls.m = json.load(fh)
            with gzip.open(os.path.join(cls.out, "parts", "part-0001.json.gz"), "rt") as fh:
                cls.part = json.load(fh)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        self.assertEqual(self.p.returncode, 0, self.p.stderr[-2000:])

    def test_the_screen_data_says_spectronaut_wrote_the_report(self):
        m = self.m
        self.assertTrue(m["supported"])
        self.assertEqual(m["report_origin"]["engine"], "Spectronaut")
        self.assertIn("declaration", m["report_origin"]["source"])
        d = m["report_declared"]
        self.assertEqual((d["level"], d["version"]), ("precursor", "21.3.261130"))
        self.assertEqual(d["columns"]["Precursor.Normalised"], "FG.Quantity")       # the JSON map, parsed
        self.assertEqual(d["rows_removed"]["removed_decoy"], 0)
        self.assertIn("EG.PEP", m["row_columns"])
        self.assertNotIn("FG.XICDBID", m["row_columns"])                            # an id, not a number to show

    def test_rows_carry_spectronauts_columns_and_none_of_dia_nns(self):
        rows = self.part["P00006"]["rows"]
        r = rows[0]
        for k in ("EG.PEP", "PG.PEP (Run-Wise)", "FG.MS2RawQuantity", "FG.XICDBID", "Stripped.Sequence",
                  "Precursor.Normalised", "Q.Value"):
            self.assertIn(k, r)
        for k in ("Quantity.Quality", "Normalisation.Factor", "Empirical.Quality", "Ms1.Area", "PG.MaxLFQ"):
            self.assertNotIn(k, r)
        # the run-wise precursor q-value that failed (EG.Qvalue 0.02 in S-04.a) is the failed check of that row
        bad = [x for x in rows if x["failed"]]
        self.assertEqual([(x["Run"], x["failed"], x["used"]) for x in bad], [("S-04.a", ["Q.Value"], False)])

    def page_D(self, pg="P00006"):
        idx = mps.parse_index(os.path.join(self.out, "index.tsv"))
        return mps.page_data(self.m, self.part[pg], None, None, index_rows=idx)

    def test_page_data_names_the_engine_and_reads_peptides_from_the_report(self):
        D = self.page_D()
        self.assertEqual((D["report"]["engine"], D["report"]["native"]), ("Spectronaut", False))
        self.assertEqual(D["report"]["columns"]["Q.Value"], "EG.Qvalue")
        self.assertIn("FG.Quantity", D["report"]["declared"]["value"])
        mod = [k for k in D["peptides"] if "[Carbamidomethyl (C)]" in k]
        self.assertTrue(mod)                                                          # Spectronaut's modification names
        for k in mod:
            self.assertRegex(D["peptides"][k], r"^[A-Z]+$")                           # ... never reach the peptide

    @unittest.skipUnless(page.BROWSER, "no Chrome, Chromium or Edge")
    def test_the_rendered_page_never_says_dia_nn(self):
        out = os.path.join(self.tmp, "P00006.html")
        rc = mps.main(["--screen-data", self.out, "--protein", "P00006", "--offline", "--out", out])
        self.assertEqual(rc, 0)
        for view in ("", "#open=explain", "#open=profile", "#open=weights"):
            text = visible_text(page.dump_dom(out, view))
            self.assertEqual(re.findall(r".{0,60}(?:DIA-NN|QuantUMS|undefined|\[object).{0,40}", text), [], view)
            self.assertIn("Spectronaut quantity (FG.Quantity)", text)
            self.assertIn("EG.Qvalue 1%", text)
            self.assertIn("Each precursor’s number is Spectronaut’s FG.Quantity", text)


class ReportOrigin(unittest.TestCase):
    """The page builder and the screen data's record of which program wrote the report (no R needed)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.dir = os.path.join(self.tmp, "screen_data")
        shutil.copytree(FIXTURE, self.dir, ignore=shutil.ignore_patterns("__pycache__", "make.py"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_a_dia_nn_report_is_native(self):
        m = mps.load_manifest(self.dir)
        self.assertEqual(mps.report_block(m), {"engine": "DIA-NN", "native": True, "declared": {}, "columns": {},
                                               "row_columns": [], "source": m["report_origin"]["source"]})

    def test_screen_data_that_does_not_record_the_origin_is_refused(self):
        f = os.path.join(self.dir, "manifest.json")
        with open(f) as fh:
            m = json.load(fh)
        del m["report_origin"]
        with open(f, "w") as fh:
            json.dump(m, fh)
        with self.assertRaises(mps.Refused) as cm:
            mps.load_manifest(self.dir)
        self.assertIn("does not record which program wrote the report", str(cm.exception))
        self.assertIn("Rebuild it with make_screen_data.R", str(cm.exception))

    def test_a_dia_nn_id_is_still_read_by_peptide_of(self):
        rec = {"precursors": [{"id": "AAC(UniMod:4)DEK2"}], "rows": [{"Precursor.Id": "AAC(UniMod:4)DEK2"}]}
        self.assertEqual(mps.peptide_map(rec), {"AAC(UniMod:4)DEK2": "AACDEK"})


if __name__ == "__main__":
    unittest.main()
