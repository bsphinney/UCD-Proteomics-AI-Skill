#!/usr/bin/env python3
"""
box_save.py -- Save a finished session's results to the Core's shared UC Davis Box folder when HIVE
cannot be reached, and copy them back to HIVE when it returns. Core staff only.

The Core director decided this on 2026-12-07 (HIVE maintenance until 2026-12-14): results must not
be left only on one laptop. The copy goes through the Box Drive folder on this computer, into ONE
shared folder, "Proteomics Core - skill results" (the director shares it with Core staff; it then
appears at the top of their Box Drive folder), one subfolder per session, named as the session
folder is named. Sharing is done by people in Box, never here. The folder holds client data: no
file's contents are ever printed or logged, only names, sizes and checksums.

What is saved: the session's results and the records needed to understand them -- the reports,
tables, figures, Methods, the reproducibility bundle, README/AGENTS.md, input/ (conditions, FASTA,
parameters) and logs/ (decisions, commands, reviews, QC records). What is NOT saved
(results_files() below, the one list): the analysis conversation (logs/conversation/, all that
save_transcript.py writes: the director chose session results only), raw files anywhere
(.d folders, .raw, .wiff, .mzML, .dia ...), symbolic links (output/raw_data), the search
output folders (output/search/, output/search_*/ and any folder holding a search_provenance.json)
except each one's small search_provenance.json, the raw archives staged for a deposit
(output/DATA_SUBMISSION/upload_staging), and what the session zip already leaves out as bulk or
scratch (DIA-NN .quant files, predicted spectral libraries, scratch_files.py's rule).

  python3 box_save.py where [--json]
      Is Box Drive here, and the shared folder in it? Exit 0 yes, 3 no (with what to do).
  python3 box_save.py save <session dir> [--hive-dest <HIVE session dir>] [--name <box name>]
      Copy the results into <shared folder>/<name>/ (a re-save updates that copy: changed files
      are replaced, nothing is ever deleted from Box), write box_manifest.json (size, SHA-256 and
      SHA-1 of every file) and PENDING_HIVE_SYNC.txt. Exit 0 saved, 1 some files could not be
      copied, 2 not a session, 3 Box not available.
  python3 box_save.py auto --session <dir> [--hive-dest <dir>] [--hive-unreachable] [--core-staff]
      The hook (session.py finalize, core_sync.sh --put): when this is a Core session, HIVE cannot
      be reached and Box is here, save; otherwise say why nothing was done. Always exit 0: the
      session never fails over Box. Its "say" is the line to give the user.
  python3 box_save.py confirm <session> --result <json file>
      Check the upload against Box's own record. Only an agent with a Box connector (MCP) can
      read that record; it writes what it found (per file: found, size, sha1, Box file id) and
      this compares it with the manifest and writes BOX_CONFIRMED.json or BOX_NOT_CONFIRMED.json.
      Exit 0 confirmed, 3 not confirmed, 2 a result file that cannot be read.
  python3 box_save.py pending [--json]
      The Box sessions still waiting to go back to HIVE.
  python3 box_save.py sync-to-hive [--session <box name>]... [--to <HIVE folder>] [--dry-run]
      Copy each pending session to its place on HIVE (the HIVE session dir recorded at save, or
      <--to>/<box name>), through hive_exec.sh: each file is read from this computer's session
      when it is still here and unchanged, else from the Box Drive copy; checked against the
      manifest; put into a staging folder beside the destination; checked again on HIVE; copied
      in; checked a third time. A file HIVE already has with DIFFERENT content stops that session:
      nothing is copied and the differing files are listed. Then PENDING_HIVE_SYNC.txt is replaced
      by HIVE_SYNCED.txt (who, when, where) and HIVE gets logs/box_sync.jsonl. Exit 0 all synced
      (or none pending), 3 HIVE not reached, 4 a session stopped on a conflict, 5 a session has no
      HIVE place (give --to), 1 another failure.
  python3 box_save.py hive-finish --staging <dir> --dest <dir>
      Internal: runs ON HIVE from the staging folder (sync-to-hive ships this file with the data,
      so HIVE's own copy of the skill may be older). Python 3.6 safe.

Environment: SKILL_BOX_DIR -- the shared folder itself, or the Box Drive folder holding it (an
unusual Box Drive location, and the tests); SKILL_HIVE_EXEC / HIVE_EXEC -- the HIVE transport
(default hive_exec.sh beside this file); SKILL_BOX_AUTO=0 -- the hook does nothing. Standard
library only.
"""
import argparse
import datetime
import getpass
import glob as _glob
import hashlib
import json
import ntpath
import os
import platform
import posixpath
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))

BOX_FOLDER = "Proteomics Core - skill results"
# Box's id for that shared folder: the same for every collaborator it is shared with. A HINT for
# the agent's Box connector check (confirm) and recorded beside what the agent found -- the folder
# is always found by its exact name, never by this id alone.
SHARED_FOLDER_ID_HINT = "445015487935"
BOX_ENV = "SKILL_BOX_DIR"
AUTO_ENV = "SKILL_BOX_AUTO"
ALLOW_TEMP_ENV = "SKILL_BOX_ALLOW_TEMP"      # tests only: let the hook act on a temp folder
MANIFEST = "box_manifest.json"
PENDING = "PENDING_HIVE_SYNC.txt"
SYNCED = "HIVE_SYNCED.txt"
CONFIRMED = "BOX_CONFIRMED.json"
NOT_CONFIRMED = "BOX_NOT_CONFIRMED.json"
MARKERS = (MANIFEST, PENDING, SYNCED, CONFIRMED, NOT_CONFIRMED)
SCHEMA = "box_save/1"
HIVE_LOG = "logs/box_sync.jsonl"            # on HIVE, in the session: one line per sync
STAGING_PREFIX = ".box_incoming."
SYNC_DIR = ".box_sync"                       # inside the staging folder: the list and this script
JOB_ABOVE_BYTES = 300 * 1024 * 1024          # above this the HIVE-side checks run as a SLURM job
BOX_DRIVE_URL = "https://www.box.com/drive"

EXIT_OK, EXIT_PARTIAL, EXIT_USAGE, EXIT_NO_BOX = 0, 1, 2, 3
EXIT_HIVE_DOWN, EXIT_CONFLICT, EXIT_NO_DEST = 3, 4, 5

# Raw MS data, by name: never copied to Box (the director's decision: results only)
RAW_DIR_SUFFIXES = (".d",)
RAW_FILE_SUFFIXES = (".raw", ".wiff", ".wiff2", ".wiff.scan", ".mzml", ".mzml.gz", ".mzxml",
                     ".mzxml.gz", ".dia", ".tdf", ".tdf_bin", ".baf")
SEARCH_RECORD = "search_provenance.json"
# save_transcript.CONV_DIR (a test ties the two): the conversation copies, never sent to Box
CONVERSATION_DIR = "logs/conversation"
JUNK_NAMES = frozenset((".DS_Store", "Thumbs.db", "desktop.ini", "__pycache__"))

EXCLUDED_LABELS = {
    "raw": "raw MS files (.d folders, .raw, .wiff, .mzML, .dia ...): never copied, they stay where "
           "they are",
    "links": "symbolic links (output/raw_data and the like: links to raw files)",
    "search": "the search output folders (output/search and the like): large, kept where they are "
              "-- each one's search_provenance.json IS copied",
    "staging": "output/DATA_SUBMISSION/upload_staging (raw archives staged for a deposit)",
    "conversation": "logs/conversation (the analysis conversation, save_transcript.py: the "
                    "director chose session results only; kept where it is)",
    "bulk": "DIA-NN .quant intermediates and predicted spectral libraries (rebuilt from the "
            "search; kept where they are)",
    "scratch": "scratch files (scratch_files.py: caches, partial writes, stale copies)",
    "junk": "system files (.DS_Store, Thumbs.db, __pycache__)",
    "unsafe_name": "files whose names hold a newline or a backslash (cannot be listed safely)",
}


# ------------------------------------------------------------------------------- small things --
def now():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def who():
    try:
        return getpass.getuser()
    except Exception:                                  # noqa: BLE001 -- never fatal
        return "unknown"


def human(n):
    for unit in ("bytes", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return ("%d %s" % (n, unit)) if unit == "bytes" else ("%.1f %s" % (n, unit))
        n /= 1024.0
    return str(n)


def hashes(path, chunk=1 << 20):
    """(sha256, sha1, size) of a file, read once."""
    h256, h1, size = hashlib.sha256(), hashlib.sha1(), 0
    with open(path, "rb") as fh:
        while True:
            b = fh.read(chunk)
            if not b:
                break
            h256.update(b)
            h1.update(b)
            size += len(b)
    return h256.hexdigest(), h1.hexdigest(), size


def sha256_of(path):
    return hashes(path)[0]


def read_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            v = json.load(fh)
        return v if isinstance(v, dict) else None
    except (OSError, ValueError):
        return None


def write_json(path, obj):
    tmp = path + ".box_tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, indent=2, sort_keys=False)
        fh.write("\n")
    os.replace(tmp, path)


def write_text(path, text):
    tmp = path + ".box_tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)


def remove_quietly(path):
    try:
        os.remove(path)
    except OSError:
        pass


def emit(obj, as_json=True):
    if as_json:
        print(json.dumps(obj, indent=2))
    elif obj.get("say"):
        print(obj["say"])


# --------------------------------------------------------------------------- finding Box Drive --
def platform_kind(system=None, release=None, env=None):
    """mac | windows | msys (Git Bash / MSYS2 Python) | cygwin | wsl | linux."""
    system = platform.system() if system is None else system
    release = platform.release() if release is None else release
    env = os.environ if env is None else env
    s = (system or "").upper()
    if s == "DARWIN":
        return "mac"
    if s == "WINDOWS":
        return "windows"
    if s.startswith("CYGWIN"):
        return "cygwin"
    if s.startswith(("MSYS", "MINGW")):
        return "msys"
    if s == "LINUX" and ("microsoft" in (release or "").lower() or env.get("WSL_DISTRO_NAME")):
        return "wsl"
    return "linux"


def win_to_posix(path, kind):
    """C:\\Users\\x -> /c/Users/x (msys), /cygdrive/c/Users/x (cygwin), /mnt/c/Users/x (wsl) --
    the way hive_exec.sh's winpath() spells a drive path for a Unix-style shell. A path that is
    not a drive path is returned as it is."""
    m = re.match(r"^([A-Za-z]):(?:[\\/](.*))?$", path or "")
    if not m:
        return path
    drive, rest = m.group(1).lower(), (m.group(2) or "").replace("\\", "/").rstrip("/")
    head = {"msys": "/%s", "cygwin": "/cygdrive/%s", "wsl": "/mnt/%s"}.get(kind, "/%s") % drive
    return head + ("/" + rest if rest else "")


def box_roots(kind=None, env=None, home=None, glob=None):
    """The places Box Drive's folder can be on this computer, most likely first."""
    kind = platform_kind() if kind is None else kind
    env = os.environ if env is None else env
    home = os.path.expanduser("~") if home is None else home
    glob = _glob.glob if glob is None else glob
    out = []
    if kind == "mac":
        cs = posixpath.join(home, "Library", "CloudStorage")
        out.append(posixpath.join(cs, "Box-Box"))                  # Box Drive on macOS 12.3+
        out += sorted(p for p in glob(posixpath.join(cs, "Box-*")) if p not in out)
        out.append(posixpath.join(home, "Box"))                     # Box Drive before File Provider
    elif kind == "windows":
        if env.get("USERPROFILE"):
            out.append(ntpath.join(env["USERPROFILE"], "Box"))     # Box Drive's default
        if env.get("HOMEDRIVE") and env.get("HOMEPATH"):
            out.append(ntpath.join(env["HOMEDRIVE"] + env["HOMEPATH"], "Box"))
        out.append(ntpath.join(home, "Box"))
        # Box Drive placed elsewhere (an admin's setting, a second disk): <drive>:\Box
        out += ["%s:\\Box" % c for c in "CDEFGHIJKLMNOPQRSTUVWXYZ"]
    elif kind in ("msys", "cygwin"):
        if env.get("USERPROFILE"):
            out.append(posixpath.join(win_to_posix(env["USERPROFILE"], kind), "Box"))
        out.append(posixpath.join(home, "Box"))
    elif kind == "wsl":
        up = env.get("USERPROFILE")                  # passed only when WSLENV lists it
        if up:
            out.append(posixpath.join(win_to_posix(up, "wsl") if ":" in up else up, "Box"))
        skip = {"Public", "Default", "Default User", "All Users", "WsiAccount"}
        out += sorted(p for p in glob("/mnt/*/Users/*/Box")
                      if posixpath.basename(posixpath.dirname(p)) not in skip)
        out.append(posixpath.join(home, "Box"))
    else:
        out.append(posixpath.join(home, "Box"))
    seen, uniq = set(), []
    for p in out:
        if p not in seen:
            seen.add(p)
            uniq.append(p)
    return uniq


def find_box(env=None, kind=None, home=None, isdir=None, glob=None):
    """{"available", "folder" (the shared folder), "box_root", "how", "checked", "message"}."""
    env = os.environ if env is None else env
    kind = platform_kind(env=env) if kind is None else kind
    isdir = os.path.isdir if isdir is None else isdir
    pm = ntpath if kind == "windows" else posixpath
    res = {"available": False, "folder": None, "box_root": None, "how": None, "checked": [],
           "platform": kind, "message": None}
    given = (env.get(BOX_ENV) or "").strip()
    if given:
        given = os.path.expanduser(given)
        res["checked"].append(given)
        inner = pm.join(given, BOX_FOLDER)
        if pm.basename(given.rstrip("/\\")) != BOX_FOLDER and isdir(inner):
            res.update(available=True, folder=inner, box_root=given, how=BOX_ENV)
        elif isdir(given):
            res.update(available=True, folder=given, box_root=pm.dirname(given.rstrip("/\\")),
                       how=BOX_ENV)
        else:
            res["message"] = ("%s is set to %s, which is not a folder on this computer. Point it at "
                              "the shared Box folder \"%s\" (or the Box Drive folder that holds it), "
                              "or unset it to let the skill find Box Drive itself."
                              % (BOX_ENV, given, BOX_FOLDER))
        return res
    roots_found = []
    for root in box_roots(kind=kind, env=env, home=home, glob=glob):
        res["checked"].append(root)
        if not isdir(root):
            continue
        roots_found.append(root)
        folder = pm.join(root, BOX_FOLDER)
        if isdir(folder):
            res.update(available=True, folder=folder, box_root=root, how="Box Drive")
            return res
    if roots_found:
        res["box_root"] = roots_found[0]
        res["message"] = ("Box Drive is on this computer (%s), but the shared folder \"%s\" is not "
                          "in it. Ask the Core director to share that folder with you in Box; once "
                          "you accept the invitation it appears at the top of your Box Drive "
                          "folder. Then run this again." % (roots_found[0], BOX_FOLDER))
    else:
        res["message"] = ("Box Drive was not found on this computer, so the results cannot be saved "
                          "to UC Davis Box. Install Box Drive (%s, or from UC Davis IT), sign in "
                          "with your UC Davis account, and ask the Core director to share the "
                          "folder \"%s\" with you. Then run this again. (If Box Drive is installed "
                          "somewhere unusual, set %s to its folder.)"
                          % (BOX_DRIVE_URL, BOX_FOLDER, BOX_ENV))
    return res


# ----------------------------------------------------------------------- what goes to Box -------
def _here_on_path():
    """The skill's other scripts (scratch_files, record_run, skill_version) import from here."""
    if HERE not in sys.path:
        sys.path.insert(0, HERE)


def _is_raw_dir(name):
    return name.lower().endswith(RAW_DIR_SUFFIXES)


def _is_raw_file(name):
    return name.lower().endswith(RAW_FILE_SUFFIXES)


def _is_search_dir(session_dir, root, name):
    """A search output folder: output/search, output/search_<x>, or any folder holding a
    search_provenance.json (finalize's own test for the session zip)."""
    full = os.path.join(root, name)
    if os.path.abspath(root) == os.path.join(os.path.abspath(session_dir), "output"):
        low = name.lower()
        if low == "search" or low.startswith(("search_", "search-")):
            return True
    return os.path.isfile(os.path.join(full, SEARCH_RECORD))


def results_files(session_dir):
    """THE include/exclude rule: ([rel paths with "/"], {excluded label: count}). See the module
    header for the list in words."""
    _here_on_path()
    try:
        import scratch_files
    except ImportError:                                 # a partial copy: no scratch rule
        scratch_files = None
    sdir = os.path.abspath(session_dir)
    staging = os.path.join(sdir, "output", "DATA_SUBMISSION", "upload_staging")
    # the analysis conversation (save_transcript.py: logs/conversation/ -- <id>.jsonl, index.json,
    # conversation.md): the director chose session results only, not the conversation
    conversation = os.path.join(sdir, *CONVERSATION_DIR.split("/"))
    keep, excluded = [], {}

    def drop(label, n=1):
        if n:
            excluded[EXCLUDED_LABELS[label]] = excluded.get(EXCLUDED_LABELS[label], 0) + n

    def count_tree(path):
        n = 0
        for _r, _d, fs in os.walk(path):
            n += len(fs)
        return n or 1

    for root, dirs, files in os.walk(sdir):
        dirs.sort()
        for d in list(dirs):
            full = os.path.join(root, d)
            if os.path.islink(full):
                dirs.remove(d)
                drop("links")
            elif d in JUNK_NAMES:
                dirs.remove(d)
                drop("junk", count_tree(full))
            elif _is_raw_dir(d):
                dirs.remove(d)
                drop("raw")
            elif os.path.abspath(full) == staging:
                dirs.remove(d)
                drop("staging", count_tree(full))
            elif os.path.abspath(full) == conversation:
                dirs.remove(d)
                drop("conversation", count_tree(full))
            elif _is_search_dir(sdir, root, d):
                dirs.remove(d)
                rec = os.path.join(full, SEARCH_RECORD)
                n = count_tree(full)
                if os.path.isfile(rec) and not os.path.islink(rec):
                    keep.append(os.path.relpath(rec, sdir).replace(os.sep, "/"))
                    n -= 1
                drop("search", n)
        if scratch_files is not None:
            files, k = scratch_files.prune(root, dirs, files)
            drop("scratch", k)
        for fn in sorted(files):
            full = os.path.join(root, fn)
            rel = os.path.relpath(full, sdir).replace(os.sep, "/")
            if os.path.islink(full):
                drop("links")
            elif fn in JUNK_NAMES:
                drop("junk")
            elif _is_raw_file(fn):
                drop("raw")
            elif fn.lower().endswith((".quant", ".predicted.speclib")):
                drop("bulk")
            elif "\n" in rel or "\\" in rel:
                drop("unsafe_name")
            elif os.path.isfile(full):
                keep.append(rel)
    return sorted(set(keep)), excluded


def is_session(path):
    return (os.path.isdir(path)
            and (os.path.isfile(os.path.join(path, "session.json"))
                 or (os.path.isdir(os.path.join(path, "input"))
                     and os.path.isdir(os.path.join(path, "output")))))


# --------------------------------------------------------------------------------- save -------
def origin_of(session_dir):
    return {"host": socket.gethostname(), "path": os.path.abspath(session_dir)}


def _same_origin(man, origin):
    src = (man or {}).get("source") or {}
    return src.get("host") == origin["host"] and src.get("path") == origin["path"]


def box_target(shared, name, origin):
    """The Box folder for this session: <name>, or <name>_2, _3 ... when <name> already holds
    another computer's or another folder's session (never written over)."""
    for i in range(1, 100):
        cand = os.path.join(shared, name if i == 1 else "%s_%d" % (name, i))
        if not os.path.exists(cand):
            return cand, False
        man = read_json(os.path.join(cand, MANIFEST))
        if man is not None and _same_origin(man, origin):
            return cand, True
    raise RuntimeError("no free Box folder name for %s" % name)


def _skill_version():
    try:
        _here_on_path()
        import skill_version
        return skill_version.skill_version()
    except Exception:                                  # noqa: BLE001
        return "unknown"


def pending_text(name, hive_dest, saved_at):
    dest = hive_dest or "not recorded -- give the HIVE folder with --to"
    return ("This session's results were saved to UC Davis Box on %s because HIVE could not be "
            "reached. They have NOT yet been copied back to HIVE.\n\n"
            "Session: %s\nPlace on HIVE: %s\n\n"
            "When HIVE is back, on a computer with Box Drive and the skill, run:\n"
            "    python3 scripts/box_save.py sync-to-hive\n"
            "It copies the files to HIVE, checks every one, and replaces this file with "
            "HIVE_SYNCED.txt. Nothing is deleted from Box. Every file and its checksums are listed in "
            "%s.\n" % (saved_at, name, dest, MANIFEST))


def save(session_dir, hive_dest=None, name=None, box=None, reason=None):
    """Copy the session's results to Box. -> result dict (status saved|partial|no_box|not_session)."""
    sdir = os.path.abspath(os.path.expanduser(session_dir))
    if not is_session(sdir):
        return {"status": "not_session", "exit": EXIT_USAGE,
                "say": "%s is not an analysis session folder (no session.json, input/ and output/)."
                       % sdir}
    box = find_box() if box is None else box
    if not box["available"]:
        return {"status": "no_box", "exit": EXIT_NO_BOX, "say": box["message"],
                "checked": box["checked"]}
    if not name:
        name = posixpath.basename(hive_dest.rstrip("/")) if hive_dest else os.path.basename(sdir)
    origin = origin_of(sdir)
    target, existed = box_target(box["folder"], name, origin)
    os.makedirs(target, exist_ok=True)
    old = read_json(os.path.join(target, MANIFEST)) if existed else None
    old_files = (old or {}).get("files") or {}
    rels, excluded = results_files(sdir)
    files, copied, unchanged, failed, total = {}, 0, 0, [], 0
    for rel in rels:
        src = os.path.join(sdir, *rel.split("/"))
        dst = os.path.join(target, *rel.split("/"))
        try:
            h256, h1, size = hashes(src)
        except OSError as e:
            failed.append({"file": rel, "why": "could not be read (%s)" % (e.strerror or e)})
            continue
        was = old_files.get(rel) or {}
        try:
            if (was.get("sha256") == h256 and os.path.isfile(dst)
                    and os.path.getsize(dst) == size):
                unchanged += 1             # the Box copy is this file already: not read again
            else:
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                tmp = dst + ".box_tmp"
                shutil.copyfile(src, tmp)
                os.replace(tmp, dst)
                copied += 1
        except OSError as e:
            remove_quietly(dst + ".box_tmp")
            failed.append({"file": rel, "why": "could not be copied (%s)" % (e.strerror or e)})
            continue
        files[rel] = {"size": size, "sha256": h256, "sha1": h1}
        total += size
    left = sorted(set(old_files) - set(files))
    saved_at = now()
    hist = list((old or {}).get("history") or [])
    hist.append({"saved_at": saved_at, "saved_by": who(), "files": len(files), "copied": copied,
                 "unchanged": unchanged, "failed": len(failed)})
    man = {
        "schema": SCHEMA,
        "about": "UC Davis Proteomics Core: a session's results saved to Box while HIVE could not "
                 "be reached (box_save.py). Client data: Core staff only.",
        "session_name": name,
        "box_folder": os.path.basename(target),
        "source": dict(origin, user=who()),
        "hive_dest": hive_dest or (old or {}).get("hive_dest"),
        "saved_at": saved_at,
        "saved_by": who(),
        "reason": reason or "HIVE could not be reached",
        "skill_version": _skill_version(),
        "files": files,
        "total_bytes": total,
        "excluded": excluded,
        "failed": failed,
        "left_from_earlier_save": left,
        "history": hist,
        "syncs": list((old or {}).get("syncs") or []),
        "confirmations": list((old or {}).get("confirmations") or []),
        "box_confirmed": False,
    }
    write_json(os.path.join(target, MANIFEST), man)
    write_text(os.path.join(target, PENDING), pending_text(name, man["hive_dest"], saved_at))
    # records about an EARLIER save no longer describe this one (our own records, not results)
    for stale in (SYNCED, CONFIRMED, NOT_CONFIRMED):
        remove_quietly(os.path.join(target, stale))
    status = "partial" if failed else "saved"
    rel_box = "%s/%s" % (BOX_FOLDER, os.path.basename(target))
    back = ("to %s" % man["hive_dest"]) if man["hive_dest"] else "to the HIVE folder you name with --to"
    say = ("HIVE could not be reached, so this session's results were saved to UC Davis Box instead: "
           "\"%s\" (%d files, %s%s). The raw files and the search folder were not copied; they stay "
           "where they are on this computer. The Box copy is marked PENDING_HIVE_SYNC: when HIVE is "
           "back, `python3 scripts/box_save.py sync-to-hive` copies it %s, checks every file and "
           "marks it returned. Nothing is ever deleted from Box. Box Drive uploads in the "
           "background: before closing this computer, check that the Box Drive icon in the menu bar "
           "(Mac) or system tray (Windows) says it is up to date."
           % (rel_box, len(files), human(total),
              ("; %d unchanged since the last save" % unchanged) if existed else "", back))
    if failed:
        say += (" %d file(s) could not be copied: %s." %
                (len(failed), "; ".join("%s %s" % (f["file"], f["why"]) for f in failed[:5])))
    if os.path.basename(target) != name:
        say += (" (\"%s\" in Box already held another session, so this one is \"%s\".)"
                % (name, os.path.basename(target)))
    return {"status": status, "exit": EXIT_PARTIAL if failed else EXIT_OK, "say": say,
            "box_folder": target, "files": len(files), "copied": copied, "unchanged": unchanged,
            "total_bytes": total, "excluded": excluded, "failed": failed,
            "left_from_earlier_save": left, "hive_dest": man["hive_dest"],
            "updated": existed}


# --------------------------------------------------------------------------------- HIVE -------
def hive_exec_path():
    return (os.environ.get("SKILL_HIVE_EXEC") or os.environ.get("HIVE_EXEC")
            or os.path.join(HERE, "hive_exec.sh"))


def hive_env_file():
    return os.environ.get("HIVE_ENV_FILE") or os.path.join(
        os.path.expanduser("~"), ".config", "ucdavis-proteomics", "hive.env")


def hive_user():
    if os.environ.get("HIVE_USER"):
        return os.environ["HIVE_USER"]
    try:
        with open(hive_env_file(), encoding="utf-8") as fh:
            for line in fh:
                m = re.match(r"\s*(?:export\s+)?HIVE_USER=['\"]?([^'\"\s]+)", line)
                if m:
                    return m.group(1)
    except OSError:
        pass
    return None


def run_hive(args, timeout=600):
    """(exit code, stdout, stderr) of hive_exec.sh <args>; exit None when it could not run."""
    try:
        r = subprocess.run(["bash", hive_exec_path()] + list(args), stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                           universal_newlines=True, timeout=timeout)
        return r.returncode, r.stdout, r.stderr
    except (OSError, subprocess.SubprocessError) as e:
        return None, "", "%s: %s" % (type(e).__name__, e)


def hive_reachable(timeout=90):
    rc, out, _err = run_hive(["echo BOX_HIVE_OK"], timeout=timeout)
    return rc == 0 and "BOX_HIVE_OK" in out


# --------------------------------------------------------------------------------- auto -------
def _in_temp(path):
    roots = {tempfile.gettempdir(), "/tmp", "/private/tmp", "/var/folders", "/private/var/folders"}
    p = os.path.realpath(path)
    return any(p == os.path.realpath(r) or p.startswith(os.path.realpath(r) + os.sep)
               for r in roots)


def _test_run(path):
    try:
        _here_on_path()
        import record_run
        return record_run.no_record_reason(path)
    except Exception:                                  # noqa: BLE001
        if (os.environ.get("RECORD_RUN") or "").strip().lower() in ("off", "0", "no", "false"):
            return "RECORD_RUN=off"
        return None


def _analysis_for(session_dir):
    j = read_json(os.path.join(session_dir, "session.json")) or {}
    return bool(j.get("analysis_for"))


def auto(session_dir, hive_dest=None, hive_unreachable=False, core_staff=False, box=None):
    """The hook. Never raises; -> {"status", "say", ...}. Statuses: saved / partial (it acted),
    no_box (HIVE down, Box not here: say what to do), and the quiet ones -- off, on_hive, test,
    not_core, no_hive_login, hive_reachable -- where nothing was tried."""
    try:
        sdir = os.path.abspath(os.path.expanduser(session_dir))
        if (os.environ.get(AUTO_ENV) or "").strip() == "0":
            return {"status": "off", "say": None, "why": "%s=0" % AUTO_ENV}
        if os.path.isdir("/quobyte") and not os.environ.get(ALLOW_TEMP_ENV):
            return {"status": "on_hive", "say": None, "why": "this is HIVE"}
        if _in_temp(sdir) and os.environ.get(ALLOW_TEMP_ENV) != "1":
            return {"status": "test", "say": None, "why": "a session in a temp folder (a test)"}
        tr = _test_run(sdir)
        if tr and os.environ.get(ALLOW_TEMP_ENV) != "1":
            return {"status": "test", "say": None, "why": str(tr)}
        box = find_box() if box is None else box
        staff_signal = core_staff or _analysis_for(sdir) or box["available"]
        if not staff_signal:
            return {"status": "not_core", "say": None,
                    "why": "not a Core session and no Core Box folder here"}
        if not hive_unreachable:
            if not hive_user():
                return {"status": "no_hive_login", "say": None,
                        "why": "no HIVE login on this computer: nothing was going to HIVE"}
            if hive_reachable():
                return {"status": "hive_reachable", "say": None, "why": "HIVE answered"}
        if not box["available"]:
            return {"status": "no_box", "say": "HIVE could not be reached, and the results could not "
                    "be saved to Box either, so they are only on this computer for now (%s). %s"
                    % (sdir, box["message"]), "checked": box["checked"]}
        res = save(sdir, hive_dest=hive_dest, box=box)
        res.pop("exit", None)
        return res
    except Exception as e:                             # noqa: BLE001 -- never fail the session
        return {"status": "error", "say": "Saving the results to Box failed (%s: %s); they are only "
                "on this computer for now. Run `python3 scripts/box_save.py save %s` to try again."
                % (type(e).__name__, e, shlex.quote(str(session_dir)))}


# ------------------------------------------------------------------------------ confirm -------
def _box_session(arg, box=None):
    """A Box session folder from a Box folder name, a path to one, or the local session it came
    from (its manifest's source). -> path or None."""
    if arg and os.path.isfile(os.path.join(arg, MANIFEST)):
        return os.path.abspath(arg)
    box = find_box() if box is None else box
    if not box["available"]:
        return None
    cand = os.path.join(box["folder"], arg or "")
    if arg and os.path.isfile(os.path.join(cand, MANIFEST)):
        return cand
    origin = origin_of(arg) if arg else None
    for d in sorted(os.listdir(box["folder"])):
        man = read_json(os.path.join(box["folder"], d, MANIFEST))
        if man and origin and _same_origin(man, origin):
            return os.path.join(box["folder"], d)
    return None


class BadResult(ValueError):
    pass


def _id_str(v):
    return None if v is None else str(v)


def read_result(path):
    """The agent's record of what Box holds -> {rel: {"found", "size", "sha1", "id"}}. Accepted:
    {"files": [{"path", "found", "size", "sha1", "id"}, ...]} (the documented form) or
    {"files": {"<path>": {...}}}. Anything else is refused with what is wrong."""
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except OSError as e:
        raise BadResult("the result file %s cannot be read (%s)" % (path, e.strerror or e))
    except ValueError as e:
        raise BadResult("the result file %s is not valid JSON (%s)" % (path, e))
    if not isinstance(data, dict) or "files" not in data:
        raise BadResult("the result file must be a JSON object with a \"files\" list")
    files = data["files"]
    if isinstance(files, dict):
        files = [dict(v, path=k) if isinstance(v, dict) else {"path": k, "bad": v}
                 for k, v in files.items()]
    if not isinstance(files, list):
        raise BadResult("\"files\" must be a list of {path, found, size, sha1, id}")
    for key in ("shared_folder_id", "session_folder_id"):
        v = data.get(key)
        if v is not None and not isinstance(v, (str, int)):
            raise BadResult("\"%s\" must be Box's folder id (a string of digits)" % key)
    out = {"__folders__": {"shared_folder_id": data.get("shared_folder_id"),
                           "session_folder_id": data.get("session_folder_id")}}
    for i, f in enumerate(files):
        if not isinstance(f, dict) or not isinstance(f.get("path"), str) or not f["path"]:
            raise BadResult("files[%d] has no \"path\" (the file's path inside the session's Box "
                            "folder, e.g. output/Analysis_Report.html)" % i)
        if not isinstance(f.get("found"), bool):
            raise BadResult("files[%d] (%s): \"found\" must be true or false" % (i, f["path"]))
        if f["found"]:
            if not isinstance(f.get("size"), int) or isinstance(f.get("size"), bool):
                raise BadResult("files[%d] (%s): found, but \"size\" is not a whole number"
                                % (i, f["path"]))
            if not isinstance(f.get("sha1"), str) or not re.match(r"^[0-9a-fA-F]{40}$", f["sha1"]):
                raise BadResult("files[%d] (%s): found, but \"sha1\" is not a 40-character SHA-1"
                                % (i, f["path"]))
        rel = f["path"].replace("\\", "/").lstrip("/")
        out[rel] = {"found": f["found"], "size": f.get("size"),
                    "sha1": (f.get("sha1") or "").lower() or None, "id": f.get("id")}
    return out


def confirm(session_arg, result_path, box=None):
    target = _box_session(session_arg, box=box)
    if target is None:
        return {"status": "no_session", "exit": EXIT_USAGE,
                "say": "No Box copy of %s was found (give the Box folder's name, its path, or the "
                       "local session folder)." % session_arg}
    try:
        found = read_result(result_path)
    except BadResult as e:
        return {"status": "bad_result", "exit": EXIT_USAGE,
                "say": "The Box check was not recorded: %s." % e}
    folders = found.pop("__folders__", {})
    man = read_json(os.path.join(target, MANIFEST)) or {}
    files = man.get("files") or {}
    missing, different, ok = [], [], 0
    for rel, want in sorted(files.items()):
        got = found.get(rel)
        if not got or not got["found"]:
            missing.append(rel)
        elif got["size"] != want.get("size") or (got["sha1"] or "") != (want.get("sha1") or ""):
            why = []
            if got["size"] != want.get("size"):
                why.append("size %s in Box, %s saved" % (got["size"], want.get("size")))
            if (got["sha1"] or "") != (want.get("sha1") or ""):
                why.append("SHA-1 differs")
            different.append({"file": rel, "why": "; ".join(why)})
        else:
            ok += 1
    rec = {"schema": SCHEMA, "checked_at": now(), "checked_by": who(),
           "box_folder": os.path.basename(target),
           "shared_folder_id": _id_str(folders.get("shared_folder_id")),
           "shared_folder_id_expected": SHARED_FOLDER_ID_HINT,
           "session_folder_id": _id_str(folders.get("session_folder_id")),
           "files_saved": len(files), "files_in_box": ok,
           "missing": missing, "different": different,
           "box_file_ids": {k: v["id"] for k, v in sorted(found.items())
                            if k in files and v["found"] and v.get("id") is not None},
           "how": "the agent read Box's own file details (Box connector) and box_save.py compared "
                  "them with the manifest's size and SHA-1"}
    confirmed = not missing and not different
    keep, drop = (CONFIRMED, NOT_CONFIRMED) if confirmed else (NOT_CONFIRMED, CONFIRMED)
    write_json(os.path.join(target, keep), rec)
    remove_quietly(os.path.join(target, drop))
    man.setdefault("confirmations", []).append(
        {"checked_at": rec["checked_at"], "checked_by": rec["checked_by"], "confirmed": confirmed,
         "missing": len(missing), "different": len(different)})
    man["box_confirmed"] = confirmed
    write_json(os.path.join(target, MANIFEST), man)
    if confirmed:
        say = ("Box has every file of \"%s\" (%d files, sizes and SHA-1 checksums match): the upload "
               "is confirmed." % (os.path.basename(target), ok))
    else:
        say = ("Box does not have all of \"%s\" yet: %d of %d files confirmed; missing: %s; "
               "different: %s. Box Drive may still be uploading: wait and check again."
               % (os.path.basename(target), ok, len(files), ", ".join(missing[:10]) or "none",
                  ", ".join(d["file"] for d in different[:10]) or "none"))
    return {"status": "confirmed" if confirmed else "not_confirmed",
            "exit": EXIT_OK if confirmed else 3, "say": say, "record": os.path.join(target, keep),
            "missing": missing, "different": different, "files_in_box": ok,
            "files_saved": len(files)}


# ------------------------------------------------------------------------------ pending -------
def pending(box=None):
    box = find_box() if box is None else box
    if not box["available"]:
        return {"status": "no_box", "exit": EXIT_NO_BOX, "say": box["message"], "pending": []}
    out = []
    for d in sorted(os.listdir(box["folder"])):
        full = os.path.join(box["folder"], d)
        if not os.path.isfile(os.path.join(full, PENDING)):
            continue
        man = read_json(os.path.join(full, MANIFEST)) or {}
        out.append({"box_folder": d, "path": full, "saved_at": man.get("saved_at"),
                    "saved_by": man.get("saved_by"), "files": len(man.get("files") or {}),
                    "total_bytes": man.get("total_bytes"), "hive_dest": man.get("hive_dest"),
                    "box_confirmed": bool(man.get("box_confirmed"))})
    say = ("%d session(s) in Box are waiting to go back to HIVE%s" %
           (len(out), (": " + ", ".join(p["box_folder"] for p in out)) if out else "."))
    return {"status": "ok", "exit": EXIT_OK, "say": say, "pending": out}


# ------------------------------------------------------------------------- sync to HIVE -------
def _source_for(rel, want, man, box_dir):
    """The copy to send: this computer's session when it is still here and unchanged, else the
    Box Drive copy, checked against the manifest. -> (path, "local"|"box") or (None, why)."""
    src = man.get("source") or {}
    if src.get("host") == socket.gethostname() and src.get("path"):
        local = os.path.join(src["path"], *rel.split("/"))
        try:
            if (os.path.isfile(local) and os.path.getsize(local) == want.get("size")
                    and sha256_of(local) == want.get("sha256")):
                return local, "local"
        except OSError:
            pass
    boxed = os.path.join(box_dir, *rel.split("/"))
    try:
        if os.path.isfile(boxed) and sha256_of(boxed) == want.get("sha256"):
            return boxed, "box"
    except OSError as e:
        return None, "the Box copy could not be read (%s)" % (e.strerror or e)
    if not os.path.isfile(boxed):
        return None, "not in the Box copy"
    return None, "the Box copy differs from what was saved"


def sync_one(box_dir, to=None, dry_run=False):
    name = os.path.basename(box_dir)
    man = read_json(os.path.join(box_dir, MANIFEST))
    if not man or not isinstance(man.get("files"), dict):
        return {"box_folder": name, "status": "failed", "exit": EXIT_PARTIAL,
                "say": "%s: its %s cannot be read; nothing was sent." % (name, MANIFEST)}
    dest = man.get("hive_dest") or (posixpath.join(to.rstrip("/"), name) if to else None)
    if not dest:
        return {"box_folder": name, "status": "no_dest", "exit": EXIT_NO_DEST,
                "say": "%s: no place on HIVE is recorded for it. Run sync-to-hive --session \"%s\" "
                       "--to <the HIVE folder it belongs in>." % (name, name)}
    files = man["files"]
    if dry_run:
        return {"box_folder": name, "status": "would_sync", "exit": EXIT_OK, "hive_dest": dest,
                "files": len(files),
                "say": "%s: would copy %d files (%s) to HIVE %s." %
                       (name, len(files), human(man.get("total_bytes") or 0), dest)}
    stage_local = tempfile.mkdtemp(prefix="box_sync_")
    stamp = datetime.datetime.now().strftime("%Y%m%d%H%M%S")
    stage_name = "%s%s.%s" % (STAGING_PREFIX, name.replace(" ", "_"), stamp)
    try:
        root = os.path.join(stage_local, stage_name)
        os.makedirs(os.path.join(root, SYNC_DIR))
        read_from, problems = {"local": 0, "box": 0}, []
        for rel, want in sorted(files.items()):
            path, how = _source_for(rel, want, man, box_dir)
            if path is None:
                problems.append("%s (%s)" % (rel, how))
                continue
            dst = os.path.join(root, *rel.split("/"))
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copyfile(path, dst)
            if sha256_of(dst) != want.get("sha256"):
                problems.append("%s (changed while it was being read)" % rel)
                continue
            read_from[how] += 1
        if problems:
            return {"box_folder": name, "status": "failed", "exit": EXIT_PARTIAL,
                    "say": "%s: nothing was sent to HIVE, because %d file(s) could not be read as "
                           "they were saved: %s." % (name, len(problems), "; ".join(problems[:10]))}
        with open(os.path.join(root, SYNC_DIR, "files.json"), "w", encoding="utf-8") as fh:
            json.dump({"files": {k: {"sha256": v["sha256"], "size": v["size"]}
                                 for k, v in files.items()}}, fh)
        record = {"synced_at": now(), "synced_by": who(), "hive_user": hive_user(),
                  "from_host": socket.gethostname(), "box_folder": name, "hive_dest": dest,
                  "files": len(files), "read_from": read_from,
                  "box_confirmed": bool(man.get("box_confirmed")),
                  "saved_at": man.get("saved_at"), "saved_by": man.get("saved_by")}
        with open(os.path.join(root, SYNC_DIR, "record.json"), "w", encoding="utf-8") as fh:
            json.dump(record, fh)
        shutil.copyfile(os.path.abspath(__file__), os.path.join(root, SYNC_DIR, "box_save.py"))
        parent = posixpath.dirname(dest.rstrip("/")) or "/"
        staging = posixpath.join(parent, stage_name)
        rc, out, err = run_hive(["--put", root, parent.rstrip("/") + "/"], timeout=6 * 3600)
        if rc != 0:
            return {"box_folder": name, "status": "failed", "exit": EXIT_PARTIAL,
                    "say": "%s: the copy to HIVE failed (hive_exec.sh --put exit %s); nothing on "
                           "HIVE was changed and the Box copy is still pending. %s"
                           % (name, rc, (err or "").strip()[-300:])}
        cmd = "python3 %s hive-finish --staging %s --dest %s" % (
            shlex.quote(posixpath.join(staging, SYNC_DIR, "box_save.py")), shlex.quote(staging),
            shlex.quote(dest))
        big = (man.get("total_bytes") or 0) > JOB_ABOVE_BYTES
        args = (["--job", "--time", "60", "--mem", "2G", "--no-preempt", cmd] if big else [cmd])
        rc, out, err = run_hive(args, timeout=3 * 3600)
        got = None
        for line in (out or "").splitlines():
            if line.startswith("BOX_FINISH "):
                try:
                    got = json.loads(line[len("BOX_FINISH "):])
                except ValueError:
                    got = None
        if not isinstance(got, dict):
            return {"box_folder": name, "status": "failed", "exit": EXIT_PARTIAL,
                    "say": "%s: HIVE's check did not answer (exit %s); the Box copy is still "
                           "pending. %s" % (name, rc, (err or "").strip()[-300:])}
        if got.get("status") == "conflict":
            diff = got.get("differing") or []
            return {"box_folder": name, "status": "conflict", "exit": EXIT_CONFLICT,
                    "hive_dest": dest, "differing": diff,
                    "say": "%s: STOPPED -- HIVE already has this session at %s with different "
                           "content in %d file(s): %s. Nothing was copied and nothing was "
                           "overwritten; the Box copy is still pending. Decide which copy is right "
                           "(compare the files), then copy by hand or move the HIVE files aside."
                           % (name, dest, len(diff), ", ".join(diff[:20]))}
        if got.get("status") != "synced":
            return {"box_folder": name, "status": "failed", "exit": EXIT_PARTIAL,
                    "say": "%s: HIVE could not finish the copy (%s); the Box copy is still pending."
                           % (name, got.get("why") or got.get("status"))}
        record.update(hive_host=got.get("hive_host"), copied=got.get("copied"),
                      already_there=got.get("same"), verified_on_hive=True)
        write_text(os.path.join(box_dir, SYNCED), synced_text(record))
        remove_quietly(os.path.join(box_dir, PENDING))
        man.setdefault("syncs", []).append(record)
        write_json(os.path.join(box_dir, MANIFEST), man)
        return {"box_folder": name, "status": "synced", "exit": EXIT_OK, "hive_dest": dest,
                "copied": got.get("copied"), "already_there": got.get("same"),
                "read_from": read_from, "box_confirmed": record["box_confirmed"],
                "say": "%s: back on HIVE at %s (%d files checked there; %s copied, %s already "
                       "identical). The Box copy is kept and marked HIVE_SYNCED."
                       % (name, dest, len(files), got.get("copied"), got.get("same"))}
    finally:
        shutil.rmtree(stage_local, ignore_errors=True)


def synced_text(r):
    return ("This session's results were copied back to HIVE and checked there.\n\n"
            "When: %s\nBy: %s (HIVE login %s), from %s\nWhere on HIVE: %s:%s\nFiles: %s (%s copied, "
            "%s already identical on HIVE), every one checked by SHA-256 on HIVE\n"
            "Read from: %s from the computer's own session, %s from this Box copy\n"
            "Box upload confirmed before the sync: %s\n\n"
            "This Box copy is kept; nothing was deleted. HIVE's own record is %s in the session.\n"
            % (r["synced_at"], r["synced_by"], r.get("hive_user") or "unknown", r["from_host"],
               r.get("hive_host") or "HIVE", r["hive_dest"], r["files"], r.get("copied"),
               r.get("already_there"), r["read_from"]["local"], r["read_from"]["box"],
               "yes" if r["box_confirmed"] else "no", HIVE_LOG))


def sync_to_hive(names=None, to=None, dry_run=False, box=None):
    box = find_box() if box is None else box
    if not box["available"]:
        return {"status": "no_box", "exit": EXIT_NO_BOX, "say": box["message"], "sessions": []}
    todo = []
    for d in sorted(os.listdir(box["folder"])):
        full = os.path.join(box["folder"], d)
        if names and d not in names:
            continue
        if os.path.isfile(os.path.join(full, PENDING)):
            todo.append(full)
    if names:
        unknown = sorted(set(names) - {os.path.basename(t) for t in todo})
        if unknown:
            return {"status": "unknown", "exit": EXIT_USAGE, "sessions": [],
                    "say": "Not pending in Box: %s (see `box_save.py pending`)." % ", ".join(unknown)}
    if not todo:
        return {"status": "none", "exit": EXIT_OK, "sessions": [],
                "say": "No session in Box is waiting to go back to HIVE."}
    if not dry_run and not hive_reachable():
        return {"status": "hive_down", "exit": EXIT_HIVE_DOWN, "sessions": [],
                "say": "HIVE still cannot be reached; nothing was changed. %d session(s) wait in Box: "
                       "run this again when HIVE is back." % len(todo)}
    results = [sync_one(t, to=to, dry_run=dry_run) for t in todo]
    codes = [r["exit"] for r in results]
    code = (EXIT_CONFLICT if EXIT_CONFLICT in codes else EXIT_NO_DEST if EXIT_NO_DEST in codes
            else EXIT_PARTIAL if any(codes) else EXIT_OK)
    return {"status": "done", "exit": code, "sessions": results,
            "say": "\n".join(r["say"] for r in results)}


# --------------------------------------------------------------- on HIVE: finish the copy -------
def hive_finish(staging, dest):
    """Runs ON HIVE. Check the staged files, refuse to overwrite different content in <dest>,
    copy, check again, append the sync record to <dest>/logs/box_sync.jsonl, remove the staging
    folder. Prints one line: BOX_FINISH {json}. Python 3.6 safe."""
    staging = os.path.abspath(os.path.expanduser(staging))
    dest = os.path.abspath(os.path.expanduser(dest))
    sync = os.path.join(staging, SYNC_DIR)
    if not (os.path.basename(staging).startswith(STAGING_PREFIX) and os.path.isdir(sync)):
        return {"status": "failed", "why": "not a box_save staging folder: %s" % staging}
    try:
        with open(os.path.join(sync, "files.json"), encoding="utf-8") as fh:
            files = json.load(fh)["files"]
        with open(os.path.join(sync, "record.json"), encoding="utf-8") as fh:
            record = json.load(fh)
    except (OSError, ValueError, KeyError) as e:
        return {"status": "failed", "why": "the staged list cannot be read (%s)" % e}
    bad = [rel for rel, w in sorted(files.items())
           if sha256_of(os.path.join(staging, *rel.split("/"))) != w["sha256"]]
    if bad:
        shutil.rmtree(staging, ignore_errors=True)
        return {"status": "failed", "why": "%d file(s) arrived damaged: %s" % (len(bad),
                                                                            ", ".join(bad[:10]))}
    differing, same = [], 0
    for rel, w in sorted(files.items()):
        there = os.path.join(dest, *rel.split("/"))
        if os.path.lexists(there):
            if os.path.isfile(there) and sha256_of(there) == w["sha256"]:
                same += 1
            else:
                differing.append(rel)
    if differing:
        shutil.rmtree(staging, ignore_errors=True)
        return {"status": "conflict", "differing": differing}
    copied = 0
    for rel in sorted(files):
        there = os.path.join(dest, *rel.split("/"))
        if os.path.exists(there):
            continue
        os.makedirs(os.path.dirname(there), exist_ok=True)
        tmp = there + ".box_tmp"
        shutil.copyfile(os.path.join(staging, *rel.split("/")), tmp)
        os.replace(tmp, there)
        copied += 1
    bad = [rel for rel, w in sorted(files.items())
           if sha256_of(os.path.join(dest, *rel.split("/"))) != w["sha256"]]
    if bad:
        return {"status": "failed", "why": "%d file(s) differ after the copy: %s; the staging "
                                           "folder %s is kept" % (len(bad), ", ".join(bad[:10]),
                                                                  staging)}
    record.update(hive_host=socket.gethostname(), copied=copied, already_there=same,
                  verified_on_hive=True)
    os.makedirs(os.path.join(dest, "logs"), exist_ok=True)
    with open(os.path.join(dest, *HIVE_LOG.split("/")), "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record) + "\n")
    shutil.rmtree(staging, ignore_errors=True)
    return {"status": "synced", "copied": copied, "same": same, "hive_host": socket.gethostname()}


# --------------------------------------------------------------------------------- main -------
def main(argv=None):
    ap = argparse.ArgumentParser(description="Save session results to the Core's UC Davis Box "
                                             "folder when HIVE cannot be reached, and copy them "
                                             "back to HIVE later.")
    sub = ap.add_subparsers(dest="cmd")
    w = sub.add_parser("where", help="is Box Drive here, with the shared folder?")
    w.add_argument("--json", action="store_true")
    s = sub.add_parser("save", help="copy a session's results to Box")
    s.add_argument("session")
    s.add_argument("--hive-dest", help="the session's folder on HIVE, where it goes back to")
    s.add_argument("--name", help="the Box folder's name (default: the session folder's)")
    s.add_argument("--json", action="store_true")
    a = sub.add_parser("auto", help="the hook: save to Box when HIVE cannot be reached")
    a.add_argument("--session", required=True)
    a.add_argument("--hive-dest")
    a.add_argument("--hive-unreachable", action="store_true",
                   help="the caller already found HIVE unreachable (no second try)")
    a.add_argument("--core-staff", action="store_true",
                   help="the person is Core staff (say what to do when Box is missing)")
    c = sub.add_parser("confirm", help="compare Box's own file details with the manifest")
    c.add_argument("session", help="the Box folder's name or path, or the local session folder")
    c.add_argument("--result", required=True, help="the JSON the agent wrote from the Box connector")
    c.add_argument("--json", action="store_true")
    p = sub.add_parser("pending", help="Box sessions waiting to go back to HIVE")
    p.add_argument("--json", action="store_true")
    y = sub.add_parser("sync-to-hive", help="copy pending Box sessions back to HIVE")
    y.add_argument("--session", action="append", dest="names", metavar="BOX_NAME")
    y.add_argument("--to", help="HIVE folder for sessions with no recorded place: <to>/<name>")
    y.add_argument("--dry-run", action="store_true")
    y.add_argument("--json", action="store_true")
    h = sub.add_parser("hive-finish", help=argparse.SUPPRESS)
    h.add_argument("--staging", required=True)
    h.add_argument("--dest", required=True)
    args = ap.parse_args(argv)
    if args.cmd is None:
        ap.print_help()
        return EXIT_USAGE
    if args.cmd == "hive-finish":
        try:
            res = hive_finish(args.staging, args.dest)
        except Exception as e:                         # noqa: BLE001 -- report, never a traceback
            res = {"status": "failed", "why": "%s: %s" % (type(e).__name__, e)}
        print("BOX_FINISH " + json.dumps(res))
        return EXIT_OK if res.get("status") == "synced" else (
            EXIT_CONFLICT if res.get("status") == "conflict" else EXIT_PARTIAL)
    if args.cmd == "where":
        b = find_box()
        say = (("Box is ready: results go to %s" % b["folder"]) if b["available"] else b["message"])
        emit(dict(b, say=say), args.json)
        return EXIT_OK if b["available"] else EXIT_NO_BOX
    if args.cmd == "auto":
        res = auto(args.session, hive_dest=args.hive_dest,
                   hive_unreachable=args.hive_unreachable, core_staff=args.core_staff)
        print(json.dumps(res, indent=2))
        if res.get("say"):
            sys.stderr.write("[box] %s\n" % res["say"])
        return EXIT_OK
    if args.cmd == "save":
        res = save(args.session, hive_dest=args.hive_dest, name=args.name)
    elif args.cmd == "confirm":
        res = confirm(args.session, args.result)
    elif args.cmd == "pending":
        res = pending()
    else:
        res = sync_to_hive(names=args.names, to=args.to, dry_run=args.dry_run)
    code = res.pop("exit", EXIT_OK)
    emit(res, getattr(args, "json", True) or args.cmd != "pending")
    return code


if __name__ == "__main__":
    sys.exit(main())
