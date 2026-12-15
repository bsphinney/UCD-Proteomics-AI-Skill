#!/usr/bin/env python3
"""Re-run a finished session's steps after the search with another copy of the skill's scripts, and list what changed (#61).

This is the quick tier of the dataset suite. No agent takes part and no search is run: the stored
search result of a finished session is copied to a new folder, the commands that session recorded
after its search (logs/commands.log) are run again there with the scripts of the branch under
test, and the new folder is compared with the old one by suite_snapshot. The pass rule is
"nothing differs".

Usage:
    python3 tools/suite_replay.py SESSION_DIR --work NEW_DIR [--scripts SCRIPTS_DIR] [--list]
                                  [--with-detection] [--env-file FILE] [--commands FILE]
        --scripts          the scripts to test (default: this checkout's skill scripts)
        --with-detection   also re-run step 2 and the search parameters; the raw files the
                           session read must still be where they were
        --commands         a file of the steps, one command per line as in commands.log, for a
                           session that ran them from a job script and did not log them
        --env-file         a shell file to read first for what those steps need (for
                           example where the Thermo readers are)
        --list      print the commands that would be run, and run nothing
        exit 0 nothing differs, 1 something differs, 2 a step failed

What is re-run: the steps that turn a search result into numbers, and only those:
    collect_conditions.py --validate, silac.py --validate, run_silac.R, run_de.R, normalization_check.py, make_figures.R,
    audit_results.py, sample_quality.py.
A step that named a person (--by) gets the login from the old session's staff-only record, because
commands.log holds a placeholder there. The normalisation check's exit 3 (it stops to ask) is not
a failure.
With --with-detection, also the steps before the search that decide how it would be run:
    detect_acquisition.py, resolve_defaults.py, estimate_params.py.
Without it the detection and the parameters are COPIED from the old session, so they always
compare equal: a change to step 2 or to the parameter scripts is not tested.
What is never re-run: the search itself, and everything an agent writes (the report, the Methods
document, the reviews). Those belong to the full tier.

The old session is only read. NEW_DIR gets a copy of input/ and of the files of output/search
(spectral libraries and sub-folders are left out: the steps above do not read them). Each step's
output is in NEW_DIR/logs/replay_NN_<script>.log. Standard library only.
"""
import argparse
import getpass
import glob
import json
import os
import re
import shlex
import shutil
import subprocess
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import suite_snapshot  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_SCRIPTS = os.path.join(os.path.dirname(HERE), "skill", "ucdavis-proteomics-core-pipeline", "scripts")
REPLAYED = ("collect_conditions.py", "silac.py", "run_silac.R", "run_de.R", "normalization_check.py", "make_figures.R",
            "audit_results.py", "sample_quality.py")
BEFORE_SEARCH = ("detect_acquisition.py", "resolve_defaults.py", "estimate_params.py")
INTERPRETERS = ("python", "python3", "Rscript", "bash")
STAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z?\s+")
ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
SKIPPED_SEARCH_FILES = (".speclib",)
# Exit codes that are an answer and not a failure: the normalisation check stops to ask with 3.
ALSO_FINE = {("normalization_check.py", "run"): (3,)}
# commands.log holds a placeholder where a command named a person (staff.py redacts these flags).
NAME_FLAGS = ("--by", "--override-by")
LOGIN = re.compile(r"^[a-z0-9_.-]+$")


def parse_line(line):
    """(env, argv, stdout file) of one commands.log line, or None when it is not a command."""
    text = STAMP.sub("", line.strip())
    if not text or text.startswith("#"):
        return None
    try:
        tokens = shlex.split(text, comments=True)
    except ValueError:
        return None
    env = {}
    while tokens and ASSIGNMENT.match(tokens[0]):
        key, _, value = tokens.pop(0).partition("=")
        env[key] = value
    out = None
    if ">" in tokens:
        i = tokens.index(">")
        out = tokens[i + 1] if i + 1 < len(tokens) else None
        tokens = tokens[:i]
    return (env, tokens, out) if tokens else None


def script_of(argv):
    """The base name of the script a command runs, or None."""
    if len(argv) >= 2 and os.path.basename(argv[0]) in INTERPRETERS:
        return os.path.basename(argv[1])
    return None


def wanted(argv):
    name = script_of(argv)
    if name not in REPLAYED:
        return False
    return "--validate" in argv if name in ("collect_conditions.py", "silac.py") else True


def _last(parsed, script, default):
    return max((i for i, (_, argv, _) in enumerate(parsed) if script_of(argv) == script),
               default=default)


def recorded(session, detection=False, commands=None):
    """The session's recorded commands to re-run, parsed: those after its last search, and with
    `detection` first the step-2 and parameter commands between its last `session.py init` and
    that search (a session that was set up twice is replayed as it was set up last)."""
    path = commands or os.path.join(session, "logs", "commands.log")
    if not os.path.isfile(path):
        raise SystemExit(f"suite_replay: {path} is missing: this session recorded no commands "
                         "(--commands gives them in a file)")
    with open(path, encoding="utf-8", errors="replace") as fh:
        parsed = [p for p in (parse_line(ln) for ln in fh) if p]
    search = _last(parsed, "run_search.py", -1)
    after = [p for p in parsed[search + 1:] if wanted(p[1])]
    if not detection:
        return after
    if search < 0:
        raise SystemExit("suite_replay: --with-detection needs a session that recorded its search")
    start = max((i for i, (_, argv, _) in enumerate(parsed[:search])
                 if script_of(argv) == "session.py" and "init" in argv), default=-1)
    before = [p for p in parsed[start + 1:search] if script_of(p[1]) in BEFORE_SEARCH]
    return before + after


def expand(args):
    """A recorded file pattern (the shell expanded it when the command first ran) as its files."""
    out = []
    for a in args:
        found = sorted(glob.glob(a)) if os.path.isabs(a) and glob.has_magic(a) else []
        out.extend(found or [a])
    return out


def read_env(path):
    """The environment after a shell has read `path` (export lines, `source`, $HOME and so on)."""
    if not os.path.isfile(path):
        raise SystemExit(f"suite_replay: {path} is missing")
    done = subprocess.run(["bash", "-c", 'set -a; . "$1" >/dev/null 2>&1; env -0', "bash", path],
                          stdout=subprocess.PIPE, stdin=subprocess.DEVNULL)
    env = {}
    for item in done.stdout.decode("utf-8", "replace").split("\0"):
        key, sep, value = item.partition("=")
        if sep and key:
            env[key] = value
    return env


def decided_by(session):
    """The login the session's staff-only records name for its last decision, else this account's."""
    found = None
    for path in sorted(glob.glob(os.path.join(session, "logs", "*.staff.json"))):
        try:
            with open(path, encoding="utf-8") as fh:
                entries = json.load(fh).get("entries") or []
        except (OSError, ValueError, AttributeError):
            continue
        for e in entries:
            if isinstance(e, dict) and isinstance(e.get("by"), str) and LOGIN.match(e["by"]):
                found = e["by"]
    return found or getpass.getuser()


def with_login(args, login):
    """A redacted --by value (anything that is not a login) replaced by the recorded login."""
    out = list(args)
    for i, a in enumerate(out[:-1]):
        if a in NAME_FLAGS and not LOGIN.match(out[i + 1]):
            out[i + 1] = login
    return out


def plan(session, work, scripts, detection=False, commands=None):
    """[(env, argv, stdout file)] to run in `work`: each step's script from `scripts`, each path
    that pointed into the old session pointing into the new folder."""
    name = re.escape(os.path.basename(os.path.normpath(session)))
    inside = re.compile(r"(?:(?<=^)|(?<=[=:,]))[^=:,\s]*/" + name + r"(?=/|$)")
    steps = []
    login = decided_by(session)
    for env, argv, out in recorded(session, detection, commands):
        program = sys.executable if os.path.basename(argv[0]).startswith("python") else argv[0]
        rest = with_login([inside.sub(lambda m: work, a) for a in argv[2:]], login)
        if os.path.basename(argv[1]) in BEFORE_SEARCH:
            rest = expand(rest)
        steps.append((env, [program, os.path.join(scripts, os.path.basename(argv[1]))] + rest,
                      inside.sub(lambda m: work, out) if out else None))
    return steps


def prepare(session, work):
    """Copy what the steps read into the new folder. The old session is not written to."""
    if os.path.exists(work) and os.listdir(work):
        raise SystemExit(f"suite_replay: {work} is not empty; give a new folder")
    source = os.path.join(session, "output", "search")
    if not os.path.isdir(source):
        raise SystemExit(f"suite_replay: {source} is missing: there is no stored search to start from")
    os.makedirs(os.path.join(work, "logs"))
    if os.path.isdir(os.path.join(session, "input")):
        shutil.copytree(os.path.join(session, "input"), os.path.join(work, "input"))
    dest = os.path.join(work, "output", "search")
    os.makedirs(dest)
    for entry in sorted(os.listdir(source)):
        path = os.path.join(source, entry)
        if os.path.isfile(path) and not entry.endswith(SKIPPED_SEARCH_FILES):
            shutil.copy2(path, os.path.join(dest, entry))


def run(steps, work, extra_env=None):
    """Run each step in the new folder. Returns [(number, script, exit code)]."""
    results = []
    for n, (env, argv, out) in enumerate(steps, 1):
        script = os.path.basename(argv[1])
        log = os.path.join(work, "logs", f"replay_{n:02d}_{script}.log")
        with open(log, "w", encoding="utf-8") as err:
            err.write("$ " + " ".join(shlex.quote(a) for a in argv) + "\n")
            err.flush()
            target = os.path.join(work, out) if out else None
            stdout = open(target, "w", encoding="utf-8") if target else err
            try:
                code = subprocess.run(argv, cwd=work, env=dict(os.environ, **(extra_env or {}), **env), stdout=stdout,
                                      stderr=err, stdin=subprocess.DEVNULL).returncode
            except OSError as exc:
                err.write(f"could not start: {exc}\n")
                code = 127
            finally:
                if target:
                    stdout.close()
        fine = code == 0 or code in ALSO_FINE.get((script, argv[2] if len(argv) > 2 else ""), ())
        note = "ok" if code == 0 else f"exit {code}" + (" (it stops to ask; the next step answers)"
                                                        if fine else f" (see {log})")
        print(f"  {n:2d}. {script}: {note}", flush=True)
        results.append((n, script, 0 if fine else code))
    return results


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("session", help="a finished session folder with a stored search")
    ap.add_argument("--work", required=True, help="a new, empty folder for the re-run")
    ap.add_argument("--scripts", default=DEFAULT_SCRIPTS, help="the scripts folder to test")
    ap.add_argument("--list", action="store_true", help="print the commands and run nothing")
    ap.add_argument("--with-detection", action="store_true",
                    help="also re-run step 2 and the search parameters (needs the raw files)")
    ap.add_argument("--commands", metavar="FILE",
                    help="read the steps from this file, not from the session's logs/commands.log")
    ap.add_argument("--env-file", help="a shell file to read before the steps (their environment)")
    ap.add_argument("--ignore", nargs="*", default=[], metavar="KEY",
                    help="snapshot keys to leave out of the comparison")
    a = ap.parse_args(argv)
    session = os.path.abspath(os.path.expanduser(a.session))
    work = os.path.abspath(os.path.expanduser(a.work))
    scripts = os.path.abspath(os.path.expanduser(a.scripts))
    if not os.path.isdir(scripts):
        raise SystemExit(f"suite_replay: {scripts} is not a folder")
    extra_env = read_env(os.path.expanduser(a.env_file)) if a.env_file else {}
    steps = plan(session, work, scripts, a.with_detection,
                 os.path.abspath(os.path.expanduser(a.commands)) if a.commands else None)
    if not steps:
        raise SystemExit("suite_replay: the session recorded none of the steps this tool re-runs "
                         f"after its search ({', '.join(REPLAYED)})")
    if a.list:
        for env, cmd, out in steps:
            prefix = "".join(f"{k}={shlex.quote(v)} " for k, v in env.items())
            print(prefix + " ".join(shlex.quote(c) for c in cmd) + (f" > {out}" if out else ""))
        return 0
    prepare(session, work)
    print(f"Re-running {len(steps)} step(s) in {work} with {scripts}")
    results = run(steps, work, extra_env)
    rows = suite_snapshot.compare(suite_snapshot.snapshot(session), suite_snapshot.snapshot(work),
                                  tuple(a.ignore) + suite_snapshot.DEFAULT_IGNORE)
    print()
    print(suite_snapshot.report(rows, ("recorded", "re-run")))
    failed = [f"{n}. {s}" for n, s, code in results if code != 0]
    if failed:
        print(f"\n{len(failed)} step(s) failed: {', '.join(failed)}")
        return 2
    return 1 if rows else 0


if __name__ == "__main__":
    sys.exit(main())
