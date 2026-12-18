"""Tests for the audit's sample_depth and sample_signal checks: a sample with far fewer quantified
proteins, or far less MS1 signal, than the rest of its set is a WARN the client reads, a pull-down
control that is usual for its own group is not, and an input the audit cannot count says
nothing."""
import csv
import os
import sys
import tempfile
import unittest

SCRIPTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts")
sys.path.insert(0, SCRIPTS)
import audit_results as ar  # noqa: E402

try:
    import pyarrow as pa
    import pyarrow.parquet as pq
    HAVE_ARROW = True
except ImportError:
    HAVE_ARROW = False


class _Files(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def report(self, counts):
        """A DIA-NN-format report with `counts[run]` protein groups in each run."""
        rows = [(run, f"P{i:05d}", f"P{i:05d}", f"GENE{i}", 1000.0 + i, 0.001)
                for run, n in counts.items() for i in range(n)]
        cols = ["Run", "Protein.Group", "Protein.Ids", "Genes", "PG.MaxLFQ", "Q.Value"]
        path = os.path.join(self.tmp.name, "report.parquet")
        pq.write_table(pa.table({c: [r[i] for r in rows] for i, c in enumerate(cols)}), path)
        return path

    def conditions(self, groups):
        path = os.path.join(self.tmp.name, "conditions.csv")
        with open(path, "w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["File.Name", "Group"])
            w.writerows((f"{s}.raw", g) for s, g in groups.items())
        return path



@unittest.skipUnless(HAVE_ARROW, "pyarrow not installed")
class SampleDepth(_Files):
    def run_check(self, counts, groups=None):
        findings = []
        ar.audit_sample_depth(findings, {"input": self.report(counts)},
                              self.conditions(groups) if groups else None)
        return findings

    def test_one_poor_sample_is_a_warning_the_client_can_read(self):
        counts = {f"s{i}": 500 for i in range(1, 8)}
        counts["s8"] = 120
        (f,) = self.run_check(counts)
        self.assertEqual((f["check"], f["status"]), ("sample_depth", "WARN"))
        self.assertIn("s8 (120)", f["message"])
        self.assertIn("set median 500", f["message"])
        label, meaning = ar.client_row(f)
        self.assertEqual(label, "Proteins per sample")
        self.assertIn("1 of 8 samples had far fewer proteins quantified than the rest (s8)",
                      meaning)

    def test_an_even_set_passes(self):
        (f,) = self.run_check({f"s{i}": 480 + 5 * i for i in range(1, 9)})
        self.assertEqual(f["status"], "PASS")

    def test_controls_usual_for_their_group_are_not_a_warning(self):
        counts = {f"bait{i}": 500 for i in range(1, 6)}
        counts.update({f"igg{i}": 100 for i in range(1, 4)})
        groups = {s: ("IgG" if s.startswith("igg") else "bait") for s in counts}
        (f,) = self.run_check(counts, groups)
        self.assertEqual(f["status"], "PASS")
        self.assertIn("3 more are low for the set and usual for their own group (IgG)",
                      f["message"])

    def test_a_run_the_conditions_file_does_not_list_is_left_out(self):
        counts = {f"s{i}": 500 for i in range(1, 7)}
        counts["blank"] = 5
        (f,) = self.run_check(counts, {s: "a" if s < "s4" else "b" for s in counts
                                       if s != "blank"})
        self.assertEqual(f["status"], "PASS")
        self.assertIn("6 samples", f["message"])

    def test_a_small_set_or_another_kind_of_input_says_nothing(self):
        self.assertEqual(self.run_check({"a": 500, "b": 500, "c": 500, "d": 500, "e": 50}), [])
        findings = []
        ar.audit_sample_depth(findings, {"input": os.path.join(self.tmp.name, "pg.tsv")})
        ar.audit_sample_depth(findings, {})
        self.assertEqual(findings, [])



@unittest.skipUnless(HAVE_ARROW, "pyarrow not installed")
class SampleSignal(_Files):
    def stats(self, signal):
        """DIA-NN's stats file beside the report, with MS1.Signal per run."""
        report = self.report({s: 10 for s in signal})
        with open(report[:-len(".parquet")] + ".stats.tsv", "w") as fh:
            fh.write("File.Name\tPrecursors.Identified\tMS1.Signal\tMS2.Signal\n")
            for s, v in signal.items():
                fh.write(f"/data/{s}.raw\t1000\t{v}\t{v / 50}\n")
        return report

    def run_signal(self, signal, groups=None):
        findings = []
        ar.audit_sample_signal(findings, {"input": self.stats(signal)},
                               self.conditions(groups) if groups else None)
        return findings

    def test_one_run_with_little_signal_is_a_warning_the_client_can_read(self):
        signal = {f"s{i}": 3e11 for i in range(1, 8)}
        signal["s8"] = 6e10
        (f,) = self.run_signal(signal)
        self.assertEqual((f["check"], f["status"]), ("sample_signal", "WARN"))
        self.assertIn("s8 (6e+10)", f["message"])
        self.assertIn("MS1 signal (set median 3e+11)", f["message"])
        label, meaning = ar.client_row(f)
        self.assertEqual(label, "Signal per sample")
        self.assertIn("1 of 8 samples had far less signal recorded by the instrument than the "
                      "rest (s8). This can mean less material was injected", meaning)

    def test_the_spread_of_real_sets_passes(self):
        # the widest per-run spread in the suite's four DIA-NN sets: 0.79 to 1.10 of the median
        ratios = (0.79, 0.94, 0.99, 1.01, 1.01, 1.10)
        (f,) = self.run_signal({f"s{i}": r * 2e11 for i, r in enumerate(ratios)})
        self.assertEqual(f["status"], "PASS")

    def test_a_control_group_with_less_signal_is_usual_for_its_group(self):
        signal = {f"bait{i}": 3e11 for i in range(1, 6)}
        signal.update({f"igg{i}": 5e10 for i in range(1, 4)})
        groups = {s: ("IgG" if s.startswith("igg") else "bait") for s in signal}
        (f,) = self.run_signal(signal, groups)
        self.assertEqual(f["status"], "PASS")
        self.assertIn("usual for their own group (IgG)", f["message"])

    def test_no_stats_file_says_nothing(self):
        findings = []
        ar.audit_sample_signal(findings, {"input": self.report({f"s{i}": 10 for i in range(8)})})
        self.assertEqual(findings, [])


if __name__ == "__main__":
    unittest.main()
