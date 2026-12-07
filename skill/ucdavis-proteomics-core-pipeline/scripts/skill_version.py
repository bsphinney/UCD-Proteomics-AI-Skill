#!/usr/bin/env python3
"""
skill_version.py  --  The ONE reader of this skill's version: .claude-plugin/plugin.json beside
scripts/. In the installed skill it is always there. On HIVE it is there when both folders were
put up together (`hive_exec.sh --put-skill`, again after every skill update).

Every record that names the skill version reads it here: record_run.py, provenance.py,
make_deposit.py (sdrf.tsv, prepare_upload.sbatch), core_submission.py. Three cannot import it and
carry a mirror, kept equal by tests/test_skill_version.py: notify_slack.py (on HIVE it also runs
from stdin, with no sibling to import), report_issue.sh (bash; on Windows `python3` is often the
Microsoft Store stub) and skill_version.R (R: run_de.R's, for the DE-LIMP session).

When plugin.json is not there -- a scripts/ folder copied up on its own -- the version is UNKNOWN,
a tagged value, never a guessed one (CLAUDE.md rule 2): it used to read "0.0.0" in sdrf.tsv.

It is also the Python reader of core_admins.txt beside it, the Proteomics Core admins:
core_admins(), line for line what skill_version.sh's skill_core_admins prints (bash). notes.py
imports it; notes.py's copy sent over stdin to HIVE carries a copy, kept equal by
tests/test_notes.py.

    python3 skill_version.py        # prints the version, or UNKNOWN

It is also the session-start UPDATE NOTICE (2.18.0), run by the plugin's SessionStart hook
(hooks/hooks.json): `python3 skill_version.py --update-notice` prints nothing when this copy is
the latest release, and otherwise one plain notice, every session until it is updated -- the two
`claude plugin` commands, `/reload-plugins`, the new version's one-line summary (the first
paragraph of its CHANGELOG entry) and, when the `claude` CLI is on PATH, the instruction to run
them unasked. The latest release is `version` in .claude-plugin/marketplace.json on GitHub main,
fetched with a 3 s limit and cached ~12 h in ~/.proteomics-pipeline/update_check.json; offline it
is silent (and retried hourly). A git checkout (HIVE) is told how far behind origin/main it is and
`git -C <dir> pull --ff-only`. It never raises and always exits 0. This is the quick, cached notice
that works without the agent following SKILL.md; skill_version.sh --session-start / --update
(SKILL.md step 0, access.md "Step 0") remain the full check and the update itself.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
UNKNOWN = "(unknown — plugin.json not found)"
# The same tag in ASCII, for a file whose validators may take nothing else (sdrf.tsv)
UNKNOWN_ASCII = UNKNOWN.strip("()").replace(" — ", " - ")
# The skill's repository when plugin.json names none (from 2.15 its own; up to 2.15 it was
# DE-LIMP). plugin.json's `repository` is what records use; this is only its stand-in.
REPOSITORY = "https://github.com/bsphinney/UCD-Proteomics-AI-Skill"


def skill_version(here=HERE):
    """The version in <here>/../.claude-plugin/plugin.json, or UNKNOWN when it cannot be read."""
    try:
        with open(os.path.join(here, "..", ".claude-plugin", "plugin.json"),
                  encoding="utf-8") as fh:
            v = json.load(fh).get("version")
    except (OSError, ValueError, AttributeError, TypeError):
        v = None
    return v.strip() if isinstance(v, str) and v.strip() else UNKNOWN


def plugin_meta(here=HERE):
    """The whole of plugin.json ({} when it cannot be read), for its other fields (name,
    repository). The version is skill_version()'s: it says when it is unknown."""
    try:
        with open(os.path.join(here, "..", ".claude-plugin", "plugin.json"),
                  encoding="utf-8") as fh:
            m = json.load(fh)
    except (OSError, ValueError, TypeError):
        return {}
    return m if isinstance(m, dict) else {}


#: Where Claude Code records its plugin installs; SKILL_INSTALLED_PLUGINS points a test elsewhere.
INSTALLED_PLUGINS_ENV = "SKILL_INSTALLED_PLUGINS"


def _git(root, *args):
    """Output of `git -C root args`, or None on any failure (no git, not a repo, timeout)."""
    try:
        r = subprocess.run(["git", "-C", root] + list(args), capture_output=True, text=True,
                           timeout=15)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout if r.returncode == 0 else None


def _plugin_record_commit(root, plugins_file=None):
    """The gitCommitSha Claude Code recorded for the plugin install at `root`, or None."""
    path = plugins_file or os.environ.get(INSTALLED_PLUGINS_ENV) or os.path.join(
        os.path.expanduser("~"), ".claude", "plugins", "installed_plugins.json")
    try:
        with open(path, encoding="utf-8") as fh:
            plugins = (json.load(fh) or {}).get("plugins") or {}
        want = os.path.realpath(root)
        for entries in plugins.values():
            for e in entries if isinstance(entries, list) else []:
                ip = e.get("installPath") if isinstance(e, dict) else None
                sha = e.get("gitCommitSha") if isinstance(e, dict) else None
                if (isinstance(ip, str) and isinstance(sha, str) and sha.strip()
                        and os.path.realpath(ip) == want):
                    return sha.strip()
    except (OSError, ValueError, AttributeError, TypeError):
        pass
    return None


def skill_commit(here=HERE, plugins_file=None):
    """The git commit of the copy of the skill that is running (the folder above `here`, i.e.
    from __file__, so on HIVE it is the HIVE checkout's). Never raises. Returns
      {"commit": <40-hex or "unknown">, "short": <7 or "unknown">, "dirty": True/False/None,
       "source": "git checkout" | "plugin install record" | "unknown", "reason": <str, if unknown>,
       "repository": <plugin.json's>}
    1. a git checkout: `git rev-parse HEAD`; dirty = any uncommitted change under the skill folder.
    2. a Claude Code plugin-cache copy (no .git): installed_plugins.json's gitCommitSha for the
       entry whose installPath is this folder (dirty is None: not checkable).
    3. otherwise "unknown", with why."""
    root = os.path.realpath(os.path.join(here, ".."))
    out = {"commit": "unknown", "short": "unknown", "dirty": None, "source": "unknown",
           "repository": plugin_meta(here).get("repository") or REPOSITORY}
    sha = (_git(root, "rev-parse", "HEAD") or "").strip()
    top = (_git(root, "rev-parse", "--show-toplevel") or "").strip()
    if len(sha) >= 40 and top:
        status = _git(root, "status", "--porcelain", "--", root)
        out.update(commit=sha, short=sha[:7], source="git checkout",
                   dirty=None if status is None else bool(status.strip()))
        return out
    sha = _plugin_record_commit(root, plugins_file)
    if sha:
        out.update(commit=sha, short=sha[:7], source="plugin install record")
        return out
    out["reason"] = ("not a git checkout, and no Claude Code plugin install record names this "
                     "folder")
    return out


def commit_label(info):
    """How the commit reads after the version: "abc1234", "abc1234, uncommitted changes", or
    "commit unknown"."""
    if not info or info.get("commit") in (None, "unknown"):
        return "commit unknown"
    return info["short"] + (", uncommitted changes" if info.get("dirty") else "")


#: The characters sed's [[:space:]] matches (skill_version.sh strips them from both ends).
_SPACE = " \t\n\r\x0b\x0c"


def admin_lines(text):
    """core_admins.txt's text -> its admins, in file order: `#` to the end of a line dropped,
    blanks at both ends and every CR removed, empty lines skipped -- skill_version.sh's
    `sed 's/#.*//; s/[[:space:]]*$//; s/^[[:space:]]*//' | tr -d '\r' | grep -v '^$'`."""
    out = []
    for ln in text.split("\n"):
        ln = ln.split("#", 1)[0].rstrip(_SPACE).lstrip(_SPACE).replace("\r", "")
        if ln:
            out.append(ln)
    return out


def core_admins(path=None):
    """The Proteomics Core admins in core_admins.txt (`path`, default beside this file). [] when
    it is missing or unreadable: no admins, and whatever they would vouch for is not trusted."""
    try:
        with open(path or os.path.join(HERE, "core_admins.txt"), "rb") as fh:
            data = fh.read()
    except OSError:
        return []
    return admin_lines(data.decode("utf-8", "replace"))


# ---- the session-start update notice -------------------------------------------------------
RAW = "https://raw.githubusercontent.com/bsphinney/UCD-Proteomics-AI-Skill/main/"
#: Where the latest release is read; a test points these at file:// URLs (no network in tests).
LATEST_URL_ENV, CHANGELOG_URL_ENV = "SKILL_LATEST_URL", "SKILL_CHANGELOG_URL"
CACHE_DIR_ENV = "SKILL_UPDATE_CACHE_DIR"
MARKETPLACE = "ucdavis-proteomics-core"
PLUGIN_ID = "ucdavis-proteomics-core-pipeline@" + MARKETPLACE
CACHE_TTL = 12 * 3600          # a good answer is reused this long
RETRY_AFTER = 3600             # after a failed fetch (offline), try again this late
FETCH_TIMEOUT = 3              # seconds, per request


def _cache_path(cache_dir=None):
    return os.path.join(cache_dir or os.environ.get(CACHE_DIR_ENV) or os.path.join(
        os.path.expanduser("~"), ".proteomics-pipeline"), "update_check.json")


def _vtuple(v):
    """'2.17.0' (or 'v2.17.0', '2.17.0-rc1') -> (2, 17, 0); None when it is not a plain version."""
    m = re.match(r"^v?(\d+(?:\.\d+)*)", v.strip()) if isinstance(v, str) else None
    return tuple(int(x) for x in m.group(1).split(".")) if m else None


def _fetch(url, timeout=FETCH_TIMEOUT):
    """The text at url (https or file), or None on any failure or a slow answer."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return r.read(2_000_000).decode("utf-8", "replace")
    except Exception:
        return None


def _changelog_summary(text, version):
    """The first paragraph of `version`'s entry in CHANGELOG.md text (`## [Skill X.Y.Z] ...`), on
    one line and at most ~400 characters; "" when there is none."""
    m = re.search(r"^## \[(?:Skill )?v?" + re.escape(version) + r"\][^\n]*\n+", text or "", re.M)
    if not m:
        return ""
    para = re.split(r"\n\s*\n|\n#", text[m.end():], maxsplit=1)[0]
    para = " ".join(para.split())
    return para if len(para) <= 400 else para[:397].rsplit(" ", 1)[0] + "..."


def latest_release(cache_dir=None, now=None):
    """{"version", "summary"} of the latest release, or None when it is not known. One short
    fetch of marketplace.json (+ the CHANGELOG when the version is new), cached in
    <cache_dir>/update_check.json for 12 h (1 h after a failed fetch, so an offline session is
    not slowed every time); a stale answer is still used when the refresh fails."""
    path = _cache_path(cache_dir)
    now = time.time() if now is None else now
    try:
        with open(path, encoding="utf-8") as fh:
            cache = json.load(fh)
        if not isinstance(cache, dict):
            cache = {}
    except (OSError, ValueError):
        cache = {}
    checked = cache.get("checked")
    age = now - checked if isinstance(checked, (int, float)) else None
    if age is not None and 0 <= age < (CACHE_TTL if cache.get("ok") else RETRY_AFTER):
        return {"version": cache["version"], "summary": cache.get("summary", "")} \
            if cache.get("version") else None
    new = {"checked": now, "ok": False, "version": cache.get("version"),
           "summary": cache.get("summary", "")}
    text = _fetch(os.environ.get(LATEST_URL_ENV) or RAW + ".claude-plugin/marketplace.json")
    try:
        ver = json.loads(text).get("version") if text else None
    except (ValueError, AttributeError):
        ver = None
    if _vtuple(ver):
        summary = cache.get("summary", "") if ver == cache.get("version") else ""
        if not summary:
            summary = _changelog_summary(
                _fetch(os.environ.get(CHANGELOG_URL_ENV) or RAW + "CHANGELOG.md") or "", ver)
        new.update(ok=True, version=ver, summary=summary)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(new, fh)
    except OSError:
        pass
    return {"version": new["version"], "summary": new["summary"]} if new["version"] else None


def _installed_versions(plugins_file=None):
    """The versions installed_plugins.json records for this plugin (a list, maybe empty)."""
    path = plugins_file or os.environ.get(INSTALLED_PLUGINS_ENV) or os.path.join(
        os.path.expanduser("~"), ".claude", "plugins", "installed_plugins.json")
    try:
        with open(path, encoding="utf-8") as fh:
            entries = ((json.load(fh) or {}).get("plugins") or {}).get(PLUGIN_ID) or []
        return [e["version"] for e in entries if isinstance(e, dict) and _vtuple(e.get("version"))]
    except (OSError, ValueError, AttributeError, TypeError):
        return []


def _checkout_behind(root, refresh):
    """(toplevel, commits behind origin/main) for a git checkout, or None. `refresh` first runs a
    time-limited `git fetch origin main`."""
    top = (_git(root, "rev-parse", "--show-toplevel") or "").strip()
    if not top:
        return None
    if refresh:
        try:
            subprocess.run(["git", "-C", top, "fetch", "--quiet", "origin", "main"],
                           capture_output=True, timeout=8, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError):
            pass
    n = (_git(top, "rev-list", "--count", "HEAD..origin/main") or "").strip()
    return (top, int(n)) if n.isdigit() else None


# Updating is safe while another session runs an analysis (the old version's folder stays on
# disk); reloading in the middle of one is not.
RELOAD_TIMING = (" If an analysis is running in this session, they type it after it finishes: a reload mid-analysis runs the later steps on the new version and the earlier ones on the old, and the run's records would mix the two.")

# Who updates without asking. The director's rule (run, don't ask) is for Core staff; anyone
# else who installed the public skill is asked first, so their version never changes between
# two analyses unless they chose it. staff.core_staff() -- THE test of Core staff -- can take
# a HIVE round trip, too slow for every session start, so each time it confirms a person it
# records that here, and the notice trusts a confirmation from the last STAFF_CONFIRMED_DAYS.
# No record, an old one or an unreadable one: ask. (The record only changes how this person's
# own copy is updated; it grants nothing else.)
STAFF_CONFIRMED_FILE = "core_staff_confirmed.json"
STAFF_CONFIRMED_DAYS = 30


def staff_confirmed_path(cache_dir=None):
    return os.path.join(os.path.dirname(_cache_path(cache_dir)), STAFF_CONFIRMED_FILE)


def record_staff_confirmed(login, how, cache_dir=None, now=None):
    """Called by staff.core_staff() when it confirms a person. Never raises."""
    try:
        p = staff_confirmed_path(cache_dir)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as fh:
            json.dump({"login": login, "how": how, "at": now if now is not None else time.time()}, fh)
    except Exception:
        pass


def staff_confirmed(cache_dir=None, now=None):
    """True when staff.core_staff() confirmed this person in the last STAFF_CONFIRMED_DAYS."""
    try:
        with open(staff_confirmed_path(cache_dir), encoding="utf-8") as fh:
            at = float(json.load(fh).get("at"))
    except Exception:
        return False
    age = (now if now is not None else time.time()) - at
    return 0 <= age <= STAFF_CONFIRMED_DAYS * 86400


def update_notice(here=HERE, plugins_file=None, cache_dir=None, now=None, claude_on_path=None):
    """The notice text, or "" when nothing is to be said (up to date, or the latest release is
    not known). Never raises."""
    try:
        return _update_notice(here, plugins_file, cache_dir, now, claude_on_path)
    except Exception:
        return ""


def _update_notice(here, plugins_file, cache_dir, now, claude_on_path):
    running = skill_version(here)
    if not _vtuple(running):
        return ""
    info = skill_commit(here, plugins_file)
    cache_file = _cache_path(cache_dir)
    try:
        stale = (time.time() if now is None else now) - os.path.getmtime(cache_file) > CACHE_TTL
    except OSError:
        stale = True
    latest = latest_release(cache_dir, now)
    newer = bool(latest and _vtuple(latest["version"]) > _vtuple(running))
    if info["source"] == "git checkout":
        behind = _checkout_behind(os.path.realpath(os.path.join(here, "..")), refresh=stale)
        if not behind or behind[1] == 0:
            return ""
        top, n = behind
        return ("Skill update available: this copy of the skill (%s, a git checkout in %s) is %d "
                "commit%s behind origin/main%s.%s\nTo update it, run: git -C %s pull --ff-only"
                % (running, top, n, "" if n == 1 else "s",
                   " (latest release %s)" % latest["version"] if newer else "",
                   " What is new: " + latest["summary"] if newer and latest["summary"] else "",
                   top))
    if not newer:
        return ""
    new = latest["version"]
    if any((_vtuple(v) or ()) >= _vtuple(new) for v in _installed_versions(plugins_file)):
        return ("Skill update installed, not yet loaded: this session still runs skill %s and %s "
                "is installed. Tell the person to type /reload-plugins (only they can).%s"
                % (running, new, RELOAD_TIMING))
    if claude_on_path is None:
        claude_on_path = bool(shutil.which("claude"))
    head = ("Skill update available: you are running the UC Davis Proteomics skill %s; the latest "
            "release is %s.%s\nTo update, run these two commands in a terminal, then type "
            "/reload-plugins in Claude Code:\nclaude plugin marketplace update %s\n"
            "claude plugin update %s\n"
            % (running, new, " What is new: " + latest["summary"] if latest["summary"] else "",
               MARKETPLACE, PLUGIN_ID))
    if claude_on_path and staff_confirmed(cache_dir, now):
        return head + ("Agent: this person is Core staff and the `claude` CLI is on PATH, so run "
                       "those two commands yourself now, without asking, then tell the person to "
                       "type /reload-plugins (only they can).%s Mention this notice in one line "
                       "before other work, every session until the skill is updated." % RELOAD_TIMING)
    if claude_on_path:
        return head + ("Agent: before other work, ask the person in one line whether to update the "
                       "skill now (it changes the version later analyses run on; each run records "
                       "its version). If yes, run those two commands yourself, then tell them to "
                       "type /reload-plugins (only they can).%s If no, do not ask again this "
                       "session." % RELOAD_TIMING)
    return head + ("Agent: tell the person this in one line before other work, every session "
                   "until the skill is updated.%s" % RELOAD_TIMING)


def label(version, ascii=False):
    """How a version reads after the skill's name: "v2.8.0", or the UNKNOWN tag as it is --
    UNKNOWN_ASCII with ascii=True."""
    if version == UNKNOWN:
        return UNKNOWN_ASCII if ascii else UNKNOWN
    return f"v{version}"


if __name__ == "__main__":
    if sys.argv[1:] == ["--update-notice"]:
        _n = update_notice()
        if _n:
            print(_n)
        sys.exit(0)
    print(skill_version())
