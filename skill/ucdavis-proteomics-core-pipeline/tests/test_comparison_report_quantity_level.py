#!/usr/bin/env python3
"""
make_comparison_report.py carries the quantity label and the "not comparable" warning that
compare_searches.py puts in its JSON (search_comparison.json), next to the median CV.

The label and warning come from the JSON's quantity_label / quantity_warning /
intensity_comparable, never from an engine name. A comparison with no declared peptide-level
search (undeclared, or protein-level only) renders exactly as before.

Synthetic comparison folders only; stdlib only.
"""
import csv
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")

WARNING = ("PepEng's report declares its quantity at peptide level (Highest-peptide intensity): "
           "its rows were collapsed to the highest peptide per protein and run. Its CV and its "
           "intensity agreement (Pearson, Spearman) with Other are NOT comparable with "
           "protein-level (MaxLFQ-type) quantities; compare identification counts, not CV or "
           "intensity.")


def summary(label, cv):
    return {"search": label, "runs": 3, "protein_groups": 4000, "per_run_min": 3500,
            "per_run_median": 3600, "per_run_max": 3700, "complete_in_all_runs": 3000,
            "completeness_pct": 75.0, "median_cv_pct": cv, "q_basis": "Lib.PG.Q.Value",
            "rows_dropped_by_q": 0}


def make_folder(d, result=None):
    rows = [summary("PepEng", 87.0), summary("Other", 34.0)]
    with open(os.path.join(d, "search_summary.csv"), "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    if result is not None:
        with open(os.path.join(d, "search_comparison.json"), "w") as fh:
            json.dump(result, fh)


def build(d, result=None):
    src = os.path.join(d, "src")
    out = os.path.join(d, "out")
    os.makedirs(src)
    make_folder(src, result)
    r = subprocess.run([sys.executable, os.path.join(SCRIPTS, "make_comparison_report.py"),
                        "--out", out, "--search-comparison", src],
                       capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise AssertionError(r.stderr)
    with open(os.path.join(out, "COMPARISON_REPORT.md")) as fh:
        md = fh.read()
    with open(os.path.join(out, "COMPARISON_REPORT.html")) as fh:
        page = fh.read()
    return md, page


PEPTIDE_RESULT = {
    "searches": [
        {"label": "PepEng", "quantity_level": "peptide", "quantity_label": "Highest-peptide intensity",
         "quantity_warning": WARNING},
        {"label": "Other", "quantity_level": "protein", "quantity_label": "Other MaxLFQ intensity",
         "quantity_warning": None}],
    "pairs": [{"pair": "PepEng vs Other", "intensity_comparable": False}],
}
PROTEIN_RESULT = {
    "searches": [
        {"label": "PepEng", "quantity_level": "protein", "quantity_label": "A MaxLFQ intensity",
         "quantity_warning": None},
        {"label": "Other", "quantity_level": None, "quantity_label": None, "quantity_warning": None}],
    "pairs": [{"pair": "PepEng vs Other", "intensity_comparable": True}],
}


class TheQuantityInTheReport(unittest.TestCase):
    def test_peptide_level_search_gets_label_and_warning(self):
        with tempfile.TemporaryDirectory() as d:
            md, page = build(d, PEPTIDE_RESULT)
        self.assertIn("Highest-peptide intensity", md)
        self.assertIn("Warning: quantities are not comparable", md)
        self.assertIn(WARNING, md)
        self.assertIn("Not comparable:", md)
        # the HTML data carries the same label and warning, and the page renders them
        self.assertIn("Highest-peptide intensity", page)
        self.assertIn("NOT comparable with protein-level (MaxLFQ-type)", page)
        self.assertIn('id="qwarn"', page)

    def test_the_other_search_is_not_flagged(self):
        with tempfile.TemporaryDirectory() as d:
            md, _ = build(d, PEPTIDE_RESULT)
        self.assertNotIn("**Other** quantity: Other MaxLFQ intensity (its median CV", md)

    def test_protein_level_only_is_unchanged(self):
        with tempfile.TemporaryDirectory() as d:
            md, page = build(d, PROTEIN_RESULT)
        with tempfile.TemporaryDirectory() as d2:
            md0, page0 = build(d2, None)              # no JSON at all: the old behaviour
        self.assertEqual(md, md0)
        self.assertEqual(page, page0)
        self.assertNotIn("not comparable", md.lower())

    def test_missing_json_still_builds(self):
        with tempfile.TemporaryDirectory() as d:
            md, _ = build(d, None)
        self.assertIn("## 1. Factual observations", md)


if __name__ == "__main__":
    unittest.main()
