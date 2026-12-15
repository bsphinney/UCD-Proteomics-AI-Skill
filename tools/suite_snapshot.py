#!/usr/bin/env python3
"""Record what a finished analysis session decided and found, and compare two such records (#61).

A major change to the skill is run on a fixed suite of datasets before it goes to main. This is
the comparison: it reads a session folder's own records and writes one small JSON, and it lists
every difference between two of them.

Usage:
    python3 tools/suite_snapshot.py snapshot SESSION_DIR [--out snap.json]
    python3 tools/suite_snapshot.py compare BEFORE.json AFTER.json [--ignore KEY_PREFIX ...]
        exit 0 when nothing differs, 1 when something does

What a snapshot holds (a part whose file is absent is recorded as null, never guessed):
- step 2: acquisition, instrument, m/z range, resolution, whether it asked for confirmation,
  and each distinct warning with the number of files it was raised for;
- the experiment type, the sample type and the groups of conditions.csv;
- the workflow chosen, the engine and its version, and the search parameters file, line by line;
- protein groups in the expression matrix, and per DE table the rows tested, the significant
  rows up and down (adj.P.Val < the cutoff the run recorded) and the Evidence tiers;
- the DE method, design, contrasts, filters and R package versions from de_provenance.json (a new
  package version can move the numbers with no change to the skill);
- the audit's overall status and each check's status;
- the sample-quality flags, and the Methods text.

compare treats a contrast and its reverse (B-A, A-B) as one contrast with the signs swapped: the
naming is one row, and the counts are compared under the first record's name.

Paths, dates, times and checksums are left out or masked, so two runs of one analysis in two
folders compare equal. The snapshot holds file names and group names from the session: keep the
snapshots of Core work off GitHub. Standard library only.
"""
import argparse
import collections
import csv
import glob
import json
import os
import re
import sys

sys.dont_write_bytecode = True

SCHEMA = "suite_snapshot/1"
PATHISH = re.compile(r"(?:(?<=[\s\"'=:(,])|^)(?:~|\.{0,2})?/(?:[^\s\"',;:()]+/)*([^\s\"',;:()/]*)")
STAMP = re.compile(r"\b\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?Z?)?\b")
CLOCK = re.compile(r"\b\d{1,2}:\d{2}:\d{2}\b")
SECONDS = re.compile(r"\b\d+(?:\.\d+)? s\b")


def mask(text):
    """Text with paths cut to their last part and dates, times and durations masked."""
    text = PATHISH.sub(lambda m: m.group(1) or "<dir>", str(text))
    text = STAMP.sub("<date>", text)
    text = CLOCK.sub("<time>", text)
    return SECONDS.sub("<n> s", text)


def _json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _lines(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return [ln.rstrip("\n") for ln in fh]
    except OSError:
        return None


def _rows(path):
    try:
        with open(path, encoding="utf-8", errors="replace", newline="") as fh:
            return list(csv.DictReader(fh))
    except OSError:
        return None


def _num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def acquisition(session):
    d = _json(os.path.join(session, "input", "acquisition.json"))
    if d is None:
        return None
    files = d.get("files") or []
    warnings = collections.Counter()
    for f in files:
        name = os.path.basename(str(f.get("file", "")).rstrip("/"))
        for w in f.get("warnings") or []:
            warnings[mask(w).replace(name, "<file>")] += 1
    per_file = collections.Counter(
        f"{f.get('vendor')} | {f.get('acquisition')} | {f.get('confidence')} | {f.get('instrument')}"
        for f in files)
    keys = ("overall", "instrument", "instruments_seen", "precursor_mz_range",
            "precursor_mz_range_mixed", "precursor_mz_range_source", "ms1_resolution",
            "ms2_resolution", "needs_confirmation")
    out = {k: d.get(k) for k in keys}
    out.update(n_files=len(files), files_by_kind=dict(per_file), warnings=dict(warnings),
               n_low_confidence=len(d.get("low_confidence_files") or []),
               n_without_range=len(d.get("precursor_mz_range_files_without") or []),
               n_resolution_unknown=len((d.get("orbitrap_resolution_unknown") or {}).get("files") or [])
               if isinstance(d.get("orbitrap_resolution_unknown"), dict)
               else (None if d.get("orbitrap_resolution_unknown") is None else 1),
               n_dashed_run_names=len(d.get("dashed_run_names") or []))
    return out


def design(session):
    rows = _rows(os.path.join(session, "input", "conditions.csv"))
    exp = _json(os.path.join(session, "input", "experiment_type.json")) or {}
    sample = _json(os.path.join(session, "input", "sample_type.json")) or {}
    out = {"experiment_type": exp.get("type"), "experiment_type_source": exp.get("source"),
           "sample_type": sample.get("sample_type"), "n_runs": None, "columns": None, "groups": None}
    if rows is not None:
        out["n_runs"] = len(rows)
        out["columns"] = sorted(rows[0]) if rows else []
        out["groups"] = dict(collections.Counter(r.get("Group", "") for r in rows))
    return out


def search(session):
    wf = os.path.join(session, "input", "wf")
    man = _json(os.path.join(wf, "workflow.manifest.json"))
    if man is None:
        return None
    engine = man.get("engine") or {}
    params = {}
    for path in sorted(glob.glob(os.path.join(wf, "params.*"))):
        if path.endswith(".json") and not path.endswith("params.json"):
            continue        # the rationale sidecar: its text is the params file's, with reasons
        params[os.path.basename(path)] = [mask(ln) for ln in (_lines(path) or []) if ln.strip()]
    return {"workflow": man.get("id"), "acquisition": man.get("acquisition"),
            "instrument_class": man.get("instrument_class"),
            "resolution": {k: (man.get("resolution") or {}).get(k) for k in ("ms1", "ms2", "source")},
            "needs_confirmation": man.get("needs_confirmation"),
            "ask_user": mask(man["ask_user"]) if man.get("ask_user") else None,
            "engine": {k: engine.get(k) for k in ("name", "version") if k in engine} or mask(engine),
            "de_defaults": man.get("de"), "notes": [mask(n) for n in man.get("notes") or []],
            "params": params}


def differential(session):
    tables = os.path.join(session, "output", "tables")
    prov = _json(os.path.join(tables, "de_provenance.json"))
    adjp = (prov or {}).get("adjp")
    cutoff = adjp if isinstance(adjp, (int, float)) else 0.05
    matrix = _lines(os.path.join(tables, "Expression_Matrix.csv"))
    out = {"protein_groups": None if matrix is None else max(len(matrix) - 1, 0),
           "adjp_cutoff": cutoff, "tables": {}, "provenance": None}
    for path in sorted(glob.glob(os.path.join(tables, "DE_*.csv"))):
        rows = _rows(path) or []
        sig = [r for r in rows if (_num(r.get("adj.P.Val")) is not None
                                   and _num(r.get("adj.P.Val")) < cutoff)]
        out["tables"][os.path.basename(path)] = {
            "rows": len(rows), "significant": len(sig),
            "up": sum(1 for r in sig if (_num(r.get("logFC")) or 0) > 0),
            "down": sum(1 for r in sig if (_num(r.get("logFC")) or 0) < 0),
            "evidence": dict(collections.Counter(r.get("Evidence", "") for r in rows))
            if rows and "Evidence" in rows[0] else None}
    if prov is not None:
        keep = ("pipeline_id", "method", "rollup_method", "de_engine", "q_cutoff", "adjp", "logfc",
                "significance_rule", "design", "contrasts", "n_samples", "groups",
                "filters_applied", "significant_per_contrast", "declared_quantity", "packages")
        out["provenance"] = {k: prov.get(k) for k in keep}
    removed = _lines(os.path.join(tables, "contaminants_removed.csv"))
    out["contaminant_groups_removed"] = None if removed is None else max(len(removed) - 1, 0)
    return out


def audit(session):
    d = _json(os.path.join(session, "output", "AUDIT.json"))
    if d is None:
        return None
    return {"overall": d.get("overall"), "n_fail": d.get("n_fail"), "n_warn": d.get("n_warn"),
            "checks": {str(f.get("check")): f.get("status") for f in d.get("findings") or []},
            "messages": {str(f.get("check")): mask(f.get("message", ""))
                         for f in d.get("findings") or [] if f.get("status") != "PASS"}}


def quality(session):
    d = _json(os.path.join(session, "output", "SAMPLE_QUALITY.json"))
    if d is None:
        return None
    flags = d.get("flags") or []
    return {"n_samples": len(d.get("samples") or []), "matrix_complete": d.get("matrix_complete"),
            "flags": sorted(mask(json.dumps(f, sort_keys=True)) for f in flags)}


def methods(session):
    lines = _lines(os.path.join(session, "output", "tables", "methods.txt"))
    return None if lines is None else [mask(ln) for ln in lines if ln.strip()]


def snapshot(session):
    session = os.path.abspath(os.path.expanduser(session))
    if not os.path.isdir(session):
        raise SystemExit(f"suite_snapshot: {session} is not a folder")
    env = _json(os.path.join(session, "input", "env.json")) or {}
    prov = _json(os.path.join(session, "output", "tables", "de_provenance.json")) or {}
    return {"schema": SCHEMA,
            "skill_version": prov.get("skill_version"),
            "platform": {"os": env.get("os"), "arch": env.get("arch")},
            "acquisition": acquisition(session), "design": design(session),
            "search": search(session), "differential": differential(session),
            "audit": audit(session), "sample_quality": quality(session),
            "methods": methods(session)}


def flatten(value, prefix=""):
    """{dotted key: leaf}. A list of plain values is one leaf; the Methods are one leaf per line."""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            out.update(flatten(v, f"{prefix}.{k}" if prefix else str(k)))
        return out or {prefix: {}}
    return {prefix: value}


def _table_part(contrast):
    """A contrast as the DE table's file name spells it (R's make.names: other characters -> '.')."""
    return re.sub(r"[^A-Za-z0-9_.]", ".", contrast)


def _reverse_of(contrast, others):
    """The member of `others` that is `contrast` with its two sides swapped, or None."""
    for m in re.finditer("-", contrast):
        swapped = contrast[m.end():] + "-" + contrast[:m.start()]
        if swapped in others:
            return swapped
    return None


def align_contrasts(before, after):
    """(after rewritten, [(before's name, after's name)]) for contrasts `after` names the other way.

    Which group comes first in a contrast is a naming choice, not a result: B-A and A-B are one
    comparison with every sign swapped. Each such contrast of `after` is renamed to `before`'s
    spelling, in the contrast list, the per-contrast counts and the DE table's name, and its up and
    down counts change places. The counts are then compared like any others."""
    da, db = before.get("differential") or {}, after.get("differential") or {}
    pa, pb = da.get("provenance") or {}, db.get("provenance") or {}
    ca, cb = pa.get("contrasts"), pb.get("contrasts")
    if not (isinstance(ca, list) and isinstance(cb, list)):
        return after, []
    pairs = []
    for c in cb:
        if isinstance(c, str) and c not in ca:
            rev = _reverse_of(c, [x for x in ca if isinstance(x, str) and x not in cb])
            if rev:
                pairs.append((rev, c))
    if not pairs:
        return after, []
    after = json.loads(json.dumps(after))
    db = after["differential"]
    pb = db["provenance"]
    for mine, theirs in pairs:
        pb["contrasts"] = [mine if c == theirs else c for c in pb["contrasts"]]
        per = pb.get("significant_per_contrast")
        if isinstance(per, dict) and theirs in per:
            per[mine] = per.pop(theirs)
        tables = db.get("tables") or {}
        for name in list(tables):
            tail = "_" + _table_part(theirs) + ".csv"
            if name.endswith(tail):
                t = tables.pop(name)
                t["up"], t["down"] = t.get("down"), t.get("up")
                tables[name[:-len(tail)] + "_" + _table_part(mine) + ".csv"] = t
    return after, pairs


def compare(before, after, ignore=()):
    """[(key, before, after)] for every leaf that differs, in key order.

    A contrast named in the opposite direction is one row (differential.contrast_direction)."""
    after, reversed_pairs = align_contrasts(before, after)
    a, b = flatten(before), flatten(after)
    rows = []
    if reversed_pairs:
        a["differential.contrast_direction"] = [mine for mine, _ in reversed_pairs]
        b["differential.contrast_direction"] = [theirs for _, theirs in reversed_pairs]
    for key in sorted(set(a) | set(b)):
        if any(key == p or key.startswith(p + ".") for p in ignore):
            continue
        va, vb = a.get(key, "<absent>"), b.get(key, "<absent>")
        if va == vb:
            continue
        if isinstance(va, list) and isinstance(vb, list) and key.split(".")[0] in ("methods", "search"):
            gone = [x for x in va if x not in vb]
            new = [x for x in vb if x not in va]
            rows.append((key, gone or "(same lines, another order)", new or "(same lines, another order)"))
            continue
        rows.append((key, va, vb))
    return rows


def _cell(v, width=110):
    s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, sort_keys=True)
    s = s.replace("|", "\\|").replace("\n", " ")
    return s if len(s) <= width else s[:width - 1] + "…"


def report(rows, names=("before", "after")):
    if not rows:
        return "No differences."
    out = [f"{len(rows)} difference(s).", "", f"| What | {names[0]} | {names[1]} |", "|---|---|---|"]
    out += [f"| {k} | {_cell(a)} | {_cell(b)} |" for k, a, b in rows]
    return "\n".join(out)


# By default the two things that say WHICH release and computer made the record are not
# differences: comparing a release with the next one is the point.
DEFAULT_IGNORE = ("skill_version", "platform")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("snapshot", help="write a session folder's record")
    s.add_argument("session")
    s.add_argument("--out", help="the JSON to write (default: print it)")
    c = sub.add_parser("compare", help="list every difference between two records")
    c.add_argument("before")
    c.add_argument("after")
    c.add_argument("--ignore", nargs="*", default=[], metavar="KEY",
                   help="keys (and everything under them) to leave out, e.g. methods")
    c.add_argument("--strict", action="store_true",
                   help="also compare the skill version and the platform")
    a = ap.parse_args(argv)
    if a.cmd == "snapshot":
        text = json.dumps(snapshot(a.session), indent=1, ensure_ascii=False, sort_keys=True)
        if a.out:
            with open(a.out, "w", encoding="utf-8") as fh:
                fh.write(text + "\n")
            print(f"wrote {a.out}")
        else:
            print(text)
        return 0
    before, after = _json(a.before), _json(a.after)
    for path, d in ((a.before, before), (a.after, after)):
        if not isinstance(d, dict) or d.get("schema") != SCHEMA:
            raise SystemExit(f"suite_snapshot: {path} is not a {SCHEMA} record")
    rows = compare(before, after, tuple(a.ignore) + (() if a.strict else DEFAULT_IGNORE))
    print(report(rows, (os.path.basename(a.before), os.path.basename(a.after))))
    return 1 if rows else 0


if __name__ == "__main__":
    sys.exit(main())
