#!/usr/bin/env python3
"""The protein screen page (scripts/protein_screen.tmpl.html), rendered in headless Chrome.

Pages are built with make_protein_screen.py from the hand-made mini screen data
(tests/fixtures/screen_data_mini: groups A, B, C; contrasts B-A and C-A) and, when R with limpa is
installed, from the synthetic analysis that make_screen_data.R runs on (screen_fixture.py). Each page
is loaded with --headless=new --virtual-time-budget=8000 --dump-dom, the browser found the way
html_to_pdf.py finds it. Every test skips when there is no Chrome, Chromium or Edge.
"""
import copy
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")
sys.path.insert(0, SCRIPTS)
sys.path.insert(0, HERE)

import html_to_pdf  # noqa: E402
import make_protein_screen as mps  # noqa: E402

BROWSER = html_to_pdf.find_browser()
SCRIPT = os.path.join(SCRIPTS, "make_protein_screen.py")
FIXTURE = os.path.join(HERE, "fixtures", "screen_data_mini")

# Words, names, files and dates of the one dataset the page was first drawn for. None may reach a page.
MOCKUP_LITERALS = [r"\bFeb\b", r"\bMar\b", "February", "March", "HeLa", "FL020226", "FL100326", "BASP1", "SURF6",
                   "POTEE", "P80723", "DE_dpc_Mar.Feb", "2026-10-26", "mockup", "Mockup"]
MISSING_BLOCKS = ("xic", "check_routes", "fran", "report_text")

SEQ = "MK" + "AEEATEAQEVVEATPEGACTEPR" + "GG" + "LGSEQGGGK" + "AAAA"
UNIPROT = {"acc": "P10001", "id": "AAA_HUMAN", "reviewed": "UniProtKB reviewed (Swiss-Prot)", "name": "Protein A",
           "gene": "GENEA", "organism": "Homo sapiens", "length": len(SEQ), "sequence": SEQ,
           "function": "Does a thing, as UniProt words it.", "location": ["Cytoplasm"], "uniprot_version": 3,
           "uniprot_updated": "2026-09-02", "release": "2026_03", "fetched_at": "2026-10-28"}


def dump_dom(html_path, hash_=""):
    """The page's DOM after its scripts ran, from headless Chrome with a throwaway profile.

    `hash_` (e.g. "#open=profile") opens folded sections, as the page's own #open= option does.
    """
    profile = tempfile.mkdtemp(prefix="screen_chrome_")
    try:
        p = subprocess.run([BROWSER, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
                            "--user-data-dir=" + profile, "--virtual-time-budget=8000", "--dump-dom",
                            "file://" + os.path.abspath(html_path) + hash_],
                           capture_output=True, text=True, timeout=180)
    finally:
        shutil.rmtree(profile, ignore_errors=True)
    if not p.stdout.strip():
        raise AssertionError("Chrome returned no DOM:\n" + p.stderr[-2000:])
    return p.stdout


def render_state(dom):
    m = re.search(r'<body[^>]*data-render="([^"]*)"', dom)
    return "data-render=" + (m.group(1) if m else "(not set)")


ALL_OPEN = "#open=weights,profile,sankey,health,picture"


def make_page(*args, screen_data=FIXTURE):
    """make_protein_screen.py --offline -> the page's path."""
    out = os.path.join(tempfile.mkdtemp(prefix="screen_page_"), "page.html")
    p = subprocess.run([sys.executable, SCRIPT, "--screen-data", screen_data, "--out", out, "--offline", *args],
                       capture_output=True, text=True)
    if p.returncode != 0:
        raise AssertionError("make_protein_screen.py failed (%d):\n%s" % (p.returncode, p.stderr[-3000:]))
    return out


def build_page(*args, screen_data=FIXTURE, hash_=""):
    """make_protein_screen.py --offline -> (html text, dom)."""
    out = make_page(*args, screen_data=screen_data)
    with open(out, encoding="utf-8") as fh:
        html = fh.read()
    return html, dump_dom(out, hash_)


def page_from_D(D, hash_=""):
    """Render D into the template directly (no CLI) -> dom."""
    with open(mps.TEMPLATE, encoding="utf-8") as fh:
        page = mps.render(fh.read(), D)
    out = os.path.join(tempfile.mkdtemp(prefix="screen_page_"), "page.html")
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(page)
    return dump_dom(out, hash_)


def mini_D(protein="P10001", contrast=None, uniprot=None):
    man = mps.load_manifest(FIXTURE)
    idx = mps.parse_index(os.path.join(FIXTURE, "index.tsv"))
    row = next(r for r in idx if r["Protein.Group"] == protein)
    rec = mps.read_record(FIXTURE, row, man)
    return mps.page_data(man, rec, contrast, uniprot, index_rows=idx,
                         uniprot_reason=None if uniprot else "offline: UniProt was not consulted")


def rendered(dom):
    """The DOM's markup without <script> and <style> contents.

    The dumped DOM still holds the page's script, and with it the data D and every string the script
    could write, so checks for rendered output must not look there.
    """
    return re.sub(r"<(script|style)\b.*?</\1>", " ", dom, flags=re.S | re.I)


def visible_text(dom):
    """The rendered markup without tags, whitespace collapsed: roughly what a reader sees."""
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", rendered(dom)))


def story(dom):
    """The visible text of the short answer."""
    m = re.search(r'<div class="qt-story".*?</ol>', rendered(dom), re.S)
    return visible_text(m.group(0)) if m else ""


class PageChecks:
    """The brief's checks, for a page of an analysis with groups A, B and C, showing the comparison B-A."""

    def test_renders_ok(self):
        self.assertIn('data-render="ok"', self.dom, render_state(self.dom))

    def test_no_mockup_literals(self):
        for pat in MOCKUP_LITERALS:
            m = re.search(pat, self.dom)
            self.assertIsNone(m, "%s: ...%s..." % (pat, self.dom[max(0, m.start() - 80):m.end() + 80] if m else ""))

    def test_names_this_analysis(self):
        text = visible_text(self.dom)
        self.assertIn("B vs A", text)
        self.assertIn("DE_dpc_B.A.csv", text)
        # where the page names the table its numbers were read from (the footer also lists sources by name)
        self.assertIn("Comparison B vs A (tables/DE_dpc_B.A.csv)", text)
        self.assertIn("Read from tables/DE_dpc_B.A.csv \u2192 logFC, adj.P.Val", text)

    def test_missing_blocks_say_so(self):
        for block in MISSING_BLOCKS:
            self.assertRegex(rendered(self.dom), r'data-missing="%s">[^<]*<b>[^<]+</b> Not on this page yet \(listed at '
                             r'the top of the page\)\.<' % block, block)

    def test_what_is_not_built_yet_is_listed_once_at_the_top(self):
        r = rendered(self.dom)
        self.assertLess(r.index('id="qt-later"'), r.index('id="qt-b1"'))
        later = visible_text(re.search(r'<p class="qt-later".*?</p>', r, re.S).group(0)).strip()
        # the mini fixture records the same reason for every part it skipped: one sentence, every part named.
        # Screen data written since the XIC block was built, for a session without XIC files, gives its own reason first.
        rest = ("whether the search library holds a peptide unique to one protein; other routes to a fold change and "
                "the checks against them; facts from FRAN (the Core’s database of past searches); each number in the "
                "analysis report traced to its file, rule and step.")
        if "No XIC files found" in later:
            self.assertRegex(later, r"^Not on this page yet\. No XIC files found: looked for [^:]+ in search/report_xic; give "
                                    r"make_screen_data\.R --xic (<|&lt;)folder(>|&gt;): the peaks \(XICs\) for each sample\. Added in a "
                                    r"later part \(design section 12\): " + re.escape(rest) + "$")
        else:
            self.assertEqual(later, "Not on this page yet. Added in a later part (design section 12): the peaks (XICs) "
                                    "for each sample; " + rest)
        self.assertEqual(visible_text(self.dom).count("design section 12"), 1)

    def test_three_groups_render(self):
        text = visible_text(self.dom)
        self.assertIn("not in this comparison", text)            # group C's samples
        self.assertIn("C 1 not in this comparison", text)        # the precursor table labels each of C's samples
        self.assertIn("Samples of C are not in this comparison", text)

    def test_interval_is_not_said_to_come_from_the_de_table(self):
        """The DE tables have no CI.L/CI.R (run_de.R's topTable has no confint): block 3 shows the interval
        make_screen_data.R made from the table's t and limma's degrees of freedom, and says so."""
        text = visible_text(self.dom)
        self.assertNotIn("CI.L", text)
        self.assertIn("95% interval the change ± the t-quantile × its standard error", text)
        self.assertIn("the 95% interval: make_screen_data.R, from t and those degrees of freedom", text)

    def test_csp_no_network(self):
        self.assertIn("default-src 'none'", self.html)

    def test_shares_are_not_called_a_nudge(self):
        text = visible_text(self.dom)
        self.assertIsNone(re.search(r"nudg", text, re.I), "the page describes shares as a nudge")
        self.assertIn("checked against direct recalculation", text)

    def test_wording_rules(self):
        """Spec section 7: never 'no measurement' for a gap; 'inferred' only for protein values."""
        text = visible_text(self.dom)
        self.assertNotIn("no measurement", text.lower())
        for m in re.finditer(r"inferred", text):
            ctx = text[max(0, m.start() - 60):m.end() + 60].lower()
            self.assertNotRegex(ctx, r"(peptide|precursor)s? (was|were|is|are) inferred", ctx)


@unittest.skipUnless(BROWSER, "no Chrome, Chromium or Edge found")
class MiniPage(PageChecks, unittest.TestCase):
    """GENEA (P10001) from the mini fixture, offline: the default comparison B-A."""

    @classmethod
    def setUpClass(cls):
        path = make_page("--protein", "GENEA")
        with open(path, encoding="utf-8") as fh:
            cls.html = fh.read()
        cls.dom, cls.dom_open = dump_dom(path), dump_dom(path, ALL_OPEN)

    def test_title_names_the_gene(self):
        self.assertIn("<title>GENEA: where its number comes from</title>", self.dom)

    def test_offline_card_says_uniprot_is_missing(self):
        self.assertRegex(rendered(self.dom), r'data-missing="uniprot">Not on this page: offline: UniProt was not consulted')

    def test_cutoffs_come_from_the_analysis(self):
        text = visible_text(self.dom)
        self.assertIn("Q.Value 1%", text)
        self.assertIn("Lib.Q.Value 1%", text)

    def test_colours_by_role(self):
        """Drawn marks, not the script: the protein-value dots of B (numerator), A (denominator), C (other)."""
        r = rendered(self.dom_open)
        for role in ("num", "den", "other"):
            self.assertRegex(r, r'<circle [^>]*r="6" fill="var\(--%s\)"' % role, role)

    def test_amounts_are_full_numbers(self):
        """An amount is written out in full (the fixture's quantities are 1,000,000), never as "1.00 M" or "4 k"."""
        text = visible_text(self.dom)
        self.assertIn("1,000,000", text)
        self.assertNotRegex(text, r"\d (?:k|M)\b")

    def test_weights_said_even_when_they_are(self):
        # fixture: every weight 100, so 50% each, 2 per group
        self.assertIn("limma gave the values of A and B about the same weight (median 100 and 100); within each "
                      "group they hardly differ.", story(self.dom))


@unittest.skipUnless(BROWSER, "no Chrome, Chromium or Edge found")
class MiniPageVariants(unittest.TestCase):
    def test_other_comparison(self):
        html, dom = build_page("--protein", "GENEA", "--contrast", "C-A")
        self.assertIn('data-render="ok"', dom, render_state(dom))
        text = visible_text(dom)
        self.assertIn("C vs A", text)
        self.assertIn("DE_dpc_C.A.csv", text)
        self.assertIn("Read from tables/DE_dpc_C.A.csv \u2192 logFC, adj.P.Val", text)
        self.assertIn("B 1 not in this comparison", text)        # now group B's samples
        self.assertNotIn("DEFAULT", text)                         # chosen, and the quantity is recorded

    def test_default_comparison_is_tagged(self):
        # repo rule 2: 2 comparisons and no --contrast -> the first, and the page says nobody chose it
        text = visible_text(build_page("--protein", "GENEA")[1])
        self.assertIn("Comparison B vs A (tables/DE_dpc_B.A.csv) · the first comparison, chosen by default "
                      "(DEFAULT — not user-confirmed)", text)
        self.assertEqual(text.count("DEFAULT"), 1)

    def test_unrecorded_quantity_is_tagged(self):
        # repo rule 2: no `quantities` in the analysis record -> the page falls back to Precursor.Normalised, tagged
        D = mini_D(contrast="B-A")
        D["analysis"]["quantities"] = None
        text = visible_text(page_from_D(D, ALL_OPEN))
        tag = ("Precursor.Normalised (DEFAULT — not user-confirmed: this screen data does not record which "
               "quantity the analysis read)")
        self.assertIn("log2 of DIA-NN’s " + tag, text)
        self.assertIn("limpa uses the log2 of the result (DEFAULT — not user-confirmed", text)
        D["contrib"] = {}                  # no shares: the Sankey opens on its intensity view, which names the quantity
        self.assertIn("the quantity limpa read, " + tag, visible_text(page_from_D(D, ALL_OPEN)))
        self.assertNotIn("DEFAULT", visible_text(page_from_D(mini_D(contrast="B-A"), ALL_OPEN)))

    def test_untested_protein_with_withheld_shares(self):
        html, dom = build_page("--protein", "P10004")
        self.assertIn('data-render="ok"', dom, render_state(dom))
        self.assertIn("not tested in this comparison", visible_text(dom))
        self.assertRegex(rendered(dom), r'data-missing="shares"><b>Shares\.</b> Withheld for this protein: '
                                        r'refit differs from the delivered value by 5\.15e-05')

    def test_cutoffs_follow_the_manifest(self):
        d = os.path.join(tempfile.mkdtemp(), "screen_data")
        shutil.copytree(FIXTURE, d, ignore=shutil.ignore_patterns("make.py", "__pycache__"))
        mp = os.path.join(d, "manifest.json")
        with open(mp) as fh:
            m = json.load(fh)
        m["analysis"]["q_cutoffs"] = [0.05, 0.005]
        with open(mp, "w") as fh:
            json.dump(m, fh)
        html, dom = build_page("--protein", "GENEA", screen_data=d)
        text = visible_text(dom)
        self.assertIn("Q.Value 5%", text)
        self.assertIn("Lib.Q.Value 0.5%", text)

    def test_uniprot_card_is_verbatim(self):
        dom = page_from_D(mini_D(uniprot=copy.deepcopy(UNIPROT)))
        self.assertIn('data-render="ok"', dom, render_state(dom))
        self.assertNotIn('data-missing="uniprot"', rendered(dom))
        text = visible_text(dom)
        for fact in ("Does a thing, as UniProt words it.", "Location: Cytoplasm", "UniProtKB reviewed (Swiss-Prot)",
                     "AAA_HUMAN", "Homo sapiens", "release 2026_03", "fetched 2026-10-28", "annotation updated 2026-09-02"):
            self.assertIn(fact, text, fact)
        self.assertIn('href="https://www.uniprot.org/uniprotkb/P10001/entry"', rendered(dom))

    @staticmethod
    def group_D(pg, facts=None):
        """GENEA's page data, its record filed as protein group `pg`, with UniProt answering for it."""
        man = mps.load_manifest(FIXTURE)
        idx = mps.parse_index(os.path.join(FIXTURE, "index.tsv"))
        rec = mps.read_record(FIXTURE, next(r for r in idx if r["Protein.Group"] == "P10001"), man)
        rec["pg"] = pg
        return mps.page_data(man, rec, None, copy.deepcopy(UNIPROT), index_rows=idx, facts=facts)

    def test_isoform_page_has_no_coverage_and_says_the_canonical_entry_is_shown(self):
        note = "P10001-2 is an isoform, which has no UniProt entry of its own; the canonical entry, P10001, is shown"
        fact = {"source": "UniProt", "status": "ok", "url": "https://rest.uniprot.org/uniprotkb/P10001.json",
                "release": "2026_03", "fetched_at": "2026-10-28", "licence": "CC BY 4.0",
                "fields": [["Accession", "P10001"]], "note": note}
        dom = page_from_D(self.group_D("P10001-2", [fact]))
        self.assertIn('data-render="ok"', dom, render_state(dom))
        r = rendered(dom)
        self.assertNotIn('aria-label="Sequence coverage"', r)
        self.assertRegex(r, r'data-missing="coverage"><b>Sequence coverage and peptide positions\.</b> Not shown: '
                            r"this protein group's accession is the isoform P10001-2")
        self.assertIn(note, visible_text(dom))

    def test_multi_accession_card_says_the_first_accessions_entry_is_shown(self):
        dom = page_from_D(self.group_D("P10001;P10009"))
        self.assertIn('data-render="ok"', dom, render_state(dom))
        self.assertIn("This protein group holds 2 accessions (P10001, P10009); the facts on this card are for the "
                      "first, P10001.", visible_text(dom))
        self.assertIn('aria-label="Sequence coverage"', rendered(dom))
        self.assertNotIn("protein group holds", visible_text(page_from_D(self.group_D("P10001"))))

    def test_xic_block_draws_when_present(self):
        # screen_xic.py's layout: a cell per precursor and run; traces [label, MS level, time group, values]
        D = mini_D()
        D["missing"].pop("xic", None)
        v = [10, 300, 900, 280, 12]
        cell = {"rt": [[12.40, 12.45, 12.50, 12.55, 12.60], [12.41, 12.46, 12.51, 12.56, 12.61]],
                "tr": [["y7^1", 2, 0, v], ["b3^1", 2, 0, v], ["ms1", 1, 1, v]],
                "found": 1, "apex": 12.5, "win": [12.45, 12.55], "apex_in": 1}
        ids = D["proteins"]["P10001"]["prec_ids"]
        S = D["samples"]
        D["xic"] = {p: dict({s: cell for s in S[2:]},
                            **{S[0]: {"none": "not in file", "found": 1, "apex": 12.5},   # no trace in the first sample
                               S[1]: dict(cell, found=0)}) for p in ids}                # a trace, no report row
        D["xic_meta"] = {"engine": "DIA-NN", "source": "DIA-NN’s XIC files (--xic), one .xic.parquet per run",
                         "values": "intensities as DIA-NN stored them, to 4 significant digits", "runs_without_file": []}
        D["rows"] = [r for r in D["rows"] if r.get("sample", r["Run"]) != S[1]]
        for k in range(len(ids)):
            D["proteins"]["P10001"]["prec"][k][1] = None
        con = D["contrast"]
        cmp_n = sum(1 for g in D["groups"] if g in (con["num"], con["den"]))
        rows = min(len(ids), 10)
        dom = page_from_D(D)
        self.assertIn('data-render="ok"', dom, render_state(dom))
        r = rendered(dom)
        self.assertLess(r.index('id="qt-b2"'), r.index('id="qt-bx"'))             # directly under the grid
        self.assertLess(r.index('id="qt-bx"'), r.index('id="qt-b3"'))
        self.assertEqual(len(re.findall(r'<td class="qt-xth', r)), rows * cmp_n)  # laid out like the grid
        self.assertEqual(len(re.findall(r'<td class="qt-xth[^"]* none"', r)), rows)    # stated, not drawn
        self.assertEqual(len(re.findall(r'<td class="qt-xth nf"', r)), rows)          # drawn, marked not found
        self.assertNotIn('class="qt-xpanel', r)                                       # the full trace opens on click
        text = visible_text(dom)
        later = visible_text(re.search(r'<p class="qt-later".*?</p>', r, re.S).group(0))
        self.assertNotIn("the peaks (XICs)", later)                                  # on the page now
        self.assertIn("every stored point", text)
        self.assertIn("the shaded band the peak’s start to stop as the report records them", text)
        self.assertIn("nothing is drawn or filled in for it", text)
        self.assertIn("to 4 significant digits", text)
        for word in ("good", "bad", "poor", "trustworthy"):
            self.assertNotIn(word, visible_text(re.search(r'id="qt-bx".*?id="qt-b3"', r, re.S).group(0)).lower())
        # a click opens one full trace: the trace where the report has no row, its window, no quality numbers
        dom = page_from_D(D, "#p=%s&s=1&xc=1" % urllib.parse.quote(ids[0], safe=""))
        text = visible_text(dom)
        self.assertEqual(len(re.findall(r'<div class="qt-xpanel', rendered(dom))), 1)
        self.assertIn("trace, no row in the report", text)
        self.assertIn("Peak start to stop as the report records them: 12.45–12.55 min", text)
        self.assertIn("so there are no quality numbers for it", text)
        dom = page_from_D(D, "#p=%s&s=0&xc=1" % urllib.parse.quote(ids[0], safe=""))
        text = visible_text(dom)
        self.assertIn("This run’s XIC file holds no trace of this precursor.", text)
        self.assertIn("the report records no peak start or stop, so no window is drawn", text)

    def test_xic_block_built_without_this_proteins_traces_says_so(self):
        D = mini_D()
        D["missing"]["xic"] = "no trace of this protein’s precursors in the XIC files, in any run of this analysis"
        D["xic_meta"] = {"engine": "DIA-NN", "source": "DIA-NN’s XIC files (--xic), one .xic.parquet per run"}
        text = visible_text(page_from_D(D))
        self.assertIn("The peaks behind the values", text)                 # the block on screen says it in one line
        self.assertIn("Not shown: no trace of this protein’s precursors", text)
        self.assertNotIn("Not on this page yet. No trace", text)
        self.assertNotIn("Not in this version of the screen data: no trace", text)

    def test_the_weights_matter_cut_off_is_stated(self):
        # GENEA: a plain average of A and B gives +0.20; limma's answer is +0.50
        text = visible_text(page_from_D(mini_D()))
        self.assertIn("Here the weights matter (the plain average and limma’s answer differ by more than 0.05 log2). "
                      "A plain average of the 4 values gives +0.20.", text)
        D = mini_D()
        D["proteins"]["P10001"]["logFC"] = 0.22
        text = visible_text(page_from_D(D))
        self.assertIn("Here the weights barely matter (the plain average and limma’s answer are within 0.05 log2): "
                      "a plain average of the 4 values gives +0.200, limma +0.220.", text)

    def test_uneven_weights_are_not_called_even(self):
        D = weights_D([0.8, 0.2, 0.5, 0.5, 0.5, 0.5])      # no sample inferred
        text = story(page_from_D(D))
        self.assertNotIn("hardly differ", text)
        self.assertIn("within A, A 1 carries 80% of the A mean, where an equal share would be 50%", text)

    def test_inferred_values_with_more_weight_are_not_said_to_get_less(self):
        D = weights_D([0.6, 0.4, 0.5, 0.5, 0.5, 0.5], nobs=[0, 2, 2, 2, 2, 2])   # A 1 inferred, yet weighted more
        dom = page_from_D(D)
        self.assertNotIn("less weight", story(dom))
        self.assertIn("in A the inferred value got more weight than the found one (150% of its weight)", story(dom))
        self.assertNotIn("here the inferred value", visible_text(dom))      # step 1 makes no such claim either

    def test_inferred_values_with_less_weight_are_said_to_get_less(self):
        D = weights_D([0.1, 0.9, 0.5, 0.5, 0.5, 0.5], nobs=[0, 2, 2, 2, 2, 2])
        dom = page_from_D(D)
        self.assertIn("in A the inferred value got less weight than the found one (11% of its weight)", story(dom))
        self.assertIn("here the inferred value in A 1 got less weight than the found values in A", visible_text(dom))

    def test_inferred_values_with_about_the_same_weight_are_not_said_to_get_less(self):
        # the bug: an inferred value weighted like its found neighbour was said to get "less weight", step 1
        # said a larger error bar "counts for less" and the glossary that a wide error bar "means less weight"
        D = weights_D([0.71, 0.73, 1.3, 1.34, 1.0, 1.0], nobs=[0, 2, 2, 2, 2, 2], se=[1.21, 0.77, 0.6, 0.62, 0.5, 0.5])
        dom = page_from_D(D)
        text = visible_text(dom)
        self.assertIn("limma gave B’s values 1.8 times the weight of A’s (median 1.32 against 0.72); in A the "
                      "inferred value got about the same weight as the found one (97% of its weight).", story(dom))
        self.assertNotIn("got less weight", text)
        self.assertNotIn("means less weight", text)
        self.assertNotIn("counts for less", text)
        self.assertIn("Here limma gave B’s values 1.8 times the weight of A’s", text)            # step 1
        self.assertRegex(text, r"Weights limma doesn’t treat the values equally.*?Whether an inferred value gets "
                               r"less weight than a found one is a question of the data, not a rule: for GENEA, "
                               r"limma gave B’s values 1\.8 times the weight of A’s")              # the glossary
        self.assertNotIn("SD)⁴", text)
        # limpa 1.4.0 defines voomaLmFitWithImputation (limpa's namespace, not limma's): cited as limpa's
        self.assertIn("limpa source code (dpcQuant, peptides2ProteinBFGS, dpcDE, voomaLmFitWithImputation)", text)

    def test_a_broken_page_says_so(self):
        dom = page_from_D(None)
        self.assertRegex(dom, r'data-render="error: [^"]+"')


def weights_D(w, nobs=None, se=None):
    """GENEA's page data (B-A; samples A 1, A 2, B 1, B 2, C 1, C 2) with these limma weights, each sample's
    share of its group's weight to match, and, when given, these found-precursor counts and error bars.
    Synthetic numbers only."""
    D = mini_D()
    groups = D["groups"]
    tot = {g: sum(x for x, gg in zip(w, groups) if gg == g) for g in set(groups)}
    D["routes"]["P10001"]["w"] = list(w)
    D["routes"]["P10001"]["wshare"] = [x / tot[g] for x, g in zip(w, groups)]
    if nobs is not None:
        D["proteins"]["P10001"]["nobs"] = list(nobs)
    if se is not None:
        D["proteins"]["P10001"]["se"] = list(se)
    return D


def weights_block(dom):
    """The visible text of the folded block 'How limma uses limpa's information'."""
    m = re.search(r'<div class="qt-second"><h4>How limma uses.*?</div></div>', rendered(dom), re.S)
    return visible_text(m.group(0)) if m else ""


@unittest.skipUnless(BROWSER, "no Chrome, Chromium or Edge found")
class WeightsExplained(unittest.TestCase):
    """The weights block says what this protein's weights were: between the groups (ratio of the medians),
    within each group, inferred against found, and what that means for the fold change, the test and the
    share column. Every number comes from the weights in the page data; synthetic weights."""

    def block(self, D):
        dom = page_from_D(D, "#open=weights")
        self.assertIn('data-render="ok"', dom, render_state(dom))
        return dom, weights_block(dom)

    def test_the_weight_itself_is_shown_beside_the_share(self):
        _, b = self.block(weights_D([0.81, 0.83, 1.3, 1.34, 1.0, 1.0]))
        self.assertIn("limma weight Share of its group’s mean", b)
        self.assertIn("A 1 20.00 ±0.10 2 found 0.81 49% of the A mean", b)
        self.assertIn("B 2 20.30 ±0.10 2 found 1.34 51% of the B mean", b)

    def test_near_equal_weights_are_called_near_equal(self):
        _, b = self.block(weights_D([1.2, 1.22, 1.18, 1.22, 1.0, 1.0]))
        self.assertIn("The weights hardly differ between the groups: the median weight is 1.21 in A and 1.2 in B "
                      "(within 10% of each other).", b)
        self.assertIn("Within each group they hardly differ (A: 1.2 to 1.22; B: 1.18 to 1.22).", b)
        self.assertIn("the two groups’ values carry about the same weight in total (2.42 in A, 2.4 in B), so they "
                      "add about equally to the uncertainty of the fold change.", b)
        self.assertIn("Here no sample does: each is within 5 percentage points of an equal share.", b)
        self.assertNotIn("less weight", b)
        self.assertNotIn("times the weight", b)

    def test_a_difference_between_the_groups_is_said_with_its_ratio(self):
        _, b = self.block(weights_D([0.81, 0.83, 1.3, 1.34, 1.0, 1.0]))
        self.assertIn("The weights differ between the groups: the median weight is 1.32 in B against 0.82 in A, "
                      "so B’s values carry 1.6 times the weight of A’s.", b)
        self.assertIn("Within each group they hardly differ (A: 0.81 to 0.83; B: 1.3 to 1.34).", b)
        # each group adds 1 / (its total weight) to the fold change's variance: 1/1.64 against 1/2.64
        self.assertIn("B’s values carry more weight in total (2.64 against 1.64 in A), so A’s mean is the less "
                      "certain of the two: it makes up 62% of the fold change’s variance, B’s 38%.", b)
        # the share column cannot show a between-group difference, and the page says so
        self.assertIn("so it shows differences within a group only; the difference between the groups does not "
                      "show in it.", b)

    def test_inferred_and_found_in_one_group_with_about_the_same_weight(self):
        _, b = self.block(weights_D([0.71, 0.73, 1.3, 1.34, 1.0, 1.0], nobs=[0, 2, 2, 2, 2, 2],
                                    se=[1.21, 0.77, 0.6, 0.62, 0.5, 0.5]))
        self.assertIn("In A, the inferred value (A 1) gets 0.71, about the same as its found value (0.73): 97% "
                      "of its weight.", b)
        self.assertIn("in A the inferred value pulls on its mean about as hard as the found one.", b)
        self.assertNotIn("less weight", b)

    def test_inferred_and_found_in_one_group_with_less_weight(self):
        _, b = self.block(weights_D([0.5, 0.95, 1.3, 1.34, 1.0, 1.0], nobs=[0, 2, 2, 2, 2, 2]))
        self.assertIn("In A, the inferred value (A 1) gets 0.5, less than its found value (0.95): 53% of its "
                      "weight.", b)
        self.assertIn("in A the inferred value pulls on its mean less than the found one (about 53% as hard).", b)

    def test_a_group_of_inferred_values_only(self):
        _, b = self.block(weights_D([0.6, 0.6, 1.5, 1.5, 1.0, 1.0], nobs=[0, 0, 2, 2, 2, 2]))
        self.assertIn("Every value of A in this comparison is inferred, so there is no found value in A to compare "
                      "their weights with.", b)
        self.assertIn("A’s mean rests on inferred values only.", b)
        self.assertIn("It applies here: every value of A is inferred.", b)
        self.assertNotIn("about the same as its found", b)

    def test_the_mechanism_is_only_what_the_code_does(self):
        _, b = self.block(weights_D([0.81, 0.83, 1.3, 1.34, 1.0, 1.0]))
        # limpa 1.4.0 voomaLmFitWithImputation: w <- 1/f(mu)^4, f the lowess trend of sqrt(sigma) -> 1/variance
        self.assertIn("A value’s weight is 1 / its predicted variance", b)
        self.assertNotIn("SD)⁴", b)
        self.assertIn("a difference in weight within a group comes from the error bars alone", b)
        self.assertIn("the page says what the weights are, not which of the two made them so", b)
        self.assertIn("It does not apply here: no group of this protein is inferred throughout.", b)

    def test_the_whole_analysis_line(self):
        _, b = self.block(weights_D([0.81, 0.83, 1.3, 1.34, 1.0, 1.0]))
        # the mini fixture's manifest weights_context
        self.assertIn("Across the whole analysis (24 values, 4 of them inferred, every protein and every sample): "
                      "inferred values get a median 65% of the weight of found ones; within the same protein and "
                      "group, 87% (5th to 95th percentile 74% to 96%, over 2 proteins with both kinds in a group).", b)

    def test_screen_data_from_before_the_whole_analysis_line_still_renders(self):
        D = weights_D([0.81, 0.83, 1.3, 1.34, 1.0, 1.0])
        D["weights_context"] = None
        D["missing"]["weights_context"] = ("this screen data was made before make_screen_data.R recorded it; "
                                           "rebuild the screen data to add it")
        dom, b = self.block(D)
        self.assertIn('data-missing="weights_context"', rendered(dom))
        self.assertIn("Across the whole analysis. Not in this screen data: this screen data was made before", b)
        self.assertIn("B’s values carry 1.6 times the weight of A’s", b)      # the protein's own weights still are


@unittest.skipUnless(BROWSER, "no Chrome, Chromium or Edge found")
class FoundOnly(unittest.TestCase):
    """Step 1 and the short answer set the change among found samples only beside limma's estimate, as a neutral
    description: never as the truer number, never with the inferred values as suspect. Synthetic values (B-A:
    A 1, A 2 against B 1, B 2), limma's estimate set to +1.90."""

    def page(self, prot, nobs):
        D = weights_D([1.0, 1.0, 1.0, 1.0, 1.0, 1.0], nobs=nobs)
        D["proteins"]["P10001"]["prot"] = prot
        D["proteins"]["P10001"]["logFC"] = 1.9
        dom = page_from_D(D)
        self.assertIn('data-render="ok"', dom, render_state(dom))
        return dom

    def assert_neutral(self, text):
        for bad in ("comes from the inferred", "% of the plain-average change", "honest", "truer", "true change",
                    "How much rests", "comes from samples where"):
            self.assertNotIn(bad, text)

    def test_the_found_only_change_beside_limmas(self):
        dom = self.page([7.6, 10.4, 11.5, 11.4, 20.4, 20.5], [0, 2, 2, 2, 2, 2])
        said = ("Among the 3 samples where the protein was found (leaving out the inferred value in A 1), a plain "
                "average gives +1.05; limma’s estimate, from all 4 values, is +1.90.")
        self.assertIn("Among found samples only. " + said + " A description of the values, not a second estimate or "
                      "test: the found-only figure simply leaves out what the inferred value carries.", visible_text(dom))
        self.assertIn(said, story(dom))
        self.assert_neutral(visible_text(dom))

    def test_a_group_with_no_found_value(self):
        dom = self.page([7.6, 7.6, 11.5, 11.4, 20.4, 20.5], [0, 0, 2, 2, 2, 2])
        self.assertIn("Every value of A is one limpa inferred, so there is no change among found samples only to set "
                      "beside limma’s; limma’s estimate, from all 4 values, is +1.90.", story(dom))
        self.assert_neutral(visible_text(dom))

    def test_nothing_is_said_when_no_value_is_inferred(self):
        dom = self.page([10.4, 10.5, 11.5, 11.4, 20.4, 20.5], [2, 2, 2, 2, 2, 2])
        self.assertNotIn("Among found samples only", visible_text(dom))
        self.assertNotIn("samples where the protein was found", story(dom))


def block_text(dom, n):
    """The visible text of block n (1 the answer, 2 the values behind it, 3 to the fold change)."""
    m = re.search(r'<div class="qt-blk" id="qt-b%d">.*?(?=<div class="qt-blk" id=|<h3 style=)' % n, rendered(dom), re.S)
    return visible_text(m.group(0)) if m else ""


def fold_html(dom, key):
    """The rendered markup of the fold (<details data-key=key>), opening tag included."""
    m = re.search(r'<details class="qt-fold[^"]*" data-key="%s".*?(?=<details class="qt-fold[^"]*" data-key=|<p class="qt-foot">Built by)'
                  % key, rendered(dom), re.S)
    return m.group(0) if m else ""


@unittest.skipUnless(BROWSER, "no Chrome, Chromium or Edge found")
class ThreeBlocks(unittest.TestCase):
    """The page opens on three blocks (the answer; the values behind it; from those values to the fold change); one
    sample worked through, the other routes and everything else are folded until asked for. GENEA of the mini
    fixture, B-A (A 1, A 2 against B 1, B 2; group C is not in the comparison), and synthetic variants."""

    @classmethod
    def setUpClass(cls):
        cls.dom = page_from_D(mini_D())

    def test_three_blocks_then_three_closed_folds(self):
        r = rendered(self.dom)
        at = [r.index(x) for x in ('id="qt-b1"', 'id="qt-b2"', 'id="qt-b3"', 'data-key="worked"', 'data-key="routes"',
                                   'data-key="more"')]
        self.assertEqual(at, sorted(at))
        for key in ("worked", "routes", "more"):
            self.assertRegex(r, r'<details class="qt-fold[^"]*" data-key="%s" id="fold-%s">' % (key, key))   # closed
        more = fold_html(self.dom, "more")
        for part in ('id="qt-card"', 'id="qt-story"', 'id="qt-s1"', 'id="qt-s2"', 'id="qt-s3"', 'id="qt-s4"', 'id="qt-explain"'):
            self.assertIn(part, more, part)               # everything on the earlier page is still there, folded
        self.assertRegex(rendered(page_from_D(mini_D(), "#open=more")), r'<details class="qt-fold all" data-key="more" id="fold-more" open="?')

    def test_the_answer(self):
        b = block_text(self.dom, 1)
        self.assertIn("GENEA is higher in B than in A.", b)
        self.assertIn("A : found in 2 of 2", b)
        self.assertIn("+0.50 log2 (1.41× higher in B than in A), adjusted p 0.030: called changed (cutoff 0.05).", b)
        self.assertIn("(cutoff 0.05). On a log2 scale +1 is double and −1 is half.", b)
        self.assertEqual(visible_text(self.dom).count("+1 is double"), 1)              # said once
        self.assertIn("from its own data: found in every sample of the comparison (2 of A, 2 of B).", b)
        self.assertNotIn("benchmark", b.lower())                       # no benchmark line without a record
        self.assertEqual(len(re.findall(r'<i class="f"', rendered(self.dom))), 4)

    def test_the_values_behind_it(self):
        b = block_text(self.dom, 2)
        self.assertIn("A 1 A 2 B 1 B 2 AEEATEAQEVVEATPEGAC*TEPR 3+ 20.00 20.20 20.40 20.60", b)
        self.assertNotIn("C 1", b)                                     # not in the comparison
        self.assertIn("precursors found 2 of 2 2 of 2 2 of 2 2 of 2", b)
        self.assertIn("limpa’s protein value 20.00 20.10 20.20 20.30", b)
        self.assertIn("± error bar 0.10 0.10 0.10 0.10", b)
        self.assertIn("as an amount (2 to that power) 1,048,576 1,123,836", b)
        self.assertIn("the log2 of its Precursor.Normalised", b)
        self.assertIn("it is a model fit over all of this protein’s precursors in all samples at once", b)
        self.assertIn("QuantUMS combines the precursor’s fragment and MS1 signals", b)

    def test_from_the_values_to_the_fold_change(self):
        b = block_text(self.dom, 3)
        for said in ("A mean (20.00 + 20.10) ÷ 2 (computed on this page) 20.05",
                     "B mean (20.20 + 20.30) ÷ 2 (computed on this page) 20.25",
                     "Difference plain average: 20.25 − 20.05 (computed on this page) +0.200",
                     "limma’s answer the same comparison with each value weighted (weights 100 to 100) +0.500 log2 = 1.41×",
                     "Here limma gave the values of A and B about the same weight",
                     "the change ÷ its standard error = +0.50 ÷ 0.15", "t = 3.33",
                     "from t with 9.5 degrees of freedom", "p = 0.001",
                     "corrected for testing 3 proteins (Benjamini–Hochberg) 0.030, below 0.05: called changed",
                     "95% interval the change ± the t-quantile × its standard error +0.20 to +0.80"):
            self.assertIn(said, b)

    @staticmethod
    def detection_D(logfc=1.5):
        """A found in no sample (its values inferred), B in both: a protein found in one group only."""
        D = weights_D([1.0] * 6, nobs=[0, 0, 2, 2, 2, 2])
        p = D["proteins"]["P10001"]
        p["prec"] = [[None, None, 20.4, 20.6, 20.8, 21.0], [None, None, 20.4, 20.6, 20.8, None]]
        p["prot"] = [18.0, 18.0, 20.2, 20.3, 20.4, 20.5]
        p["logFC"] = logfc
        return D

    def test_a_protein_found_in_one_group_only_leads_with_where_it_was_found(self):
        dom = page_from_D(self.detection_D())
        self.assertIn('data-render="ok"', dom, render_state(dom))
        b = block_text(dom, 1)
        self.assertIn("GENEA is higher in B than in A, where it was found in none of the 2 samples (against 2 of 2 in B).", b)
        self.assertIn("limpa reads a sample where none of its precursors was found as “probably low” and infers its "
                      "value (2 of A’s 2 values here).", b)
        self.assertIn("found in one group only: in 2 of 2 B samples and in none of the 2 A samples.", b)
        self.assertEqual(len(re.findall(r'<i class="r"', rendered(dom))), 2)
        self.assertIn("gap gap", block_text(dom, 2))

    def test_identical_inferred_values_are_explained(self):
        b = block_text(page_from_D(self.detection_D()), 2)
        self.assertIn("The 2 inferred values are the same (18.00 ± 0.10). That is how limpa works, not a coincidence:", b)
        D = self.detection_D()
        D["proteins"]["P10001"]["prot"][1] = 18.3                       # not the same: no such sentence
        self.assertNotIn("inferred values are the same", block_text(page_from_D(D), 2))
        self.assertNotIn("inferred values are the same", block_text(self.dom, 2))

    def test_the_pattern_does_not_lead_when_the_direction_goes_against_it(self):
        b = block_text(page_from_D(self.detection_D(logfc=-1.5)), 1)
        self.assertIn("GENEA is higher in A than in B.", b)
        self.assertNotIn("where it was found", b)

    def test_one_sample_worked_through(self):
        D = self.detection_D()
        w = visible_text(fold_html(page_from_D(D), "worked"))
        # A has no found sample: the found sample comes from B, the first of the comparison with something found
        self.assertIn("Two samples side by side: B 1, where 2 of its 2 precursors were found, and A 1, where none "
                      "was. They are the first sample of the comparison where nothing was found and the first where "
                      "something was (no sample of A had a precursor found).", w)
        self.assertIn("B 1 (b1; found)", w)
        self.assertIn("A 1 (a1; nothing found)", w)
        self.assertIn("DIA-NN quantity × normalisation factor = normalised log2 → limpa", w)
        self.assertIn("gap: DIA-NN reported no value", w)
        self.assertIn("A model fit, not a sum: it cannot be redone by hand.", w)
        self.assertIn("Not shown: each precursor’s own offset in limpa’s fit", w)
        self.assertIn("limpa keeps only the protein values, their error bars and the number found", w)

    def test_many_precursors_show_the_ten_found_most_often(self):
        D = mini_D()
        p = D["proteins"]["P10001"]
        p["prec_ids"] = ["PEPTIDE%sK2" % c for c in "ABCDEFGHIJKL"]
        # precursor k is found in k % 5 of the 4 comparison samples (A 1, A 2, B 1, B 2), never in C
        p["prec"] = [[20.0 if j < k % 5 else None for j in range(4)] + [None, None] for k in range(12)]
        D["peptides"] = {pid: pid[:-1] for pid in p["prec_ids"]}
        b = block_text(page_from_D(D), 2)
        self.assertIn("Showing the 10 of 12 precursors found in the most samples of this comparison", b)
        self.assertIn("show all 12", b)
        self.assertIn("PEPTIDEEK", b)                                   # found in 4 of 4
        # three are found in none: A, F and K (0, 5, 10); the tenth place goes to the first in limpa's order
        self.assertIn("PEPTIDEAK", b)
        self.assertNotIn("PEPTIDEFK", b)
        self.assertNotIn("PEPTIDEKK", b)
        b = block_text(page_from_D(D, "#open=allprec"), 2)
        self.assertIn("All 12 precursors limpa used are shown.", b)
        self.assertIn("PEPTIDEKK", b)

    def test_one_slot_for_the_xic_block(self):
        with open(mps.TEMPLATE, encoding="utf-8") as fh:
            self.assertEqual(fh.read().count("XIC SLOT"), 1)
        with open(os.path.join(SCRIPTS, "make_protein_screen.py"), encoding="utf-8") as fh:
            self.assertEqual(fh.read().count("XIC SLOT"), 1)


@unittest.skipUnless(BROWSER, "no Chrome, Chromium or Edge found")
class BenchmarkLines(unittest.TestCase):
    """Lines drawn from a recorded benchmark (make_protein_screen.py --benchmark) appear only when the page data
    carries a record, read every number from it, and print the record's dataset, design, date and limits beside
    them. A synthetic record (test_make_protein_screen.synthetic_benchmark) and synthetic pages."""

    @classmethod
    def setUpClass(cls):
        import test_make_protein_screen as tmp
        cls.bench = mps.load_benchmark(tmp.synthetic_benchmark())

    def page(self, D):
        D["benchmark"] = self.bench
        dom = page_from_D(D)
        self.assertIn('data-render="ok"', dom, render_state(dom))
        return block_text(dom, 1)

    def test_a_protein_found_in_one_group_only(self):
        b = self.page(ThreeBlocks.detection_D(logfc=1.5))
        self.assertIn("From a recorded benchmark (internal: not cleared for pages that go to a client).", b)
        self.assertIn("On the benchmark, 20 to 30% of limpa’s calls on proteins of this kind were wrong, against 1 to 2% "
                      "for proteins found in every sample.", b)
        self.assertIn("limpa had the direction right for 7 of 8 such proteins.", b)
        self.assertIn("Treat the size as a floor: on the benchmark, limpa’s estimates for proteins of this kind came out "
                      "lower than the true change (median +0.50 for a true +1.00).", b)
        self.assertIn("⚠ This change is under 2.00 log2. On the benchmark, unchanged proteins of this kind came out at "
                      "about ±0.60 log2 (5 cases), so a change this small on such a protein says little.", b)
        self.assertIn("The benchmark: a synthetic benchmark for tests. Dataset: SYNTHETIC-1. Design: two groups, 3 vs 3. "
                      "Date: 2026-01-01.", b)
        self.assertIn("Limits : made-up numbers; tests only.", b)
        self.assertIn("Record: bench.json", b)

    def test_no_small_change_warning_for_a_large_change(self):
        b = self.page(ThreeBlocks.detection_D(logfc=2.5))
        self.assertNotIn("says little", b)

    def test_a_protein_found_in_every_sample(self):
        b = self.page(mini_D())
        self.assertIn("On the benchmark, 1 to 2% of limpa’s calls on proteins of this kind were wrong.", b)
        self.assertNotIn("floor", b)

    def test_off_without_a_record(self):
        b = block_text(page_from_D(ThreeBlocks.detection_D()), 1)
        self.assertNotIn("benchmark", b.lower())
        self.assertNotIn("floor", b)


def share_D(other_b1=0.05, total_b1=0.95):
    """GENEA's page data with shares that add up: 40% + 50% own, 5% other samples, 5% limpa's prior and the gaps
    (c2, with one gap: 40% + 5% + 55%); in B 1 (sample 2) other `other_b1` and total `total_b1`."""
    D = mini_D()
    cb, n = D["contrib"]["P10001"], len(D["samples"])
    cb["own"] = [[0.4] * n, [0.5 if i != 5 else None for i in range(n)]]
    cb["other"], cb["total"] = [0.05] * n, [0.95] * n
    cb["total"][5] = 0.45
    cb["other"][2], cb["total"][2] = other_b1, total_b1
    return D


def share_bars(dom):
    """{sample index: [(width %, title)]}: the slices of each share bar, as drawn."""
    out = {}
    for m in re.finditer(r'<div class="lab qt-hit" data-s="(\d+)".*?<div class="bar">(.*?)<div class="max">', rendered(dom), re.S):
        out[int(m.group(1))] = [(float(w), html.unescape(t)) for w, t in
                                re.findall(r'<div class="seg"[^>]*? style="width:([\d.]+)%;[^"]*" title="([^"]*)"', m.group(2))]
    return out


@unittest.skipUnless(BROWSER, "no Chrome, Chromium or Edge found")
class ShareTotals(unittest.TestCase):
    """A sample's shares add up to 100% only when none is negative; a figure must never misstate them."""

    def check_widths(self, bars, scale):
        """Every slice is as wide as its % label on one scale (100% = 1/scale of the track); no bar overflows."""
        for si, segs in bars.items():
            self.assertLessEqual(sum(w for w, _ in segs), 100.01, si)
            for w, title in segs:
                pct = int(re.search(r"(\d+)%", title).group(1))
                self.assertLessEqual(abs(w - pct / scale), 0.5 / scale + 0.01, (si, w, title))

    def test_a_total_above_100_percent_is_drawn_to_scale_and_said(self):
        dom = page_from_D(share_D(other_b1=0.18, total_b1=1.08))        # limpa's prior and the gaps: -8%
        self.assertIn('data-render="ok"', dom, render_state(dom))
        bars = share_bars(dom)
        self.assertEqual([round(w, 2) for w, _ in bars[2]], [round(100 * x / 1.08, 2) for x in (0.5, 0.4, 0.18)])
        self.check_widths(bars, 1.08)
        self.assertIn('class="mark" style="left:92.59%"', rendered(dom))            # where 100% is
        text = visible_text(dom)
        self.assertIn("Its slices add up to 108%: limpa’s prior and the gaps pull the other way, by 8%.", text)
        self.assertEqual(text.count("pull the other way"), 1)                          # B 1 only
        self.assertNotIn("adding up to 100%", text)
        self.assertIn("its slices add up to that sample’s protein value (100%), except where part of the value "
                      "pulls the other way", text)

    def test_a_negative_other_samples_share_is_not_hidden(self):
        dom = page_from_D(share_D(other_b1=-0.1, total_b1=0.8))         # other -10%, prior and gaps +20%
        bars = share_bars(dom)
        self.assertEqual([round(w, 2) for w, _ in bars[2]], [round(100 * x / 1.1, 2) for x in (0.5, 0.4, 0.2)])
        self.check_widths(bars, 1.1)
        self.assertIn("Its slices add up to 110%: the same peptides found in other samples pull the other way, "
                      "by 10%.", visible_text(dom))
        # B 1 has no light slice (its "other samples" part is negative): the key says when one is drawn
        self.assertNotIn("other samples", " ".join(t for _, t in bars[2]))
        self.assertIn("The light slice, drawn where that part is positive, comes from the same peptides found in "
                      "other samples, and the amber slice, likewise, rests on peptides not found in this sample",
                      visible_text(dom))

    def test_shares_that_add_up_need_no_mark(self):
        dom = page_from_D(share_D())
        self.check_widths(share_bars(dom), 1.0)
        self.assertNotIn('class="mark"', rendered(dom))
        text = visible_text(dom)
        self.assertIn("One bar per sample: its slices add up to that sample’s protein value (100%).", text)
        self.assertNotIn("pull the other way", text)

    def test_the_short_answer_has_no_negative_rest(self):
        D = mini_D("P10002")                                    # one peptide
        cb = D["contrib"]["P10002"]
        self.assertIn("the rest comes from other samples and limpa’s prior", story(page_from_D(D)))
        cb["own"], cb["total"] = [[1.05] * 6], [1.05] * 6
        s = story(page_from_D(D))
        self.assertIn("Its only peptide carries 105% of each sample’s value; other samples and limpa’s prior make up "
                      "the difference, pulling the other way where it is above 100%.", s)
        self.assertNotIn("the rest comes", s)

    def test_the_sankey_says_where_bands_add_up_to_more(self):
        text = visible_text(page_from_D(share_D(other_b1=0.18, total_b1=1.08), "#open=sankey"))
        self.assertIn("Each sample’s bands add up to 100% of its protein value, except in B 1, where they add up to "
                      "108%: limpa’s prior and the gaps pull the other way, by 8%, which a band cannot show.", text)
        text = visible_text(page_from_D(share_D(), "#open=sankey"))
        self.assertIn("Each sample’s bands add up to 100% of its protein value.", text)
        self.assertNotIn("pull the other way", text)

    def test_the_sankey_summarises_more_than_two_samples(self):
        D = share_D(other_b1=0.15, total_b1=1.05)                    # B 1: 105%
        cb = D["contrib"]["P10001"]
        cb["other"][0], cb["total"][0] = 0.18, 1.08                  # A 1: 108%
        cb["other"][3], cb["total"][3] = 0.12, 1.02                  # B 2: 102%
        text = visible_text(page_from_D(D, "#open=sankey"))
        self.assertIn("Each sample’s bands add up to 100% of its protein value, except in 3 samples, where part of "
                      "the value pulls the other way, by 2–8%, which a band cannot show; each sample’s bar in the "
                      "figure above says which part.", text)
        self.assertNotIn("except in A 1", text)


@unittest.skipUnless(BROWSER, "no Chrome, Chromium or Edge found")
class RFixturePage(PageChecks, unittest.TestCase):
    """P00001 (up in B) from make_screen_data.R's own output on the synthetic limpa analysis."""

    @classmethod
    def setUpClass(cls):
        import screen_fixture as fx
        if not fx.r_has(*fx.R_NEEDS):
            raise unittest.SkipTest("needs R with " + "/".join(fx.R_NEEDS))
        tmp = tempfile.mkdtemp(prefix="screen_r_")
        s = fx.make_session(tmp)
        p = subprocess.run(["Rscript", os.path.join(SCRIPTS, "make_screen_data.R"), "--session", s["session"]],
                           capture_output=True, text=True)
        if p.returncode != 0:
            raise AssertionError("make_screen_data.R failed:\n" + p.stderr[-3000:])
        cls.html, cls.dom = build_page("--protein", "P00001",
                                       screen_data=os.path.join(s["output"], "screen_data"))

    def test_report_checksum_was_verified(self):
        self.assertIn("search/report.parquet\u2019s sha256 matches the one recorded when the screen data was made",
                      visible_text(self.dom))


def build_list(*args, screen_data=FIXTURE):
    """make_protein_screen.py --top ... --offline -> (out dir, the list page's DOM)."""
    out = os.path.join(tempfile.mkdtemp(prefix="screen_list_"), "top")
    p = subprocess.run([sys.executable, SCRIPT, "--screen-data", screen_data, "--out-dir", out, "--offline", *args],
                       capture_output=True, text=True)
    if p.returncode != 0:
        raise AssertionError("make_protein_screen.py --top failed (%d):\n%s" % (p.returncode, p.stderr[-3000:]))
    return out, dump_dom(os.path.join(out, "index.html"))


@unittest.skipUnless(BROWSER, "no Chrome, Chromium or Edge found")
class ListPage(unittest.TestCase):
    """The top-N list page, B-A of the mini data: two proteins are called (P10001 up, P10003 down)."""

    @classmethod
    def setUpClass(cls):
        cls.out, cls.dom = build_list("--top", "5")
        cls.text = html.unescape(visible_text(cls.dom))

    def test_renders_ok(self):
        self.assertIn('data-render="ok"', self.dom, render_state(self.dom))

    def test_header_states_comparison_rule_and_k_of_n(self):
        self.assertIn("B vs A", self.text)
        self.assertIn("2 of 5 requested", self.text)
        self.assertIn("Called changed at adjusted p < 0.05; ranked by p-value; no fold-change cut.", self.text)

    def test_says_only_k_when_fewer_are_called(self):
        self.assertIn("Only 2 proteins are called changed in B vs A", self.text)

    def test_no_only_sentence_when_enough_are_called(self):
        _, dom = build_list("--top", "2")
        t = visible_text(dom)
        self.assertNotRegex(t, r"Only \d+ proteins? (is|are) called")
        self.assertIn("2 of 2 requested", t)

    def test_rows_in_p_value_order_with_their_columns(self):
        rows = re.findall(r"<tr>.*?</tr>", re.search(r"<tbody>.*?</tbody>", rendered(self.dom), re.S).group(0), re.S)
        self.assertEqual(len(rows), 2)
        first, second = (visible_text(r).strip() for r in rows)
        self.assertTrue(first.startswith("1 GENEA P10001 AAA_HUMAN +0.50 log2 1.41× 0.03 A 2/2 · B 2/2 no yes"), first)
        self.assertIn("GENEX P10003", second)
        self.assertIn("−0.10 log2 0.93× 0.04", second)
        self.assertNotIn("P10002", self.text)             # sits at adj.P.Val == adjp: not called, never a filler
        self.assertNotIn("P10004", self.text)             # untested

    def test_an_adjusted_p_just_under_the_cutoff_does_not_print_as_the_cutoff(self):
        d = copy.deepcopy(mini_list_D())
        d["proteins"][0]["adjP"] = 0.04973
        out = os.path.join(tempfile.mkdtemp(prefix="screen_list_"), "x.html")
        with open(mps.LIST_TEMPLATE, encoding="utf-8") as fh:
            open(out, "w", encoding="utf-8").write(mps.render(fh.read(), d))
        self.assertIn("0.0497", visible_text(dump_dom(out)))

    def test_default_comparison_is_tagged_on_the_list(self):
        self.assertIn("Comparison B vs A · the first comparison, chosen by default (DEFAULT — not user-confirmed)",
                      self.text)
        _, dom = build_list("--top", "5", "--contrast", "B-A")
        self.assertNotIn("DEFAULT", visible_text(dom))

    def test_offline_list_has_no_uniprot_link(self):
        self.assertNotRegex(rendered(self.dom), r'href="https?://[^"]*uniprot')
        self.assertNotIn("UniProt release", self.text)

    def _with_names(self, edit=None):
        d = copy.deepcopy(mini_list_D())
        for r in d["proteins"]:
            r["fact"], r["fact_why"] = "Name of " + r["pg"], None
            r["fact_src"] = {"source": "UniProt", "release": "2026_03", "fetched_at": "2026-10-28",
                             "url": "https://rest.uniprot.org/uniprotkb/%s.json" % r["pg"], "acc": "P12345"}
        if edit:
            edit(d)
        out = os.path.join(tempfile.mkdtemp(prefix="screen_list_"), "x.html")
        with open(mps.LIST_TEMPLATE, encoding="utf-8") as fh:
            open(out, "w", encoding="utf-8").write(mps.render(fh.read(), d))
        return dump_dom(out)

    def test_names_carry_source_release_fetch_date_and_link(self):
        dom = self._with_names()
        t = html.unescape(visible_text(dom))
        self.assertEqual(t.count("Protein names: UniProt release 2026_03, fetched 2026-10-28"), 1)
        self.assertEqual(re.findall(r'<a href="([^"]+)">Name of', rendered(dom)),
                         ["https://www.uniprot.org/uniprotkb/P12345/entry"] * 2)      # the human page, not the JSON
        self.assertEqual(re.findall(r'<a class="muted"[^>]*href="([^"]+)">record', rendered(dom)),
                         ["https://rest.uniprot.org/uniprotkb/P10001.json", "https://rest.uniprot.org/uniprotkb/P10003.json"])
        self.assertIn("“record” links the exact record the value was fetched from", t)

    def test_differing_releases_are_shown_per_row(self):
        def edit(d):
            d["proteins"][1]["fact_src"]["release"] = "2026_04"
        t = html.unescape(visible_text(self._with_names(edit)))
        self.assertIn("UniProt release 2026_03, fetched 2026-10-28", t)
        self.assertIn("UniProt release 2026_04, fetched 2026-10-28", t)
        self.assertNotIn("Protein names: UniProt", t)

    def test_a_groups_entry_note_is_shown_under_its_name(self):
        def edit(d):
            d["proteins"][0]["fact_note"] = "UniProt entry of P10001, the group's first accession"
        t = html.unescape(visible_text(self._with_names(edit)))
        self.assertIn("Name of P10001 record UniProt entry of P10001, the group's first accession", t)
        self.assertEqual(t.count("the group's first accession"), 1)

    def test_a_bad_accession_is_not_linked(self):
        def edit(d):
            d["proteins"][0]["fact_src"]["acc"] = "x/../evil"
        self.assertNotIn("evil", rendered(self._with_names(edit)))

    def test_a_foreign_url_is_not_linked(self):
        def edit(d):
            d["proteins"][0]["fact_src"]["url"] = "https://evil.example/x"
        dom = self._with_names(edit)
        self.assertNotIn("evil.example", rendered(dom))

    def test_fact_line_says_why_when_nothing_was_looked_up(self):
        self.assertIn("not reached", self.text)

    def test_every_row_links_its_page(self):
        links = re.findall(r'<a href="([^"]+)"', rendered(self.dom))
        self.assertEqual(links, ["GENEA.html", "GENEX.html"])
        for l in links:
            self.assertTrue(os.path.isfile(os.path.join(self.out, l)))

    def test_a_linked_page_renders(self):
        self.assertIn('data-render="ok"', dump_dom(os.path.join(self.out, "GENEA.html")))

    def test_names_no_dataset_of_the_mockup(self):
        for pat in MOCKUP_LITERALS:
            self.assertIsNone(re.search(pat, rendered(self.dom)), pat)

    def test_zero_called_still_builds_and_says_so(self):
        _, dom = build_list("--top", "5", "--contrast", "B-A", "--direction", "up")
        self.assertIn("Only 1 protein is called changed in B vs A", visible_text(dom))
        d = copy.deepcopy(mini_list_D())
        d["proteins"], d["called"] = [], 0
        out = os.path.join(tempfile.mkdtemp(prefix="screen_list_"), "x.html")
        with open(mps.LIST_TEMPLATE, encoding="utf-8") as fh:
            open(out, "w", encoding="utf-8").write(mps.render(fh.read(), d))
        t = visible_text(dump_dom(out))
        self.assertIn("Only 0 proteins are called changed in B vs A", t)
        self.assertNotIn("<table", rendered(dump_dom(out)))

    def test_hostile_values_are_escaped(self):
        d = copy.deepcopy(mini_list_D())
        d["proteins"][0]["names"] = "<img src=x onerror=alert(1)>"
        d["proteins"][0]["fact"] = "</script><b id=pwned>x</b>"
        out = os.path.join(tempfile.mkdtemp(prefix="screen_list_"), "x.html")
        with open(mps.LIST_TEMPLATE, encoding="utf-8") as fh:
            open(out, "w", encoding="utf-8").write(mps.render(fh.read(), d))
        dom = dump_dom(out)
        self.assertIn('data-render="ok"', dom)
        self.assertNotIn("<b id=pwned", rendered(dom))
        self.assertIn("&lt;img src=x onerror=alert(1)&gt;", rendered(dom))


def mini_list_D():
    import json as _json
    out, _ = None, None
    tmp = os.path.join(tempfile.mkdtemp(prefix="screen_list_"), "top")
    subprocess.run([sys.executable, SCRIPT, "--screen-data", FIXTURE, "--out-dir", tmp, "--offline", "--top", "5"],
                   capture_output=True, text=True, check=True)
    with open(os.path.join(tmp, "index.html"), encoding="utf-8") as fh:
        m = re.search(r"const D = (\{.*?\});\nconst CT", fh.read(), re.S)
    return _json.loads(m.group(1))


if __name__ == "__main__":
    unittest.main()
