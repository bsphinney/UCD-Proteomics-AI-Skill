#!/usr/bin/env python3
"""Tests for tools/suite_snapshot.py: a session's record, and the comparison of two (#61)."""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import suite_snapshot as ss  # noqa: E402


def _write(root, rel, text):
    path = os.path.join(root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text if isinstance(text, str) else json.dumps(text))


def make_session(root, raw_dir="/data/a", up=2, resolution=60000, warning=None, date="2026-12-08"):
    files = [{"file": f"{raw_dir}/run{i}.raw", "vendor": "Thermo", "acquisition": "DIA",
              "confidence": "high", "instrument": "Orbitrap Exploris 480",
              "warnings": [warning.format(file=f"{raw_dir}/run{i}.raw")] if warning else []}
             for i in (1, 2)]
    _write(root, "input/acquisition.json", {
        "overall": "DIA", "instrument": "Orbitrap Exploris 480", "precursor_mz_range": [400.0, 900.0],
        "ms1_resolution": resolution, "ms2_resolution": 30000, "needs_confirmation": bool(warning),
        "low_confidence_files": [], "files": files})
    _write(root, "input/conditions.csv", "File.Name,Group\nrun1,A\nrun2,B\n")
    _write(root, "input/experiment_type.json", {"type": "other", "source": "the user"})
    _write(root, "input/wf/workflow.manifest.json", {
        "id": "diann_orbitrap_dia", "acquisition": "DIA", "engine": {"name": "diann", "version": "2.7.0"},
        "resolution": {"ms1": resolution, "ms2": 30000, "source": "detected"}, "notes": []})
    _write(root, "input/wf/params.cfg", f"--qvalue 0.01\n--mass-acc 15\n--fasta {raw_dir}/search.fasta\n")
    _write(root, "input/wf/params.cfg.rationale.json", {"written": date})
    _write(root, "output/tables/Expression_Matrix.csv", "Protein.Group,run1,run2\nP1,1,2\nP2,3,4\nP3,5,6\n")
    rows = ["Protein.Group,logFC,adj.P.Val,Evidence"]
    rows += [f"P{i},1.0,0.001,measured in both" for i in range(up)]
    rows += ["P8,-1.0,0.01,presence call", "P9,0.1,0.9,measured in both"]
    _write(root, "output/tables/DE_dpc_B.A.csv", "\n".join(rows) + "\n")
    _write(root, "output/tables/de_provenance.json", {
        "skill_version": "2.18.0", "adjp": 0.05, "method": "dpc", "contrasts": ["B-A"],
        "written": f"{date}T19:25:34Z", "input_sha256": "abc"})
    _write(root, "output/tables/methods.txt",
           f"Search: DIA-NN 2.7.0 on {date}.\nFASTA: {raw_dir}/search.fasta\n\nDE: limpa.\n")
    _write(root, "output/AUDIT.json", {"overall": "WARN", "n_fail": 0, "n_warn": 1, "findings": [
        {"check": "replication", "status": "PASS", "message": "ok"},
        {"check": "normalization_check", "status": "WARN", "message": f"see {raw_dir}/x.log"}]})
    return root


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.a = make_session(os.path.join(self.tmp.name, "a"))

    def test_it_reads_the_sessions_own_records(self):
        s = ss.snapshot(self.a)
        self.assertEqual(s["acquisition"]["ms1_resolution"], 60000)
        self.assertEqual(s["acquisition"]["n_files"], 2)
        self.assertEqual(s["design"]["groups"], {"A": 1, "B": 1})
        self.assertEqual(s["search"]["engine"], {"name": "diann", "version": "2.7.0"})
        self.assertEqual(list(s["search"]["params"]), ["params.cfg"])   # not the rationale sidecar
        self.assertEqual(s["differential"]["protein_groups"], 3)
        self.assertEqual(s["differential"]["tables"]["DE_dpc_B.A.csv"],
                         {"rows": 4, "significant": 3, "up": 2, "down": 1,
                          "evidence": {"measured in both": 3, "presence call": 1}})
        self.assertEqual(s["audit"]["checks"], {"replication": "PASS", "normalization_check": "WARN"})

    def test_the_same_analysis_in_another_folder_on_another_day_is_equal(self):
        b = make_session(os.path.join(self.tmp.name, "b"), raw_dir="/elsewhere/deep/b", date="2027-01-02")
        self.assertEqual(ss.compare(ss.snapshot(self.a), ss.snapshot(b)), [])

    def test_a_missing_part_is_null_not_a_guess(self):
        os.remove(os.path.join(self.a, "output", "AUDIT.json"))
        os.remove(os.path.join(self.a, "output", "tables", "Expression_Matrix.csv"))
        s = ss.snapshot(self.a)
        self.assertIsNone(s["audit"])
        self.assertIsNone(s["differential"]["protein_groups"])

    def test_a_changed_count_a_lost_resolution_and_a_new_warning_are_each_listed(self):
        b = make_session(os.path.join(self.tmp.name, "b"), up=1, resolution=None,
                         warning="{file}: instrument unknown")
        keys = [k for k, _, _ in ss.compare(ss.snapshot(self.a), ss.snapshot(b))]
        for want in ("acquisition.ms1_resolution", "acquisition.needs_confirmation",
                     "acquisition.warnings.<file>: instrument unknown",
                     "differential.tables.DE_dpc_B.A.csv.significant",
                     "differential.tables.DE_dpc_B.A.csv.up", "search.resolution.ms1"):
            self.assertIn(want, keys)
        # one warning text raised for two files is one row with the count
        self.assertEqual(ss.snapshot(b)["acquisition"]["warnings"], {"<file>: instrument unknown": 2})

    def test_a_changed_methods_line_shows_only_that_line(self):
        b = make_session(os.path.join(self.tmp.name, "b"))
        _write(b, "output/tables/methods.txt", "Search: DIA-NN 2.7.0 on 2026-12-08.\nFASTA: /x/search.fasta\nDE: limma.\n")
        rows = ss.compare(ss.snapshot(self.a), ss.snapshot(b))
        self.assertEqual(rows, [("methods", ["DE: limpa."], ["DE: limma."])])

    def test_the_command_line_exits_1_on_a_difference_and_0_on_none(self):
        b = make_session(os.path.join(self.tmp.name, "b"), up=1)
        pa, pb = os.path.join(self.tmp.name, "a.json"), os.path.join(self.tmp.name, "b.json")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            ss.main(["snapshot", self.a, "--out", pa])
            ss.main(["snapshot", b, "--out", pb])
            self.assertEqual(ss.main(["compare", pa, pa]), 0)
            self.assertEqual(ss.main(["compare", pa, pb]), 1)
            self.assertEqual(ss.main(["compare", pa, pb, "--ignore", "differential"]), 0)
        self.assertIn("No differences.", out.getvalue())
        self.assertIn("| differential.tables.DE_dpc_B.A.csv.up | 2 | 1 |", out.getvalue())

    def _reversed(self, name, up):
        """Session `a` again with the contrast named A-B: the same result, every sign swapped."""
        b = make_session(os.path.join(self.tmp.name, name))
        os.remove(os.path.join(b, "output/tables/DE_dpc_B.A.csv"))
        rows = ["Protein.Group,logFC,adj.P.Val,Evidence"]
        rows += [f"P{i},-1.0,0.001,measured in both" for i in range(up)]
        rows += ["P8,1.0,0.01,presence call", "P9,-0.1,0.9,measured in both"]
        _write(b, "output/tables/DE_dpc_A.B.csv", "\n".join(rows) + "\n")
        _write(b, "output/tables/de_provenance.json", {
            "skill_version": "2.18.0", "adjp": 0.05, "method": "dpc", "contrasts": ["A-B"],
            "significant_per_contrast": {"A-B": up + 1}})
        return b

    def test_a_reversed_contrast_is_one_row_not_one_per_count(self):
        _write(self.a, "output/tables/de_provenance.json", {
            "skill_version": "2.18.0", "adjp": 0.05, "method": "dpc", "contrasts": ["B-A"],
            "significant_per_contrast": {"B-A": 3}})
        rows = ss.compare(ss.snapshot(self.a), ss.snapshot(self._reversed("b", up=2)))
        self.assertEqual(rows, [("differential.contrast_direction", ["B-A"], ["A-B"])])

    def test_a_reversed_contrast_still_shows_a_changed_count_under_the_first_name(self):
        _write(self.a, "output/tables/de_provenance.json", {
            "skill_version": "2.18.0", "adjp": 0.05, "method": "dpc", "contrasts": ["B-A"],
            "significant_per_contrast": {"B-A": 3}})
        rows = ss.compare(ss.snapshot(self.a), ss.snapshot(self._reversed("b", up=1)))
        self.assertEqual(rows, [
            ("differential.contrast_direction", ["B-A"], ["A-B"]),
            ("differential.provenance.significant_per_contrast.B-A", 3, 2),
            ("differential.tables.DE_dpc_B.A.csv.evidence.measured in both", 3, 2),
            ("differential.tables.DE_dpc_B.A.csv.rows", 4, 3),
            ("differential.tables.DE_dpc_B.A.csv.significant", 3, 2),
            ("differential.tables.DE_dpc_B.A.csv.up", 2, 1)])

    def test_two_different_contrasts_are_not_taken_for_a_reversal(self):
        b = self._reversed("b", up=2)
        _write(b, "output/tables/de_provenance.json", {
            "skill_version": "2.18.0", "adjp": 0.05, "method": "dpc", "contrasts": ["A-C"]})
        keys = [k for k, _, _ in ss.compare(ss.snapshot(self.a), ss.snapshot(b))]
        self.assertNotIn("differential.contrast_direction", keys)
        self.assertIn("differential.tables.DE_dpc_A.B.csv.rows", keys)

    def test_a_changed_package_version_is_listed(self):
        b = make_session(os.path.join(self.tmp.name, "b"))
        for root, version in ((self.a, "1.2.5"), (b, "1.4.2")):
            path = os.path.join(root, "output/tables/de_provenance.json")
            with open(path, encoding="utf-8") as fh:
                prov = json.load(fh)
            prov["packages"] = {"limpa": version, "limma": "3.66.0"}
            _write(root, "output/tables/de_provenance.json", prov)
        self.assertEqual(ss.compare(ss.snapshot(self.a), ss.snapshot(b)),
                         [("differential.provenance.packages.limpa", "1.2.5", "1.4.2")])

    def test_the_release_is_not_a_difference_unless_asked(self):
        s = ss.snapshot(self.a)
        t = dict(s, skill_version="2.19.0")
        self.assertEqual(ss.compare(s, t, ss.DEFAULT_IGNORE), [])
        self.assertEqual([k for k, _, _ in ss.compare(s, t)], ["skill_version"])

    def test_mask(self):
        self.assertEqual(ss.mask("read /a/b/run1.raw in 0.2 s at 2026-12-08T10:45:57Z"),
                         "read run1.raw in <n> s at <date>")
        self.assertEqual(ss.mask("ratio 3/3 and K*/R*"), "ratio 3/3 and K*/R*")


if __name__ == "__main__":
    unittest.main()
