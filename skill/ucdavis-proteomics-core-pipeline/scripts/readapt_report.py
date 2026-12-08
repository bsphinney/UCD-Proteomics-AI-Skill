#!/usr/bin/env python3
"""
readapt_report.py -- re-adapt an adapted report that declares nothing, before its DE reads it.

An adapter's report (Sage, FragPipe, AlphaDIA, Radiant) declares what its numbers are in parquet
metadata (delimp.quantity.*, run_search.py QUANTITY_META). A report adapted before skill 2.9
declares nothing, so a DE re-run on it was described as DIA-NN's ("MaxLFQ + limma", "DIA-NN
PG.MaxLFQ"). run_de.R asks `check` first, and refuses (exit 4, the reason and the exact command on
stderr) when the report needs this; `run` is that command.

  python3 readapt_report.py check --report <report.parquet>   # JSON: {"action": proceed|readapt|stop, ...}
  python3 readapt_report.py run   --report <report.parquet>   # re-adapts, records it; exit 0, or 4 = stopped
  python3 readapt_report.py run   --report <report.parquet> --add-identified-column
                                  # a report that declares its quantity but has no Identified.In.Run
                                  # column (Sage, FragPipe DDA: made before 2.17): re-adapted from the
                                  # engine's PSM table, which adds it. Never run by run_de.R, never
                                  # needed for DIA-NN, and a "proceed" when there is no PSM table.

What `check` decides, in order (the report's own records first; its columns only last):
  - not a parquet, or it declares its quantity ........................ proceed (as before)
  - DIA-NN wrote it (make_methods.report_written_by: its log beside the report, or the search
    record names DIA-NN) ............................................... proceed (as before)
  - no search record (or one naming no engine), and no engine output beside the report ... proceed,
    and `engine` says who wrote it as far as the report itself shows: "DIA-NN" when it carries
    at least MIN_DIANN_COLUMNS of DIANN_ONLY_COLUMNS (columns DIA-NN writes and none of the
    skill's converters do), else "unrecorded" -- the DE then runs as before, but its record and
    Methods say the engine is not recorded instead of naming DIA-NN
  - no search record, but an engine's output beside it; or the record cannot rebuild the command
    (tools, bundle, params file, FASTA or inputs not recorded); or the report is not
    <search folder>/report.parquet; or an engine run_search.py cannot adapt ....... stop
  - the search's session is finalized (output/FINALIZED.json) ........... stop: a re-run belongs in
    a new session (session.py init --reanalysis-of <prior> --beside); a delivered folder is never
    written to
  - otherwise ......................................................... readapt

Every `proceed` answer carries `engine`: "declared" (the report says what it is), "DIA-NN" (its
log, the search record, or its DIA-NN-only columns), "unrecorded" (none of these), or null for a
report that is not a parquet (no adapter writes one: read as DIA-NN's, as before). run_de.R
records it as de_provenance.json `report_origin`, which the Methods read.

`run` moves the old report aside (diann_parallel.set_aside: report.parquet.stale-<time>, never
deleted), runs the search's own run_search.py command again with --adapt-only, built from
search_provenance.json (engine, tools, bundle, params_file, fasta, files: --adapt-only reads the
engine's existing output and never the raw files), and keeps the new report only when it now
declares its quantity; otherwise it puts the old one back and stops. What it did (what was found,
the command, the old and new sha256, the time) goes to search_provenance.json `readapt` and, when
the folder is inside a session, to logs/decisions.md.

Identified.In.Run (protein_ids.IDENTIFIED_IN_RUN): the Sage and FragPipe adapters flag each row
True when the engine's own PSM table (Sage results.sage.parquet, FragPipe psm.tsv) identified that
peptide / protein in that run. Their quantities are traced or transferred across runs (Sage's MS1
tracing, IonQuant match-between-runs), so compare_searches.py counts a protein in a run only when
the flag says so. A report made before the column existed gets it with --add-identified-column.
"""
import argparse
import datetime
import glob
import hashlib
import json
import os
import shlex
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

EXIT_STOP = 4                      # distinct from run_de.R's own failures (1) and the check's (3)
ADAPTERS = ("sage", "fragpipe", "alphadia", "radiant")
# An engine's own output, beside a report that has no search record: evidence an adapter wrote it
ENGINE_OUTPUTS = ("lfq.parquet", "combined_protein.tsv", "pg.matrix.parquet", "pg.matrix.tsv")
# Columns DIA-NN writes in its report and none of the skill's converters write: run_search.py's
# adapters (Sage, FragPipe DDA, AlphaDIA, Radiant: Run, Protein.Group, PG.MaxLFQ, the q-columns,
# Protein.Names, Genes, Peptide.Id, a companion quantity -- before 2.9 only the first four kinds),
# radiant_to_delimp.py (precursor columns, RT, PG.Quantity, Ms1.Apex.Area) and spectronaut_report.py
# (precursor columns, RT, its own EG./FG./PG. columns). Every one of these is in DIA-NN's own
# report.parquet, read from real ones on 2026-12-07 (two 72-column reports and a 71-column one
# from an earlier release). A report carrying at least MIN_DIANN_COLUMNS of them was written by
# DIA-NN; one stray column is not enough.
DIANN_ONLY_COLUMNS = ("iRT", "Predicted.RT", "Predicted.iRT", "RT.Start", "RT.Stop", "Ms1.Area",
                      "Ms1.Profile.Corr", "Mass.Evidence", "Genes.MaxLFQ", "Genes.MaxLFQ.Unique")
MIN_DIANN_COLUMNS = 2
# What `engine` says when nothing identifies the report's engine (de_provenance.json report_origin)
UNRECORDED = "unrecorded"
DEFAULT_TOOLS = os.path.join("~", ".proteomics-pipeline", "tools", "tools.json")   # SKILL.md step 5
STEP = "8. differential expression (re-adapt)"
SESSION_DEPTH = 4                  # how far above the search folder a session's files are looked for


def _json(path):
    try:
        with open(path) as fh:
            doc = json.load(fh)
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def declares_quantity(report):
    """True when the parquet carries run_search.py's delimp.quantity.* metadata."""
    import pyarrow.parquet as pq
    import run_search
    meta = pq.read_schema(report).metadata or {}
    return any(k.decode("utf-8", "replace").startswith(run_search.QUANTITY_META) for k in meta)


def diann_wrote(report, search):
    """-> (source or None): make_methods.report_written_by, the one definition, asked of the report
    and, for FragPipe's DIA route (the copy in <out> has no log beside it; DIA-NN's own report in
    dia-quant-output/ has), of that report."""
    import make_methods
    cands = [report] + sorted(glob.glob(os.path.join(search, "**", "dia-quant-output", "report.*"),
                                        recursive=True))
    for cand in cands:
        rec, _why = make_methods.report_written_by(cand)
        if rec:
            return rec["source"]
    return None


def diann_columns(report):
    """-> (the DIANN_ONLY_COLUMNS the report carries, None) or (None, why they could not be read)."""
    try:
        import pyarrow.parquet as pq
        names = set(pq.read_schema(report).names)
    except Exception as e:                       # ImportError included: nothing read, said so
        return None, f"its columns could not be read here ({e})"
    return [c for c in DIANN_ONLY_COLUMNS if c in names], None


def engine_from_columns(report, why):
    """The last evidence asked, when no record says who wrote the report: its columns. -> the
    proceed answer's (engine, why). `why`: what the records did not show, said in either case."""
    have, err = diann_columns(report)
    if have is not None and len(have) >= MIN_DIANN_COLUMNS:
        return "DIA-NN", (f"{why}; but it carries columns only DIA-NN writes "
                          f"({', '.join(have)}), so DIA-NN wrote it")
    seen = err or (f"it carries {len(have)} of the columns that identify the program that wrote "
                   f"it ({', '.join(have)}; {MIN_DIANN_COLUMNS} needed)" if have else
                   "none of its columns identifies the program that wrote it")
    return UNRECORDED, f"{why}; {seen}"


def _up(path, n=SESSION_DEPTH):
    d = os.path.abspath(path)
    for _ in range(n + 1):
        yield d
        d = os.path.dirname(d)


def finalized_stamp(search):
    import report_files
    for d in _up(search):
        p = os.path.join(d, report_files.FINALIZED_RECORD)
        if os.path.isfile(p):
            return p
    return None


def session_root(search):
    return next((d for d in _up(search) if os.path.isfile(os.path.join(d, "session.json"))), None)


def manual_command(prov, search, missing=()):
    """The search's own run_search.py command with --adapt-only: the recorded values, <...> where
    one is not recorded."""
    tools = prov.get("tools") or DEFAULT_TOOLS
    argv = ["python3", os.path.join(HERE, "run_search.py"), "--tools", tools,
            "--bundle", prov.get("bundle") or "<workflow.manifest.json>",
            "--engine", str(prov.get("engine") or "<engine>"),
            "--params", prov.get("params_file") or "<the params file the search ran with>",
            "--fasta", prov.get("fasta") or "<the FASTA>", "--out", search,
            "--files", *(prov.get("files") or ["<the inputs>"]), "--adapt-only"]
    return " ".join(shlex.quote(str(x)) if not str(x).startswith("<") else str(x) for x in argv)


def assess(report):
    """-> dict: action (proceed | readapt | stop), why, and for readapt/stop `command` (what to
    run), for readapt `argv`, `search`, `engine`."""
    report = os.path.abspath(report)
    out = {"report": report}

    def done(action, why, **kw):
        out.update(action=action, why=why, **kw)
        return out

    if not (report.endswith(".parquet") and os.path.isfile(report)):
        return done("proceed", "not a parquet report: nothing here declares anything", engine=None)
    noarrow = None
    try:
        declared = declares_quantity(report)
    except ImportError as e:            # decided from the records below; stops only an adapter's report
        declared, noarrow = None, e
    except Exception as e:                                   # an unreadable parquet: run_de.R says so
        return done("proceed", f"the report's metadata could not be read ({e})", engine=UNRECORDED)
    if declared:
        return done("proceed", "the report declares its quantity", engine="declared")
    from session import search_folder_of, SEARCH_RECORD
    search = search_folder_of(report)
    src = diann_wrote(report, search)
    if src:
        return done("proceed", f"DIA-NN wrote this report ({src})", engine="DIA-NN")
    prov = _json(os.path.join(search, SEARCH_RECORD))
    engine = str(prov.get("engine") or "").lower()
    cmd = f"python3 {shlex.quote(os.path.join(HERE, 'readapt_report.py'))} run --report {shlex.quote(report)}"
    if not prov:
        if any(os.path.exists(os.path.join(search, n)) for n in ENGINE_OUTPUTS):
            return done("stop", f"this report declares nothing, nothing shows DIA-NN wrote it, and "
                                f"{search} holds another engine's output but no search record "
                                f"({SEARCH_RECORD}) to say how it was adapted. Run the search's own "
                                f"run_search.py command again with --adapt-only, then the DE.",
                        command=manual_command({}, search))
        eng, why = engine_from_columns(report, (
            f"the report declares nothing, no search record ({SEARCH_RECORD}) and no search "
            f"engine's log or output is beside it"))
        return done("proceed", why, engine=eng)
    if not engine:
        eng, why = engine_from_columns(report, (
            f"the report declares nothing, the search record ({SEARCH_RECORD}) names no engine, "
            f"and no search engine's log is beside it"))
        return done("proceed", why, engine=eng)
    if noarrow is not None:
        return done("stop", f"the search record names {engine}, and what the report declares cannot "
                            f"be read here ({noarrow}). Install pyarrow for {sys.executable}, then "
                            f"run the DE again.")
    if engine not in ADAPTERS:
        return done("stop", f"this report declares nothing and the search record names "
                            f"{engine}, which run_search.py cannot adapt again.",
                    command=manual_command(prov, search))
    if os.path.realpath(report) != os.path.realpath(os.path.join(search, "report.parquet")):
        return done("stop", f"this report declares nothing and is not {search}/report.parquet, "
                            f"which is what --adapt-only writes. Re-adapt the search, "
                            f"then run the DE on its report.parquet.", command=manual_command(prov, search))
    stamp = finalized_stamp(search)
    if stamp:
        return done("stop", f"this {engine} report was adapted before skill 2.9 and declares "
                            f"nothing, so a DE on it would be described as DIA-NN's; but the "
                            f"session is finalized ({stamp}) and a delivered session is never "
                            f"written to. A re-run belongs in a new session: session.py init "
                            f"--reanalysis-of <this session> --beside, and search again there.")
    tools = prov.get("tools") if prov.get("tools") and os.path.isfile(prov["tools"]) else \
        (os.path.expanduser(DEFAULT_TOOLS) if os.path.isfile(os.path.expanduser(DEFAULT_TOOLS)) else None)
    missing = [k for k, ok in (
        ("tools.json", tools), ("bundle", prov.get("bundle") and os.path.isfile(prov["bundle"])),
        ("params_file", prov.get("params_file") and os.path.isfile(prov["params_file"])),
        ("fasta", prov.get("fasta")), ("files", prov.get("files"))) if not ok]
    if missing:
        return done("stop", f"this {engine} report declares nothing and cannot be re-adapted "
                            f"automatically: {', '.join(missing)} not recorded in {SEARCH_RECORD}, "
                            f"or no longer there. Run the search's own command again with "
                            f"--adapt-only, then the DE.", command=manual_command(prov, search))
    argv = [sys.executable, os.path.join(HERE, "run_search.py"), "--tools", tools,
            "--bundle", prov["bundle"], "--engine", engine, "--params", prov["params_file"],
            "--fasta", prov["fasta"], "--out", search, "--files", *prov["files"], "--adapt-only"]
    return done("readapt", f"this {engine} report was adapted before skill 2.9: it declares no "
                           f"quantity, and nothing shows DIA-NN wrote it", command=cmd,
                argv=argv, search=search, engine=engine)


def psm_table(search, engine):
    """The engine's PSM table beside a search, or None: Sage's results.sage.parquet, FragPipe's
    psm.tsv (in the folder, or one folder down: an experiment's)."""
    if engine == "sage":
        hits = glob.glob(os.path.join(search, "**", "results.sage.parquet"), recursive=True)
    elif engine == "fragpipe":
        hits = (glob.glob(os.path.join(search, "psm.tsv"))
                + glob.glob(os.path.join(search, "*", "psm.tsv")))
    else:
        return None
    return sorted(hits)[0] if hits else None


def has_identified_column(report):
    import pyarrow.parquet as pq
    from protein_ids import IDENTIFIED_IN_RUN
    return IDENTIFIED_IN_RUN in pq.read_schema(report).names


def assess_identified(report):
    """-> the assess() dict, for a report that declares its quantity: `readapt` (with argv) when
    it is a Sage / FragPipe adapter's report with no Identified.In.Run column and the engine's PSM
    table is beside it, else `proceed` (nothing to add, or nothing it could be added from: said
    in `why`). Never `stop`: a missing optional column never holds an analysis up."""
    report = os.path.abspath(report)
    out = {"report": report}

    def done(action, why, **kw):
        out.update(action=action, why=why, **kw)
        return out

    if not (report.endswith(".parquet") and os.path.isfile(report)):
        return done("proceed", "not a parquet report", engine=None)
    try:
        if has_identified_column(report):
            return done("proceed", "the report already has the Identified.In.Run column",
                        engine="declared")
    except Exception as e:                                    # noqa: BLE001
        return done("proceed", f"the report's columns could not be read ({e})", engine=UNRECORDED)
    from session import search_folder_of, SEARCH_RECORD
    search = search_folder_of(report)
    prov = _json(os.path.join(search, SEARCH_RECORD))
    engine = str(prov.get("engine") or "").lower()
    if engine not in ("sage", "fragpipe"):
        return done("proceed", f"the search record names {engine or 'no engine'}: its rows are not "
                               f"flagged (DIA-NN's are run-level identifications already)")
    if os.path.realpath(report) != os.path.realpath(os.path.join(search, "report.parquet")):
        return done("proceed", f"the report is not {search}/report.parquet, which is what "
                               f"--adapt-only writes")
    psm = psm_table(search, engine)
    if not psm:
        return done("proceed", f"no PSM table ({'results.sage.parquet' if engine == 'sage' else 'psm.tsv'}) "
                               f"beside the report to flag the identifications from")
    if finalized_stamp(search):
        return done("proceed", "the session is finalized; a delivered session is never written to")
    tools = prov.get("tools") if prov.get("tools") and os.path.isfile(prov["tools"]) else \
        (os.path.expanduser(DEFAULT_TOOLS) if os.path.isfile(os.path.expanduser(DEFAULT_TOOLS)) else None)
    missing = [k for k, ok in (
        ("tools.json", tools), ("bundle", prov.get("bundle") and os.path.isfile(prov["bundle"])),
        ("params_file", prov.get("params_file") and os.path.isfile(prov["params_file"])),
        ("fasta", prov.get("fasta")), ("files", prov.get("files"))) if not ok]
    if missing:
        return done("proceed", f"the search record cannot rebuild the command ({', '.join(missing)} "
                               f"not recorded or no longer there)", command=manual_command(prov, search))
    argv = [sys.executable, os.path.join(HERE, "run_search.py"), "--tools", tools,
            "--bundle", prov["bundle"], "--engine", engine, "--params", prov["params_file"],
            "--fasta", prov["fasta"], "--out", search, "--files", *prov["files"], "--adapt-only"]
    return done("readapt", f"this {engine} report has no Identified.In.Run column and {psm} is "
                           f"beside it", command=f"python3 {shlex.quote(os.path.join(HERE, 'readapt_report.py'))} "
                           f"run --report {shlex.quote(report)} --add-identified-column",
                argv=argv, search=search, engine=engine)


def _record(search, rec):
    path = os.path.join(search, "search_provenance.json")
    prov = _json(path)
    prov["readapt"] = rec
    with open(path + ".tmp", "w") as fh:
        json.dump(prov, fh, indent=2)
    os.replace(path + ".tmp", path)


def run(report, add_identified=False):
    """-> (exit code, JSON-able dict). 0 when nothing was needed or the report was re-adapted."""
    a = assess_identified(report) if add_identified else assess(report)
    if a["action"] == "proceed":
        return 0, a
    if a["action"] == "stop":
        return EXIT_STOP, a
    import diann_parallel
    report, search = a["report"], a["search"]
    old_sha, when = sha256(report), datetime.datetime.now(datetime.timezone.utc)
    aside = diann_parallel.set_aside(report)

    def back(why, tail=""):
        if os.path.lexists(report):
            diann_parallel.set_aside(report)             # a report that did not meet the test
        os.rename(aside, report)
        return EXIT_STOP, dict(a, action="stop", why=f"{why}. The earlier report is back in "
                               f"place; nothing was changed.{tail}",
                               command=manual_command(_json(os.path.join(search, "search_provenance.json")), search))
    try:
        p = subprocess.run(a["argv"], capture_output=True, text=True)
    except OSError as e:
        return back(f"run_search.py --adapt-only could not start ({e})")
    tail = "\n" + "\n".join((p.stderr or p.stdout or "").strip().splitlines()[-8:])
    if p.returncode != 0 or not os.path.isfile(report):
        return back(f"run_search.py --adapt-only failed (exit {p.returncode})", tail)
    if not declares_quantity(report):
        return back("the re-adapted report still declares no quantity", tail)
    if add_identified and not has_identified_column(report):
        return back("the re-adapted report still has no Identified.In.Run column", tail)
    new_sha = sha256(report)
    found = ("an adapted report with no Identified.In.Run column (adapted before the column "
             "existed), with the engine's PSM table beside it" if add_identified else
             "an adapted report that declares no quantity (adapted before skill 2.9), with "
             "no sign DIA-NN wrote it")
    rec = {"when": when.strftime("%Y-%m-%dT%H:%M:%SZ"), "engine": a["engine"],
           "found": found, "ran": " ".join(shlex.quote(x) for x in a["argv"]),
           "old_report": aside, "old_sha256": old_sha, "new_sha256": new_sha}
    _record(search, rec)
    sess = session_root(search)
    if sess:
        import log_decision
        rec["decisions_log"] = log_decision.append(
            sess, (f"Re-adapted {report}: it had no Identified.In.Run column" if add_identified
                   else f"Re-adapted {report} before the DE: it declared no quantity"),
            f"found: {rec['found']}; ran: {rec['ran']}; old report kept as {aside} "
            f"(sha256 {old_sha}); new report sha256 {new_sha}; at {rec['when']}. Standing rule: "
            f"fix it and record the decision.", step=STEP)
    return 0, dict(a, action="readapted", **rec)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", choices=("check", "run"))
    ap.add_argument("--report", required=True)
    ap.add_argument("--add-identified-column", action="store_true",
                    help="run: add the Identified.In.Run column to a Sage / FragPipe report that "
                         "declares its quantity but has none (from the engine's PSM table)")
    a = ap.parse_args(argv)
    if a.what == "check":
        res = assess(a.report)
        res.pop("argv", None)
        print(json.dumps(res))
        return 0
    code, res = run(a.report, a.add_identified_column)
    res.pop("argv", None)
    print(json.dumps(res, indent=2))
    if code:
        sys.stderr.write(f"[readapt_report] STOPPED: {res['why']}\n"
                         + (f"[readapt_report] Run: {res['command']}\n" if res.get("command") else ""))
    return code


if __name__ == "__main__":
    sys.exit(main())
