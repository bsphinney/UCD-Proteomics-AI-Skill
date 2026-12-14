#!/usr/bin/env python3
"""Run the quick tier (suite_replay) on every session of a suite list and say which ones changed (#61).

Usage:
    python3 tools/suite_run.py LIST.tsv --work NEW_DIR [--scripts SCRIPTS_DIR]
        exit 0 nothing differs anywhere, 1 something differs, 2 a step failed or a session is missing

LIST.tsv has one finished session per line, tab-separated; `#` starts a comment:
    name <TAB> session folder <TAB> options (optional)
The options are suite_replay's own, for example `--with-detection --env-file ~/env.sh`.

Each session is re-run in NEW_DIR/<name>, and suite_replay's full report for it is written to
NEW_DIR/<name>.report.txt. A list of Core work names clients: keep it and NEW_DIR off GitHub.
On a UC Davis cluster run this inside a job, never on a login node. Standard library only.
"""
import argparse
import contextlib
import io
import os
import re
import shlex
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import suite_replay  # noqa: E402

VERDICT = {0: "no differences", 1: "DIFFERS", 2: "A STEP FAILED"}


def read_list(path):
    """[(name, session, [options])] from the list file."""
    entries, seen = [], set()
    with open(path, encoding="utf-8") as fh:
        for n, line in enumerate(fh, 1):
            line = line.rstrip("\n")
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            cells = [c.strip() for c in line.split("\t")]
            if len(cells) < 2 or not cells[0] or not cells[1]:
                raise SystemExit(f"suite_run: {path} line {n}: need a name, a tab and a session folder")
            name = cells[0]
            if not re.fullmatch(r"[A-Za-z0-9_.-]+", name) or name in seen:
                raise SystemExit(f"suite_run: {path} line {n}: the name '{name}' must be unique and "
                                 "made of letters, digits, _ . -")
            seen.add(name)
            entries.append((name, cells[1], shlex.split(cells[2]) if len(cells) > 2 else []))
    if not entries:
        raise SystemExit(f"suite_run: {path} lists no session")
    return entries


def run_one(name, session, options, work, scripts):
    """(exit code, report text) of one session's replay. A refusal is exit 2 with its message."""
    argv = [session, "--work", os.path.join(work, name)] + (["--scripts", scripts] if scripts else [])
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            code = suite_replay.main(argv + options)
    except SystemExit as exc:
        code = 2
        out.write(f"{exc}\n")
    return code, out.getvalue()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("list", help="the suite list (name, session folder, options; tab-separated)")
    ap.add_argument("--work", required=True, help="a new folder for the re-runs and their reports")
    ap.add_argument("--scripts", help="the scripts folder to test (default: this checkout's)")
    a = ap.parse_args(argv)
    entries = read_list(a.list)
    work = os.path.abspath(os.path.expanduser(a.work))
    os.makedirs(work, exist_ok=True)
    worst, lines = 0, []
    for name, session, options in entries:
        code, text = run_one(name, os.path.expanduser(session), options, work, a.scripts)
        with open(os.path.join(work, f"{name}.report.txt"), "w", encoding="utf-8") as fh:
            fh.write(text)
        found = re.search(r"^(\d+) difference\(s\)\.", text, re.M)
        detail = f" ({found.group(1)} rows)" if code == 1 and found else ""
        lines.append(f"  {name}: {VERDICT.get(code, f'exit {code}')}{detail}")
        print(lines[-1], flush=True)
        worst = max(worst, code)
    print(f"\n{len(entries)} session(s): {VERDICT.get(worst, 'failed')}. Reports: {work}/<name>.report.txt")
    return worst


if __name__ == "__main__":
    sys.exit(main())
