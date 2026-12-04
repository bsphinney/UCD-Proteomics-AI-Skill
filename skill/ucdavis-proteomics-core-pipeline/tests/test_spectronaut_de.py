#!/usr/bin/env python3
"""A limpa DE on a Spectronaut report describes Spectronaut's numbers as Spectronaut's (architectural rule 1).

Until 2026-12 run_de.R --method dpc said "DIA-NN's cross-run normalisation (Precursor.Normalised)" and
"the rule of DIA-NN's --cont-quant-exclude" of every report it read. Now the report spectronaut_report.py
writes declares itself, and the DE's record, methods.txt and reproducibility log are worded from that.
A DIA-NN report declares nothing and keeps its description.
"""
import json
import os
import re
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import screen_fixture  # noqa: E402
import spectronaut_fixture as snf  # noqa: E402

try:
    import pyarrow  # noqa: F401
    HAVE_ARROW = True
except ImportError:
    HAVE_ARROW = False


def diann_mentions(text):
    """Mentions of DIA-NN in `text`, apart from limpa's own function name readDIANN."""
    return re.findall(r".{0,60}(?:DIA-NN|(?<!read)DIANN).{0,40}", text)


@unittest.skipUnless(HAVE_ARROW and snf.r_has(*snf.R_NEEDS), "pyarrow and R with limpa, arrow, nanoparquet are needed")
class SpectronautDE(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.s = snf.make_session(cls.tmp)
        with open(os.path.join(cls.s["tables"], "de_provenance.json")) as fh:
            cls.prov_text = fh.read()
        cls.prov = json.loads(cls.prov_text)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_the_record_names_spectronaut_and_its_own_column(self):
        p = self.prov
        self.assertEqual(p["pipeline_id"], "dpc")
        self.assertIn("Spectronaut's FG.Quantity", p["rollup_method"])
        self.assertIn("as Spectronaut reported it, FG.Quantity", p["normalisation"])
        self.assertIn("cross-run normalisation (strategy: Automatic)", p["normalisation"])
        self.assertIn("Protein Qvalue Cutoff (Run) 0.05", p["identification_fdr"])
        self.assertEqual(p["declared_quantity"]["label"], "Spectronaut")
        self.assertEqual(p["declared_quantity"]["level"], "precursor")
        self.assertIn("to the Spectronaut report", p["contaminants"]["rule"])

    def test_nothing_the_de_wrote_calls_it_dia_nn(self):
        self.assertEqual(diann_mentions(self.prov_text), [])
        for name in ("methods.txt", "reproducibility_log.R"):
            with open(os.path.join(self.s["tables"], name)) as fh:
                self.assertEqual(diann_mentions(fh.read()), [], name)

    def test_the_run_wise_q_value_filter_ran_on_spectronauts_column(self):
        # one precursor of P00006 has EG.Qvalue 0.02 in S-04.a: the DE's Q.Value filter leaves that cell out
        import pyarrow.parquet as pq
        d = pq.read_table(self.s["report"]).to_pydict()
        bad = [(r, i) for r, i, q in zip(d["Run"], d["Precursor.Id"], d["Q.Value"]) if q == 0.02]
        self.assertEqual(len(bad), 1)
        out = snf.rscript(f'''s <- readRDS("{self.s["tables"]}/DE-LIMP_session.rds")
          cat(is.na(s$raw_data$E["{bad[0][1]}", "{bad[0][0]}"]))''')
        self.assertEqual(out.strip(), "TRUE")

    def test_a_dia_nn_report_keeps_its_description(self):
        s = screen_fixture.make_session(os.path.join(self.tmp, "diann"))
        with open(os.path.join(s["tables"], "de_provenance.json")) as fh:
            p = json.load(fh)
        self.assertEqual(p["normalisation"],
                         "DIA-NN's cross-run normalisation (Precursor.Normalised); limpa applies none of its own")
        self.assertEqual(p["rollup_method"],
                         "DPC-Quant (Detection Probability Curve quantification, dpcCN) of Precursor.Normalised")
        self.assertIsNone(p.get("declared_quantity"))
        self.assertIn("DIA-NN's --cont-quant-exclude", p["contaminants"]["rule"])


if __name__ == "__main__":
    unittest.main()
