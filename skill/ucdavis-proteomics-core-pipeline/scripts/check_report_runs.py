#!/usr/bin/env python3
"""
check_report_runs.py  --  Fail unless a DIA-NN report holds every input run.

DIA-NN exits 0 when it cannot read a run, and simply leaves that run out of the cross-run
report. Measured on DIA-NN 2.7.0 (HIVE, 2026-09-16): a single-shot search of one readable
Exploris .raw, one truncated .raw and one path that does not exist logged
"ERROR: DIA-NN tried but failed to load the following files: ...", exited 0, and wrote a
report.parquet whose Run column held 1 of the 3 runs. SLURM records COMPLETED, the watcher
reports success, and the DE step quietly analyses fewer samples than were acquired. The
5-step chain catches this at step 5 by counting .quant files; the single-shot search has no
per-file .quant directory to count, so it checks the report itself.

A run counts as present when the report has rows for it. The report is read two ways:

  1. report.parquet's Run column (pyarrow, else polars) -- the file the DE step consumes,
     so this is the authoritative answer.
  2. DIA-NN's own <report>.stats.tsv, with no third-party packages at all, for a job whose
     python has no parquet reader (the stdlib-only CI; HIVE's /usr/bin/python3 has none
     unless the user pip-installed one into ~/.local). DIA-NN lists every run it ATTEMPTED
     there -- in the measurement above the truncated and the nonexistent file both had rows,
     with 0 in every column -- so a row only counts when Precursors.Identified > 0. The
     .pg_matrix.tsv header is no help either: it named all 3 runs.

If neither can be read (no parquet reader and the cfg passed --no-stats) the check FAILS:
an unverified run count reported as success is exactly the failure this exists to stop.

Usage:
  check_report_runs.py --report <out>/report.parquet --files-list <file with one input per line>
Exit 0 when every input is present; 1 otherwise, with the missing runs named.
"""
import argparse
import csv
import os
import re
import sys

# DIA-NN's main-report Run column is "raw file name without file path" (DIA-NN README,
# Main output reference), and without its extension.
_EXTS = (".raw", ".d", ".mzml", ".wiff", ".wiff2", ".dia")


def run_name(path):
    """The name DIA-NN reports a run under: the file name, no folder, no extension."""
    base = os.path.basename(str(path).replace("\\", "/").rstrip("/"))
    stem, ext = os.path.splitext(base)
    return stem if ext.lower() in _EXTS else base


# DIA-NN reads '--' anywhere on its command line -- or in a --cfg file, which is how FragPipe hands
# it the runs -- as the start of an option (the evidence is at diann_parallel.dashed_input_plan),
# so an input whose FILE NAME holds one can be searched only under another name: a link named by
# renamed_dashed_name(). THE rule, read by every step that names such a run: run_search.py /
# diann_parallel.py --rename-dashed-runs name the link with it, detect_acquisition.py (step 2)
# reports it, collect_conditions.py --rename-dashed-runs writes it into conditions.csv, and the
# FragPipe route's refusal shows it.
DIANN_OPTION_MARK = "--"
RENAME_DASHED_FLAG = "--rename-dashed-runs"


def dashed(path):
    """True when DIA-NN would cut `path` into an option."""
    return DIANN_OPTION_MARK in str(path or "")


def renamed_dashed_name(name):
    """A file (or run) name with every run of two or more '-' made one: 'a--b.d' -> 'a-b.d'."""
    return re.sub(r"-{2,}", "-", name)


def dashed_file_names(files):
    """[{"file", "run_name", "renamed_run_name"}] for the inputs whose FILE NAME holds '--' -- the
    run name each would get under --rename-dashed-runs (a '--' in a folder only is linked under
    the same name, so it is not listed)."""
    out = []
    for f in files:
        base = os.path.basename(str(f).replace("\\", "/").rstrip("/"))
        if dashed(base):
            out.append({"file": f, "run_name": run_name(f),
                        "renamed_run_name": run_name(renamed_dashed_name(base))})
    return out


def dashed_names_text(recs):
    """Each dashed input and the name it would be searched as, one pair per two lines."""
    return "".join(f"  {r['file']}\n      would be searched as {r['renamed_run_name']}\n"
                   for r in recs)


def runs_from_parquet(report):
    """Distinct Run values in report.parquet, or None when no parquet reader is installed.

    A report that exists but cannot be read raises: that is a broken result, not a reason
    to fall back to a weaker check."""
    try:
        import pyarrow.parquet as pq
        col = pq.read_table(report, columns=["Run"]).column("Run")
        return {str(r) for r in col.unique().to_pylist() if r is not None}
    except ImportError:
        pass
    try:
        import polars as pl
        return {str(r) for r in pl.read_parquet(report, columns=["Run"])["Run"].unique()
                .to_list() if r is not None}
    except ImportError:
        return None


def stats_path(report):
    """DIA-NN writes <report stem>.stats.tsv next to <report stem>.parquet (DIA-NN 1.x:
    next to <report stem>.tsv)."""
    stem = next((report[:-len(e)] for e in (".parquet", ".tsv") if report.endswith(e)), report)
    return stem + ".stats.tsv"


def _num(row, col):
    try:
        return float(row.get(col) or 0)
    except ValueError:
        return 0.0


def stats_rows(path):
    """{run name: row} for every run in DIA-NN's stats file, or None when there is none."""
    if not os.path.exists(path):
        return None
    with open(path, newline="") as fh:
        return {run_name(r["File.Name"]): r for r in csv.DictReader(fh, delimiter="\t")
                if r.get("File.Name")}


def runs_from_stats(path):
    """Run names DIA-NN's stats file shows with at least one identified precursor, or None
    when there is no stats file to read."""
    rows = stats_rows(path)
    if rows is None:
        return None
    return {name for name, r in rows.items() if _num(r, "Precursors.Identified") > 0}


def distinct_inputs(files):
    """(each input once, [repeated paths]) -- THE rule for one file listed more than once, which
    every route that takes a file list follows (run_search.py for every engine, diann_parallel.py,
    radiant_parallel.py, ht_manifest.py, and verify() below): the file is searched ONCE, because
    an engine cannot take it twice, and the repeat is FLAGGED (repeats_text), never refused and
    never dropped silently. "The same file" is judged on the RESOLVED path, so a symlink and its
    target, or `a/./x.d` and `a/x.d`, are one. The first spelling is kept, in first-seen order. A
    repeat is {"path", "times", "also_listed_as": [other spellings]}.

    Why: STAN's HT manifest listed one run 4 times and another twice (100 lines for 96 files) with
    every gate PASS (a staff plate, 2026-10-01); searched as given, those runs would count 2-4
    times in the experiment and the empirical library. Brett (2026-10-01): repeats are okay, but
    they are flagged."""
    order, seen = [], {}
    for f in files:
        key = os.path.realpath(str(f).rstrip("/"))
        if key in seen:
            seen[key].append(f)
        else:
            seen[key] = [f]
            order.append(f)
    repeats = [{"path": v[0], "times": len(v),
                "also_listed_as": sorted({x for x in v[1:] if x != v[0]})}
               for v in seen.values() if len(v) > 1]
    return order, repeats


def repeated_names(files):
    """[{"run_name", "paths"}]: DIFFERENT files (distinct_inputs) that share a run name -- a rerun
    in another folder, one name on two plates. Kept in every list and flagged (repeats_text). An
    engine cannot search them as given: DIA-NN names a run by its file name without the folder,
    so /plate1/s1.raw and /plate2/s1.raw become ONE Run in the report (and, in the 5-step chain,
    two array tasks writing one .quant), and Sage converts both to one mzML name -- so every
    engine route searches each through a link under a name of its own (unique_run_names)."""
    by = {}
    for f in distinct_inputs(files)[0]:
        by.setdefault(run_name(f), []).append(f)
    return [{"run_name": n, "paths": v} for n, v in by.items() if len(v) > 1]


# Different files that share a run name are searched under names of their own: each through a link
# in <out>/input_links/ named <label>__<file name>, where <label> is the folder(s) that tell them
# apart (unique_run_names: the one rule). Runs whose name no other input shares keep their name.
SHARED_NAME_SEP = "__"
# Where every route puts the links it searches through (the '--' links of diann_parallel too;
# scratch_files.INPUT_LINKS_DIR, which a test ties to this).
INPUT_LINKS_DIR = "input_links"


def _label_part(s):
    """A folder name as part of a run name: every character outside [A-Za-z0-9_] made '_', so the
    label is safe in a file name, on a DIA-NN command line (no '--'), in R, and as a FragPipe
    experiment (fragpipe_experiment keeps exactly these characters)."""
    return re.sub(r"[^A-Za-z0-9_]", "_", s)


def unique_run_names(files):
    """({path: the FILE NAME it is searched under}, [repeated_names() entries left unnamed]) --
    THE rule for different files that share a run name. Only those files are renamed; every other
    input keeps its name, and so its run name, exactly.

    The new name is <label>__<file name>. <label> is the last k folders of the file's path joined
    by '__' (each folder name made safe: _label_part), with the smallest k at which every file of
    the group gets a different run name, none equal to another input's run name:
        /data/plate1/s1.d, /data/plate2/s1.d        -> plate1__s1.d, plate2__s1.d
        /data/A/mar25/x.raw, /data/B/mar25/x.raw    -> A__mar25__x.raw, B__mar25__x.raw
    Files in ONE folder that share a run name differ only in their format (s1.d beside s1.raw): the
    label then also carries the extension (raw_d__s1.d, raw_raw__s1.raw). A group that still
    cannot be told apart (folder names equal once made safe) is returned unnamed, and the route
    stops (names_stop). Pure and deterministic: the same list always gives the same names, so the
    list stages, conditions and a replay name the runs as the search did."""
    kept = distinct_inputs(files)[0]
    groups = repeated_names(kept)
    if not groups:
        return {}, []
    grouped = {p for g in groups for p in g["paths"]}
    taken = {run_name(f) for f in kept if f not in grouped}
    renames, unnamed = {}, []
    for g in groups:
        paths = g["paths"]
        bases = [os.path.basename(str(p).replace("\\", "/").rstrip("/")) for p in paths]
        folders = [[x for x in os.path.dirname(os.path.abspath(str(p).rstrip("/"))).split(os.sep)
                    if x] for p in paths]
        exts = [_label_part(os.path.splitext(b)[1].lstrip(".")) for b in bases]
        depth = max(1, max(len(x) for x in folders))
        chosen = None
        for with_ext in (False, True):
            for k in range(1, depth + 1):
                labels = [SHARED_NAME_SEP.join(_label_part(x) for x in fs[-k:]) or "root"
                          for fs in folders]
                if with_ext:
                    labels = [f"{lab}_{e}" if e else lab for lab, e in zip(labels, exts)]
                names = [f"{lab}{SHARED_NAME_SEP}{b}" for lab, b in zip(labels, bases)]
                runs = [run_name(n) for n in names]
                if len(set(runs)) == len(runs) and not set(runs) & taken:
                    chosen = names
                    break
            if chosen:
                break
        if chosen is None:
            unnamed.append(g)
            continue
        renames.update(zip(paths, chosen))
        taken |= {run_name(n) for n in chosen}
    return renames, unnamed


def searched_run_names(files):
    """{path: the run name it is searched under}, for the inputs unique_run_names() renames only
    (every other input's run name is run_name(path)). What the list stages, conditions and the
    report say a shared-name file becomes."""
    return {p: run_name(n) for p, n in unique_run_names(files)[0].items()}


def unique_names_plan(files, out):
    """How the inputs that share a run name reach the engine: a link each, in
    <out>/input_links/, under the name unique_run_names() gives it. Pure -- make_name_links()
    creates them, once nothing else is left to refuse.

    -> {"links": [{"original", "link", "target", "run_name", "original_run_name"}],
        "refused": why they cannot be named apart, or None}. `target` is the file's real path
    (the link points there, so a container needs only the link's folder and that one bound)."""
    renames, unnamed = unique_run_names(files)
    d = os.path.join(os.path.abspath(out), INPUT_LINKS_DIR)
    links = [{"original": p, "link": os.path.join(d, n),
              "target": os.path.realpath(str(p).rstrip("/")), "run_name": run_name(n),
              "original_run_name": run_name(p)} for p, n in renames.items()]
    refused = None
    if unnamed:
        refused = ("their folders do not tell them apart once made safe for a run name ("
                   + "; ".join(f"{r['run_name']}: {', '.join(r['paths'])}" for r in unnamed)
                   + "), so no unique name can be made from them")
    return {"links": links, "refused": refused}


def make_name_links(links):
    """Create the links unique_names_plan() planned, replacing a stale link of the same name.
    -> {original: link}. Raises OSError (a filesystem that takes no links, no room, no right to
    write) or ValueError (something that is not a link has that name); the caller stops with
    names_stop()."""
    made = {}
    for r in links:
        link, target = r["link"], r.get("target") or os.path.realpath(r["original"])
        os.makedirs(os.path.dirname(link), exist_ok=True)
        if os.path.islink(link) and os.readlink(link) != target:
            os.unlink(link)
        elif os.path.lexists(link) and not os.path.islink(link):
            raise ValueError(f"{link} exists and is not a link; move it, or search into another "
                             "--out")
        if not os.path.islink(link):
            os.symlink(target, link)
        made[r["original"]] = link
    return made


def unique_names_note(plan, prog):
    """The FLAG a route prints when it searches shared-name files through links ('' when none)."""
    if not plan["links"]:
        return ""
    return (f"[{prog}] FLAG: {len(plan['links'])} input file(s) share a run name with another; "
            f"each is searched under a run name of its own, through a link in "
            f"{os.path.dirname(plan['links'][0]['link'])} (recorded in search_provenance.json "
            f"unique_run_names; conditions.csv must use these names):\n"
            + "".join(f"[{prog}]   {r['original']} -> run {r['run_name']}\n"
                      for r in plan["links"]))


def link_target_dirs(paths):
    """The folders of the files the links among `paths` point to, where they differ from the
    link's own folder: what a container whose binds map each input folder elsewhere (/mnt/inN)
    must also bind at the SAME path, so the link resolves inside it. In order, each once."""
    out = []
    for p in paths:
        p = os.path.abspath(str(p).rstrip("/"))
        real = os.path.dirname(os.path.realpath(p))
        if real != os.path.dirname(p) and real not in out:
            out.append(real)
    return out


def repeats_text(repeated_paths=(), repeated_names_=(), searched_as=None):
    """THE wording of the flag, one sentence per kind -- stderr, the HT manifest, and the analysis
    report all print these. `searched_as`: {path: run name} for the shared-name files
    (searched_run_names), said beside each path."""
    out = []
    if repeated_paths:
        out.append(f"{len(repeated_paths)} input file(s) were listed more than once; each is "
                   f"searched once: " + "; ".join(
                       f"{r['path']} (listed {r['times']} times"
                       + (f", also as {', '.join(r['also_listed_as'])}" if r.get("also_listed_as")
                          else "") + ")" for r in repeated_paths))
    if repeated_names_:
        sa = searched_as or {}
        named = all(p in sa for r in repeated_names_ for p in r["paths"])
        if named:
            out.append(f"{len(repeated_names_)} run name(s) are shared by different files, all "
                       f"kept and each searched under a run name of its own: " + "; ".join(
                           f"{r['run_name']}: " + ", ".join(f"{p} as {sa[p]}" for p in r["paths"])
                           for r in repeated_names_))
        else:
            out.append(f"{len(repeated_names_)} run name(s) are shared by different files, all "
                       f"kept: " + "; ".join(f"{r['run_name']}: {', '.join(r['paths'])}"
                                             for r in repeated_names_))
    return out


def repeats_note(repeated_paths, prog, repeated_names_=(), searched_as=None):
    """repeats_text() as stderr lines."""
    return "".join(f"[{prog}] FLAG: {t}\n"
                   for t in repeats_text(repeated_paths, repeated_names_, searched_as))


def names_stop(repeated_names_, prog, why=None, now="Nothing was written or submitted."):
    """THE message an engine route stops with when different inputs share a run name and they
    cannot be searched under names of their own (`why`: unique_names_plan's refusal, or the links
    could not be made): what is shared, that the list keeps and flags them, and why the search
    cannot take them as given."""
    return (f"[{prog}] STOPPED before searching: different input files share a run name -- "
            + "; ".join(f"{r['run_name']}: {', '.join(r['paths'])}" for r in repeated_names_)
            + ". They are kept in the file list and flagged (repeated_names). A search takes such "
              "files under run names of their own, each through a link in <out>/"
            + INPUT_LINKS_DIR + " named for its folder (plate1" + SHARED_NAME_SEP + "s1.d), but "
            + f"here that could not be done: {why or 'no reason was given'}. Passed as given, "
              "DIA-NN names a run by its file name without the folder, so they would become ONE "
              "run in the report (two samples merged), and Sage converts both to one mzML name; "
              "every engine route holds to the same rule. Ways out: fix what is said above (a "
              "--out on a filesystem that takes links); if they are re-injections of one sample, "
              "keep one (core_submission.py locate --reinjections latest, or leave the other out "
              "of the list); otherwise give one a different name (a link under another name "
              f"works), or search them separately. {now}")


# DIA-NN's per-run Normalisation.Instability, a column of <report>.stats.tsv (DIA-NN 2.7.0 writes
# it, between Median.Mass.Acc.MS2.Corrected and Median.RT.Prediction.Acc). Its README documents
# neither what the value means nor a cutoff, so the threshold is this skill's, set between two
# measured cohorts (a staff report, DIA-NN 2.7.0): an E. coli cohort at 0.04-0.07, and a
# timsTOF tissue cohort at 0.67-1.00 in every run, whose Precursor.Normalised /
# Precursor.Quantity ratio then spread ~8-fold between runs and varied with RT inside each run.
# The ONE definition: audit_results.py warns on it and record_run.py records it.
NORM_INSTABILITY_COLUMN = "Normalisation.Instability"
NORM_INSTABILITY_WARN = 0.3
NORM_INSTABILITY_BASIS = (
    f"DIA-NN documents no cutoff for {NORM_INSTABILITY_COLUMN}; {NORM_INSTABILITY_WARN:g} is this "
    "skill's, between a cohort that measured 0.04-0.07 and one that measured 0.67-1.00 in every "
    "run (DIA-NN 2.7.0)")


def normalisation_instability(report, runs=None):
    """DIA-NN's Normalisation.Instability per run, from the stats file beside `report`.

    -> None when there is no stats file (another engine's report, or --no-stats), else
    {"stats_file", "column" (False: this DIA-NN wrote no such column), "per_run" {run: value},
    "median", "max", "flagged" {run: value above NORM_INSTABILITY_WARN}, "threshold", "basis"}.
    A run with no identified precursor is left out: DIA-NN writes 0 for a run it could not load or
    found nothing in, which says nothing about its normalisation. `runs` (run names, as
    run_name() gives them) restricts the answer to the runs an analysis used."""
    path = stats_path(report)
    rows = stats_rows(path)
    if rows is None:
        return None
    rec = {"stats_file": path, "column": False, "per_run": {}, "median": None, "max": None,
           "flagged": {}, "threshold": NORM_INSTABILITY_WARN, "basis": NORM_INSTABILITY_BASIS}
    want = {run_name(r) for r in runs} if runs else None
    for name, r in rows.items():
        if NORM_INSTABILITY_COLUMN not in r:
            return rec
        rec["column"] = True
        if (want is not None and name not in want) or _num(r, "Precursors.Identified") <= 0:
            continue
        rec["per_run"][name] = _num(r, NORM_INSTABILITY_COLUMN)
    vals = sorted(rec["per_run"].values())
    if vals:
        mid = len(vals) // 2
        rec["median"] = vals[mid] if len(vals) % 2 else (vals[mid - 1] + vals[mid]) / 2
        rec["max"] = vals[-1]
    rec["flagged"] = {k: v for k, v in rec["per_run"].items() if v > NORM_INSTABILITY_WARN}
    return rec


def duplicate_run_names(files):
    """The run names repeated_names() finds, sorted -- what a check that only needs the names
    reads (the step-5 report check)."""
    return sorted(r["run_name"] for r in repeated_names(files))


def sharing_run_name(files, names):
    """'s1: /a/s1.raw, /b/s1.raw; ...' -- the distinct inputs behind each shared run name."""
    return "; ".join(f"{r['run_name']}: {', '.join(r['paths'])}" for r in repeated_names(files)
                     if r["run_name"] in names)


def why_missing(name, stats, stats_file):
    """One line saying what the evidence shows about a run that is not in the report.

    A run is absent both when DIA-NN could not load it and when it loaded the run but nothing
    passed the q-value filter (a blank or a failed injection), and the log line naming load
    failures exists only for the first. The stats file separates them only one way round: a
    run with MS1/MS2 signal was read. Measured on DIA-NN 2.7.0 (on HIVE): a wash
    injection searched beside a real run had MS1.Signal 3.48e11 and MS2.Signal 5.39e9 with 1
    precursor identified, where the unreadable runs of the earlier measurement had 0. All zeros
    is NOT proof of a load failure, though: two readable runs searched against an empty library
    also had 0 in every column, so that case keeps both explanations."""
    r = (stats or {}).get(name)
    load = ("DIA-NN could not load it (its log names such files after 'ERROR: DIA-NN tried "
            "but failed to load the following files')")
    if r is not None and max(_num(r, "MS1.Signal"), _num(r, "MS2.Signal")) > 0:
        return (f"  {name}: DIA-NN read it ({stats_file}: MS1.Signal {_num(r, 'MS1.Signal'):.3g},"
                f" MS2.Signal {_num(r, 'MS2.Signal'):.3g}) but identified nothing that passed "
                "the report's q-value filter -- a blank, wash or failed injection? If it is "
                "not a sample, leave it out of the inputs.")
    seen = f"all zeros in {stats_file}" if r is not None else "not in the report"
    return f"  {name}: {seen} -- {load}, or it identified nothing in it."


# What to do about a run the report does not hold -- the same for the single-shot search job and
# the 5-step chain's step 5, which both run verify() after DIA-NN has written the report.
# Re-running the job does not help, and neither does dropping the run from file_list.txt and
# resubmitting step 5 alone: the step's --f list and run count are fixed when the chain is
# generated, so it fails "N inputs map to only N-1 distinct run names" (tested with the suite's fake
# DIA-NN, 2026-10-15). The report on disk already holds every other run, so the cheap recovery is
# to accept the missing run on the record (--accept-missing: re-checks that report, runs nothing).
MISSING_RUN_WHAT_TO_DO = (
    "What to do -- do NOT resubmit this job, and do not edit the file list: it fails the same way. "
    "The report was written without the run(s) above ({report}). If DIA-NN read a run and found "
    "nothing in it (a blank, a wash, a failed injection) and the user or Core staff agree it is not "
    "a sample: record that -- python3 {script} --report {report} --files-list {listing} "
    "--accept-missing <run> --reason \"<why, in their words>\" (it re-checks this report, runs "
    "nothing, and writes the decision to {accepted}) -- then leave the run out of conditions.csv "
    "and go on with this report. If DIA-NN could not load a run, or it is a real sample: check the "
    "file (copied completely? readable?) and search again, or ask Core staff before any DE.")
ACCEPTED_SUFFIX = ".accepted_missing.json"


def accepted_path(report):
    """Where a decision to go on without runs the report lacks is recorded: beside the report."""
    stem = next((report[:-len(e)] for e in (".parquet", ".tsv") if report.endswith(e)), report)
    return stem + ACCEPTED_SUFFIX


def verify(report, files, parquet_runs=runs_from_parquet, accepted=(), listing=None):
    """(ok, message). `parquet_runs` is injectable so the stdlib route can be tested. `accepted`:
    runs the user decided to go on without (--accept-missing); the report may lack exactly those.
    `listing`: the input list's path, for the message."""
    files = distinct_inputs(files)[0]           # a file listed twice was searched once
    n = len(files)
    expected = [run_name(f) for f in files]
    dupes = duplicate_run_names(files)
    if dupes:
        return False, (f"FAILED: {n} inputs but only {len(set(expected))} distinct run names -- "
                       f"different files share a name ({sharing_run_name(files, dupes)}). DIA-NN "
                       "names a run by its file name without the folder, so these would be merged "
                       "into one Run in the report. Search them with run_search.py (or "
                       "diann_parallel.py), which links each under a run name of its own, or "
                       "rename them, or search them separately.")
    runs = parquet_runs(report)
    source = os.path.basename(report)
    if runs is None:
        sp = stats_path(report)
        runs = runs_from_stats(sp)
        source = f"{os.path.basename(sp)} (runs with identified precursors; no parquet reader)"
        if runs is None:
            return False, (f"FAILED: cannot confirm the report holds all {n} runs: this python "
                           f"({sys.executable}) has neither pyarrow nor polars to read {report}, "
                           f"and DIA-NN wrote no {sp} (was --no-stats in the cfg?). "
                           "Install pyarrow, or check the Run column by hand before using it.")
    # The COUNT decides; names only say which. Every Run in the report comes from one of the
    # inputs, so n distinct Runs from n distinctly named inputs means all are there even if
    # DIA-NN spells some format's name differently from run_name() -- a naming guess must not
    # fail a complete search.
    accepted = set(accepted or ())
    if accepted:
        unknown = sorted(accepted - set(expected))
        present = sorted(accepted & set(runs))
        if unknown or present:
            return False, ("FAILED: --accept-missing must name runs of the input list that the "
                           "report lacks; " + "; ".join(
                               x for x in ((f"not an input: {', '.join(unknown)}" if unknown
                                            else ""),
                                           (f"in the report: {', '.join(present)}" if present
                                            else "")) if x))
        if len(runs) == n - len(accepted) and set(expected) - set(runs) == accepted:
            return True, (f"OK: report holds {len(runs)} of {n} runs ({source}); left out by "
                          f"decision: {', '.join(sorted(accepted))}")
    if len(runs) != n:
        missing = [e for e in expected if e not in runs]
        which = f" Missing: {', '.join(missing)}." if missing else ""
        sp = stats_path(report)
        stats = stats_rows(sp)
        lines = [f"FAILED: the report holds {len(runs)} of {n} runs ({source}).{which}"]
        lines += [why_missing(m, stats, os.path.basename(sp)) for m in missing]
        lines.append("DIA-NN exits 0 either way, so this job fails rather than hand the DE "
                     "step fewer samples than were acquired.")
        lines.append(MISSING_RUN_WHAT_TO_DO.format(
            report=report, listing=listing or "<the job's input list>",
            accepted=accepted_path(report), script=os.path.abspath(__file__)))
        return False, "\n".join(lines)
    return True, f"OK: report holds all {n} runs ({source})"


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--report", required=True)
    ap.add_argument("--files-list", required=True, help="one input path per line")
    ap.add_argument("--accept-missing", action="append", default=[], metavar="RUN",
                    help="a run the report lacks that the user or Core staff decided to go on "
                         "without (a blank, a wash, a failed injection). Repeatable; needs "
                         "--reason. Re-checks the report (runs nothing) and records the decision "
                         "in <report>" + ACCEPTED_SUFFIX)
    ap.add_argument("--reason", help="why, in their words (with --accept-missing)")
    a = ap.parse_args()
    if a.accept_missing and not (a.reason or "").strip():
        ap.error("--accept-missing needs --reason \"<why, in their words>\"")
    with open(a.files_list) as fh:
        files = [ln.strip() for ln in fh if ln.strip()]
    try:
        ok, msg = verify(a.report, files, accepted=a.accept_missing, listing=a.files_list)
    except Exception as e:                        # an unreadable report is a failed search
        ok, msg = False, f"FAILED: could not read {a.report}: {type(e).__name__}: {e}"
    if ok and a.accept_missing:
        import datetime
        import json
        from safe_write import write_file
        write_file(accepted_path(a.report), json.dumps({
            "report": os.path.abspath(a.report), "files_list": os.path.abspath(a.files_list),
            "runs": sorted(set(a.accept_missing)), "reason": a.reason.strip(),
            "recorded_at": datetime.datetime.now(datetime.timezone.utc).isoformat(
                timespec="seconds"),
            "what": "runs the report lacks that the user or Core staff decided to go on without; "
                    "the search was not re-run"}, indent=2) + "\n")
        msg += f" -- recorded in {accepted_path(a.report)}"
    print(msg, file=sys.stdout if ok else sys.stderr)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
