"""Protein.Names is position-aligned with Protein.Group: protein_ids.group_entry_names() writes one name per
accession group_accessions() returns, '' where a member has none (DIA-NN's own Protein.Names), and the
places that show the names whole or take the first still read them as before. Synthetic headers only."""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")
sys.path.insert(0, SCRIPTS)

import protein_ids  # noqa: E402
import make_analysis_html  # noqa: E402
import make_protein_screen  # noqa: E402

ALBU = "sp|P02769|ALBU_BOVIN;sp|Cont_P02769|ALBU_BOVIN"
NO_NAME_MIDDLE = "sp|P11111|AAA_HUMAN;PGM_000123;sp|P33333|CCC_HUMAN"


def aligned(group):
    accs = protein_ids.group_accessions(group).split(";")
    names = protein_ids.group_entry_names(group)
    return accs, (names.split(";") if names else [])


class NamesFollowAccessions(unittest.TestCase):
    def test_a_contaminant_copy_keeps_its_own_name(self):
        self.assertEqual(protein_ids.group_accessions(ALBU), "P02769;Cont_P02769")
        self.assertEqual(protein_ids.group_entry_names(ALBU), "ALBU_BOVIN;ALBU_BOVIN")

    def test_a_header_with_no_entry_name_leaves_a_blank_in_place(self):
        self.assertEqual(protein_ids.group_accessions(NO_NAME_MIDDLE), "P11111;PGM_000123;P33333")
        self.assertEqual(protein_ids.group_entry_names(NO_NAME_MIDDLE), "AAA_HUMAN;;CCC_HUMAN")

    def test_equal_lengths_when_accessions_repeat(self):
        for g in ("sp|P1|A_HUMAN;sp|P1|A_HUMAN;sp|P2|B_HUMAN", "P1;sp|P2|B_HUMAN;P1;;sp|P2|B_HUMAN",
                  "sp|P1|;sp|P2|B_HUMAN;sp|P1|A_HUMAN", ALBU, NO_NAME_MIDDLE):
            accs, names = aligned(g)
            self.assertEqual(len(accs), len(names), g)
        self.assertEqual(aligned("sp|P1|A_HUMAN;sp|P1|A_HUMAN;sp|P2|B_HUMAN")[1], ["A_HUMAN", "B_HUMAN"])

    def test_no_names_at_all_is_blank(self):
        self.assertEqual(protein_ids.group_entry_names("P1;P2"), "")
        self.assertEqual(protein_ids.group_entry_names(""), "")


class DisplaysAreUnchanged(unittest.TestCase):
    def test_a_row_is_labelled_by_its_first_name_not_a_blank(self):
        r = {"Protein.Group": "P1;P2", "Protein.Names": ";HVM51_MOUSE", "Genes": ""}
        self.assertEqual(make_analysis_html.gene_label(r, describe=False), "HVM51_MOUSE")
        self.assertTrue(make_analysis_html.is_ig_chain("", ";HVM51_MOUSE"))

    def test_the_screen_shows_each_name_once_and_no_blanks(self):
        self.assertEqual(make_protein_screen._shown_names("ALBU_BOVIN;ALBU_BOVIN"), "ALBU_BOVIN")
        self.assertEqual(make_protein_screen._shown_names(";NAME_HUMAN;"), "NAME_HUMAN")
        self.assertIsNone(make_protein_screen._shown_names(";"))
        self.assertIsNone(make_protein_screen._shown_names(None))


if __name__ == "__main__":
    unittest.main()
