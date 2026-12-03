#!/usr/bin/env python3
"""spectronaut_report.py -- read a Spectronaut long-format report and write the precursor report the DE reads, declared as Spectronaut's.

    python3 spectronaut_report.py --report <Spectronaut report .tsv> --out <report.parquet>
                          [--setup <ExperimentSetupOverview .txt>] [--fasta <FASTA> ...] [--summary <file.json>]

Input: a Spectronaut "Normal" (long-format) report, one row per run and precursor (the BGS Factory
Report) or one row per run, precursor and fragment (a report with F.* columns; the first row of
each run and precursor is kept). Output: one row per run and precursor under the column names
limpa::readDIANN() and run_de.R read, plus Spectronaut's own columns that have no such name
(EG.PEP, FG.MS2RawQuantity, FG.XICDBID ...), under Spectronaut's names.

The output DECLARES what it is (parquet schema metadata delimp.quantity.*, run_search.py
QUANTITY_META): level "precursor", label "Spectronaut", what FG.Quantity is, and `columns`, the
map from each column written under a DIA-NN name to the Spectronaut column it holds, or to
"placeholder" when the report has no such column. Nothing downstream may describe these rows as
DIA-NN's: it reads the declaration.

What FG.Quantity is (MS level, cross-run normalisation, imputation) and Spectronaut's version are
read from the ExperimentSetupOverview file Spectronaut writes beside the report (--setup, else the
only *ExperimentSetupOverview*.txt in the report's folder); what that file does not say is written
as "not recorded", never assumed.

Rows left out, each counted in the declaration and the summary: decoys (EG.IsDecoy), imputed values
(EG.IsImputed: limpa models a missing value as missing, so a filled-in one must not reach it), and
rows without a positive FG.Quantity.

Exit 0 = written; exit 2 = refused (the reason on stderr): not a Spectronaut long-format report, a
column the DE needs is missing, or one run and precursor has two different values.
Needs pyarrow. Must run on Python 3.9.
"""
import argparse
import glob
import gzip
import json
import math
import os
import re
import sys

QUANTITY_META = "delimp.quantity."      # run_search.py QUANTITY_META (the one name of the declaration)
# Crossref-verified 2026-12-02 (doi in brackets)
CITATION = ("Spectronaut (Bruderer et al. 2015, Mol Cell Proteomics 14:1400-1410) "
            "[10.1074/mcp.M114.044305]")
NOT_RECORDED = "not recorded"

# DIA-NN-named column the DE reads <- the Spectronaut column with the same meaning.
# q-values keep their scope: Spectronaut, like DIA-NN, has run-wise and experiment-wide columns.
RENAME = [
    ("Run", "R.FileName"),
    ("Protein.Group", "PG.ProteinGroups"),
    ("Stripped.Sequence", "PEP.StrippedSequence"),
    ("Precursor.Charge", "FG.Charge"),
    ("Precursor.Normalised", "FG.Quantity"),
    ("RT", "EG.ApexRT"),
    ("Q.Value", "EG.Qvalue"),                         # run-wise precursor
    ("Global.Q.Value", "EG.GlobalPrecursorQvalue"),   # experiment-wide precursor
    ("Lib.Q.Value", "EG.LibraryQvalue"),              # library entry
    ("PG.Q.Value", "PG.QValue (Run-Wise)"),           # run-wise protein group
    ("Global.PG.Q.Value", "PG.Qvalue"),               # experiment-wide protein group
    ("Lib.PG.Q.Value", "PG.LibraryQvalue"),           # library entry, protein group
]
# Optional pairs, renamed to DIA-NN's names only when the report has both (a report schema made in Spectronaut's GUI and passed
# with -rs can add them; the BGS Factory Report has neither): the elution group's integration boundaries.
OPTIONAL_PAIRS = ((("RT.Start", "EG.StartRT"), ("RT.Stop", "EG.EndRT")),)
REQUIRED = ("R.FileName", "PG.ProteinGroups", "EG.ModifiedSequence", "FG.Charge", "FG.Quantity", "EG.Qvalue")
# diann_q_columns.FDR_REQUIRED: run_de.R stops without them, so one the report lacks is written
# as a 0.0 placeholder and declared as one (as the other adapters do).
PLACEHOLDER_OK = ("Lib.Q.Value", "Lib.PG.Q.Value")
Q_COLUMNS = ("Q.Value", "Global.Q.Value", "Lib.Q.Value", "PG.Q.Value", "Global.PG.Q.Value", "Lib.PG.Q.Value")
# Spectronaut's own columns, kept under their own names when the report has them.
OWN_NUMERIC = ("EG.PEP", "PG.PEP", "PG.PEP (Run-Wise)", "EG.Cscore", "FG.MS1Quantity", "FG.MS1RawQuantity",
               "FG.MS2Quantity", "FG.MS2RawQuantity", "PG.Quantity", "EG.RTPredicted", "FG.PrecMz",
               "EG.StartQuantRT", "EG.EndQuantRT")
OWN_TEXT = ("FG.XICDBID", "E.LFQMethod")
READ_TEXT = ("PG.ProteinAccessions", "PG.Genes", "PG.ProteinNames", "PEP.IsProteotypic", "EG.IsDecoy",
             "EG.IsImputed")
# FG.Quantity is the MS2 or the MS1 quantity; the same level's raw column is its non-normalised twin.
RAW_OF = (("FG.MS2Quantity", "FG.MS2RawQuantity"), ("FG.MS1Quantity", "FG.MS1RawQuantity"))
# The quantity limpa's own readSpectronaut() reads by default (limpa 1.4.0). Compared with FG.Quantity row by
# row, and the result declared, so the record says whether the two routes read the same numbers.
EG_TOTAL = "EG.TotalQuantity (Settings)"
# What Spectronaut's documentation says of PEP.IsProteotypic (kept as Proteotypic), for the protein screen's
# wording. Spectronaut 20 manual, read 2026-12-02: the report column is not defined there; the library filter
# "Proteotypicity" is, and a separate column, PEP.IsProteinGroupSpecific, says whether a peptide belongs to
# only one protein group.
PROTEOTYPIC = ("Spectronaut's manual does not define the report column PEP.IsProteotypic; its library filters call "
               "a peptide proteotypic when it has \"a unique protein mapping (matched to a single FASTA entry from "
               "the sequence database)\" (Spectronaut 20 manual)")
# Settings read from the ExperimentSetupOverview (its "<name>:<tab><value>" lines).
SETUP_KEYS = ("Quantity MS Level", "Cross-Run Normalization", "Normalization Strategy", "Imputation Strategy",
              "Precursor Qvalue Cutoff", "Precursor Qvalue Cutoff (Experiment)",
              "Protein Qvalue Cutoff (Experiment)", "Protein Qvalue Cutoff (Run)")


class Refused(Exception):
    """The report cannot be converted safely; main() prints the message and exits 2."""


def read_setup(path):
    """{setting: value} for SETUP_KEYS, and "version", from an ExperimentSetupOverview file.

    A setting the file names more than once with different values is left out (which one applies is
    not recorded). The version is the one Spectronaut logs as running, not the raw-file converter's.
    """
    seen, version = {}, None
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            m = re.search(r"Current running version:\s*(\S+)", line)
            if m and version is None:
                version = m.group(1)
            if ":\t" not in line:
                continue
            key, val = line.split(":\t", 1)
            key = re.sub(r"^[\s│├└─]+", "", key).strip()
            if key in SETUP_KEYS:
                seen.setdefault(key, set()).add(val.strip())
    out = {k: next(iter(v)) for k, v in seen.items() if len(v) == 1}
    if version:
        out["version"] = version
    return out


def find_setup(report):
    """The only *ExperimentSetupOverview*.txt beside the report, else None."""
    hits = sorted(glob.glob(os.path.join(glob.escape(os.path.dirname(os.path.abspath(report))),
                                         "*ExperimentSetupOverview*.txt")))
    return hits[0] if len(hits) == 1 else None


def gene_map(fastas):
    """{accession: gene} from UniProt-style FASTA headers (>db|ACC|NAME ... GN=GENE), plain or .gz."""
    out = {}
    for path in fastas:
        op = gzip.open if str(path).endswith(".gz") else open
        with op(path, "rt", errors="replace") as fh:
            for line in fh:
                if line.startswith(">"):
                    parts = line[1:].split("|", 2)
                    m = re.search(r"\bGN=(\S+)", parts[2]) if len(parts) == 3 else None
                    if m:
                        out[parts[1]] = m.group(1)
    return out


def _num(x):
    """A Spectronaut cell as a float: None for an empty cell, "Filtered", "NaN" or text."""
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _true(x):
    return str(x).strip().lower() == "true"


def describe_quantity(setup, version, source):
    """What FG.Quantity is, from Spectronaut's own settings record (`setup`: read_setup(), or {})."""
    level = setup.get("Quantity MS Level")
    norm = setup.get("Cross-Run Normalization")
    if norm is None:
        norm_txt = "whether Spectronaut normalised it across runs is " + NOT_RECORDED
    elif _true(norm):
        norm_txt = "with Spectronaut's cross-run normalisation (strategy: %s)" % setup.get(
            "Normalization Strategy", NOT_RECORDED)
    else:
        norm_txt = "without cross-run normalisation by Spectronaut"
    imp = setup.get("Imputation Strategy")
    imp_txt = "imputation: %s" % (imp if imp is not None else NOT_RECORDED)
    return ("Spectronaut %s precursor quantity FG.Quantity (MS level: %s; %s; %s) from %s"
            % (version or "(version %s)" % NOT_RECORDED, level or NOT_RECORDED, norm_txt, imp_txt,
               os.path.basename(source)))


def convert(report, out, setup_path=None, fastas=(), block_size=64 << 20):
    """Write `out` from `report`; -> the summary (also what the declaration is built from)."""
    import pyarrow as pa
    import pyarrow.csv as pacsv
    import pyarrow.parquet as pq

    with (gzip.open if report.endswith(".gz") else open)(report, "rt", encoding="utf-8-sig", errors="replace") as fh:
        header = [c.strip() for c in fh.readline().rstrip("\r\n").split("\t")]
    missing = [c for c in REQUIRED if c not in header]
    if missing:
        raise Refused("%s is not a Spectronaut long-format report this reader can use: it has no %s column%s "
                      "(a Normal report with run, protein group, precursor and quantity columns is needed)"
                      % (report, ", ".join(missing), "" if len(missing) == 1 else "s"))
    have = set(header)
    fragment_level = any(c.startswith("F.") for c in header)

    columns = {}                 # DIA-NN-named column -> what it holds (the declaration's `columns`)
    for new, old in RENAME:
        if old in have:
            columns[new] = old
        elif new in PLACEHOLDER_OK:
            columns[new] = "placeholder (0.0): the report has no %s" % old
    optional = [p for pair in OPTIONAL_PAIRS if all(old in have for _, old in pair) for p in pair]
    for new, old in optional:
        columns[new] = old
    columns["Precursor.Id"] = "EG.ModifiedSequence (without its _ ends) + FG.Charge"
    columns["Modified.Sequence"] = "EG.ModifiedSequence (without its _ ends)"
    columns["Protein.Ids"] = "PG.ProteinAccessions" if "PG.ProteinAccessions" in have else "PG.ProteinGroups"
    if "PEP.IsProteotypic" in have:
        columns["Proteotypic"] = "PEP.IsProteotypic (True = 1)"
    gmap = gene_map(fastas)
    columns["Genes"] = ("PG.Genes" if "PG.Genes" in have else
                        "GN= of each accession's FASTA header (%s)" % ", ".join(os.path.basename(f) for f in fastas)
                        if fastas else "empty: the report has no PG.Genes and no FASTA was given")
    columns["Protein.Names"] = ("PG.ProteinNames" if "PG.ProteinNames" in have
                                else "empty: the report has no PG.ProteinNames")

    wanted = [c for c in dict.fromkeys(list(REQUIRED) + [old for _, old in RENAME + optional] + list(OWN_NUMERIC)
                                       + list(OWN_TEXT) + list(READ_TEXT) + [EG_TOTAL]) if c in have]
    reader = pacsv.open_csv(
        report, read_options=pacsv.ReadOptions(block_size=block_size),
        parse_options=pacsv.ParseOptions(delimiter="\t", quote_char=False),
        convert_options=pacsv.ConvertOptions(include_columns=wanted, strings_can_be_null=False,
                                             column_types={c: pa.string() for c in wanted}))

    rows = {k: [] for k in ["Run", "Protein.Group", "Protein.Ids", "Protein.Names", "Genes", "Proteotypic",
                            "Stripped.Sequence", "Modified.Sequence", "Precursor.Id", "Precursor.Charge",
                            "Precursor.Normalised", "RT"] + [new for new, _ in optional] + list(Q_COLUMNS)
            + [c for c in OWN_NUMERIC + OWN_TEXT if c in have]}
    seen = {}                    # (run, precursor id) -> (protein group, FG.Quantity as text) of the kept row
    n = {"input_rows": 0, "removed_decoy": 0, "removed_imputed": 0, "removed_no_positive_quantity": 0,
         "repeated_rows_of_a_kept_precursor": 0}
    q_missing = {q: 0 for q in Q_COLUMNS if columns.get(q) in have}
    raw_same = {norm: (0, True) for norm, raw in RAW_OF if norm in have and raw in have}
    eg_differs = 0 if EG_TOTAL in have else None
    gene_cache = {}

    def genes_of(accs):
        if accs not in gene_cache:
            gene_cache[accs] = ";".join(dict.fromkeys(g for g in (gmap.get(a.strip()) for a in accs.split(";")) if g))
        return gene_cache[accs]

    for batch in reader:
        d = {c: batch.column(c).to_pylist() for c in batch.schema.names}
        for i in range(batch.num_rows):
            n["input_rows"] += 1
            run = d["R.FileName"][i]
            mod = d["EG.ModifiedSequence"][i].strip("_")
            charge = d["FG.Charge"][i].strip()
            pid = mod + charge
            pg = d["PG.ProteinGroups"][i]
            qty_txt = d["FG.Quantity"][i]
            key = (run, pid)
            if key in seen:                       # a fragment-level report repeats the precursor's cells
                if seen[key] != (pg, qty_txt):
                    raise Refused("%s gives run %s, precursor %s twice with different protein groups or "
                                  "FG.Quantity values (%s / %s and %s / %s): one value per run and precursor "
                                  "is needed" % (report, run, pid, seen[key][0], seen[key][1], pg, qty_txt))
                n["repeated_rows_of_a_kept_precursor"] += 1
                continue
            seen[key] = (pg, qty_txt)
            if "EG.IsDecoy" in d and _true(d["EG.IsDecoy"][i]):
                n["removed_decoy"] += 1
                continue
            if "EG.IsImputed" in d and _true(d["EG.IsImputed"][i]):
                n["removed_imputed"] += 1
                continue
            qty = _num(qty_txt)
            if qty is None or not qty > 0:
                n["removed_no_positive_quantity"] += 1
                continue
            accs = d["PG.ProteinAccessions"][i] if "PG.ProteinAccessions" in d else pg
            rows["Run"].append(run)
            rows["Protein.Group"].append(pg)
            rows["Protein.Ids"].append(accs)
            rows["Protein.Names"].append(d["PG.ProteinNames"][i] if "PG.ProteinNames" in d else "")
            rows["Genes"].append(d["PG.Genes"][i] if "PG.Genes" in d else genes_of(accs) if gmap else "")
            rows["Proteotypic"].append(int(_true(d["PEP.IsProteotypic"][i])) if "PEP.IsProteotypic" in d else None)
            rows["Stripped.Sequence"].append(d["PEP.StrippedSequence"][i] if "PEP.StrippedSequence" in d else None)
            rows["Modified.Sequence"].append(mod)
            rows["Precursor.Id"].append(pid)
            rows["Precursor.Charge"].append(int(float(charge)) if _num(charge) is not None else None)
            rows["Precursor.Normalised"].append(qty)
            rows["RT"].append(_num(d["EG.ApexRT"][i]) if "EG.ApexRT" in d else None)
            for new, old in optional:
                rows[new].append(_num(d[old][i]))
            for q in Q_COLUMNS:
                src = columns.get(q)
                if src in d:
                    v = _num(d[src][i])
                    q_missing[q] += v is None
                    rows[q].append(v)
                else:
                    rows[q].append(0.0 if q in PLACEHOLDER_OK else None)
            for c in OWN_NUMERIC:
                if c in d:
                    rows[c].append(_num(d[c][i]))
            for c in OWN_TEXT:
                if c in d:
                    rows[c].append(d[c][i])
            if eg_differs is not None:
                v = _num(d[EG_TOTAL][i])
                eg_differs += not (v is not None and math.isclose(v, qty, rel_tol=1e-9))
            for norm in raw_same:
                v = _num(d[norm][i])
                cnt, same = raw_same[norm]
                raw_same[norm] = (cnt + 1, same and v is not None and math.isclose(v, qty, rel_tol=1e-9))

    if not rows["Run"]:
        raise Refused("%s has no row with a positive FG.Quantity that is not a decoy or imputed" % report)
    # Precursor.Quantity (the non-normalised value) only when the report shows which raw column is
    # FG.Quantity's twin: FG.Quantity equals FG.MS2Quantity (or FG.MS1Quantity) on every kept row.
    level_seen = [norm for norm, (cnt, same) in raw_same.items() if cnt and same]
    if len(level_seen) == 1:
        raw_col = dict(RAW_OF)[level_seen[0]]
        rows["Precursor.Quantity"] = list(rows[raw_col])
        columns["Precursor.Quantity"] = "%s (FG.Quantity equals %s on every row)" % (raw_col, level_seen[0])
    for q in [q for q in Q_COLUMNS if q not in columns]:
        del rows[q]                                # an optional q-column the report lacks is not written
    for c in ("Proteotypic", "Stripped.Sequence", "RT"):
        if all(v is None for v in rows[c]):
            del rows[c]

    setup_path = setup_path or find_setup(report)
    setup = read_setup(setup_path) if setup_path else {}
    version = setup.get("version")
    lfq = sorted(set(rows.get("E.LFQMethod", [])))
    removed = {k: v for k, v in n.items() if k.startswith("removed_")}
    placeholders = [q for q in Q_COLUMNS if str(columns.get(q, "")).startswith("placeholder")]
    cut = ", ".join("%s %s" % (k, setup[k]) for k in SETUP_KEYS if "Cutoff" in k and k in setup)
    declared = {
        "level": "precursor", "label": "Spectronaut", "engine": "spectronaut",
        "version": version or NOT_RECORDED,
        "value": describe_quantity(setup, version, report),
        "identification": ("Spectronaut's own identification cutoffs, from its analysis settings (%s): in Spectronaut, "
                           "only the precursors and protein groups that pass them count as identified and go on to "
                           "its later steps (Spectronaut manual, identification settings)" % cut if cut
                           else "Spectronaut's own identification cutoffs are " + NOT_RECORDED),
        "q_columns": ("Spectronaut's q-values under the DE's column names (see columns)"
                      + ("; %s %s 0.0 placeholder%s, so the DE's filter on %s keeps every row"
                         % (" and ".join(placeholders), "is a" if len(placeholders) == 1 else "are",
                            "" if len(placeholders) == 1 else "s", "it" if len(placeholders) == 1 else "them")
                         if placeholders else "")),
        "columns": json.dumps(columns, sort_keys=True),
        "proteotypic": PROTEOTYPIC if "Proteotypic" in rows else None,
        "rows_removed": json.dumps(removed, sort_keys=True),
        "row_level": "fragment (first row of each run and precursor kept)" if fragment_level else "precursor",
        "protein_quantity": ("PG.Quantity is Spectronaut's own protein quantity (E.LFQMethod: %s), kept as reported"
                             % ", ".join(lfq) if "PG.Quantity" in rows and lfq else None),
        "limpa_default_quantity": (
            "the report has no %s, the column limpa's readSpectronaut() reads by default" % EG_TOTAL
            if eg_differs is None else
            "FG.Quantity equals %s, the column limpa's readSpectronaut() reads by default, on every row kept"
            % EG_TOTAL if eg_differs == 0 else
            "FG.Quantity differs from %s, the column limpa's readSpectronaut() reads by default, on %d of %d rows kept"
            % (EG_TOTAL, eg_differs, len(rows["Run"]))),
        "setup": json.dumps({k: v for k, v in setup.items()}, sort_keys=True) if setup else None,
        "setup_file": os.path.basename(setup_path) if setup_path else NOT_RECORDED,
        "source": os.path.basename(report),
        "citation": CITATION,
    }
    tbl = pa.table(rows).replace_schema_metadata(
        {QUANTITY_META + k: str(v) for k, v in declared.items() if v is not None})
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    tmp = out + ".tmp"
    pq.write_table(tbl, tmp)
    os.replace(tmp, out)
    summary = dict(n, output_rows=len(rows["Run"]), runs=len(set(rows["Run"])),
                   precursors=len(set(rows["Precursor.Id"])), protein_groups=len(set(rows["Protein.Group"])),
                   q_values_not_numeric={columns[q]: c for q, c in q_missing.items() if c},
                   fragment_level=fragment_level, columns=columns,
                   declared={k: v for k, v in declared.items() if v is not None and k not in ("columns", "rows_removed")})
    return summary


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0].split(" -- ", 1)[1])
    ap.add_argument("--report", required=True, help="Spectronaut long-format (Normal) report, .tsv or .tsv.gz")
    ap.add_argument("--out", required=True, help="the report.parquet to write")
    ap.add_argument("--setup", help="Spectronaut's ExperimentSetupOverview .txt (default: the only one beside the report)")
    ap.add_argument("--fasta", action="append", default=[], help="FASTA for gene names when the report has no PG.Genes")
    ap.add_argument("--summary", help="also write the conversion summary (JSON) here")
    a = ap.parse_args(argv)
    try:
        for f in [a.report] + ([a.setup] if a.setup else []) + a.fasta:
            if not os.path.isfile(f):
                raise Refused("%s does not exist" % f)
        s = convert(a.report, a.out, a.setup, a.fasta)
    except Refused as e:
        print("spectronaut_report: " + str(e), file=sys.stderr)
        return 2
    text = json.dumps(s, indent=2, sort_keys=True)
    if a.summary:
        with open(a.summary, "w") as fh:
            fh.write(text + "\n")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
