#!/usr/bin/env python3
"""spectronaut_report.py: a Spectronaut long-format report becomes the DE's precursor report, declared as Spectronaut's.

The report is synthetic (made-up accessions and peptides). Checked: the column map and its scopes,
the rows left out and their counts, the declaration (parquet metadata delimp.quantity.*), a
fragment-level report, the settings read from Spectronaut's own ExperimentSetupOverview, and the
refusals.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")
sys.path.insert(0, SCRIPTS)

try:
    import pyarrow.parquet as pq
    HAVE_ARROW = True
except ImportError:
    HAVE_ARROW = False

import spectronaut_report as sr  # noqa: E402

FACTORY = ["E.LFQMethod", "R.FileName", "PG.LibraryQvalue", "PG.Qvalue", "PG.QValue (Run-Wise)", "PG.ProteinGroups",
           "PG.ProteinAccessions", "PG.Quantity", "PEP.StrippedSequence", "PEP.IsProteotypic", "EG.GlobalPrecursorQvalue",
           "EG.LibraryQvalue", "EG.ModifiedSequence", "EG.IsDecoy", "EG.ApexRT", "EG.Qvalue", "EG.PEP", "EG.IsImputed",
           "FG.XICDBID", "FG.Charge", "FG.Quantity"]
SETUP = """BGS Factory Settings
   ├─ Identification
   │  ├─ Precursor Qvalue Cutoff:\t0.01
   │  ├─ Protein Qvalue Cutoff (Experiment):\t0.01
   │  ├─ Protein Qvalue Cutoff (Run):\t0.05
   ├─ Quantification
   │  │  ├─ Imputation Strategy:\tNone
   │  ├─ Quantity MS Level:\tMS2
   │  ├─ Cross-Run Normalization:\tTrue
   │  │  ├─ Normalization Strategy:\tAutomatic
   ├─ HTRMS Version: 21.3.1.2
INFO:    [01/12/2026 20:49:58] -> Current running version: 21.3.261130
"""


def row(run, pg, seq, charge, qty, **kw):
    r = {"E.LFQMethod": "MaxLFQ", "R.FileName": run, "PG.LibraryQvalue": "0", "PG.Qvalue": "0.002",
         "PG.QValue (Run-Wise)": "0.004", "PG.ProteinGroups": pg, "PG.ProteinAccessions": pg, "PG.Quantity": "900.5",
         "PEP.StrippedSequence": seq.replace("[Carbamidomethyl (C)]", ""), "PEP.IsProteotypic": "True",
         "EG.GlobalPrecursorQvalue": "0.0005", "EG.LibraryQvalue": "0.0001", "EG.ModifiedSequence": "_%s_" % seq,
         "EG.IsDecoy": "False", "EG.ApexRT": "12.5", "EG.Qvalue": "3.8E-29", "EG.PEP": "0.0003", "EG.IsImputed": "False",
         "FG.XICDBID": "144744804", "FG.Charge": str(charge), "FG.Quantity": str(qty)}
    r.update(kw)
    return r


def write_tsv(path, rows, header=FACTORY):
    with open(path, "w") as fh:
        fh.write("\t".join(header) + "\n")
        for r in rows:
            fh.write("\t".join(r.get(c, "") for c in header) + "\n")


ROWS = [
    row("run1", "P00001", "AAC[Carbamidomethyl (C)]DEK", 2, 286.125),
    row("run2", "P00001", "AAC[Carbamidomethyl (C)]DEK", 2, 300.5),
    row("run1", "P00001;P00002", "LLGGK", 3, 55.0, **{"PEP.IsProteotypic": "False"}),
    row("run1", "P00003", "DECOYK", 2, 40.0, **{"EG.IsDecoy": "True"}),
    row("run2", "P00001", "LLGGK", 3, 61.0, **{"EG.IsImputed": "True"}),
    row("run2", "P00004", "NOQTYK", 2, "NaN"),
    row("run1", "P00004", "NOQTYK", 2, "Filtered"),
    row("run1", "P00005", "ZEROK", 2, 0),
    row("run2", "P00005", "ZEROK", 2, 18.0, **{"PG.QValue (Run-Wise)": "NaN"}),
]


@unittest.skipUnless(HAVE_ARROW, "pyarrow is needed")
class SpectronautReport(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.rep = os.path.join(self.tmp, "x_Report_BGS Factory Report (Normal).tsv")
        self.out = os.path.join(self.tmp, "out", "report.parquet")

    def run_cli(self, *extra):
        return subprocess.run([sys.executable, os.path.join(SCRIPTS, "spectronaut_report.py"), "--report", self.rep,
                               "--out", self.out] + list(extra), capture_output=True, text=True)

    def read(self):
        t = pq.read_table(self.out)
        meta = {k.decode()[len("delimp.quantity."):]: v.decode() for k, v in (t.schema.metadata or {}).items()
                if k.decode().startswith("delimp.quantity.")}
        return t.to_pydict(), meta

    def test_columns_keep_their_meaning_and_scope(self):
        write_tsv(self.rep, ROWS)
        p = self.run_cli()
        self.assertEqual(p.returncode, 0, p.stderr)
        d, meta = self.read()
        self.assertEqual(d["Run"], ["run1", "run2", "run1", "run2"])
        self.assertEqual(d["Precursor.Id"][0], "AAC[Carbamidomethyl (C)]DEK2")
        self.assertEqual(d["Stripped.Sequence"][0], "AACDEK")
        self.assertEqual(d["Precursor.Normalised"][:2], [286.125, 300.5])
        self.assertEqual(d["Proteotypic"], [1, 1, 0, 1])
        # run-wise and experiment-wide q-values are not swapped
        self.assertEqual((d["Q.Value"][0], d["Global.Q.Value"][0], d["Lib.Q.Value"][0]), (3.8e-29, 0.0005, 0.0001))
        self.assertEqual((d["PG.Q.Value"][0], d["Global.PG.Q.Value"][0], d["Lib.PG.Q.Value"][0]), (0.004, 0.002, 0.0))
        self.assertIsNone(d["PG.Q.Value"][3])                     # Spectronaut's NaN is a missing value, not 0
        cols = json.loads(meta["columns"])
        self.assertEqual(cols["PG.Q.Value"], "PG.QValue (Run-Wise)")
        self.assertEqual(cols["Global.PG.Q.Value"], "PG.Qvalue")
        self.assertEqual(cols["Precursor.Normalised"], "FG.Quantity")
        # Spectronaut's own columns keep Spectronaut's names
        self.assertEqual(d["EG.PEP"][0], 0.0003)
        self.assertEqual(d["FG.XICDBID"][0], "144744804")
        self.assertEqual(d["PG.Quantity"][0], 900.5)
        # nothing is passed off as DIA-NN's protein quantity or its non-normalised value
        self.assertNotIn("PG.MaxLFQ", d)
        self.assertNotIn("Precursor.Quantity", d)

    def test_peak_start_and_stop_are_carried_when_the_report_has_both(self):
        # EG.StartRT / EG.EndRT (a GUI-made report schema can add them; the factory report has neither)
        rows = [row("run1", "P00001", "LLGGK", 2, 50.0, **{"EG.StartRT": "12.41", "EG.EndRT": "12.62",
                                                          "EG.StartQuantRT": "12.43", "EG.EndQuantRT": "12.6",
                                                          "EG.RTPredicted": "12.47", "FG.PrecMz": "488.2665"})]
        extra = ["EG.StartRT", "EG.EndRT", "EG.StartQuantRT", "EG.EndQuantRT", "EG.RTPredicted", "FG.PrecMz"]
        write_tsv(self.rep, rows, FACTORY + extra)
        p = self.run_cli()
        self.assertEqual(p.returncode, 0, p.stderr)
        d, meta = self.read()
        self.assertEqual((d["RT.Start"], d["RT.Stop"]), ([12.41], [12.62]))
        cols = json.loads(meta["columns"])
        self.assertEqual((cols["RT.Start"], cols["RT.Stop"]), ("EG.StartRT", "EG.EndRT"))
        for c, v in (("EG.StartQuantRT", 12.43), ("EG.EndQuantRT", 12.6), ("EG.RTPredicted", 12.47), ("FG.PrecMz", 488.2665)):
            self.assertEqual(d[c], [v])                         # kept under Spectronaut's own names
        # only one of the pair: neither is renamed, nothing made up
        write_tsv(self.rep, rows, FACTORY + ["EG.StartRT"])
        self.assertEqual(self.run_cli().returncode, 0)
        d, meta = self.read()
        self.assertNotIn("RT.Start", d)
        self.assertNotIn("RT.Start", json.loads(meta["columns"]))

    def test_rows_left_out_are_counted(self):
        write_tsv(self.rep, ROWS)
        summ = os.path.join(self.tmp, "s.json")
        self.assertEqual(self.run_cli("--summary", summ).returncode, 0)
        with open(summ) as fh:
            s = json.load(fh)
        self.assertEqual((s["input_rows"], s["output_rows"]), (9, 4))
        self.assertEqual((s["removed_decoy"], s["removed_imputed"], s["removed_no_positive_quantity"]), (1, 1, 3))
        self.assertEqual(s["q_values_not_numeric"], {"PG.QValue (Run-Wise)": 1})
        _, meta = self.read()
        self.assertEqual(json.loads(meta["rows_removed"]),
                         {"removed_decoy": 1, "removed_imputed": 1, "removed_no_positive_quantity": 3})

    def test_declares_itself_as_spectronaut(self):
        write_tsv(self.rep, ROWS)
        with open(os.path.join(self.tmp, "x_ExperimentSetupOverview_BGS Factory Settings.txt"), "w") as fh:
            fh.write(SETUP)
        self.assertEqual(self.run_cli().returncode, 0)
        _, meta = self.read()
        self.assertEqual((meta["level"], meta["label"], meta["engine"]), ("precursor", "Spectronaut", "spectronaut"))
        self.assertEqual(meta["version"], "21.3.261130")          # the version that ran, not the raw-file converter's
        for part in ("Spectronaut 21.3.261130", "FG.Quantity", "MS level: MS2",
                     "cross-run normalisation (strategy: Automatic)", "imputation: None",
                     "x_Report_BGS Factory Report (Normal).tsv"):
            self.assertIn(part, meta["value"])
        self.assertIn("Protein Qvalue Cutoff (Run) 0.05", meta["identification"])
        self.assertIn("E.LFQMethod: MaxLFQ", meta["protein_quantity"])
        self.assertIn("10.1074/mcp.M114.044305", meta["citation"])
        for text in meta.values():
            self.assertNotIn("DIA-NN", text)

    def test_settings_not_recorded_are_said_so(self):
        write_tsv(self.rep, ROWS)
        self.assertEqual(self.run_cli().returncode, 0)            # no ExperimentSetupOverview beside the report
        _, meta = self.read()
        self.assertEqual(meta["version"], "not recorded")
        self.assertIn("MS level: not recorded", meta["value"])
        self.assertIn("whether Spectronaut normalised it across runs is not recorded", meta["value"])
        self.assertEqual(meta["setup_file"], "not recorded")

    def test_missing_library_q_values_are_declared_placeholders(self):
        header = [c for c in FACTORY if c not in ("PG.LibraryQvalue", "EG.LibraryQvalue", "EG.GlobalPrecursorQvalue")]
        write_tsv(self.rep, ROWS, header)
        self.assertEqual(self.run_cli().returncode, 0)
        d, meta = self.read()
        self.assertEqual(set(d["Lib.Q.Value"]) | set(d["Lib.PG.Q.Value"]), {0.0})
        self.assertNotIn("Global.Q.Value", d)                     # an optional column is left out, not invented
        cols = json.loads(meta["columns"])
        self.assertTrue(cols["Lib.Q.Value"].startswith("placeholder"))
        self.assertIn("Lib.Q.Value and Lib.PG.Q.Value are 0.0 placeholders", meta["q_columns"])

    def test_says_whether_the_quantity_is_the_one_limpas_own_reader_takes(self):
        """limpa's readSpectronaut() reads EG.TotalQuantity (Settings) by default; the record says if it differs."""
        eg = "EG.TotalQuantity (Settings)"
        write_tsv(self.rep, ROWS)
        self.assertEqual(self.run_cli().returncode, 0)
        self.assertIn("has no " + eg, self.read()[1]["limpa_default_quantity"])
        write_tsv(self.rep, [dict(r, **{eg: r["FG.Quantity"]}) for r in ROWS], FACTORY + [eg])
        self.assertEqual(self.run_cli().returncode, 0)
        self.assertIn("equals %s" % eg, self.read()[1]["limpa_default_quantity"])
        rows = [dict(r, **{eg: r["FG.Quantity"]}) for r in ROWS]
        rows[0][eg] = "999.0"
        write_tsv(self.rep, rows, FACTORY + [eg])
        self.assertEqual(self.run_cli().returncode, 0)
        self.assertIn("differs from %s" % eg, self.read()[1]["limpa_default_quantity"])
        self.assertIn("on 1 of 4 rows kept", self.read()[1]["limpa_default_quantity"])

    def test_fragment_level_report_gives_one_row_per_run_and_precursor(self):
        header = FACTORY + ["PG.Genes", "FG.MS2Quantity", "FG.MS2RawQuantity", "F.FrgIon", "F.PeakArea"]
        rows = []
        for r in ROWS[:3]:
            for ion in ("y3", "y4", "b2"):
                rows.append(dict(r, **{"PG.Genes": "GENE1", "FG.MS2Quantity": r["FG.Quantity"], "FG.MS2RawQuantity": "47.5",
                                       "F.FrgIon": ion, "F.PeakArea": "1.5"}))
        write_tsv(self.rep, rows, header)
        p = self.run_cli()
        self.assertEqual(p.returncode, 0, p.stderr)
        d, meta = self.read()
        self.assertEqual(len(d["Run"]), 3)
        self.assertEqual(d["Genes"], ["GENE1"] * 3)
        self.assertEqual(d["Precursor.Quantity"], [47.5] * 3)     # the raw twin of the level FG.Quantity equals
        self.assertIn("FG.MS2RawQuantity", json.loads(meta["columns"])["Precursor.Quantity"])
        self.assertTrue(meta["row_level"].startswith("fragment"))
        self.assertEqual(json.loads(p.stdout)["repeated_rows_of_a_kept_precursor"], 6)

    def test_genes_from_a_fasta_when_the_report_has_none(self):
        write_tsv(self.rep, ROWS)
        fa = os.path.join(self.tmp, "db.fasta")
        with open(fa, "w") as fh:
            fh.write(">sp|P00001|ONE_TEST Protein one OS=Test OX=1 GN=GENEA PE=1 SV=1\nAAA\n"
                     ">sp|P00002|TWO_TEST Protein two OS=Test OX=1 GN=GENEB PE=1 SV=1\nAAA\n")
        self.assertEqual(self.run_cli("--fasta", fa).returncode, 0)
        d, meta = self.read()
        self.assertEqual(d["Genes"], ["GENEA", "GENEA", "GENEA;GENEB", ""])
        self.assertIn("db.fasta", json.loads(meta["columns"])["Genes"])

    def test_refuses_a_file_that_is_not_a_spectronaut_report(self):
        with open(self.rep, "w") as fh:
            fh.write("Run\tPrecursor.Id\tProtein.Group\nr1\tAAK2\tP1\n")
        p = self.run_cli()
        self.assertEqual(p.returncode, 2)
        self.assertIn("not a Spectronaut long-format report", p.stderr)
        self.assertFalse(os.path.exists(self.out))

    def test_refuses_two_values_for_one_run_and_precursor(self):
        write_tsv(self.rep, ROWS + [row("run1", "P00001", "AAC[Carbamidomethyl (C)]DEK", 2, 999.0)])
        p = self.run_cli()
        self.assertEqual(p.returncode, 2)
        self.assertIn("twice with different", p.stderr)
        self.assertFalse(os.path.exists(self.out))

    def test_a_setting_given_twice_with_different_values_is_not_read(self):
        f = os.path.join(self.tmp, "setup.txt")
        with open(f, "w") as fh:
            fh.write("   ├─ Quantity MS Level:\tMS2\n   ├─ Quantity MS Level:\tMS1\n   ├─ Imputation Strategy:\tNone\n")
        self.assertEqual(sr.read_setup(f), {"Imputation Strategy": "None"})


if __name__ == "__main__":
    unittest.main()
