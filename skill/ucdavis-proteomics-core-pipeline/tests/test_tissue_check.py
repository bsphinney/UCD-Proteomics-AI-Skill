#!/usr/bin/env python3
"""tissue_check.py warns when a sample does not look like its stated tissue, or carries cow's
milk protein, and never says more than it measured.

Guards:
  * the arithmetic, on made-up samples: a sample whose shares are a panel's typical ones scores
    about 1; a 10% mix of a second tissue is flagged; one odd protein alone is not (the 20% trim);
  * the fixture (de-identified protein-group quantities with neutral sample names; the one kind
    of non-public data AGENTS.md allows in tests): every score, flag and milk share as expected;
  * a sample with under 40% of the set's median quantified genes is named, in a set of six or
    more;
  * skeletal muscle and heart are never compared; milk counts contaminant rows and the tissue
    scores do not;
  * the stated type is read from the user's words, and a type naming no tissue, two tissues or
    an enriched sample gets the milk rule only, with the reason said;
  * the result is a staff-only record, and for anyone who is not Core staff nothing runs.
"""
import contextlib
import gzip
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")
sys.path.insert(0, SCRIPTS)

import staff  # noqa: E402
import tissue_check as tc  # noqa: E402

FIX = os.path.join(HERE, "fixtures", "tissue_check")
TABLE = os.path.join(FIX, "cow_liver_muscle.tsv.gz")

try:
    import pyarrow  # noqa: F401
    HAVE_ARROW = True
except ImportError:
    HAVE_ARROW = False


def pure(model, lengths, panel, signal=1e9):
    """Quantities whose length-adjusted shares are `panel`'s typical ones, plus enough other
    genes to pass the minimum."""
    typical = model["markers"][panel]
    rest = [g for g in sorted(lengths) if all(g not in m for m in model["markers"].values())][:400]
    left = (1 - sum(typical.values())) / len(rest)
    q = {g: v * lengths[g] * signal for g, v in typical.items()}
    q.update({g: left * lengths[g] * signal for g in rest})
    return q


def mix(a, b, part):
    return {g: (1 - part) * a.get(g, 0.0) + part * b.get(g, 0.0) for g in set(a) | set(b)}


class Arithmetic(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.model, cls.lengths = tc.load_model()

    def one(self, quant, host, total=None, casein=0.0):
        return tc.check_sample(quant, total or sum(quant.values()), casein, host, self.model,
                               self.lengths)

    def test_every_panel_gene_has_a_length(self):
        for panel, genes in self.model["markers"].items():
            self.assertEqual([g for g in genes if g not in self.lengths], [], panel)
            self.assertEqual(len(genes), 40, panel)

    def test_a_pure_sample_scores_about_one_and_is_not_flagged(self):
        for panel in self.model["markers"]:
            r = self.one(pure(self.model, self.lengths, panel), panel)
            self.assertAlmostEqual(r["scores"][panel], 1.0, places=6, msg=panel)
            self.assertEqual(r["flags"], [], panel)

    def test_ten_percent_of_a_second_tissue_is_flagged(self):
        liver = pure(self.model, self.lengths, "liver")
        muscle = pure(self.model, self.lengths, "skeletal muscle")
        r = self.one(mix(liver, muscle, 0.10), "liver")
        # muscle's markers are partly heart's, so heart is reported beside it
        self.assertEqual(r["flags"], ["second_tissue:skeletal muscle", "second_tissue:heart"])
        self.assertLess(r["scores"]["skeletal muscle"], r["scores"]["liver"])
        self.assertIn("share markers", "\n".join(tc.summary_lines({"s1": r})))

    def test_mostly_the_other_tissue_is_a_wrong_tissue(self):
        liver = pure(self.model, self.lengths, "liver")
        muscle = pure(self.model, self.lengths, "skeletal muscle")
        r = self.one(mix(liver, muscle, 0.95), "liver")
        self.assertEqual(r["flags"], ["wrong_tissue:skeletal muscle"])

    def test_one_odd_protein_alone_is_not_a_second_tissue(self):
        liver = pure(self.model, self.lengths, "liver")
        for gene in list(self.model["markers"]["brain"])[:3]:
            q = dict(liver)
            q[gene] = max(liver.values()) * 50
            self.assertEqual(self.one(q, "liver")["flags"], [], gene)

    def test_skeletal_muscle_and_heart_are_never_compared(self):
        muscle = pure(self.model, self.lengths, "skeletal muscle")
        heart = pure(self.model, self.lengths, "heart")
        self.assertEqual(self.one(mix(muscle, heart, 0.5), "skeletal muscle")["flags"], [])
        self.assertEqual(self.one(mix(heart, muscle, 0.5), "heart")["flags"], [])

    def test_too_few_genes_is_said_and_not_scored(self):
        few = dict(list(pure(self.model, self.lengths, "liver").items())[:120])
        r = self.one(few, "liver")
        self.assertIsNone(r["scores"])
        self.assertIn("under the 300 it needs", r["tissue_check"])
        self.assertEqual(self.one(few, tc.BLOOD)["tissue_check"], "ran")

    def test_milk_is_reported_above_500_ppm_unless_the_sample_is_milk(self):
        liver = pure(self.model, self.lengths, "liver")
        total = sum(liver.values())
        self.assertFalse(self.one(liver, "liver", total, total * 400e-6)["milk_flag"])
        r = self.one(liver, "liver", total, total * 600e-6)
        self.assertTrue(r["milk_flag"])
        self.assertEqual(r["milk_ppm"], 600.0)
        self.assertFalse(self.one(liver, tc.MILK, total, total * 0.5)["milk_flag"])
        self.assertTrue(self.one(liver, None, total, total * 600e-6)["milk_flag"])

    def test_the_words_never_call_milk_protein_contamination_or_a_score_an_amount(self):
        liver = pure(self.model, self.lengths, "liver")
        muscle = pure(self.model, self.lengths, "skeletal muscle")
        total = sum(liver.values())
        r = self.one(mix(liver, muscle, 0.1), "liver", total, total * 0.01)
        text = "\n".join(tc.summary_lines({"s1": r}))
        self.assertIn("cow's milk protein 1.00% of signal", text)
        self.assertNotIn("contaminat", text.lower())
        self.assertIn("A score is not a percentage", text)
        self.assertNotRegex(text, r"\d+(\.\d+)?% (skeletal )?muscle")


class Fixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.model, cls.lengths = tc.load_model()
        with open(os.path.join(FIX, "expected.json"), encoding="utf-8") as fh:
            cls.expected = json.load(fh)["samples"]
        samples = tc.read_table(TABLE, cls.model["milk"]["genes"])
        hosts = {s: tc.panel_for(e["stated"], cls.model) for s, e in cls.expected.items()}
        cls.got = tc.check(samples, hosts, cls.model, cls.lengths)

    def test_every_sample_gives_the_expected_scores_flags_and_milk_share(self):
        self.assertEqual(sorted(self.got), sorted(self.expected))
        self.assertEqual(len(self.got), 20)
        for s, e in self.expected.items():
            g = self.got[s]
            for panel, v in e["scores"].items():
                self.assertAlmostEqual(g["scores"][panel], v, delta=1e-4, msg=f"{s} {panel}")
            self.assertEqual(g["flags"], e["flags"], s)
            self.assertEqual(g["n_genes"], e["n_genes"], s)
            self.assertAlmostEqual(g["milk_ppm"], e["milk_ppm"], delta=0.1, msg=s)
            self.assertEqual(g["milk_flag"], e["milk_flag"], s)

    def test_the_one_sample_with_few_proteins_is_named(self):
        few = [s for s, r in self.got.items() if r["few_proteins"]]
        self.assertEqual(few, ["liver_04"])
        text = "\n".join(tc.summary_lines(self.got))
        self.assertIn("liver_04 (stated: liver): second tissue: skeletal muscle; few proteins: "
                      "1118 quantified, typical here is", text)
        self.assertIn("a cutoff chosen by eye", text)

    def test_a_set_under_six_samples_has_no_few_proteins_rule(self):
        samples = tc.read_table(TABLE, self.model["milk"]["genes"])
        keep = ("liver_04", "liver_07", "liver_08", "liver_09", "liver_10")
        samples.quant = {s: samples.quant[s] for s in keep}
        got = tc.check(samples, {s: ("liver", "stated as liver") for s in keep}, self.model,
                       self.lengths)
        self.assertEqual([s for s, r in got.items() if r["few_proteins"]], [])

    def test_a_sample_is_also_compared_with_its_own_group(self):
        samples = tc.read_table(TABLE, self.model["milk"]["genes"])
        hosts = {s: (None, "no sample type is stated") for s in samples.quant}
        # as a pull-down set: three controls with few proteins, and one run that is not a sample
        for s in ("liver_08", "liver_09", "liver_10"):
            samples.quant[s] = dict(list(samples.quant[s].items())[:900])
        samples.quant["liver_14"] = dict(list(samples.quant["liver_14"].items())[:40])
        groups = {s: ("control" if s in ("liver_08", "liver_09", "liver_10") else "bait")
                  for s in samples.quant if s != "liver_14"}
        got = tc.check(samples, hosts, self.model, self.lengths, groups)
        text = "\n".join(tc.summary_lines(got))
        self.assertTrue(got["liver_08"]["few_proteins"])
        self.assertIs(got["liver_08"]["few_for_group"], False)
        self.assertIn("liver_08 (stated: none): few proteins: 900 quantified, typical here is",
                      text)
        self.assertIn("and 900 in its group (control): usual for that group", text)
        self.assertTrue(got["liver_04"]["few_for_group"])
        self.assertFalse(got["liver_14"]["few_proteins"])
        self.assertIs(got["liver_14"]["in_conditions"], False)
        self.assertIn("Not in the conditions file, so left out of the typical counts (blanks, "
                      "QC or standard runs?): liver_14.", text)

    def test_the_fixture_covers_each_kind_of_result(self):
        kinds = {f.split(":")[0] + (":borderline" if f.endswith(":borderline") else "")
                 for e in self.expected.values() for f in e["flags"]}
        self.assertEqual(kinds, {"wrong_tissue", "second_tissue", "second_tissue:borderline"})
        self.assertEqual(sum(e["milk_flag"] for e in self.expected.values()), 5)
        self.assertTrue(any(not e["flags"] and not e["milk_flag"] and e["stated"] == h
                            for e in self.expected.values()
                            for h in ("liver", "skeletal muscle")))

    def test_the_fixture_holds_quantities_and_neutral_names_only(self):
        with gzip.open(TABLE, "rt", encoding="utf-8") as fh:
            head = fh.readline().rstrip("\n").split("\t")
        self.assertEqual(head[:2], ["gene", "is_contaminant"])
        for name in head[2:]:
            self.assertRegex(name, r"^(liver|muscle)_\d\d$")


class StatedType(unittest.TestCase):
    def panel(self, text):
        return tc.panel_for(text)[0]

    def test_the_users_words_name_one_of_the_five_tissues(self):
        for text, panel in (("mouse leg muscle, flash-frozen", "skeletal muscle"),
                            ("bovine liver biopsy", "liver"), ("heart muscle", "heart"),
                            ("rat left ventricle", "heart"), ("mouse hippocampus", "brain"),
                            ("human plasma", tc.BLOOD), ("serum", tc.BLOOD),
                            ("skeletal muscle", "skeletal muscle"), ("bovine milk", tc.MILK)):
            self.assertEqual(self.panel(text), panel, text)

    def test_other_types_are_not_scored_and_the_reason_is_said(self):
        for text, why in (("", "no sample type"), ("kidney", "not one of"),
                          ("adrenal cortex", "not one of"), ("smooth muscle", "not one of"),
                          ("liver and muscle biopsies", "more than one tissue"),
                          ("mouse liver IP", "not whole tissue"),
                          ("plasma membrane prep", "not whole tissue"),
                          ("liver mitochondria", "not whole tissue"),
                          ("primary hepatocytes, cultured", "not whole tissue"),
                          ("HEK293 cells", "not whole tissue"), ("CSF", "not whole tissue")):
            panel, reason = tc.panel_for(text)
            self.assertIsNone(panel, text)
            self.assertIn(why, reason, text)


class CommandLine(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.session = os.path.join(self.tmp.name, "session")
        os.makedirs(os.path.join(self.session, "input"))
        os.makedirs(os.path.join(self.session, "logs"))

    def run_main(self, *args, who=("staffer", "on the Core staff list", None)):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(staff, "core_staff", return_value=who), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = tc.main(list(args))
            except SystemExit as e:
                code = e.code
        return code, out.getvalue(), err.getvalue()

    def record(self):
        path = os.path.join(self.session, "logs", tc.RECORD)
        return staff.read(path)[-1] if os.path.exists(path) else None

    def conditions(self, tissue_of):
        with gzip.open(TABLE, "rt", encoding="utf-8") as fh:
            names = fh.readline().rstrip("\n").split("\t")[2:]
        path = os.path.join(self.session, "input", "conditions.csv")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("File.Name,Group,Tissue\n")
            fh.writelines(f"{n},{n.split('_')[0]},{tissue_of(n)}\n" for n in names)
        return path

    def test_it_does_not_run_for_someone_who_is_not_core_staff(self):
        code, out, _ = self.run_main("--table", TABLE, "--session", self.session, "--tissue",
                                     "liver", who=(None, None, "not on the Core staff list"))
        self.assertEqual(code, 0)
        self.assertIn("did not run", out)
        self.assertNotIn("muscle", out)
        self.assertIsNone(self.record())

    def test_the_result_is_a_staff_only_record(self):
        code, out, _ = self.run_main("--table", TABLE, "--session", self.session,
                                     "--conditions", self.conditions(
                                         lambda n: "liver" if n.startswith("liver") else "muscle"),
                                     "--tissue-column", "Tissue")
        self.assertEqual(code, 0)
        rec = self.record()
        self.assertTrue(staff.is_staff_only(os.path.join(self.session, "logs", tc.RECORD)))
        self.assertTrue(rec["advisory"])
        self.assertEqual(rec["samples"]["liver_01"]["flags"], ["wrong_tissue:skeletal muscle"])
        self.assertEqual(rec["samples"]["muscle_01"]["flags"], [])
        self.assertIn("liver_01 (stated: liver): looks more like skeletal muscle", out)
        self.assertIn("the second-tissue check ran on 20", out)
        code, _, _ = self.run_main("--table", TABLE, "--tissue", "liver", "--out",
                                   os.path.join(self.tmp.name, "tissue.json"))
        self.assertEqual(code, 2)

    def test_with_no_stated_type_only_the_milk_rule_runs_and_that_is_said(self):
        code, out, _ = self.run_main("--table", TABLE, "--session", self.session)
        self.assertEqual(code, 0)
        self.assertIn("the second-tissue check ran on 0", out)
        self.assertIn("not run: no sample type is stated (20 sample(s))", out)
        self.assertIn("muscle_04 (stated: none): cow's milk protein", out)
        self.assertIn("liver_04 (stated: none): few proteins", out)
        self.assertNotIn("second tissue:", out)

    def test_the_sessions_stated_type_and_experiment_type_are_read(self):
        import experiment_type
        import sample_type
        sample_type.record(self.session, stated="cow liver biopsies")
        _, out, _ = self.run_main("--table", TABLE, "--session", self.session)
        self.assertIn("the second-tissue check ran on 20", out)
        with open(experiment_type.path_for(self.session), "w", encoding="utf-8") as fh:
            json.dump({"schema": experiment_type.SCHEMA, "type": "ip"}, fh)
        _, out, _ = self.run_main("--table", TABLE, "--session", self.session)
        self.assertIn("the second-tissue check ran on 0", out)
        self.assertIn("not whole tissue", out)

    def test_an_organism_that_is_not_a_vertebrate_is_not_scored(self):
        meta = os.path.join(self.session, "input", "search.fasta.meta.json")
        with open(meta, "w", encoding="utf-8") as fh:
            json.dump({"taxid": 562, "organism": "Escherichia coli", "superkingdom": "Bacteria"},
                      fh)
        _, out, _ = self.run_main("--table", TABLE, "--session", self.session, "--tissue", "liver")
        self.assertIn("the second-tissue check ran on 0", out)
        self.assertIn("the panels are mammalian tissues", out)

    def test_an_unreadable_input_is_said_not_raised(self):
        code, _, err = self.run_main("--table", os.path.join(self.tmp.name, "none.tsv"),
                                     "--session", self.session)
        self.assertEqual(code, 2)
        self.assertIn("could not read the input", err)

    @unittest.skipUnless(HAVE_ARROW, "pyarrow not installed")
    def test_a_report_is_read_one_quantity_per_run_and_group(self):
        import pyarrow as pa
        import pyarrow.parquet as pq
        model, lengths = tc.load_model()
        liver = pure(model, lengths, "liver")
        muscle = pure(model, lengths, "skeletal muscle")
        rows = []
        for run, quant in (("clean", liver), ("mixed", mix(liver, muscle, 0.2))):
            for i, (g, v) in enumerate(sorted(quant.items())):
                for _ in range(2):                     # two precursors of one group
                    rows.append((run, f"P{i:05d}", f"P{i:05d}", g.title(), v, 0.001))
            rows.append((run, "Cont_P02662", "Cont_P02662", "", sum(quant.values()) * 0.01, 0.001))
            rows.append((run, "P99999", "P99999", "MYH1", 1e15, 0.5))       # fails the q filter
        cols = ["Run", "Protein.Group", "Protein.Ids", "Genes", "PG.MaxLFQ", "Q.Value"]
        report = os.path.join(self.tmp.name, "report.parquet")
        pq.write_table(pa.table({c: [r[i] for r in rows] for i, c in enumerate(cols)}), report)
        code, out, err = self.run_main("--report", report, "--session", self.session,
                                       "--tissue", "liver")
        self.assertEqual(code, 0, err)
        rec = self.record()
        self.assertEqual(rec["quantity"], "PG.MaxLFQ")
        self.assertEqual(rec["samples"]["clean"]["flags"], [])
        self.assertEqual(rec["samples"]["mixed"]["flags"][0], "second_tissue:skeletal muscle")
        self.assertTrue(rec["samples"]["clean"]["milk_flag"])
        self.assertAlmostEqual(rec["samples"]["clean"]["milk_ppm"], 1e4 / 1.01, delta=1)


if __name__ == "__main__":
    unittest.main()
