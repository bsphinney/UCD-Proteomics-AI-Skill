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


# DIA-NN's column names (the DE's internal names a declared report is stored under) and DIA-NN's stats file:
# none may reach a Spectronaut page's visible text, including text the page assembles from its embedded data
DIANN_NAMES = re.compile(r"(?<![\w.])(?:Lib\.|Global\.|PG\.|Lib\.PG\.|Global\.PG\.)?Q\.Value|Precursor\.Normalised|"
                         r"Precursor\.Quantity|Protein\.Ids|Protein\.Group|report\.stats\.tsv")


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

    def page_D(self, pg="P00006", manifest=None):
        idx = mps.parse_index(os.path.join(self.out, "index.tsv"))
        return mps.page_data(manifest or self.m, self.part[pg], None, None, index_rows=idx)

    def declared_as(self, **columns):
        """This screen data's manifest with its declared column map changed (None = the column taken out)."""
        m = json.loads(json.dumps(self.m))
        cols = m["report_declared"]["columns"]
        for k, v in columns.items():
            if v is None:
                cols.pop(k, None)
            else:
                cols[k] = v
        return m

    def render(self, D, name):
        out = os.path.join(self.tmp, name)
        with open(out, "w", encoding="utf-8") as fh:
            fh.write(mps._page_text(D))
        return out

    def flagged_peptide(self):
        """The fixture's peptide of P00006 that Spectronaut flags as not proteotypic."""
        rows = self.part["P00006"]["rows"]
        bad = {r["Stripped.Sequence"] for r in rows if r.get("Proteotypic") == 0}
        self.assertEqual(len(bad), 1, bad)
        return bad.pop()

    def test_uniqueness_is_spectronauts_proteotypic_flag(self):
        # 2026-12-02: Protein.Ids of a Spectronaut report is PG.ProteinAccessions, the group's own members, so the
        # page called every peptide unique and "unique peptides" always passed. Spectronaut's flag decides now.
        D = self.page_D()
        self.assertEqual(D["report"]["uniqueness"], {"by": "flag", "column": "PEP.IsProteotypic"})
        self.assertIn("single FASTA entry", D["report"]["declared"]["proteotypic"])
        pep = self.flagged_peptide()
        sh = D["shared"]["P00006"]
        self.assertEqual(sh[pep]["proteotypic"], 0)
        self.assertEqual(sh[pep]["others"], [])                            # PG.ProteinAccessions names no other protein
        self.assertIs(mps.not_unique(sh, D["report"]["uniqueness"]), True)
        self.assertIs(mps.not_unique(self.page_D("P00001")["shared"]["P00001"], D["report"]["uniqueness"]), False)

    def test_without_the_flag_uniqueness_is_not_checked(self):
        m = self.declared_as(Proteotypic=None)
        D = self.page_D(manifest=m)
        self.assertEqual(D["report"]["uniqueness"], {"by": "none"})
        self.assertIsNone(mps.not_unique(D["shared"]["P00006"], D["report"]["uniqueness"]))

    def test_the_list_marks_the_protein_not_proteotypic(self):
        idx = mps.parse_index(os.path.join(self.out, "index.tsv"))
        rows = [r for r in idx if r["Protein.Group"] in ("P00006", "P00001")]
        rec = {r["Protein.Group"]: self.part[r["Protein.Group"]] for r in rows}
        con, _ = mps.chosen_contrast(self.m, None)
        for m, want in ((self.m, {"P00006": True, "P00001": False}), (self.declared_as(Proteotypic=None),
                                                                     {"P00006": None, "P00001": None})):
            LD = mps.list_data(m, con, 0.05, "both", 2, rows, 2, rec, idx, {pg: [] for pg in rec},
                               {pg: pg for pg in rec}, {})
            self.assertEqual({p["pg"]: p["shared"] for p in LD["proteins"]}, want)

    def test_a_spectronaut_page_names_no_dia_nn_stats_file(self):
        D = self.page_D()
        self.assertNotIn("stats", D["files"])
        self.assertEqual(D["stats"], {})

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
            self.assertEqual(re.findall(r".{0,60}" + DIANN_NAMES.pattern + r".{0,40}", text), [], view)
            self.assertIn("Spectronaut’s report came with no per-run statistics file this screen reads", text)
            self.assertNotIn("unique peptides", text)
            self.assertNotIn("is unique to this protein group", text)
        # the quantity's description is printed once in "How a protein's number is made", and MS1 is not claimed
        how = text.split("How a protein’s number is made", 1)[1].split("The method, as this analysis records it", 1)[0]
        self.assertEqual(how.count("precursor quantity FG.Quantity (MS level: MS2"), 1, how)
        self.assertNotIn("MS1", how)
        self.assertIn("Applied before these, by Spectronaut itself: Spectronaut's own identification cutoffs", text)
        # the three blocks and the worked-through fold follow the record: Spectronaut's quantity, no factor
        self.assertIn("the log2 of its FG.Quantity", text)                                      # block 2
        self.assertIn("Each precursor’s number is Spectronaut’s FG.Quantity", text)
        self.assertIn("Spectronaut’s report carries no normalisation factor: its FG.Quantity is used as reported", text)
        self.assertIn("One sample worked through: from Spectronaut’s quantity to limpa’s value", text)
        self.assertNotIn("normalisation factor =", text)

    @unittest.skipUnless(page.BROWSER, "no Chrome, Chromium or Edge")
    def test_the_rendered_page_shows_the_peptide_spectronaut_flags(self):
        pep = self.flagged_peptide()
        out = self.render(self.page_D(), "flagged.html")
        text = visible_text(page.dump_dom(out, page.ALL_OPEN))
        self.assertIn("Spectronaut flags 1 of the 4 peptides used as not proteotypic (PEP.IsProteotypic): %s." % pep, text)
        self.assertIn("⚠ 1 peptide not proteotypic", text)
        self.assertNotIn("✓ proteotypic peptides", text)
        self.assertIn("Not proteotypic Spectronaut’s own flag on a peptide (PEP.IsProteotypic false).", text)
        self.assertIn("or Spectronaut flags a peptide used as not proteotypic", text)                 # Look closer
        self.assertNotIn("normalisation was unstable", text)
        # P00001: every peptide flagged proteotypic, which is the only pass the page shows
        text = visible_text(page.dump_dom(self.render(self.page_D("P00001"), "proteo.html")))
        self.assertIn("✓ proteotypic peptides", text)
        self.assertIn("Spectronaut flags every peptide used as proteotypic (PEP.IsProteotypic).", text)

    @unittest.skipUnless(page.BROWSER, "no Chrome, Chromium or Edge")
    def test_a_report_without_the_flag_never_shows_a_pass(self):
        out = self.render(self.page_D(manifest=self.declared_as(Proteotypic=None)), "noflag.html")
        text = visible_text(page.dump_dom(out))
        self.assertIn("– peptide uniqueness not checked", text)
        self.assertIn("Whether the peptides used are unique to this protein group is not checked: Spectronaut’s report "
                      "has no proteotypic flag this screen reads.", text)
        self.assertNotRegex(text, r"✓ (?:unique|proteotypic) peptides|not proteotypic")
        self.assertEqual(re.findall(r".{0,60}" + DIANN_NAMES.pattern + r".{0,40}", text), [])

    @unittest.skipUnless(page.BROWSER, "no Chrome, Chromium or Edge")
    def test_placeholder_q_values_are_named_as_spectronaut_lacks_them(self):
        # Spectronaut's FRAN export has no library q-values: the reader writes 0.0 placeholders and declares them
        m = self.declared_as(**{"Lib.Q.Value": "placeholder (0.0): the report has no EG.LibraryQvalue",
                                "Lib.PG.Q.Value": "placeholder (0.0): the report has no PG.LibraryQvalue"})
        text = visible_text(page.dump_dom(self.render(self.page_D(manifest=m), "fran.html"), "#open=explain"))
        self.assertIn("EG.LibraryQvalue, PG.LibraryQvalue: Spectronaut’s report has no such value, so no check", text)
        self.assertEqual(re.findall(r".{0,60}" + DIANN_NAMES.pattern + r".{0,40}", text), [])

    @unittest.skipUnless(page.BROWSER, "no Chrome, Chromium or Edge")
    def test_the_list_page_words_the_column_as_spectronauts_flag(self):
        idx = mps.parse_index(os.path.join(self.out, "index.tsv"))
        rows = [r for r in idx if r["Protein.Group"] in ("P00006", "P00001")]
        rec = {r["Protein.Group"]: self.part[r["Protein.Group"]] for r in rows}
        con, _ = mps.chosen_contrast(self.m, None)
        prov = {"written_by": "test", "written_at": "2026-12-02", "verified": [], "not_checked": []}
        for m, head, cell in ((self.m, "Peptides not proteotypic", "yes"),
                              (self.declared_as(Proteotypic=None), "Shared peptides", "not checked")):
            LD = mps.list_data(m, con, 0.05, "both", 2, rows, 2, rec, idx, {pg: [] for pg in rec},
                               {pg: pg for pg in rec}, prov)
            out = os.path.join(self.tmp, "list.html")
            with open(out, "w", encoding="utf-8") as fh:
                fh.write(mps._page_text(LD, mps.LIST_TEMPLATE))
            text = visible_text(page.dump_dom(out))
            self.assertIn(head, text)
            self.assertIn(cell, text)
            self.assertEqual(re.findall(r".{0,60}" + DIANN_NAMES.pattern + r".{0,40}", text), [])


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
                                               "row_columns": [], "source": m["report_origin"]["source"],
                                               "uniqueness": {"by": "ids"}})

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
