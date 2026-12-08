#!/usr/bin/env python3
"""
compare_searches.py  --  Compare two or more SEARCHES of the same raw files, at the
search level: what each engine identified and how well it quantified it.

This is the missing half of the comparison story. compare_analyses.R compares finished
DE tables (which proteins changed); this compares the searches that fed them (which
proteins were seen at all, in how many runs, how consistently). Use it for a tool
bake-off -- e.g. DIA-NN library-free vs FragPipe/diaTracer on the same .d files.

Input is the DE contract every engine in this skill already produces: a DIA-NN-shaped
report.parquet with Run, Protein.Group, PG.MaxLFQ (+ q-value columns when available).

Reports, per search and per pair:
  - protein groups and runs identified
  - per-run protein counts (depth, and how even it is across runs)
  - data completeness: how many proteins are identified (or, without per-run identifications,
    quantified) in every run. A report with an Identified.In.Run column (the Sage and FragPipe
    adapters write one) is counted from it: a quantity traced or transferred from another run
    (MS1 tracing, match-between-runs) is not a detection. The basis each search's counts used is
    printed
  - quantitative precision: CV of each protein across runs (replicate-level only --
    with no group labels a low CV means reproducible measurement, not no biology)
  - overlap between searches (shared / unique protein groups, Jaccard), on each group's
    accession (protein_ids.normalize_protein_id): DIA-NN's "P12345;Q67890", FragPipe's
    "P12345" and Sage's "sp|P12345|ALBU_HUMAN" are all P12345
  - agreement on shared proteins: Pearson/Spearman of log2 intensity, per run

Usage:
  python3 compare_searches.py --out ./search_comparison \\
    --search "DIA-NN:/path/a/report.parquet" \\
    --search "diaTracer:/path/b/report.parquet" [--q 0.01]
"""
import argparse, json, math, os, statistics, sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
# ONE definition of the q-value columns, shared with run_search.py and (mirrored)
# the R scripts -- see diann_q_columns.py. SKILL_OPEN_DEFECTS #2.
from diann_q_columns import PROTEIN_Q_PREFERENCE
# ONE reading of a protein identifier, shared with run_search.py's FragPipe adapter.
from protein_ids import normalize_protein_id, IDENTIFIED_IN_RUN
# the columns only DIA-NN writes (readapt_report.py): how a report is told to have run-level rows
from readapt_report import DIANN_ONLY_COLUMNS, MIN_DIANN_COLUMNS


QUANTITY_META = "delimp.quantity."      # run_search.py QUANTITY_META (the one name of the declaration)
PEPTIDE_LABEL = "Highest-peptide intensity"   # build_maxlfq.R maxlfq_descriptor(), level "peptide"
QUANTITY_WARNING = (
    "{label}'s report declares its quantity at peptide level ({what}): its rows were collapsed "
    "to the highest peptide per protein and run. Its CV and its intensity agreement (Pearson, "
    "Spearman) with {others} are NOT comparable with protein-level (MaxLFQ-type) quantities; "
    "compare identification counts, not CV or intensity.")


# What a search's per-run protein counts rest on. Read from the report (its Identified.In.Run
# column, its DIA-NN-only columns), never from the engine's name.
BASIS_IDENTIFIED = "identified"
BASIS_RUN_LEVEL = "run_level_rows"
BASIS_QUANTITY = "quantity"
BASIS_TEXT = {
    BASIS_IDENTIFIED: ("identified in the run: a protein counts in a run only where the engine's "
                       "own PSM table identified it there (the report's " + IDENTIFIED_IN_RUN +
                       " column)"),
    BASIS_RUN_LEVEL: ("the report's rows: each row of a DIA-NN report is a run-level identification "
                      "that passed the run-level q-value filter"),
    BASIS_QUANTITY: ("quantity > 0, which can include values traced or transferred from other "
                     "runs (MS1 tracing, match-between-runs); this report has no per-run "
                     "identification column"),
}


def count_basis(has_flag, column_names):
    """Which basis a report's per-run counts have: BASIS_IDENTIFIED when it carries the
    per-run identification flag; BASIS_RUN_LEVEL when it carries at least MIN_DIANN_COLUMNS of the
    columns only DIA-NN writes; else BASIS_QUANTITY."""
    if has_flag:
        return BASIS_IDENTIFIED
    names = set(column_names)
    if len([c for c in DIANN_ONLY_COLUMNS if c in names]) >= MIN_DIANN_COLUMNS:
        return BASIS_RUN_LEVEL
    return BASIS_QUANTITY


def _truthy(v):
    return v is True or str(v).strip().lower() in ("true", "1", "yes", "t")


def declared_quantity(schema_metadata):
    """The quantity a report declares for itself ({key: value}, from the parquet schema metadata
    delimp.quantity.*), or {} when it declares nothing (DIA-NN's own report; a TSV)."""
    out = {}
    for k, v in (schema_metadata or {}).items():
        k = k.decode() if isinstance(k, bytes) else str(k)
        if k.startswith(QUANTITY_META):
            out[k[len(QUANTITY_META):]] = v.decode() if isinstance(v, bytes) else str(v)
    return out


def quantity_label(declared):
    """What the declared quantity is, in words, from the declaration alone (never from the
    engine's name). None when the report declares no level."""
    level = declared.get("level")
    if level == "peptide":
        return PEPTIDE_LABEL
    if level == "protein":
        return declared.get("value") or "Protein-level intensity"
    return None


def read_report(path, q_cut):
    """Read a DIA-NN-shaped report into {run: {accession: intensity}}, plus the q-value basis,
    the rows the q filter dropped, the rows whose accession another group of the same run
    already had, those accessions, the quantity the report declares (a dict, {} if none) and
    the number of peptide rows collapsed, the identifications {run: {accession}} (None when the
    report has no Identified.In.Run column) and the basis of the per-run counts (count_basis).

    A report that declares level "peptide" has one row per peptide and run: its rows are
    collapsed to the highest per (accession, run) on purpose, counted in the last value, and
    NOT reported as overlapping groups.

    Each protein group is keyed on its accession (normalize_protein_id), so engines that
    spell the same protein differently still meet. Two groups of one run that read as the same
    accession (P12345 and P12345-2) keep the larger intensity, and the row is counted.

    Filters on the GLOBAL q-value when the column exists. Run-level Q.Value is not
    comparable across tools -- the global one is the defensible cross-tool cutoff --
    so prefer Global.Q.Value / Lib.PG.Q.Value and fall back only when absent.
    """
    if not os.path.exists(path):
        sys.exit(f"No such report: {path}")

    # The FragPipe/diaTracer route emits report.TSV, not parquet — FragPipe 24 bundles
    # DIA-NN 1.8.2 beta 8, which has no parquet writer. Assuming parquet made this tool
    # unable to read the very output it exists to compare against. Accept either.
    declared = {}
    is_tsv = path.lower().endswith((".tsv", ".txt", ".csv"))
    if is_tsv:
        import csv as _csv
        delim = "," if path.lower().endswith(".csv") else "\t"
        with open(path, newline="") as fh:
            rdr = _csv.DictReader(fh, delimiter=delim)
            names = rdr.fieldnames or []
            rows = list(rdr)
        cols = {c.lower(): c for c in names}
    else:
        try:
            import pyarrow.parquet as pq
        except ImportError:
            sys.exit("pyarrow is required for parquet reports. It ships with the skill's conda env (setup.sh).")
        tbl = pq.read_table(path)
        cols = {c.lower(): c for c in tbl.column_names}
        declared = declared_quantity(tbl.schema.metadata)

    def col(*names):
        for n in names:
            if n.lower() in cols:
                return cols[n.lower()]
        return None

    c_run, c_pg = col("Run"), col("Protein.Group")
    c_id = col(IDENTIFIED_IN_RUN)
    c_int = col("PG.MaxLFQ", "PG.Quantity", "Intensity")
    if not all([c_run, c_pg, c_int]):
        sys.exit(f"{path} is not a DE-contract report (need Run, Protein.Group, PG.MaxLFQ).")
    # Preference order, NOT a filter set: the first available column wins.
    c_q = col(*PROTEIN_Q_PREFERENCE)
    q_basis = c_q or "(none — no q-value column, nothing filtered)"

    if is_tsv:
        runs = [r.get(c_run) for r in rows]
        pgs = [r.get(c_pg) for r in rows]
        ints = [r.get(c_int) for r in rows]
        qs = [r.get(c_q) for r in rows] if c_q else [0.0] * len(rows)
        flags = [_truthy(r.get(c_id)) for r in rows] if c_id else [False] * len(rows)
    else:
        runs = tbl.column(c_run).to_pylist()
        pgs = tbl.column(c_pg).to_pylist()
        ints = tbl.column(c_int).to_pylist()
        qs = tbl.column(c_q).to_pylist() if c_q else [0.0] * len(runs)
        flags = ([_truthy(f) for f in tbl.column(c_id).to_pylist()] if c_id
                 else [False] * len(runs))

    peptide = declared.get("level") == "peptide"
    data, dropped, merged, collided, collapsed = defaultdict(dict), 0, 0, set(), 0
    identified = defaultdict(set) if c_id else None
    for run, pg, val, q, flag in zip(runs, pgs, ints, qs, flags):
        try:
            q = float(q)
        except (TypeError, ValueError):
            q = 0.0
        if q > q_cut:
            dropped += 1
            continue
        if identified is not None:
            acc_id = normalize_protein_id(pg)
            identified[str(run)]            # a run with rows and nothing identified still counts
            if flag and acc_id:
                identified[str(run)].add(acc_id)
        try:
            v = float(val)
        except (TypeError, ValueError):
            continue
        acc = normalize_protein_id(pg)
        if v > 0 and acc:
            row = data[str(run)]
            if acc in row:
                if peptide:
                    collapsed += 1          # another peptide of the same protein and run
                else:
                    merged += 1
                    collided.add(acc)
                v = max(v, row[acc])
            row[acc] = v
    basis = count_basis(c_id is not None, cols.values())
    return (data, q_basis, dropped, merged, sorted(collided), declared, collapsed,
            None if identified is None else dict(identified), basis)


def cv_percent(values):
    if len(values) < 2:
        return None
    m = statistics.mean(values)
    if m <= 0:
        return None
    return 100.0 * statistics.stdev(values) / m


def pearson(xs, ys):
    n = len(xs)
    if n < 3:
        return None
    mx, my = statistics.mean(xs), statistics.mean(ys)
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    dx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    dy = math.sqrt(sum((y - my) ** 2 for y in ys))
    return num / (dx * dy) if dx and dy else None


def spearman(xs, ys):
    def rank(v):
        order = sorted(range(len(v)), key=lambda i: v[i])
        r = [0.0] * len(v)
        i = 0
        while i < len(order):                      # average ties
            j = i
            while j + 1 < len(order) and v[order[j + 1]] == v[order[i]]:
                j += 1
            avg = (i + j) / 2.0 + 1
            for k in range(i, j + 1):
                r[order[k]] = avg
            i = j + 1
        return r
    return pearson(rank(xs), rank(ys))


def summarize(label, data, identified=None):
    """One search's numbers. Proteins are COUNTED from `identified` ({run: {accession}}) when the
    report has one, else from the quantities in `data` ({run: {accession: intensity}}). The CV is
    always on the quantities, wherever they came from."""
    runs = sorted(data)
    quantified = set()
    for r in runs:
        quantified |= set(data[r])
    present = data if identified is None else {r: identified.get(r, set()) for r in runs}
    all_pgs = set()
    for r in runs:
        all_pgs |= set(present[r])
    per_run = {r: len(present[r]) for r in runs}
    complete = sum(1 for p in all_pgs if all(p in present[r] for r in runs))
    cvs = []
    for p in quantified:
        vals = [data[r][p] for r in runs if p in data[r]]
        c = cv_percent(vals)
        if c is not None:
            cvs.append(c)
    counts = list(per_run.values())
    return {
        "label": label,
        "runs": len(runs),
        "protein_groups": len(all_pgs),
        "per_run_min": min(counts) if counts else 0,
        "per_run_median": int(statistics.median(counts)) if counts else 0,
        "per_run_max": max(counts) if counts else 0,
        "complete_in_all_runs": complete,
        "completeness_pct": round(100.0 * complete / len(all_pgs), 1) if all_pgs else 0.0,
        "median_cv_pct": round(statistics.median(cvs), 1) if cvs else None,
        "per_run_counts": per_run,
        "quantified_protein_groups": len(quantified),
        "_pgs": all_pgs,
    }


def compare_pair(a, b, data_a, data_b):
    pa, pb = a["_pgs"], b["_pgs"]
    shared = pa & pb
    union = pa | pb
    # Agreement on shared proteins, per shared run, on log2 intensity.
    per_run = {}
    for run in sorted(set(data_a) & set(data_b)):
        xs, ys = [], []
        for p in shared:
            va, vb = data_a[run].get(p), data_b[run].get(p)
            if va and vb:
                xs.append(math.log2(va))
                ys.append(math.log2(vb))
        if len(xs) >= 3:
            per_run[run] = {"n": len(xs),
                            "pearson": round(pearson(xs, ys), 4),
                            "spearman": round(spearman(xs, ys), 4)}
    rs = [v["pearson"] for v in per_run.values()]
    return {
        "pair": f"{a['label']} vs {b['label']}",
        "shared": len(shared),
        f"only_{a['label']}": len(pa - pb),
        f"only_{b['label']}": len(pb - pa),
        "jaccard": round(len(shared) / len(union), 4) if union else 0.0,
        "runs_compared": len(per_run),
        "median_pearson_log2": round(statistics.median(rs), 4) if rs else None,
        "per_run": per_run,
        "_shared": shared, "_only_a": pa - pb, "_only_b": pb - pa,
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--search", action="append", default=[], metavar="LABEL:PATH",
                    help='repeat: --search "DIA-NN:/path/report.parquet"')
    ap.add_argument("--out", default="search_comparison")
    ap.add_argument("--q", type=float, default=0.01, help="q-value cutoff (default 0.01)")
    a = ap.parse_args()
    if len(a.search) < 2:
        sys.exit('Need >= 2 --search "Label:/path/report.parquet" arguments.')
    os.makedirs(a.out, exist_ok=True)

    loaded, summaries = [], []
    for spec in a.search:
        if ":" not in spec:
            sys.exit(f'--search must be "Label:/path", got: {spec}')
        label, path = spec.split(":", 1)
        (data, q_basis, dropped, merged, collided, declared, collapsed, identified,
         basis) = read_report(path.strip(), a.q)
        if not data:
            sys.exit(f"{label}: no rows survived the q <= {a.q} filter ({path}).")
        s = summarize(label.strip(), data, identified)
        s["count_basis"], s["count_basis_text"] = basis, BASIS_TEXT[basis]
        s["q_basis"], s["rows_dropped_by_q"], s["path"] = q_basis, dropped, path.strip()
        s["rows_sharing_an_accession"] = merged
        s["accessions_shared_by_groups"] = collided      # which, so they can be checked
        s["quantity_level"] = declared.get("level")          # None: the report declares nothing
        s["quantity_label"] = quantity_label(declared)
        s["peptide_rows_collapsed"] = collapsed
        loaded.append(data)
        summaries.append(s)

    # A peptide-level report (one value per peptide and run, collapsed above to the highest per
    # protein and run) is not the same quantity as a protein-level one: its CV and its intensity
    # agreement with the others are not comparable. Read from the declaration, not the engine.
    for s in summaries:
        others = [o for o in summaries if o is not s and o["quantity_level"] != "peptide"]
        s["quantity_warning"] = (
            QUANTITY_WARNING.format(label=s["label"], what=s["quantity_label"],
                                    others=", ".join(o["label"] for o in others))
            if s["quantity_level"] == "peptide" and others else None)

    pairs = []
    for i in range(len(summaries)):
        for j in range(i + 1, len(summaries)):
            pr = compare_pair(summaries[i], summaries[j], loaded[i], loaded[j])
            # one side peptide-level, the other not: the intensities are different quantities
            pr["intensity_comparable"] = ((summaries[i]["quantity_level"] == "peptide")
                                          == (summaries[j]["quantity_level"] == "peptide"))
            pairs.append(pr)

    # ---- CSVs -----------------------------------------------------------------
    import csv
    with open(os.path.join(a.out, "search_summary.csv"), "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["search", "runs", "protein_groups", "per_run_min", "per_run_median",
                    "per_run_max", "complete_in_all_runs", "completeness_pct",
                    "median_cv_pct", "q_basis", "rows_dropped_by_q", "count_basis"])
        for s in summaries:
            w.writerow([s["label"], s["runs"], s["protein_groups"], s["per_run_min"],
                        s["per_run_median"], s["per_run_max"], s["complete_in_all_runs"],
                        s["completeness_pct"], s["median_cv_pct"], s["q_basis"],
                        s["rows_dropped_by_q"], s["count_basis"]])
    for p in pairs:
        tag = p["pair"].replace(" ", "_").replace("/", "-")
        with open(os.path.join(a.out, f"unique_{tag}.csv"), "w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["protein_group", "found_only_in"])
            la, lb = p["pair"].split(" vs ")
            for pg in sorted(p["_only_a"]):
                w.writerow([pg, la])
            for pg in sorted(p["_only_b"]):
                w.writerow([pg, lb])

    # ---- markdown -------------------------------------------------------------
    md = ["# Search comparison", "",
          f"Same raw files, {len(summaries)} searches, q &le; {a.q}.", "",
          "## What each search found", "",
          "| Search | Runs | Protein groups | Per-run (min/median/max) | In every run | Median CV |",
          "|---|---|---|---|---|---|"]
    for s in summaries:
        cv = f"{s['median_cv_pct']}%" if s["median_cv_pct"] is not None else "n/a"
        md.append(f"| {s['label']} | {s['runs']} | {s['protein_groups']} | "
                  f"{s['per_run_min']} / {s['per_run_median']} / {s['per_run_max']} | "
                  f"{s['complete_in_all_runs']} ({s['completeness_pct']}%) | {cv} |")
    md += ["",
           "Depth alone does not decide which search is better: a search can identify more "
           "proteins while quantifying them less reproducibly, or find them in fewer runs. "
           "Read the three columns together — protein groups, how many survive in *every* "
           "run, and the CV.", ""]
    for s in summaries:
        acc = s["accessions_shared_by_groups"]
        same = (f" {s['rows_sharing_an_accession']} rows named an accession another group of "
                "the same run also had (isoforms, overlapping groups); the larger intensity was "
                f"kept ({', '.join(acc[:10])}{', ...' if len(acc) > 10 else ''})."
                if s["rows_sharing_an_accession"] else "")
        qty = ""
        if s["quantity_label"]:
            qty = f" Quantity (from the report's own declaration): {s['quantity_label']}."
        if s["peptide_rows_collapsed"]:
            qty += (f" {s['peptide_rows_collapsed']} peptide rows were collapsed to the highest "
                    "per protein and run.")
        md.append(f"- **{s['label']}** — q filtered on `{s['q_basis']}`, "
                  f"{s['rows_dropped_by_q']} rows dropped.{same}{qty} "
                  f"Counts (proteins per run, in every run, overlap) rest on: "
                  f"{s['count_basis_text']}. CV and intensity agreement use the quantities. "
                  f"`{s['path']}`")
        if s["count_basis"] == BASIS_IDENTIFIED and \
                s["quantified_protein_groups"] != s["protein_groups"]:
            md.append(f"  - {s['label']}: {s['quantified_protein_groups']} protein groups have a "
                      f"quantity in at least one run, {s['protein_groups']} were identified in at "
                      "least one run; the difference is quantity traced or transferred from other "
                      "runs.")
    if len({s["count_basis"] for s in summaries}) > 1:
        md += ["", "> **Counts are not like for like.** These searches' per-run counts rest on "
               "different bases (listed above): a count of quantities includes values traced or "
               "transferred from other runs, a count of identifications does not. Compare "
               "depth and completeness only between searches counted the same way, or "
               "re-adapt the report that has no identification column "
               "(`readapt_report.py run --add-identified-column`)."]
    for s in summaries:
        if s["quantity_warning"]:
            md += ["", f"> **Warning: quantities are not comparable.** {s['quantity_warning']}"]
    md += ["", "## How the searches agree", ""]
    for p in pairs:
        la, lb = p["pair"].split(" vs ")
        md += [f"### {p['pair']}", "",
               f"- Shared protein groups: **{p['shared']}** (Jaccard {p['jaccard']})",
               f"- Only {la}: {p[f'only_{la}']}  ·  Only {lb}: {p[f'only_{lb}']}"]
        if not p["intensity_comparable"]:
            md.append("- **Not comparable:** the two searches quantify at different levels "
                      "(peptide vs protein), so the Pearson below compares different quantities.")
        if p["median_pearson_log2"] is not None:
            md.append(f"- Agreement on shared proteins, log2 intensity: median Pearson "
                      f"**{p['median_pearson_log2']}** across {p['runs_compared']} runs")
        else:
            md.append("- Not enough shared proteins in shared runs to correlate intensities.")
        md += ["", "Proteins found by only one search are the interesting ones — they are "
               "where the two approaches genuinely differ. They are listed in "
               f"`unique_{p['pair'].replace(' ', '_')}.csv`.", ""]
    md += ["## Caveats", "",
           "- CV here is computed across **all runs**, with no knowledge of experimental "
           "groups. If the runs span real conditions, a high CV may be biology rather than "
           "imprecision. It is only a precision measure when the runs are replicates.",
           "- Protein groups are compared on their first accession, without the FASTA "
           "header around it or an isoform suffix (`sp|P12345-2|X_HUMAN;Q67890` is P12345). "
           "Different FASTA files, or different protein-inference rules, still shift group "
           "membership, and depress the overlap for reasons that have nothing to do with "
           "sensitivity.",
           "- This compares searches, not conclusions. Run `compare_analyses.R` on the DE "
           "output to see whether the differences here actually change which proteins come "
           "out as significant.", ""]
    with open(os.path.join(a.out, "SEARCH_COMPARISON.md"), "w") as fh:
        fh.write("\n".join(md) + "\n")

    for s in summaries:
        s.pop("_pgs", None)
    for p in pairs:
        for k in ("_shared", "_only_a", "_only_b"):
            p.pop(k, None)
    result = {"out": a.out, "q_cutoff": a.q, "searches": summaries, "pairs": pairs,
              "report": os.path.join(a.out, "SEARCH_COMPARISON.md")}
    with open(os.path.join(a.out, "search_comparison.json"), "w") as fh:
        json.dump(result, fh, indent=2)       # make_comparison_report.py reads the quantity labels
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
