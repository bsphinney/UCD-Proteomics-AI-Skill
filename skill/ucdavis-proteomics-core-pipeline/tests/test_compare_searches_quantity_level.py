#!/usr/bin/env python3
"""
compare_searches.py reads the quantity level a report declares (parquet metadata
delimp.quantity.level), not the engine's name.

A peptide-level report (one row per peptide and run, what the Sage adapter writes) was read as
overlapping protein groups: the "rows named an accession another group of the same run also had"
message fired for every peptide row, the CV and the intensity agreement were computed on a
quantity that is not the other engine's, and nothing said so. Now a declared peptide-level report
is collapsed to the highest peptide per protein and run on purpose, labelled as such, and the
comparison warns that its CV and intensity agreement are not comparable with protein-level ones.

Synthetic reports only (accessions are public examples). Needs pyarrow; skipped without it.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

try:
    import pyarrow as pa
    import pyarrow.parquet as pq
except ImportError:                       # the stdlib-only CI: skipped
    pa = pq = None

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")

RUNS = ["r1", "r2", "r3"]
PROTEINS = ["P11111", "P22222", "P33333", "P44444"]
OVERLAP_PHRASE = "also had (isoforms, overlapping groups)"


def write(path, rows, meta=None):
    """rows: (run, protein group, intensity). Parquet with the DE-contract columns."""
    t = pa.table({"Run": [r[0] for r in rows], "Protein.Group": [r[1] for r in rows],
                  "PG.MaxLFQ": [float(r[2]) for r in rows],
                  "Lib.PG.Q.Value": [0.001] * len(rows)})
    if meta:
        t = t.replace_schema_metadata({"delimp.quantity." + k: v for k, v in meta.items()})
    pq.write_table(t, path)


def peptide_rows():
    """3 peptide rows per protein and run; the highest is 3000 * (i + 1)."""
    return [(r, f"sp|{p}|X_HUMAN", 1000.0 * (i + 1) * k)
            for r in RUNS for i, p in enumerate(PROTEINS) for k in (1, 2, 3)]


def protein_rows():
    return [(r, p, 3000.0 * (i + 1)) for r in RUNS for i, p in enumerate(PROTEINS)]


PEPTIDE_META = {"level": "peptide", "label": "Sage", "value": "Sage label-free peptide intensity"}
PROTEIN_META = {"level": "protein", "label": "FragPipe", "value": "FragPipe MaxLFQ intensity"}


def compare(out, *searches):
    args = [a for lab, path in searches for a in ("--search", f"{lab}:{path}")]
    r = subprocess.run([sys.executable, os.path.join(SCRIPTS, "compare_searches.py"),
                        "--out", out, *args], capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise AssertionError(r.stderr)
    with open(os.path.join(out, "SEARCH_COMPARISON.md")) as fh:
        return json.loads(r.stdout), fh.read()


@unittest.skipIf(pq is None, "pyarrow not installed")
class TheDeclaredLevel(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.pep = os.path.join(self.d, "pep.parquet")
        self.prot = os.path.join(self.d, "prot.parquet")
        self.bare = os.path.join(self.d, "bare.parquet")
        write(self.pep, peptide_rows(), PEPTIDE_META)
        write(self.prot, protein_rows(), PROTEIN_META)
        write(self.bare, protein_rows())            # no declaration (DIA-NN's own report)

    def run_pair(self, a, b):
        return compare(os.path.join(self.d, "out"), a, b)

    def test_peptide_rows_collapse_through_the_declared_path(self):
        res, md = self.run_pair(("PepEng", self.pep), ("Other", self.prot))
        s = res["searches"][0]
        self.assertEqual(s["quantity_level"], "peptide")
        self.assertEqual(s["peptide_rows_collapsed"], len(RUNS) * len(PROTEINS) * 2)
        self.assertEqual(s["rows_sharing_an_accession"], 0)
        self.assertEqual(s["accessions_shared_by_groups"], [])
        self.assertNotIn(OVERLAP_PHRASE, md)
        self.assertIn("collapsed to the highest per protein and run", md)

    def test_collapse_keeps_the_highest_peptide(self):
        res, _ = self.run_pair(("PepEng", self.pep), ("Other", self.prot))
        # highest peptide == the protein-level fixture's value, so the two agree exactly
        self.assertEqual(res["pairs"][0]["median_pearson_log2"], 1.0)
        self.assertEqual(res["searches"][0]["median_cv_pct"], 0.0)

    def test_labelled_from_the_declaration(self):
        res, md = self.run_pair(("PepEng", self.pep), ("Other", self.prot))
        self.assertEqual(res["searches"][0]["quantity_label"], "Highest-peptide intensity")
        self.assertEqual(res["searches"][1]["quantity_label"], "FragPipe MaxLFQ intensity")
        self.assertIn("Highest-peptide intensity", md)

    def test_warns_that_cv_and_intensity_are_not_comparable(self):
        res, md = self.run_pair(("PepEng", self.pep), ("Other", self.prot))
        w = res["searches"][0]["quantity_warning"]
        self.assertIn("PepEng's report declares its quantity at peptide level", w)
        self.assertIn("NOT comparable with protein-level (MaxLFQ-type)", w)
        self.assertIn("Other", w)
        self.assertIn(w, md)
        self.assertIsNone(res["searches"][1]["quantity_warning"])
        self.assertFalse(res["pairs"][0]["intensity_comparable"])

    def test_the_label_does_not_depend_on_the_label_given(self):
        """Branches on the declared level, never on an engine name."""
        res, _ = self.run_pair(("Whatever", self.pep), ("Other", self.prot))
        self.assertEqual(res["searches"][0]["quantity_level"], "peptide")
        self.assertIsNotNone(res["searches"][0]["quantity_warning"])
        res, _ = self.run_pair(("Sage", self.prot), ("Other", self.bare))
        self.assertIsNone(res["searches"][0]["quantity_warning"])

    def test_protein_level_declared_has_no_warning_and_no_collapse(self):
        res, md = self.run_pair(("A", self.prot), ("B", self.bare))
        for s in res["searches"]:
            self.assertIsNone(s["quantity_warning"])
            self.assertEqual(s["peptide_rows_collapsed"], 0)
        self.assertTrue(res["pairs"][0]["intensity_comparable"])
        self.assertNotIn("Warning: quantities are not comparable", md)
        self.assertEqual(res["searches"][0]["quantity_label"], "FragPipe MaxLFQ intensity")

    def test_undeclared_report_behaves_as_before(self):
        """No declaration: duplicate accessions in a run still go through the overlap path."""
        dup = os.path.join(self.d, "dup.parquet")
        write(dup, protein_rows() + [(r, "P11111-2", 5.0) for r in RUNS])   # isoform of P11111
        res, md = self.run_pair(("A", dup), ("B", self.bare))
        s = res["searches"][0]
        self.assertIsNone(s["quantity_level"])
        self.assertIsNone(s["quantity_label"])
        self.assertEqual(s["rows_sharing_an_accession"], len(RUNS))
        self.assertEqual(s["accessions_shared_by_groups"], ["P11111"])
        self.assertEqual(s["peptide_rows_collapsed"], 0)
        self.assertIn(OVERLAP_PHRASE, md)
        self.assertIsNone(s["quantity_warning"])

    def test_declared_protein_level_still_reports_real_overlaps(self):
        dup = os.path.join(self.d, "dup2.parquet")
        write(dup, protein_rows() + [(r, "P11111-2", 5.0) for r in RUNS], PROTEIN_META)
        res, md = self.run_pair(("A", dup), ("B", self.bare))
        self.assertEqual(res["searches"][0]["rows_sharing_an_accession"], len(RUNS))
        self.assertIn(OVERLAP_PHRASE, md)

    def test_two_peptide_level_reports_need_no_warning(self):
        res, md = self.run_pair(("A", self.pep), ("B", self.pep))
        self.assertTrue(all(s["quantity_warning"] is None for s in res["searches"]))
        self.assertTrue(res["pairs"][0]["intensity_comparable"])
        self.assertNotIn(OVERLAP_PHRASE, md)


if __name__ == "__main__":
    unittest.main()
