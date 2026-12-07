#!/usr/bin/env python3
"""The protein screen page (scripts/protein_screen.tmpl.html), rendered in headless Chrome.

Pages are built with make_protein_screen.py from the hand-made mini screen data
(tests/fixtures/screen_data_mini: groups A, B, C; contrasts B-A and C-A) and, when R with limpa is
installed, from the synthetic analysis that make_screen_data.R runs on (screen_fixture.py). Each page
is loaded with --headless=new --virtual-time-budget=8000 --dump-dom, the browser found the way
html_to_pdf.py finds it. Every test skips when there is no Chrome, Chromium or Edge.
"""
import atexit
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


def _tmpdir(prefix):
    """A temp folder removed when the test run ends."""
    d = tempfile.mkdtemp(prefix=prefix)
    atexit.register(shutil.rmtree, d, True)
    return d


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
    out = os.path.join(_tmpdir("screen_page_"), "page.html")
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
    out = os.path.join(_tmpdir("screen_page_"), "page.html")
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(page)
    return dump_dom(out, hash_)


def drive(D, hash_, js):
    """Render D with `js` run after the page's own script (clicks, key presses, a pointer drag), -> dom.

    `js` records what it sees in document.body.dataset (data-* attributes on <body> in the dumped DOM)."""
    with open(mps.TEMPLATE, encoding="utf-8") as fh:
        page = mps.render(fh.read(), D)
    i = page.rindex("</body>")
    page = page[:i] + "<script>\n(function () {\n" + js + "\n})();\n</script>\n" + page[i:]
    out = os.path.join(_tmpdir("screen_page_"), "page.html")
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(page)
    return dump_dom(out, hash_)


def body_data(dom):
    """The data-* attributes of <body> (what a drive() script recorded)."""
    m = re.search(r"<body([^>]*)>", dom)
    return {k: html.unescape(v) for k, v in re.findall(r'data-([\w-]+)="([^"]*)"', m.group(1) if m else "")}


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
        d = os.path.join(_tmpdir("screen_cut_"), "screen_data")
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
        self.assertNotIn('id="qt-xv"', r)                                            # the full trace opens on click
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
        self.assertEqual(len(re.findall(r'id="qt-xv"', rendered(dom))), 1)
        self.assertIn("not found here", text)
        self.assertIn("The shaded band between dashed lines is peak start to stop (12.450–12.550 min)", text)
        self.assertIn("so there are no quality numbers for it", text)
        dom = page_from_D(D, "#p=%s&s=0&xc=1" % urllib.parse.quote(ids[0], safe=""))
        text = visible_text(dom)
        self.assertIn("This run’s XIC file holds no trace of this precursor. Nothing is drawn for it.", text)
        self.assertNotIn('data-xvplot', rendered(dom))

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
        tmp = _tmpdir("screen_r_")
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
    out = os.path.join(_tmpdir("screen_list_"), "top")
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
        out = os.path.join(_tmpdir("screen_list_"), "x.html")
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
        out = os.path.join(_tmpdir("screen_list_"), "x.html")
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
        out = os.path.join(_tmpdir("screen_list_"), "x.html")
        with open(mps.LIST_TEMPLATE, encoding="utf-8") as fh:
            open(out, "w", encoding="utf-8").write(mps.render(fh.read(), d))
        t = visible_text(dump_dom(out))
        self.assertIn("Only 0 proteins are called changed in B vs A", t)
        self.assertNotIn("<table", rendered(dump_dom(out)))

    def test_hostile_values_are_escaped(self):
        d = copy.deepcopy(mini_list_D())
        d["proteins"][0]["names"] = "<img src=x onerror=alert(1)>"
        d["proteins"][0]["fact"] = "</script><b id=pwned>x</b>"
        out = os.path.join(_tmpdir("screen_list_"), "x.html")
        with open(mps.LIST_TEMPLATE, encoding="utf-8") as fh:
            open(out, "w", encoding="utf-8").write(mps.render(fh.read(), d))
        dom = dump_dom(out)
        self.assertIn('data-render="ok"', dom)
        self.assertNotIn("<b id=pwned", rendered(dom))
        self.assertIn("&lt;img src=x onerror=alert(1)&gt;", rendered(dom))


def mini_list_D():
    import json as _json
    out, _ = None, None
    tmp = os.path.join(_tmpdir("screen_list_"), "top")
    subprocess.run([sys.executable, SCRIPT, "--screen-data", FIXTURE, "--out-dir", tmp, "--offline", "--top", "5"],
                   capture_output=True, text=True, check=True)
    with open(os.path.join(tmp, "index.html"), encoding="utf-8") as fh:
        m = re.search(r"const D = (\{.*?\});\nconst CT", fh.read(), re.S)
    return _json.loads(m.group(1))



def xic_view_D(engine="DIA-NN", before=False):
    """mini_D with a trace in every run of P10001's precursors: 21 points per trace, one peak at 12.50 min whose
    height grows with the run's index, and in the first fragment a tall point at the first time (an interference).
    DIA-NN's: fragment names as DIA-NN gives them, the report's peak start and stop; Spectronaut's: its names, the
    predicted retention time, no start or stop, a fragment stored below 1 throughout, and the precursor m/z in the
    rows. The first run of the comparison has no row in the report."""
    import math
    D = mini_D()
    D["missing"].pop("xic", None)
    S, ids = D["samples"], D["proteins"]["P10001"]["prec_ids"]
    con = D["contrast"]
    cmp_ = [i for i, g in enumerate(D["groups"]) if g in (con["num"], con["den"])]
    rt = [12.30 + 0.02 * k for k in range(21)]
    rt1 = [t + 0.0045 for t in rt]
    sn = engine == "Spectronaut"
    frags = ["y6+", "b3+", "y4+ -H2O"] if sn else ["y7^1", "b3^1", "y5^1"]
    ms1 = ["mono-isotopic", "M+1"] if sn else ["ms1"]
    D["xic"] = {}
    for p in ids:
        D["xic"][p] = {}
        for j, smp in enumerate(S):
            h = 1000.37 * (j + 1)
            tr = [[f, 2, 0, [h * w * math.exp(-((k - 10) / 2.5) ** 2) for k in range(21)]]
                  for f, w in zip(frags, (1, 0.6, 0.3))]
            tr[0][3][0] = 9999.5 * (j + 1)
            if sn:
                tr[2][3] = [0.25 + 0.01 * k for k in range(21)]          # all below 1, as some Spectronaut traces are
            tr += [[m, 1, 1, [h * 5 / (q + 1) * math.exp(-((k - 10) / 3) ** 2) for k in range(21)]] for q, m in enumerate(ms1)]
            c = {"rt": [rt, rt1], "tr": tr, "found": 1, "apex": rt[10], "apex_in": 1}
            if sn:
                c["pred"] = 12.43
            else:
                c["win"] = [rt[7], rt[13]]
            if j == cmp_[0]:
                c = {"rt": [rt, rt1], "tr": tr, "found": 0}
            D["xic"][p][smp] = c
    D["xic_meta"] = {"engine": engine, "source": engine + "’s XIC files", "format": 2, "runs_without_file": [],
                     "values": "intensities and times as %s stored them in its XIC files, unrounded" % engine,
                     "marks": {"apex": "EG.ApexRT", "predicted": "EG.RTPredicted"} if sn
                     else {"apex": "RT", "window": ["RT.Start", "RT.Stop"]}}
    if sn:
        D["xic_meta"]["observed"] = {"below_one": "Seen once: the engine's own window draws such traces at zero."}
        for r in D["rows"]:
            if r["Precursor.Id"] in ids:
                r["FG.PrecMz"] = 512.25 + ids.index(r["Precursor.Id"])
    if before:
        D["xic_meta"].pop("format")
        D["xic_meta"]["before"] = mps.XIC_BEFORE
    return D, ids, cmp_, frags, ms1


def xv_hash(pid, si, extra=""):
    return "#p=%s&s=%d&xc=1%s" % (urllib.parse.quote(pid, safe=""), si, extra)


# what a drive() script uses: the mirror plot, its time range and its two halves' axis tops (fragments, MS1), a
# pointer event at a share of its width (in the upper half)
XV_JS = """
const plot = () => document.querySelector('svg[data-xvplot]');
const rec = (k) => { const p = plot(); document.body.dataset[k] = p ? [p.dataset.t0, p.dataset.t1, p.dataset.top2, p.dataset.top1].join(' ') : 'none'; };
const at = (type, share) => { const p = plot(), b = p.getBoundingClientRect();
  p.dispatchEvent(new PointerEvent(type, { bubbles: true, clientX: b.left + b.width * share, clientY: b.top + b.height * 0.25, button: 0, pointerId: 1 })); };
const head = () => { const h = document.getElementById('qt-xv-h'); return h ? h.textContent : 'closed'; };
const key = (k) => document.dispatchEvent(new KeyboardEvent('keydown', { key: k, bubbles: true }));
// a pointer move at a time (min) and a height (viewBox units) on the plot
const hoverAt = (t, y) => { const p = plot(), t0 = +p.dataset.t0, t1 = +p.dataset.t1, m = p.getScreenCTM(), pt = p.createSVGPoint();
  pt.x = 78 + (1000 - 78 - 16) * (t - t0) / (t1 - t0); pt.y = y; const s = pt.matrixTransform(m);
  p.dispatchEvent(new PointerEvent('pointermove', { bubbles: true, clientX: s.x, clientY: s.y, pointerId: 1 })); };
"""


def jsnum(v):
    """A float as JavaScript's String() writes it (shortest round trip, no trailing .0)."""
    r = repr(float(v))
    return r[:-2] if r.endswith(".0") else r


def path_ys(d):
    """The y of every point of an SVG path made of M and L commands."""
    return [float(y) for y in re.findall(r"[ML][-\d.]+ ([-\d.]+)", d)]


def legend(r):
    """The large view's one legend: its groups (fragments, MS1, markers)."""
    m = re.search(r'<div class="lg">(.*?)</div></div>', r, re.S)
    return m.group(0) if m else ""


@unittest.skipUnless(BROWSER, "no Chrome, Chromium or Edge found")
class XicView(unittest.TestCase):
    """The large XIC view a picture opens: one mirror plot drawn from the stored points, zoomable, stepping through the runs."""

    @staticmethod
    def nums(v):
        return [float(x) for x in v.split()]

    @staticmethod
    def geo(r):
        """The mirror plot's zero line and bottom edge, and its two halves' axis tops."""
        m = re.search(r'data-xvplot="1"[^>]*data-top2="([^"]+)" data-top1="([^"]+)" data-z0="([^"]+)" data-yb="([^"]+)"', r)
        return {"top2": float(m.group(1)), "top1": float(m.group(2)), "z0": float(m.group(3)), "yb": float(m.group(4))}

    def test_a_mirror_ms2_up_ms1_down_every_stored_point_and_the_records_markers(self):
        D, ids, cmp_, frags, ms1 = xic_view_D("DIA-NN")
        si = cmp_[1]
        dom = page_from_D(D, xv_hash(ids[0], si))
        self.assertIn('data-render="ok"', dom, render_state(dom))
        r = rendered(dom)
        self.assertEqual(len(re.findall(r'role="dialog"', r)), 1)
        self.assertEqual(len(re.findall(r'data-xvplot="1"', r)), 1)                            # one plot, not two panels
        self.assertEqual(re.findall(r'class="xv-tr" data-lv="2" data-name="([^"]+)"', r), frags)   # names as given
        self.assertEqual(re.findall(r'class="xv-tr" data-lv="1" data-name="([^"]+)"', r), ms1)
        g = self.geo(r)
        line = lambda name: re.search(r'data-name="%s".*?class="xv-line" d="([^"]+)"' % re.escape(name), r, re.S).group(1)
        up, down = path_ys(line("y7^1")), path_ys(line("ms1"))
        self.assertEqual((len(up), len(down)), (21, 21))
        self.assertTrue(all(y <= g["z0"] for y in up), up)                                   # fragments above the zero line
        self.assertTrue(all(y >= g["z0"] for y in down), down)                               # MS1 below it
        self.assertLess(min(up), g["z0"] - 100)
        self.assertGreater(max(down), g["z0"] + 100)
        self.assertEqual(len(re.findall(r"<circle ", re.search(r'data-name="y7\^1".*?</g></g>', r, re.S).group(0))), 21)
        self.assertEqual(sorted(set(re.findall(r'data-mk="(\w+)"', r))), ["apex", "win"])        # no predicted RT here
        apex = re.search(r'data-mk="apex"[^>]*y1="([^"]+)" y2="([^"]+)"', r)
        self.assertLess(float(apex.group(1)), g["z0"])                                     # across the full height
        self.assertEqual(float(apex.group(2)), g["yb"])
        self.assertIn('class="xv-zero"', r)
        # each half's axis: its own title, ticked with the stored (positive) values
        self.assertIn(">Fragments (MS2) intensity</text>", r)
        self.assertIn(">MS1 intensity</text>", r)
        ticks1 = re.findall(r'<text class="xv-t" data-lv="1"[^>]*>([^<]+)</text>', r)
        self.assertTrue(ticks1)
        self.assertFalse([t for t in ticks1 if t.strip()[0] in "-−"], ticks1)
        text = visible_text(dom)
        self.assertIn("the fragment (MS2) traces go up from the zero line and the precursor’s MS1 traces go down from it", text)
        self.assertIn("none of its values is negative", text)
        self.assertIn("joined by straight lines: nothing is smoothed, filled in or interpolated, and zooming only "
                      "changes the axes", text)
        self.assertIn("The dotted grey line is the apex (12.500 min), from RT in ", text)
        self.assertIn("The shaded band between dashed lines is peak start to stop (12.440–12.560 min), from RT.Start "
                      "and RT.Stop in ", text)
        self.assertIn("They run across both halves.", text)
        self.assertIn("No predicted retention time: the report has no column for it.", text)
        self.assertIn("No precursor m/z in the title", text)
        self.assertIn("it gives no fragment m/z, which the XIC file does not hold", text)
        self.assertNotIn("Spectronaut", text)
        # one legend above the plot: the fragments (up), the MS1 traces (down), then the markers
        lg = legend(r)
        self.assertEqual(len(re.findall(r'<div class="lg"', r)), 1)
        groups = re.findall(r'<div class="lgg".*?</div>', lg, re.S)
        self.assertEqual(len(groups), 3)
        self.assertIn("▲ Fragments (MS2), drawn up", groups[0])
        self.assertEqual(re.findall(r'data-act="xv-hide:2:\d+"[^>]*>.*?</svg>([^<]+)</button>', groups[0]), frags)
        self.assertIn("▼ MS1, mirrored down", groups[1])
        self.assertEqual(re.findall(r'data-act="xv-hide:1:\d+"[^>]*>.*?</svg>([^<]+)</button>', groups[1]), ms1)
        self.assertIn("Peak start to stop", groups[2])
        self.assertIn("Apex", groups[2])
        view = visible_text(re.search(r'id="qt-xv".*?Esc close', r, re.S).group(0)).lower()
        for word in ("good", "bad", "poor", "trustworthy", "reliable", "noisy"):
            self.assertNotIn(word, view)
        # the first run of the comparison has no report row: its trace, no apex or window
        dom = page_from_D(D, xv_hash(ids[0], cmp_[0]))
        self.assertEqual(re.findall(r'data-mk="(\w+)"', rendered(dom)), [])
        self.assertIn("No peak start or stop, apex or predicted retention time: the report has no row for this "
                      "precursor in this run.", visible_text(dom))

    def test_spectronauts_markers_and_screen_data_from_before(self):
        D, ids, cmp_, frags, ms1 = xic_view_D("Spectronaut")
        dom = page_from_D(D, xv_hash(ids[0], cmp_[1]))
        r, text = rendered(dom), visible_text(dom)
        self.assertEqual(sorted(set(re.findall(r'data-mk="(\w+)"', r))), ["apex", "pred"])
        self.assertIn("The dash-dot line is the predicted retention time (12.430 min), from EG.RTPredicted in ", text)
        self.assertIn("The dotted grey line is the apex (12.500 min), from EG.ApexRT in ", text)
        self.assertIn("No peak start or stop is drawn: the report has no column for them.", text)
        self.assertIn("Each half’s intensity axis fits the tallest stored point within 0.05 min of the apex (× 1.2): "
                      "the report has no start or stop to fit to.", text)
        self.assertIn("Seen once: the engine's own window draws such traces at zero.", text)    # the observed note
        self.assertIn("Fragments (MS2) up, MS1 mirrored down · precursor 512.25 m/z", text)  # titled with the m/z
        self.assertIn("Predicted retention time", re.findall(r'<div class="lgg".*?</div>', legend(r), re.S)[2])
        self.assertEqual(re.findall(r'class="xv-tr" data-lv="1" data-name="([^"]+)"', r), ms1)
        D, ids, cmp_, _, _ = xic_view_D("Spectronaut", before=True)
        for c in D["xic"][ids[0]].values():
            c.pop("pred", None)
        text = visible_text(page_from_D(D, xv_hash(ids[0], cmp_[1])))
        self.assertIn("its intensities are rounded to 4 significant digits", text)
        self.assertIn("No predicted retention time: this screen data predates it.", text)

    def test_screen_data_from_before_is_named_so_by_the_page_data(self):
        man = mps.load_manifest(FIXTURE)
        idx = mps.parse_index(os.path.join(FIXTURE, "index.tsv"))
        rec = mps.read_record(FIXTURE, next(r for r in idx if r["Protein.Group"] == "P10001"), man)
        man["xic"] = {"built": True, "engine": "DIA-NN", "values": "intensities as DIA-NN stored them, to 4 significant digits"}
        xm = mps.page_data(man, rec, None, None, index_rows=idx, uniprot_reason="offline")["xic_meta"]
        self.assertEqual(xm.get("before"), mps.XIC_BEFORE)
        man["xic"].update(format=mps.XIC_FORMAT, marks={"apex": "RT"})
        xm = mps.page_data(man, rec, None, None, index_rows=idx, uniprot_reason="offline")["xic_meta"]
        self.assertNotIn("before", xm)
        self.assertEqual(xm["marks"], {"apex": "RT"})

    def test_drag_zooms_the_time_the_intensity_follows_and_double_click_resets(self):
        D, ids, cmp_, _, _ = xic_view_D()
        si = cmp_[1]
        dom = drive(D, xv_hash(ids[0], si, "&xfit=tall"), XV_JS + """
rec('full'); at('pointerdown', 0.4); at('pointermove', 0.6); at('pointerup', 0.6); rec('zoomed');
plot().dispatchEvent(new MouseEvent('dblclick', { bubbles: true })); rec('reset');""")
        d = body_data(dom)
        full, zoomed, reset = self.nums(d["full"]), self.nums(d["zoomed"]), self.nums(d["reset"])
        self.assertLess(full[0], zoomed[0])
        self.assertLess(zoomed[1], full[1])
        self.assertLess(zoomed[0], 12.50)
        self.assertLess(12.50, zoomed[1])
        self.assertAlmostEqual(full[2], 9999.5 * (si + 1) * 1.05, places=3)     # the tallest stored point: the interference
        self.assertAlmostEqual(zoomed[2], 1000.37 * (si + 1) * 1.05, places=3)  # zoomed past it: the peak's own top
        self.assertEqual(reset, full)

    def test_fit_to_the_peak_by_default_cut_traces_marked_and_one_scale_for_every_run(self):
        D, ids, cmp_, _, _ = xic_view_D()
        si = cmp_[1]
        h = 1000.37 * (si + 1)
        dom = page_from_D(D, xv_hash(ids[0], si))
        r, text = rendered(dom), visible_text(dom)
        g = XicView.geo(r)
        self.assertAlmostEqual(g["top2"], h * 1.2, places=3)               # MS2: the tallest point inside the band
        self.assertAlmostEqual(g["top1"], h * 5 * 1.2, places=3)           # MS1: its own
        self.assertIn("Each half’s intensity axis fits the tallest stored point between the peak’s start and stop (× 1.2).", text)
        self.assertIn("Fragments cut at the top edge (each cut point marked with a triangle there): y7^1.", text)
        self.assertNotIn("MS1 cut at the bottom edge", text)
        self.assertEqual(re.findall(r'class="xv-cut" data-lv="(\d)" data-name="([^"]+)"', r), [("2", "y7^1")])   # marked where it is cut
        cut = re.search(r'class="xv-cut".*?</g>', r, re.S).group(0)
        self.assertEqual(len(re.findall(r"<path ", cut)), 1)
        self.assertEqual(min(path_ys(re.search(r'd="([^"]+)"', cut).group(1))), 12.0)      # its tip on the top edge
        dom = page_from_D(D, xv_hash(ids[0], si, "&xlock=1"))
        g = XicView.geo(rendered(dom))
        # each run's own top, the largest kept, for each half: the run with no report row has no band, so its tallest point counts
        own2 = [9999.5 * (j + 1) * 1.05 if j == cmp_[0] else 1000.37 * (j + 1) * 1.2 for j in cmp_]
        own1 = [1000.37 * (j + 1) * 5 * (1.05 if j == cmp_[0] else 1.2) for j in cmp_]
        self.assertAlmostEqual(g["top2"], max(own2), places=3)
        self.assertAlmostEqual(g["top1"], max(own1), places=3)
        self.assertIn("One intensity scale per half for every run of the comparison", visible_text(dom))
        dom = drive(D, xv_hash(ids[0], si), XV_JS + """
rec('peak'); document.querySelector('[data-act="xv-fit-tall"]').click(); rec('tall');""")
        d = body_data(dom)
        self.assertAlmostEqual(self.nums(d["peak"])[2], h * 1.2, places=3)
        self.assertAlmostEqual(self.nums(d["tall"])[2], 9999.5 * (si + 1) * 1.05, places=3)

    def test_the_legend_hides_and_shows_a_fragment(self):
        D, ids, cmp_, frags, _ = xic_view_D()
        dom = drive(D, xv_hash(ids[0], cmp_[1]), XV_JS + """
const n = () => document.querySelectorAll('g.xv-tr[data-lv="2"]').length + ' ' + document.querySelector('[data-act="xv-hide:2:0"]').getAttribute('aria-pressed');
document.body.dataset.before = n();
document.querySelector('[data-act="xv-hide:2:0"]').click(); document.body.dataset.hidden = n();
document.body.dataset.names = [...document.querySelectorAll('g.xv-tr[data-lv="2"]')].map(g => g.dataset.name).join('|');
document.body.dataset.focus = document.activeElement.dataset.act || '';
document.querySelector('[data-act="xv-hide:2:0"]').click(); document.body.dataset.shown = n();""")
        d = body_data(dom)
        self.assertEqual((d["before"], d["hidden"], d["shown"]), ("3 true", "2 false", "3 true"))
        self.assertEqual(d["names"], "|".join(frags[1:]))
        self.assertEqual(d["focus"], "xv-hide:2:0")                          # the keyboard stays on the control

    def test_previous_and_next_step_through_the_comparisons_runs_and_keys_work(self):
        D, ids, cmp_, _, _ = xic_view_D()
        dom = drive(D, xv_hash(ids[0], cmp_[1]), XV_JS + """
document.body.dataset.h0 = head();
document.querySelector('[data-act="xv-next"]').click(); document.body.dataset.h1 = head();
document.querySelector('[data-act="xv-prev"]').click(); document.querySelector('[data-act="xv-prev"]').click();
document.body.dataset.h2 = head();
key('ArrowRight'); document.body.dataset.h3 = head();
key('Escape'); document.body.dataset.h4 = head();
document.body.dataset.focus = document.activeElement ? (document.activeElement.dataset.act || document.activeElement.tagName) : '';""")
        d = body_data(dom)
        k = len(cmp_)
        self.assertIn(" in ", d["h0"])
        names = [d["h0"], d["h1"], d["h2"], d["h3"]]
        runs = [cmp_[1], cmp_[2 % k], cmp_[0], cmp_[1]]
        for h, i in zip(names, runs):
            self.assertIn("(" + D["groups"][i] + ")", h)
        self.assertNotEqual(d["h0"], d["h1"])
        self.assertEqual(d["h0"], d["h3"])
        self.assertEqual(d["h4"], "closed")                                   # Esc closes
        self.assertTrue(d["focus"].startswith("xc:"), d["focus"])            # back on a picture

    def test_hover_reads_out_the_stored_values_of_the_half_under_the_pointer(self):
        D, ids, cmp_, _, _ = xic_view_D()
        si = cmp_[1]
        c = D["xic"][ids[0]][D["samples"][si]]
        v2, v1, t1 = c["tr"][0][3][10], c["tr"][3][3][10], c["rt"][1][10]
        dom = drive(D, xv_hash(ids[0], si), XV_JS + """
const g = plot().dataset, z0 = +g.z0, yb = +g.yb;
hoverAt(12.5, z0 - 120); document.body.dataset.up = document.getElementById('qt-xv-ro').textContent;
hoverAt(12.5, (z0 + yb) / 2); document.body.dataset.down = document.getElementById('qt-xv-ro').textContent;""")
        d = body_data(dom)
        up, down = d["up"].replace("12.500000000000002", "12.5"), d["down"]
        self.assertTrue(up.startswith("Fragments (MS2), above the zero line, stored points nearest"), up)
        self.assertIn("y7^1 %s at 12.5 min" % jsnum(v2), up)
        self.assertNotIn("ms1 ", up)
        self.assertTrue(down.startswith("MS1, below the zero line, stored points nearest"), down)
        self.assertIn("ms1 %s at %s min" % (jsnum(v1), jsnum(t1)), down)                    # as stored: positive
        self.assertNotIn("y7^1", down)

    def test_a_tall_ms1_point_is_cut_and_marked_at_the_bottom_edge(self):
        D, ids, cmp_, _, ms1 = xic_view_D()
        si = cmp_[1]
        c = D["xic"][ids[0]][D["samples"][si]]
        c["tr"][3][3][0] = 1.0e6                                          # far outside the band, far above the peak
        dom = page_from_D(D, xv_hash(ids[0], si))
        r, text = rendered(dom), visible_text(dom)
        g = XicView.geo(r)
        self.assertAlmostEqual(g["top1"], 1000.37 * (si + 1) * 5 * 1.2, places=3)   # the MS1 axis still fits the peak
        self.assertIn("MS1 cut at the bottom edge (each cut point marked with a triangle there): ms1.", text)
        cut = re.search(r'class="xv-cut" data-lv="1" data-name="ms1".*?</g>', r, re.S)
        self.assertIsNotNone(cut)
        ys = path_ys(re.search(r'd="([^"]+)"', cut.group(0)).group(1))
        self.assertEqual(max(ys), g["yb"])                                 # its tip on the bottom edge
        self.assertGreater(min(ys), g["z0"])

    def test_a_run_with_only_fragment_traces_leaves_the_ms1_half_empty(self):
        D, ids, cmp_, frags, ms1 = xic_view_D()
        si = cmp_[2]
        c = D["xic"][ids[0]][D["samples"][si]]
        c["tr"] = [t for t in c["tr"] if t[1] == 2]
        dom = page_from_D(D, xv_hash(ids[0], si))
        r, text = rendered(dom), visible_text(dom)
        self.assertEqual(re.findall(r'class="xv-tr" data-lv="2" data-name="([^"]+)"', r), frags)
        self.assertEqual(re.findall(r'class="xv-tr" data-lv="1"', r), [])
        self.assertIn('<text class="xv-empty" data-lv="1"', r)
        self.assertNotIn('<text class="xv-empty" data-lv="2"', r)
        self.assertIn("No MS1 trace is stored for this run", text)
        self.assertIn("This run’s XIC file holds no MS1 trace of this precursor, so the lower half is empty.", text)
        self.assertIn("The intensity axis fits the tallest stored point between the peak’s start and stop (× 1.2).", text)
        self.assertRegex(r, r'data-act="xv-hide:1:0"[^>]*disabled')      # stored in other runs, not in this one
        # the picture: fragments drawn above its middle line, nothing below it
        cell = re.search(r'<td class="qt-xth[^"]*" data-act="xc:0:%d".*?</td>' % si, r, re.S).group(0)
        self.assertIn('data-lv="2"', cell)
        self.assertNotIn('polyline data-lv="1"', cell)

    def test_larger_pictures(self):
        D, ids, cmp_, _, _ = xic_view_D()
        dom = drive(D, "", """
const w = () => document.querySelector('td.qt-xth svg').getAttribute('width');
document.body.dataset.small = w(); document.querySelector('[data-act="xbig"]').click(); document.body.dataset.big = w();""")
        d = body_data(dom)
        self.assertEqual((d["small"], d["big"]), ("66", "124"))

    @staticmethod
    def pictures(r, n):
        """The first row's n pictures -> [(mid, MS2 ys, MS1 ys)], each half's every drawn point."""
        out = []
        for svg in re.findall(r'<td class="qt-xth[^"]*" data-act="xc:[^"]+"[^>]*>(<svg.*?</svg>)</td>', r, re.S)[:n]:
            mid = float(re.search(r'data-mid="([^"]+)"', svg).group(1))
            ys = {lv: [float(y) for pts in re.findall(r'<polyline data-lv="%d"[^>]*points="([^"]+)"' % lv, svg)
                       for y in re.findall(r",([-\d.]+)", pts)] for lv in (2, 1)}
            out.append((mid, ys[2], ys[1]))
        return out

    def test_the_pictures_are_mirrors_each_half_on_its_own_scale(self):
        D, ids, cmp_, _, _ = xic_view_D()
        n = len(cmp_)
        dom = drive(D, "", """
document.body.dataset.row = document.querySelector('#qt-bx .qt-xt tbody tr').outerHTML;
document.querySelector('[data-act="xown"]').click();
document.body.dataset.own = document.querySelector('#qt-bx .qt-xt tbody tr').outerHTML;""")
        d = body_data(dom)
        self.assertIn("drawn as a mirror on one time axis per row: the fragment (MS2) traces DIA-NN stored in its XIC "
                      "files go up from the middle line and the precursor’s MS1 traces go down from it", visible_text(dom))
        shared, own = self.pictures(d["row"], n), self.pictures(d["own"], n)
        self.assertEqual(len(shared), n)
        for mid, up, down in shared + own:
            self.assertTrue(up and down)
            self.assertTrue(all(y <= mid + 0.05 for y in up), up)          # fragments above the middle line
            self.assertTrue(all(y >= mid - 0.05 for y in down), down)      # MS1 below it
        hh = shared[0][0] - 2
        # one scale per row for each half: the fragments' tallest point (the interference, 9999.5 x (run + 1)) and
        # MS1's (its peak, 5 x 1000.37 x (run + 1)) each reach the edge only in the row's tallest run
        k = [j + 1 for j in cmp_]
        for (mid, up, down), kj in zip(shared, k):
            self.assertAlmostEqual(mid - min(up), hh * kj / max(k), delta=0.15)
            self.assertAlmostEqual(max(down) - mid, hh * kj / max(k), delta=0.15)
        # each picture scaled to its own peak: both halves of every picture reach their edge
        for mid, up, down in own:
            self.assertAlmostEqual(mid - min(up), hh, delta=0.15)
            self.assertAlmostEqual(max(down) - mid, hh, delta=0.15)

@unittest.skipUnless(BROWSER, "no Chrome, Chromium or Edge found")
class XicScoreLine(unittest.TestCase):
    """The large XIC view's quality numbers list scores only: a predicted retention time and an m/z are not scores."""

    def test_predicted_rt_and_precursor_mz_are_not_in_the_score_line(self):
        D, ids, cmp_, _, _ = xic_view_D("Spectronaut")
        D["report"].update(engine="Spectronaut", native=False)
        D["report"]["row_columns"] = ["EG.PEP", "EG.RTPredicted", "FG.PrecMz"]
        for r in D["rows"]:
            r["EG.PEP"], r["EG.RTPredicted"] = 0.0123, 12.43
        dom = page_from_D(D, xv_hash(ids[0], cmp_[1]))
        view = visible_text(re.search(r'id="qt-xv".*?Esc close', rendered(dom), re.S).group(0))
        self.assertIn("EG.PEP 0.0123", view)                                    # a score stays
        self.assertNotIn("EG.RTPredicted 12.4", view)                           # not among the scores
        self.assertNotIn("FG.PrecMz 512", view)
        self.assertIn("predicted retention time (12.430 min), from EG.RTPredicted in ", view)   # shown as a marker
        self.assertIn("MS1 mirrored down · precursor 512.25 m/z", view)          # and in the plot's title


@unittest.skipUnless(BROWSER, "no Chrome, Chromium or Edge found")
class ScreenWording(unittest.TestCase):
    """What the page says about limpa's version and how it writes a count come from the record and one format."""

    def test_limpa_version_in_the_code_citations_is_the_one_the_run_recorded(self):
        D = mini_D()
        D["share_method"] = {"method": "derivative", "limpa_version": "9.8.7"}
        text = visible_text(page_from_D(D, ALL_OPEN))
        self.assertIn("limpa 9.8.7 code: dpcDE", text)
        self.assertIn("limpa 9.8.7’s code (dpcDE", text)
        self.assertNotIn("1.4.0", text)

    def test_no_recorded_limpa_version_means_no_version_in_the_citations(self):
        D = mini_D()
        D.pop("share_method", None)
        text = visible_text(page_from_D(D, ALL_OPEN))
        self.assertIn("limpa code: dpcDE", text)
        self.assertNotIn("1.4.0", text)

    def test_counts_in_the_page_text_have_the_thousands_separator(self):
        D = mini_D()
        D["n_tested"], D["n_sig"] = 2635, 1234
        pr = D["proteins"]["P10001"]
        extra = 2635 - len(pr["prec_ids"])                      # copies of the first precursor, under made-up sequences
        names = ["".join(chr(65 + (i // 26 ** d) % 26) for d in range(3)) + "AAK2" for i in range(extra)]
        pr["prec"] = pr["prec"] + [copy.deepcopy(pr["prec"][0]) for _ in names]
        pr["prec_ids"] = pr["prec_ids"] + names
        text = visible_text(page_from_D(D, ALL_OPEN))
        self.assertIn("built from 2,635 precursors", text)
        self.assertIn("1,234 proteins called changed", text)
        self.assertNotIn("2635", text)
        self.assertNotIn("1234", text)

    def test_list_page_counts_have_the_thousands_separator(self):
        d = copy.deepcopy(mini_list_D())
        d["called"], d["asked"], d["n_tested"] = 2635, 2, 4321
        out = os.path.join(_tmpdir("screen_list_"), "x.html")
        with open(mps.LIST_TEMPLATE, encoding="utf-8") as fh:
            open(out, "w", encoding="utf-8").write(mps.render(fh.read(), d))
        text = visible_text(dump_dom(out))
        self.assertIn("2,635 proteins are called changed", text)
        self.assertIn("4,321 proteins tested", text)
        self.assertNotRegex(text, r"(?<![\w,.-])\d{4,}(?![\d.-])")


if __name__ == "__main__":
    unittest.main()
