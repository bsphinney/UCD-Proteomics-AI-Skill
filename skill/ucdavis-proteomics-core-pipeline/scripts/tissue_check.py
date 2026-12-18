#!/usr/bin/env python3
"""
tissue_check.py -- warns Core staff when a sample does not look like its stated tissue, or
carries cow's milk protein. Advisory and staff-only: it never changes a sample type, removes a
sample or edits a result.

sample_quality.py asks "is contamination driving the DE?" (a panel confounded with group).
This asks a different question, one sample at a time: "is this sample what the label says?"

  1. SECOND TISSUE or WRONG TISSUE, for five stated types: liver, skeletal muscle, heart, brain
     and plasma/serum. Any other stated type, or none, gets rules 2 and 3 only, and the output
     says the tissue check did not run.
  2. COW'S MILK PROTEIN (the four caseins) as a share of all signal. The caseins are in the
     contaminant list, so no tissue panel sees them. Present is not the same as contamination:
     blocking agents and some storage media carry them.
  3. FEW PROTEINS: a sample with under 40% of the set's median number of quantified genes, in
     a set of six or more. With a conditions file it is also compared with its own group's
     median (three or more samples), and both are reported: an IgG or bead-only control is low
     for the set and usual for its group. Runs the conditions file does not list (blanks, QC
     and standard runs) are named as such and left out of every median. The 40% was chosen by
     eye, not fitted: a deliberately small sample shows the same.

The method (panels and thresholds: tissue_panels.json, the one definition):
  * one quantity per gene (the first gene symbol of a group, upper-cased), contaminant rows
    left out;
  * share[g] = (quantity[g] / protein length[g]) / the sum of that over every gene with a length
    (human_gene_lengths.json);
  * for a panel, ratio[g] = min(share[g] / typical[g], 2), and 0 for a gene not quantified;
    the highest 20% of the ratios are dropped and the rest averaged. A pure sample of the
    panel's tissue scores roughly 0.5 to 1. THE SCORE IS NOT A PERCENTAGE (20% muscle reads as
    about 9%): report a flag, never an amount. The 20% trim is what keeps one odd protein
    from raising a false alarm; do not remove it;
  * for the stated tissue h, another panel u is reported when score[u] is above
    thresholds[h][u]: "looks more like u" when score[u] is above score[h], else "second tissue"
    ("borderline" under twice the threshold). Skeletal muscle and heart share markers and are
    never compared with each other;
  * milk: the caseins' quantity / all quantity, contaminant rows included; reported above
    500 ppm (0.05%), unless the stated type is milk.

It does not run the tissue check on: a sample with under 300 quantified genes that have a
length (plasma/serum excepted); an enriched or fractionated sample (an IP, a pull-down,
phospho, vesicles, organelles, cells in culture: the experiment-type record, or such a word in
the stated type); an organism that is not a vertebrate. The milk and few-proteins rules run
on every sample.

Limits, measured by the Core on computer-made mixtures of held-out samples (real sensitivity is
lower, since a mixture made by adding intensities loses no protein below detection): 5% of a
second tissue was flagged in 80 to 100% of mixtures and 2% in 50 to 93%, with no false alarm in
the tissue pairs and 2% for plasma in brain. Blood in a tissue is often normal. The thresholds
for skeletal muscle and heart as the stated tissue rest on few projects and are provisional.
Fitted on DIA-NN and Spectronaut protein-group quantities; not tested on Sage or FragPipe
output. Tested on human, mouse, rat, cow, pig, dog and cat.

Usage:
  python3 tissue_check.py --report <search_out>/report.parquet --session <session>
      [--tissue liver | --conditions conditions.csv --tissue-column Tissue]
      [--fasta-meta search.fasta.meta.json] [--out tissue_check.staff.json]
  python3 tissue_check.py --table quantities.tsv[.gz] --tissue liver --out x.staff.json
      # a wide table: gene, optional is_contaminant (1/0), then one column per sample

The stated type is the session's (sample_type.py), read for the five tissues' own words; it is
never taken from file names. --tissue or --tissue-column says it outright (liver, skeletal
muscle, heart, brain, plasma, serum, milk), and --tissue-column is how a set holding more than
one tissue is checked. The result is a staff-only record (<session>/logs/tissue_check.staff.json,
or --out, whose name must end in .staff.json): never delivered, never in the session zip. For
anyone who is not Core staff the check does not run.

Exit 0 whatever it finds; 2 when the input cannot be read. Stdlib only (pyarrow for --report).
"""
import argparse
import csv
import gzip
import json
import math
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from fetch_fasta import is_contaminant_accession  # noqa: E402  the one contaminant-tag rule

PANELS_FILE = os.path.join(HERE, "tissue_panels.json")
LENGTHS_FILE = os.path.join(HERE, "human_gene_lengths.json")
RECORD = "tissue_check.staff.json"
TAG = "[tissue_check]"

TRIM = 0.2                  # the share of a panel's highest ratios dropped before the mean
RATIO_CAP = 2.0
MIN_GENES = 300             # quantified genes with a length, below which a tissue is not scored
FEW_FRACTION = 0.4          # of the set's median quantified genes: under it, "few proteins"
FEW_MIN_SAMPLES = 6         # a smaller set has no usable median
FEW_MIN_GROUP = 3           # nor a smaller group
BLOOD = "blood fluid"
NAME = {BLOOD: "plasma/serum"}
MILK = "milk"
# Panels never compared with each other: they share their markers.
RELATED = (frozenset(("skeletal muscle", "heart")),)
# The Core's contaminant list holds the four bovine caseins under these accessions; a report
# whose contaminant entries carry no gene symbol is matched by them.
CASEIN_ACCESSIONS = {"P02662": "CSN1S1", "P02663": "CSN1S2", "P02666": "CSN2", "P02668": "CSN3"}

# The stated sample type is the user's own words (sample_type.py). These are the words that name
# one of the five tissues; a type naming none, or more than one, is not scored.
TISSUE_WORDS = (
    ("liver", r"\b(liver|hepatic)\b"),
    ("heart", r"\b(heart|cardiac|myocardi\w*|ventric\w*|atri(?:um|a|al))\b"),
    ("skeletal muscle", r"\b(muscles?|gastrocnemius|quadriceps|soleus|tibialis|longissimus|"
                        r"biceps|triceps)\b"),
    ("brain", r"\b(brains?|hippocamp\w*|cerebell\w*|striat\w*|cerebr(?:al|um)|prefrontal|"
              r"hypothalam\w*|midbrain|forebrain|brainstem)\b"),
    (BLOOD, r"\b(plasma|serum|sera)\b"),
)
MILK_WORDS = r"\b(milk|colostrum|whey|caseins?|dairy|mammary)\b"
# Muscle that is not skeletal muscle.
OTHER_MUSCLE = r"\b(heart|cardiac|smooth)\s+muscles?\b"
# Not whole tissue: the panels were fitted on whole tissue and biofluid.
NOT_WHOLE = (r"\b(ips?|co-?ips?|immunoprecipitat\w*|pull-?downs?|affinity|phospho\w*|enrich\w*|"
             r"evs?|exosomes?|vesicles?|mitochondri\w*|nucle(?:ar|i|us)|synaptosom\w*|"
             r"membranes?|fraction\w*|organoids?|cell\s+lines?|cells|cultur\w*|secretom\w*|"
             r"lysosom\w*|beads?|deplet\w*|cerebrospinal|csf)\b")
NOT_WHOLE_TYPES = ("ip", "proximity", "secretome", "fractions_separation")

MILK_WORDING = ("cow's milk protein present: it can come from a reagent (a blocking agent, some "
                "storage media) as well as from the sample")
FEW_WORDING = ("Few proteins: under 40% of the typical count (a cutoff chosen by eye). A "
               "deliberately small sample or a control shows the same, and a tissue flag on such "
               "a sample is less sure.")
BLOOD_WORDING = "blood in a tissue is often normal"
SHARED_MARKERS = ("Skeletal muscle and heart share markers: where both are named, one of them "
                  "may explain both.")
NOT_AN_AMOUNT = "A score is not a percentage: it says a second tissue is there, not how much."


def load_model(panels=PANELS_FILE, lengths=LENGTHS_FILE):
    """-> (the panels file, {GENE: protein length})."""
    with open(panels, encoding="utf-8") as fh:
        model = json.load(fh)
    with open(lengths, encoding="utf-8") as fh:
        table = json.load(fh)
    return model, {g.upper(): n for g, n in table["lengths"].items() if n}


def shares(quant, lengths):
    """{GENE: quantity} -> {GENE: its share of the length-adjusted signal}, over the genes that
    have a length."""
    x = {g: v / lengths[g] for g, v in quant.items() if g in lengths and v and v > 0}
    total = sum(x.values())
    return {g: v / total for g, v in x.items()} if total else {}


def score(share, typical):
    """A panel's score for one sample: the mean of min(share/typical, 2) over its genes, after
    dropping the highest 20% of them."""
    ratios = sorted(min(share.get(g, 0.0) / v, RATIO_CAP) for g, v in typical.items())
    ratios = ratios[:len(ratios) - math.ceil(TRIM * len(ratios))]
    return sum(ratios) / len(ratios)


def panel_for(stated, model=None):
    """The user's stated sample type -> (panel | "milk" | None, why). None: the tissue check
    does not run, and `why` says so in words for the reader."""
    text = " ".join(str(stated or "").lower().split())
    if not text:
        return None, "no sample type is stated"
    names = {BLOOD: BLOOD, "plasma": BLOOD, "serum": BLOOD, "muscle": "skeletal muscle",
             MILK: MILK}
    names.update({t: t for t, _ in TISSUE_WORDS})
    if text in names:
        return names[text], f"stated as {text}"
    if re.search(NOT_WHOLE, text):
        return None, ("the stated type is an enriched, fractionated or cultured sample, not "
                      "whole tissue")
    if re.search(MILK_WORDS, text):
        return MILK, "the stated type is milk"
    rest = re.sub(OTHER_MUSCLE, lambda m: m.group(1), text)
    found = [t for t, rx in TISSUE_WORDS if re.search(rx, rest)]
    if re.search(r"\bsmooth\b", rest):
        found = [t for t in found if t != "skeletal muscle"]
    if len(found) == 1:
        return found[0], f"the stated type names {NAME.get(found[0], found[0])}"
    if found:
        return None, ("the stated type names more than one tissue ("
                      + ", ".join(NAME.get(t, t) for t in found)
                      + "): say which sample is which with --tissue-column")
    return None, "the stated type is not one of liver, skeletal muscle, heart, brain, plasma/serum"


def check_sample(quant, total, casein, host, model, lengths, why_not=None):
    """One sample -> its result. `quant`: {GENE: quantity} without contaminant rows; `total`:
    all quantity, contaminants included; `casein`: the caseins' quantity; `host`: the panel of
    the stated tissue, "milk" or None."""
    res = {"stated_panel": host, "n_genes": len(quant), "scores": None, "flags": [],
           "tissue_check": None, "milk_ppm": None, "milk_flag": False}
    if total and total > 0:
        res["milk_ppm"] = round(casein / total * 1e6, 1)
        res["milk_flag"] = host != MILK and res["milk_ppm"] > model["milk"]["ppm_of_total_signal"]
    markers = model["markers"]
    share = shares(quant, lengths)
    if host not in markers:
        res["tissue_check"] = "not run: " + (why_not or "the stated type has no panel")
        return res
    if len(share) < MIN_GENES and host != BLOOD:
        res["tissue_check"] = (f"not run: {len(share)} quantified genes with a known length, "
                               f"under the {MIN_GENES} it needs")
        return res
    if not share:
        res["tissue_check"] = "not run: no quantified gene has a known length"
        return res
    res["tissue_check"] = "ran"
    res["scores"] = {t: round(score(share, markers[t]), 4) for t in markers}
    own, wrong = score(share, markers[host]), False
    others = {u: score(share, markers[u]) for u in markers
              if u != host and frozenset((u, host)) not in RELATED}
    for u, v in sorted(others.items(), key=lambda kv: -kv[1]):
        th = model["thresholds"][host].get(u)
        if (v > own and wrong) or not th or not v > th:
            continue
        wrong = wrong or v > own
        res["flags"].append(("wrong_tissue:" if v > own else "second_tissue:") + u
                            + (":borderline" if v < 2 * th else ""))
    return res


def flag_text(flag):
    kind, panel, *rest = flag.split(":")
    name = NAME.get(panel, panel)
    text = (f"looks more like {name} than the stated tissue" if kind == "wrong_tissue"
            else f"second tissue: {name}")
    if rest:
        text += " (borderline)"
    if panel == BLOOD and kind == "second_tissue":
        text += f"; {BLOOD_WORDING}"
    return text


def milk_text(ppm):
    pct = ppm / 1e4
    return f"cow's milk protein {pct:.0f}% of signal" if pct >= 10 else \
        f"cow's milk protein {pct:.2f}% of signal"


def _num(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) and v > 0 else None


def _first_gene(cell):
    return str(cell or "").split(";")[0].strip().upper()


class _Samples:
    """Per-sample quantities as they are read: gene values without contaminant rows, all
    signal, and the caseins'."""

    def __init__(self, caseins):
        self.caseins = set(caseins)
        self.quant, self.total, self.casein = {}, {}, {}

    def add(self, sample, gene, value, contaminant, accessions=()):
        self.total[sample] = self.total.get(sample, 0.0) + value
        self.quant.setdefault(sample, {})
        if gene in self.caseins or any(a in CASEIN_ACCESSIONS for a in accessions):
            self.casein[sample] = self.casein.get(sample, 0.0) + value
        if gene and not contaminant:
            q = self.quant[sample]
            q[gene] = max(value, q.get(gene, 0.0))


def read_table(path, caseins):
    """A wide table (tab- or comma-separated, .gz or not): gene, an optional is_contaminant
    column (1/0), then one column per sample. -> _Samples."""
    opener = gzip.open if path.endswith(".gz") else open
    out = _Samples(caseins)
    with opener(path, "rt", encoding="utf-8", newline="") as fh:
        head = fh.readline()
        rd = csv.reader(fh, delimiter="\t" if "\t" in head else ",")
        cols = next(csv.reader([head.rstrip("\r\n")], delimiter="\t" if "\t" in head else ","))
        low = [c.strip().lower() for c in cols]
        gi = next((i for i, c in enumerate(low) if c in ("gene", "genes")), None)
        if gi is None:
            raise ValueError(f"{path}: no gene column")
        ci = next((i for i, c in enumerate(low) if c == "is_contaminant"), None)
        samples = [(i, c) for i, c in enumerate(cols) if i not in (gi, ci)]
        for s in samples:
            out.quant.setdefault(s[1], {})
        for rec in rd:
            if len(rec) <= gi:
                continue
            gene = _first_gene(rec[gi])
            cont = ci is not None and len(rec) > ci and rec[ci].strip().lower() in (
                "1", "true", "t", "yes")
            for i, name in samples:
                v = _num(rec[i]) if i < len(rec) else None
                if v is not None:
                    out.add(name, gene, v, cont)
    return out


PG_QUANTITY = "PG.MaxLFQ"
PRECURSOR_QUANTITIES = ("Precursor.Normalised", "Precursor.Quantity")


def read_report(path, caseins, q_cutoff=None):
    """A DIA-NN-format report.parquet, with run_de.R's q-value filter -> (_Samples, the
    quantity used). One quantity per run and protein group: PG.MaxLFQ when the report has it,
    else the group's precursor quantities added up (a --dda first-pass report has no PG.MaxLFQ)."""
    import pyarrow.compute as pc
    import pyarrow.dataset as pads
    from diann_q_columns import DEFAULT_Q_CUTOFF, cutoff_for, fdr_columns, keep_expression
    ds = pads.dataset(path, format="parquet")
    have = set(ds.schema.names)
    need = [c for c in ("Run", "Protein.Group") if c not in have]
    if need:
        raise ValueError(f"{path}: no {' / '.join(need)} column")
    ids = "Protein.Ids" if "Protein.Ids" in have else "Protein.Group"
    cuts = {c: cutoff_for(c, q_cutoff or DEFAULT_Q_CUTOFF) for c in fdr_columns(have)}
    keys = ["Run", "Protein.Group"] + ([ids] if ids != "Protein.Group" else []) + (
        ["Genes"] if "Genes" in have else [])
    choices = [(c, "max") for c in (PG_QUANTITY,) if c in have] + [
        (c, "sum") for c in PRECURSOR_QUANTITIES if c in have]
    if not choices:
        raise ValueError(f"{path}: no {PG_QUANTITY} or precursor quantity column")
    table = ds.to_table(columns=keys + [c for c, _ in choices], filter=keep_expression(cuts))
    used = None
    for col, how in choices:
        top = pc.max(table[col]).as_py()
        if top is not None and math.isfinite(top) and top > 0:
            used = (col, how)
            break
    if used is None:
        raise ValueError(f"{path}: every quantity is empty or zero")
    col, how = used
    grouped = table.group_by(keys).aggregate([(col, how)]).to_pydict()
    out = _Samples(caseins)
    genes = grouped.get("Genes") or [None] * len(grouped["Run"])
    for run, pg, pid, gene, v in zip(grouped["Run"], grouped["Protein.Group"], grouped[ids],
                                     genes, grouped[f"{col}_{how}"]):
        v = _num(v)
        if v is None:
            continue
        accs = [a.strip() for a in f"{pg};{pid}".split(";") if a.strip()]
        cont = any(is_contaminant_accession(a) for a in accs)
        bare = {re.sub(r"^(?i:cont_|contam_)", "", a).split("|")[-1] for a in accs}
        out.add(str(run), _first_gene(gene), v, cont, bare)
    return out, (col if how == "max" else f"{col}, added up per protein group")


def _median(values):
    v = sorted(values)
    return (v[(len(v) - 1) // 2] + v[len(v) // 2]) / 2 if v else 0


def low_against_set(values, groups=None):
    """THE rule for "far below the rest", for any per-sample number (quantified proteins here;
    the audit also uses it for each run's MS1 signal). `values`: {sample: number}; `groups`:
    {sample: group} from the conditions file, or None when there is none, and a sample it does
    not list is not one of the set's samples (a blank, QC or standard run).
    -> {sample: {low_for_set, set_median, group, group_median, low_for_group, in_conditions}}:
    low_for_set when under FEW_FRACTION of the set's median in a set of FEW_MIN_SAMPLES or more;
    low_for_group the same against its own group's median (FEW_MIN_GROUP or more), else None."""
    listed = [s for s in values if groups is None or groups.get(s)]
    set_median = _median(values[s] for s in listed)
    by_group = {}
    for s in listed:
        by_group.setdefault((groups or {}).get(s), []).append(values[s])
    out = {}
    for s, v in values.items():
        g = (groups or {}).get(s)
        r = out[s] = {"low_for_set": False, "set_median": set_median, "group": g,
                      "group_median": None, "low_for_group": None,
                      "in_conditions": None if groups is None else bool(g)}
        if s not in listed:
            continue
        r["low_for_set"] = len(listed) >= FEW_MIN_SAMPLES and v < FEW_FRACTION * set_median
        if g is not None and len(by_group[g]) >= FEW_MIN_GROUP:
            r["group_median"] = _median(by_group[g])
            r["low_for_group"] = v < FEW_FRACTION * r["group_median"]
    return out


def few_proteins(results, groups=None):
    """Rule 3, written into each result: low_against_set on the quantified-gene counts."""
    low = low_against_set({s: r["n_genes"] for s, r in results.items()}, groups)
    for s, r in results.items():
        x = low[s]
        r.update(few_proteins=x["low_for_set"], set_median_genes=round(x["set_median"]),
                 group=x["group"], few_for_group=x["low_for_group"],
                 in_conditions=x["in_conditions"],
                 group_median_genes=None if x["group_median"] is None
                 else round(x["group_median"]))


def few_text(r):
    if not (r.get("few_proteins") or r.get("few_for_group")):
        return None
    text = f"few proteins: {r['n_genes']} quantified, typical here is {r['set_median_genes']}"
    if r.get("group_median_genes") is not None:
        text += f", and {r['group_median_genes']} in its group ({r['group']})"
        if not r["few_for_group"]:
            text += ": usual for that group"
        elif not r["few_proteins"]:
            text += ": low for that group"
    return text


def check(samples, hosts, model, lengths, groups=None):
    """-> {sample: result}. `hosts`: {sample: (panel | "milk" | None, why)}; `groups`: see
    few_proteins."""
    out = {}
    for s in sorted(samples.quant):
        host, why = hosts.get(s) or (None, "no sample type is stated")
        out[s] = check_sample(samples.quant[s], samples.total.get(s, 0.0),
                              samples.casein.get(s, 0.0), host, model, lengths, why)
        out[s]["stated_as"] = why
    few_proteins(out, groups)
    return out


def summary_lines(results):
    """What Core staff read: one line per sample with a finding, and what did not run."""
    n = len(results)
    ran = [s for s, r in results.items() if r["tissue_check"] == "ran"]
    flagged = {s: r for s, r in results.items()
               if r["flags"] or r["milk_flag"] or few_text(r)}
    lines = [f"Tissue check (advisory, Core staff only): {n} sample(s); the second-tissue check "
             f"ran on {len(ran)}, the milk-protein and few-proteins checks on all of them."]
    for why in sorted({r["tissue_check"] for r in results.values() if r["tissue_check"] != "ran"}):
        k = sum(r["tissue_check"] == why for r in results.values())
        lines.append(f"  Second-tissue check {why} ({k} sample(s)).")
    if not flagged:
        lines.append("  Nothing was flagged.")
    for s, r in sorted(flagged.items()):
        notes = [flag_text(f) for f in r["flags"]]
        if r["milk_flag"]:
            notes.append(milk_text(r["milk_ppm"]))
        if few_text(r):
            notes.append(few_text(r))
        lines.append(f"  {s} (stated: {NAME.get(r['stated_panel'], r['stated_panel']) or 'none'}): "
                     + "; ".join(notes))
    if any(r["flags"] for r in flagged.values()):
        lines.append(f"  {NOT_AN_AMOUNT}")
    if any({f.split(":")[1] for f in r["flags"]} >= set(RELATED[0]) for r in flagged.values()):
        lines.append(f"  {SHARED_MARKERS}")
    if any(r["milk_flag"] for r in flagged.values()):
        lines.append(f"  Milk: {MILK_WORDING}.")
    if any(few_text(r) for r in flagged.values()):
        lines.append(f"  {FEW_WORDING}")
    unlisted = sorted(s for s, r in results.items() if r.get("in_conditions") is False)
    if unlisted:
        lines.append(f"  Not in the conditions file, so left out of the typical counts (blanks, "
                     f"QC or standard runs?): {', '.join(unlisted)}.")
    lines.append("  A warning only: no sample type, sample or result was changed. Ask before "
                 "changing a sample type.")
    return lines


def _scope(fasta_meta):
    """Do the panels apply to the searched organism? -> (False, why) only when it is known not
    to be a vertebrate (sample_quality.panel_scope, the one rule)."""
    if not fasta_meta or not os.path.isfile(fasta_meta):
        return None, None
    from sample_quality import PANEL_ORGANISMS, panel_scope
    try:
        with open(fasta_meta, encoding="utf-8") as fh:
            meta = json.load(fh)
        taxid = int(meta["taxid"]) if meta.get("taxid") else None
    except (OSError, ValueError, TypeError):
        return None, None
    return panel_scope(taxid, meta.get("organism") or PANEL_ORGANISMS.get(taxid), meta)[:2]


def hosts_for(sample_names, a, model):
    """{sample: (panel, why)} from --tissue-column, --tissue, or the session's records."""
    if a.tissue_column:
        from sample_quality import load_conditions
        col = load_conditions(a.conditions, sample_names, column=a.tissue_column)
        return {s: panel_for(col.get(s), model) if col.get(s) else
                (None, f"no {a.tissue_column} value in the conditions file") for s in sample_names}
    if a.tissue:
        one = panel_for(a.tissue, model)
    else:
        one = None, "no sample type is stated"
        if a.session:
            import experiment_type
            import sample_type
            rec = sample_type.load(a.session)
            if rec and rec.get("stated"):
                one = panel_for(rec["stated"], model)
            etype = (experiment_type.load(a.session) or {}).get("type")
            if etype in NOT_WHOLE_TYPES and one[0] != MILK:
                one = None, ("the experiment type is "
                             + experiment_type.DEFAULTS[etype][0].split(" (")[0]
                             + ", not whole tissue")
    scope, why = _scope(a.fasta_meta or (os.path.join(a.session, "input", "search.fasta.meta.json")
                                         if a.session else None))
    if scope is False and one[0] in model["markers"]:
        one = None, f"the panels are mammalian tissues, and {why}"
    return {s: one for s in sample_names}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--report", help="a DIA-NN-format report.parquet")
    src.add_argument("--table", help="a wide table: gene, optional is_contaminant, sample columns")
    ap.add_argument("--session", help="the analysis session: its stated sample type and "
                                      "experiment type are read, and the record goes in its logs/")
    ap.add_argument("--tissue", help="the stated tissue for every sample, when the session "
                                     "records none: liver, skeletal muscle, heart, brain, plasma, "
                                     "serum or milk")
    ap.add_argument("--conditions", help="conditions.csv (default <session>/input/conditions.csv): "
                                         "the samples and their groups, and --tissue-column")
    ap.add_argument("--tissue-column", help="the conditions.csv column that states each "
                                            "sample's tissue")
    ap.add_argument("--fasta-meta", help="the search database's record, for the organism")
    ap.add_argument("--out", help=f"the staff-only record (default <session>/logs/{RECORD})")
    a = ap.parse_args(argv)
    if a.tissue_column and not a.conditions:
        ap.error("--tissue-column needs --conditions")

    import staff
    who, _, why_not = staff.core_staff()
    if not who:
        print(f"{TAG} This check is for Core staff in this release; it did not run ({why_not}).")
        return 0
    out = a.out or (os.path.join(a.session, "logs", RECORD) if a.session else None)
    if not out or not staff.is_staff_only(out):
        ap.error(f"give --session, or --out with a name ending in {staff.STAFF_SUFFIX}: the "
                 f"result is a staff-only record")
    try:
        model, lengths = load_model()
        if a.report:
            samples, quantity = read_report(a.report, model["milk"]["genes"])
        else:
            samples, quantity = read_table(a.table, model["milk"]["genes"]), "the table's values"
        if not samples.quant:
            raise ValueError("no sample has a quantity")
    except ImportError:
        print(f"{TAG} --report needs pyarrow; the check did not run.", file=sys.stderr)
        return 2
    except (OSError, ValueError, KeyError) as e:
        print(f"{TAG} could not read the input: {e}", file=sys.stderr)
        return 2
    names = sorted(samples.quant)
    conditions = a.conditions or (os.path.join(a.session, "input", "conditions.csv")
                                  if a.session else None)
    groups = None
    if conditions and os.path.isfile(conditions):
        from sample_quality import load_conditions
        groups = load_conditions(conditions, names) or None
    results = check(samples, hosts_for(names, a, model), model, lengths, groups)
    staff.append(out, {"event": "tissue_check", "at": staff.now(), "advisory": True,
                       "input": os.path.abspath(a.report or a.table), "quantity": quantity,
                       "panels_built": model.get("built"), "samples": results})
    print("\n".join(summary_lines(results)))
    print(f"  Record: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
