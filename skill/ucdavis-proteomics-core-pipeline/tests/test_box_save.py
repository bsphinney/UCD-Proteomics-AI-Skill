#!/usr/bin/env python3
"""box_save.py: results to the Core's UC Davis Box folder when HIVE cannot be reached, and back.

Synthetic only: a temp "Box" folder through SKILL_BOX_DIR, a temp "HIVE" (a fake hive_exec.sh that
runs commands and copies here), never the real Box folder or HIVE. Covers: what is copied and what
is not (no raw files, no search folder, no conversation copies), the manifest's checksums, the PENDING marker, a re-save,
Box Drive's place on each platform (Windows, Git Bash, Cygwin, WSL simulated), the plain message
when Box Drive or the shared folder is missing, the hook (auto) in each case, the Box connector
check (confirm), and sync-to-hive: the happy path, reading from Box when the local copy is gone,
a conflict on HIVE, HIVE still down, and no recorded HIVE place.
"""
import hashlib
import json
import ntpath
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")
SCRIPT = os.path.join(SCRIPTS, "box_save.py")
sys.path.insert(0, SCRIPTS)
import box_save  # noqa: E402

FOLDER = box_save.BOX_FOLDER

# hive_exec.sh stand-in: --put copies within this computer, --job runs its command, a plain
# command runs in bash. FAKE_DOWN=1: every call dies as an unreachable HIVE does (ssh's 255).
FAKE_HIVE_EXEC = r'''#!/usr/bin/env bash
printf '%s\n' "$*" >> "$FAKE_LOG"
[ -z "${FAKE_DOWN:-}" ] || { echo "ssh: connect to host hive: Operation timed out" >&2; exit 255; }
case "$1" in
  --put) mkdir -p "$3" && cp -R "$2" "$3" ;;
  --job) shift
         while [ $# -gt 1 ]; do case "$1" in --time|--mem|--cpus|--session) shift 2 ;; --*) shift ;; *) break ;; esac; done
         bash -c "$1" ;;
  *) echo "Welcome to HIVE"; bash -c "$1" ;;
esac
'''


def read(path):
    with open(path) as fh:
        return fh.read()


def load(path):
    return json.loads(read(path))


def put(path, text):
    with open(path, "w") as fh:
        fh.write(text)


def sha(path, algo="sha256"):
    h = hashlib.new(algo)
    with open(path, "rb") as fh:
        h.update(fh.read())
    return h.hexdigest()


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.d = os.path.realpath(self._tmp.name)
        self.box = self.mk("Box", FOLDER)
        self.hive = self.mk("hive")
        self.home = self.mk("home")
        self.log = os.path.join(self.d, "hive_exec.log")
        self.fake = os.path.join(self.d, "fake_hive_exec.sh")
        with open(self.fake, "w") as fh:
            fh.write(FAKE_HIVE_EXEC)
        os.chmod(self.fake, 0o755)
        self.sess = self.session("2026-12-08_Test_Study")

    def tearDown(self):
        self._tmp.cleanup()

    def mk(self, *parts):
        p = os.path.join(self.d, *parts)
        os.makedirs(p, exist_ok=True)
        return p

    def write(self, root, rel, text="x"):
        p = os.path.join(root, *rel.split("/"))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as fh:
            fh.write(text)
        return p

    def session(self, name):
        s = self.mk("work", name)
        for rel in ("session.json", "README.html", "AGENTS.md", "MANIFEST.txt",
                    "input/conditions.csv", "input/search.fasta", "input/wf/workflow.manifest.json",
                    "output/Analysis_Report.html", "output/methods.md",
                    "output/tables/DE_dpc_A_vs_B.csv", "output/figures/volcano_A_vs_B.png",
                    "output/reproducibility/run_manifest.json", "logs/commands.log",
                    "logs/decisions.md"):
            self.write(s, rel, "content of " + rel)
        # NOT for Box: the search folders (but their record), raw files, links, bulk, scratch
        self.write(s, "output/search/report.parquet", "big search report")
        self.write(s, "output/search/search_provenance.json", '{"engine": "x"}')
        self.write(s, "output/search/quant/run1.quant", "q")
        self.write(s, "output/search_sage/results.sage.tsv", "sage")
        self.write(s, "output/search_sage/search_provenance.json", '{"engine": "sage"}')
        self.write(s, "output/other_search/search_provenance.json", '{"engine": "y"}')
        self.write(s, "output/other_search/report.tsv", "r")
        self.write(s, "input/run1.raw", "raw")
        self.write(s, "input/run2.mzML", "raw")
        self.write(s, "input/run3.d/analysis.tdf", "raw")
        self.write(s, "output/lib.predicted.speclib", "lib")
        self.write(s, "output/podcast/.cache/chunk1.wav", "c")
        self.write(s, "output/DATA_SUBMISSION/upload_staging/run1.d.zip", "raw zip")
        self.write(s, "output/DATA_SUBMISSION/README.txt", "deposit readme")
        os.makedirs(os.path.join(s, "output", "raw_data"), exist_ok=True)
        os.symlink(os.path.join(s, "input", "run1.raw"), os.path.join(s, "output", "raw_data", "run1.raw"))
        return s

    def env(self, **extra):
        e = {k: v for k, v in os.environ.items()
             if not k.startswith(("HIVE_", "SKILL_BOX", "SKILL_HIVE_EXEC", "RECORD_RUN"))}
        e.update(SKILL_BOX_DIR=self.box, SKILL_HIVE_EXEC=self.fake, FAKE_LOG=self.log,
                 HOME=self.home, HIVE_ENV_FILE="/nonexistent/hive.env",
                 PYTHONDONTWRITEBYTECODE="1")
        e.update({k: str(v) for k, v in extra.items()})
        return {k: v for k, v in e.items() if v != ""}

    def run_box(self, *args, **env):
        return subprocess.run([sys.executable, SCRIPT] + list(args), capture_output=True, text=True,
                              env=self.env(**env), timeout=120)

    def saved(self, *extra, **env):
        r = self.run_box("save", self.sess, *extra, **env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return json.loads(r.stdout)

    def box_files(self, name):
        root = os.path.join(self.box, name)
        out = set()
        for r, _d, fs in os.walk(root):
            for f in fs:
                out.add(os.path.relpath(os.path.join(r, f), root).replace(os.sep, "/"))
        return out


class WhatGoesToBox(Base):
    def test_results_and_records_only(self):
        res = self.saved()
        got = self.box_files("2026-12-08_Test_Study") - set(box_save.MARKERS)
        for rel in ("README.html", "AGENTS.md", "session.json", "output/Analysis_Report.html",
                    "output/methods.md", "output/tables/DE_dpc_A_vs_B.csv",
                    "output/figures/volcano_A_vs_B.png", "output/reproducibility/run_manifest.json",
                    "logs/decisions.md", "logs/commands.log", "input/conditions.csv",
                    "output/DATA_SUBMISSION/README.txt",
                    # each search folder's own small record, and nothing else from it
                    "output/search/search_provenance.json",
                    "output/search_sage/search_provenance.json",
                    "output/other_search/search_provenance.json"):
            self.assertIn(rel, got)
        for rel in got:
            self.assertFalse(rel.endswith((".raw", ".mzML", ".tdf", ".quant", ".speclib", ".zip")), rel)
            self.assertNotIn("raw_data", rel)
            self.assertNotIn(".cache", rel)
            self.assertNotIn("upload_staging", rel)
            if rel.startswith(("output/search", "output/other_search")):
                self.assertTrue(rel.endswith("search_provenance.json"), rel)
        self.assertTrue(any("raw MS files" in k for k in res["excluded"]))
        self.assertTrue(any("search output folders" in k for k in res["excluded"]))

    def test_conversation_copies_stay_out_decisions_go_in(self):
        """The director chose session results only, not conversation transcripts: nothing
        save_transcript.py writes (logs/conversation/: <id>.jsonl, conversation.md, index.json)
        goes to Box; the rest of logs/ does."""
        import save_transcript
        self.assertEqual(save_transcript.CONV_DIR.replace(os.sep, "/"), box_save.CONVERSATION_DIR)
        conv = box_save.CONVERSATION_DIR
        for rel in (conv + "/0f3c2a9e-1111-2222-3333-444455556666.jsonl",
                    conv + "/" + save_transcript.READABLE, conv + "/" + save_transcript.INDEX):
            self.write(self.sess, rel, "a conversation")
        self.write(self.sess, "logs/decisions.json", "{}")
        self.write(self.sess, "logs/qc_bracket.json", "{}")
        res = self.saved()
        got = self.box_files(os.path.basename(res["box_folder"]))
        self.assertEqual([r for r in got if "conversation" in r], [])
        for rel in ("logs/decisions.md", "logs/decisions.json", "logs/commands.log",
                    "logs/qc_bracket.json"):
            self.assertIn(rel, got)
        man = load(os.path.join(res["box_folder"], box_save.MANIFEST))
        self.assertFalse(any("conversation" in rel for rel in man["files"]))
        self.assertEqual(res["excluded"][box_save.EXCLUDED_LABELS["conversation"]], 3)

    def test_manifest_checksums_and_pending_marker(self):
        res = self.saved("--hive-dest", "/quobyte/example/2026-12-08_Test_Study")
        target = res["box_folder"]
        man = load(os.path.join(target, box_save.MANIFEST))
        self.assertEqual(man["schema"], box_save.SCHEMA)
        self.assertEqual(man["hive_dest"], "/quobyte/example/2026-12-08_Test_Study")
        self.assertEqual(set(man["files"]), self.box_files(os.path.basename(target)) - set(box_save.MARKERS))
        for rel, f in man["files"].items():
            p = os.path.join(target, *rel.split("/"))
            self.assertEqual(f["sha256"], sha(p))
            self.assertEqual(f["sha1"], sha(p, "sha1"))
            self.assertEqual(f["size"], os.path.getsize(p))
        pend = read(os.path.join(target, box_save.PENDING))
        self.assertIn("NOT yet been copied back to HIVE", pend)
        self.assertIn("sync-to-hive", pend)
        self.assertIn("/quobyte/example/2026-12-08_Test_Study", pend)
        self.assertIn("saved to UC Davis Box", res["say"])
        self.assertIn("PENDING_HIVE_SYNC", res["say"])
        # no file content is ever in the manifest or the message
        self.assertNotIn("content of", json.dumps(man) + res["say"])

    def test_box_name_follows_the_hive_session(self):
        res = self.saved("--hive-dest", "~/core/PROT_0807/2026-12-08_PROT_0807")
        self.assertEqual(os.path.basename(res["box_folder"]), "2026-12-08_PROT_0807")

    def test_resave_updates_the_box_copy(self):
        first = self.saved()
        target = first["box_folder"]
        self.write(self.sess, "output/tables/DE_dpc_A_vs_B.csv", "new numbers")
        self.write(self.sess, "output/tables/DE_dpc_C_vs_D.csv", "a new comparison")
        os.remove(os.path.join(self.sess, "output", "methods.md"))
        put(os.path.join(target, box_save.SYNCED), "old record")
        second = self.saved()
        self.assertEqual(second["box_folder"], target)
        self.assertTrue(second["updated"])
        self.assertEqual(second["copied"], 2)
        self.assertEqual(read(os.path.join(target, "output", "tables", "DE_dpc_A_vs_B.csv")),
                         "new numbers")
        self.assertTrue(os.path.isfile(os.path.join(target, "output", "tables", "DE_dpc_C_vs_D.csv")))
        # never deleted from Box: the removed file stays, listed as left from the earlier save
        self.assertTrue(os.path.isfile(os.path.join(target, "output", "methods.md")))
        man = load(os.path.join(target, box_save.MANIFEST))
        self.assertEqual(man["left_from_earlier_save"], ["output/methods.md"])
        self.assertNotIn("output/methods.md", man["files"])
        self.assertEqual(len(man["history"]), 2)
        self.assertTrue(os.path.isfile(os.path.join(target, box_save.PENDING)))
        self.assertFalse(os.path.exists(os.path.join(target, box_save.SYNCED)))

    def test_another_session_with_the_same_name_is_not_overwritten(self):
        first = self.saved()
        other = self.mk("elsewhere")
        shutil.copytree(self.sess, os.path.join(other, "2026-12-08_Test_Study"), symlinks=True)
        r = self.run_box("save", os.path.join(other, "2026-12-08_Test_Study"))
        self.assertEqual(r.returncode, 0, r.stderr)
        second = json.loads(r.stdout)
        self.assertNotEqual(second["box_folder"], first["box_folder"])
        self.assertTrue(second["box_folder"].endswith("2026-12-08_Test_Study_2"))

    def test_not_a_session(self):
        r = self.run_box("save", self.mk("not_a_session"))
        self.assertEqual(r.returncode, 2)
        self.assertIn("not an analysis session", r.stdout)


class FindingBoxDrive(Base):
    def test_missing_box_drive_says_what_to_do(self):
        r = self.run_box("where", SKILL_BOX_DIR="")
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("Box Drive was not found", r.stdout)
        self.assertIn("Install Box Drive", r.stdout)
        self.assertIn(FOLDER, r.stdout)
        r = self.run_box("save", self.sess, SKILL_BOX_DIR="")
        self.assertEqual(r.returncode, 3)
        self.assertIn("Box Drive was not found", json.loads(r.stdout)["say"])

    def test_box_drive_without_the_shared_folder(self):
        root = "/Users/staff/Library/CloudStorage/Box-Box"
        res = box_save.find_box(env={}, kind="mac", home="/Users/staff",
                                isdir=lambda p: p == root, glob=lambda pat: [])
        self.assertFalse(res["available"])
        self.assertIn("Ask the Core director to share that folder", res["message"])

    def test_mac(self):
        folder = "/Users/staff/Library/CloudStorage/Box-Box/" + FOLDER
        res = box_save.find_box(env={}, kind="mac", home="/Users/staff",
                                isdir=lambda p: p in (folder, os.path.dirname(folder)),
                                glob=lambda pat: [])
        self.assertTrue(res["available"])
        self.assertEqual(res["folder"], folder)

    def test_windows_user_profile(self):
        want = ntpath.join(r"C:\Users\staff\Box", FOLDER)
        res = box_save.find_box(env={"USERPROFILE": r"C:\Users\staff"}, kind="windows",
                                home=r"C:\Users\staff", isdir=lambda p: p in (want, ntpath.dirname(want)))
        self.assertTrue(res["available"])
        self.assertEqual(res["folder"], want)

    def test_windows_box_on_another_drive(self):
        want = ntpath.join("E:\\Box", FOLDER)
        res = box_save.find_box(env={"USERPROFILE": r"C:\Users\staff"}, kind="windows",
                                home=r"C:\Users\staff", isdir=lambda p: p in (want, "E:\\Box"))
        self.assertEqual(res["folder"], want)

    def test_git_bash_cygwin_and_wsl(self):
        for kind, want in (("msys", "/c/Users/staff/Box"), ("cygwin", "/cygdrive/c/Users/staff/Box"),
                           ("wsl", "/mnt/c/Users/staff/Box")):
            with self.subTest(kind=kind):
                folder = want + "/" + FOLDER
                res = box_save.find_box(env={"USERPROFILE": r"C:\Users\staff"}, kind=kind,
                                        home="/home/staff", isdir=lambda p: p in (folder, want),
                                        glob=lambda pat: [])
                self.assertEqual(res["folder"], folder)
        # WSL with no USERPROFILE passed through: the Windows user folders are searched
        folder = "/mnt/c/Users/staff/Box/" + FOLDER
        res = box_save.find_box(env={}, kind="wsl", home="/home/staff",
                                isdir=lambda p: p in (folder, os.path.dirname(folder)),
                                glob=lambda pat: ["/mnt/c/Users/Public/Box", "/mnt/c/Users/staff/Box"])
        self.assertEqual(res["folder"], folder)

    def test_platform_kind(self):
        self.assertEqual(box_save.platform_kind("Windows", "10", {}), "windows")
        self.assertEqual(box_save.platform_kind("MINGW64_NT-10.0-19045", "3.4", {}), "msys")
        self.assertEqual(box_save.platform_kind("CYGWIN_NT-10.0", "3.4", {}), "cygwin")
        self.assertEqual(box_save.platform_kind("Linux", "5.15.90.1-microsoft-standard-WSL2", {}), "wsl")
        self.assertEqual(box_save.platform_kind("Linux", "5.14", {}), "linux")
        self.assertEqual(box_save.platform_kind("Darwin", "24", {}), "mac")

    def test_env_override_names_a_missing_folder(self):
        res = box_save.find_box(env={box_save.BOX_ENV: "/nowhere/at/all"})
        self.assertFalse(res["available"])
        self.assertIn("not a folder on this computer", res["message"])


class TheHook(Base):
    def auto(self, *extra, **env):
        r = self.run_box("auto", "--session", self.sess, *extra, **env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)        # never fails the session
        return json.loads(r.stdout), r.stderr

    def test_hive_down_saves_to_box_and_says_so(self):
        res, err = self.auto(SKILL_BOX_ALLOW_TEMP=1, HIVE_USER="staffer", FAKE_DOWN=1)
        self.assertEqual(res["status"], "saved")
        self.assertIn("[box] HIVE could not be reached", err)
        self.assertTrue(os.path.isfile(os.path.join(self.box, "2026-12-08_Test_Study", box_save.PENDING)))

    def test_hive_reachable_does_nothing(self):
        res, err = self.auto(SKILL_BOX_ALLOW_TEMP=1, HIVE_USER="staffer")
        self.assertEqual(res["status"], "hive_reachable")
        self.assertEqual(os.listdir(self.box), [])
        self.assertEqual(err, "")

    def test_no_box_says_what_to_do(self):
        res, err = self.auto("--hive-unreachable", "--core-staff", SKILL_BOX_ALLOW_TEMP=1,
                             SKILL_BOX_DIR="")
        self.assertEqual(res["status"], "no_box")
        self.assertIn("only on this computer", res["say"])
        self.assertIn("Install Box Drive", res["say"])

    def test_quiet_for_anyone_else_and_for_tests(self):
        res, err = self.auto("--hive-unreachable", SKILL_BOX_ALLOW_TEMP=1, SKILL_BOX_DIR="")
        self.assertEqual(res["status"], "not_core")
        self.assertEqual(err, "")
        res, err = self.auto("--hive-unreachable")                 # a temp folder: a test session
        self.assertEqual(res["status"], "test")
        res, err = self.auto("--hive-unreachable", SKILL_BOX_AUTO=0, SKILL_BOX_ALLOW_TEMP=1)
        self.assertEqual(res["status"], "off")
        self.assertEqual(os.listdir(self.box), [])

    def test_finalize_hook_is_quiet_for_a_test_session(self):
        import session
        got = session.box_fallback(self.sess)
        self.assertEqual(got["status"], "test")
        self.assertEqual(os.listdir(self.box), [])

    def test_core_sync_put_with_hive_down_saves_to_box(self):
        local = self.mk("laptop", "session")
        for rel in ("session.json", "input/conditions.csv", "output/Analysis_Report.html",
                    "output/methods.md", "output/tables/DE_dpc_A_vs_B.csv"):
            self.write(local, rel, rel)
        e = self.env(HIVE_EXEC=self.fake, FAKE_DOWN="1", SKILL_BOX_ALLOW_TEMP="1")
        r = subprocess.run(["bash", os.path.join(SCRIPTS, "core_sync.sh"), "--put", "--session",
                            "~/core/PROT_0807/2026-12-08_PROT_0807", "--local", local],
                           capture_output=True, text=True, env=e, timeout=120)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)          # the push itself failed
        self.assertIn("[box] HIVE could not be reached", r.stderr)
        target = os.path.join(self.box, "2026-12-08_PROT_0807")
        man = load(os.path.join(target, box_save.MANIFEST))
        self.assertEqual(man["hive_dest"], "~/core/PROT_0807/2026-12-08_PROT_0807")
        self.assertIn("output/Analysis_Report.html", man["files"])


class ConfirmWithBoxConnector(Base):
    def result(self, files, **top):
        p = os.path.join(self.d, "box_result.json")
        with open(p, "w") as fh:
            json.dump(dict(top, files=files), fh)
        return p

    def box_record(self, target):
        man = load(os.path.join(target, box_save.MANIFEST))
        return [{"path": rel, "found": True, "size": f["size"], "sha1": f["sha1"], "id": str(1000 + i)}
                for i, (rel, f) in enumerate(sorted(man["files"].items()))]

    def test_match_confirms(self):
        target = self.saved()["box_folder"]
        p = self.result(self.box_record(target), shared_folder_id="445015487935",
                        session_folder_id="999")
        r = self.run_box("confirm", os.path.basename(target), "--result", p)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        rec = load(os.path.join(target, box_save.CONFIRMED))
        self.assertEqual(rec["missing"], [])
        self.assertEqual(rec["different"], [])
        self.assertEqual(rec["shared_folder_id"], "445015487935")
        self.assertEqual(rec["session_folder_id"], "999")
        self.assertTrue(rec["checked_by"])
        self.assertTrue(load(os.path.join(target, box_save.MANIFEST))["box_confirmed"])

    def test_missing_file_is_not_confirmed(self):
        target = self.saved()["box_folder"]
        files = self.box_record(target)
        gone = files[0]["path"]
        files[0] = {"path": gone, "found": False}
        files.pop()                                    # and one not listed at all
        r = self.run_box("confirm", target, "--result", self.result(files))
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        rec = load(os.path.join(target, box_save.NOT_CONFIRMED))
        self.assertIn(gone, rec["missing"])
        self.assertEqual(len(rec["missing"]), 2)
        self.assertFalse(os.path.exists(os.path.join(target, box_save.CONFIRMED)))

    def test_sha1_mismatch_is_not_confirmed(self):
        target = self.saved()["box_folder"]
        files = self.box_record(target)
        files[1]["sha1"] = "0" * 40
        r = self.run_box("confirm", self.sess, "--result", self.result(files))   # by local session
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        rec = load(os.path.join(target, box_save.NOT_CONFIRMED))
        self.assertEqual([d["file"] for d in rec["different"]], [files[1]["path"]])
        self.assertIn("SHA-1", rec["different"][0]["why"])

    def test_malformed_result_is_refused(self):
        target = self.saved()["box_folder"]
        bad = os.path.join(self.d, "bad.json")
        for text, words in (("{not json", "not valid JSON"), ('{"nofiles": 1}', '"files" list'),
                            ('{"files": [{"path": "a", "found": "yes"}]}', '"found" must be'),
                            ('{"files": [{"path": "a", "found": true, "size": 3, "sha1": "xyz"}]}',
                             "40-character SHA-1")):
            with self.subTest(text=text):
                put(bad, text)
                r = self.run_box("confirm", target, "--result", bad)
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertIn(words, json.loads(r.stdout)["say"])
                self.assertFalse(os.path.exists(os.path.join(target, box_save.CONFIRMED)))
                self.assertFalse(os.path.exists(os.path.join(target, box_save.NOT_CONFIRMED)))


class SyncToHive(Base):
    def dest(self):
        return os.path.join(self.hive, "sessions", "2026-12-08_Test_Study")

    def test_happy_path_records_hive_synced(self):
        target = self.saved("--hive-dest", self.dest())["box_folder"]
        r = self.run_box("sync-to-hive", HIVE_USER="staffer")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        res = json.loads(r.stdout)["sessions"][0]
        self.assertEqual(res["status"], "synced")
        self.assertEqual(res["read_from"]["box"], 0)                   # the local copy was here
        man = load(os.path.join(target, box_save.MANIFEST))
        for rel, f in man["files"].items():
            self.assertEqual(sha(os.path.join(self.dest(), *rel.split("/"))), f["sha256"], rel)
        self.assertFalse(os.path.exists(os.path.join(target, box_save.PENDING)))
        synced = read(os.path.join(target, box_save.SYNCED))
        self.assertIn(self.dest(), synced)
        self.assertIn("staffer", synced)
        self.assertIn("Box upload confirmed before the sync: no", synced)
        log = [json.loads(x) for x in read(os.path.join(self.dest(), "logs", "box_sync.jsonl")).splitlines()]
        self.assertEqual(log[0]["hive_dest"], self.dest())
        self.assertTrue(log[0]["verified_on_hive"])
        self.assertEqual([n for n in os.listdir(os.path.dirname(self.dest()))
                          if n.startswith(box_save.STAGING_PREFIX)], [])
        # nothing in Box was deleted
        self.assertTrue(os.path.isfile(os.path.join(target, "output", "Analysis_Report.html")))
        r = self.run_box("pending", "--json")
        self.assertEqual(json.loads(r.stdout)["pending"], [])

    def test_reads_the_box_copy_when_the_local_one_is_gone(self):
        target = self.saved("--hive-dest", self.dest())["box_folder"]
        shutil.rmtree(self.sess)
        r = self.run_box("sync-to-hive", HIVE_USER="staffer")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        res = json.loads(r.stdout)["sessions"][0]
        self.assertEqual(res["read_from"]["local"], 0)
        self.assertGreater(res["read_from"]["box"], 0)
        self.assertTrue(os.path.isfile(os.path.join(target, box_save.SYNCED)))

    def test_conflict_on_hive_stops_and_lists_the_files(self):
        target = self.saved("--hive-dest", self.dest())["box_folder"]
        self.write(self.dest(), "output/tables/DE_dpc_A_vs_B.csv", "HIVE's newer numbers")
        self.write(self.dest(), "output/methods.md", "content of output/methods.md")   # identical
        r = self.run_box("sync-to-hive", HIVE_USER="staffer")
        self.assertEqual(r.returncode, 4, r.stdout + r.stderr)
        res = json.loads(r.stdout)["sessions"][0]
        self.assertEqual(res["status"], "conflict")
        self.assertEqual(res["differing"], ["output/tables/DE_dpc_A_vs_B.csv"])
        self.assertIn("STOPPED", res["say"])
        self.assertEqual(read(os.path.join(self.dest(), "output", "tables", "DE_dpc_A_vs_B.csv")),
                         "HIVE's newer numbers")
        self.assertFalse(os.path.exists(os.path.join(self.dest(), "output", "Analysis_Report.html")))
        self.assertTrue(os.path.isfile(os.path.join(target, box_save.PENDING)))
        self.assertFalse(os.path.exists(os.path.join(target, box_save.SYNCED)))
        self.assertEqual([n for n in os.listdir(os.path.dirname(self.dest()))
                          if n.startswith(box_save.STAGING_PREFIX)], [])

    def test_hive_still_down_changes_nothing(self):
        target = self.saved("--hive-dest", self.dest())["box_folder"]
        r = self.run_box("sync-to-hive", HIVE_USER="staffer", FAKE_DOWN=1)
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("still cannot be reached", json.loads(r.stdout)["say"])
        self.assertTrue(os.path.isfile(os.path.join(target, box_save.PENDING)))
        self.assertFalse(os.path.exists(self.dest()))

    def test_no_recorded_place_needs_to(self):
        target = self.saved()["box_folder"]
        r = self.run_box("sync-to-hive", HIVE_USER="staffer")
        self.assertEqual(r.returncode, 5, r.stdout + r.stderr)
        self.assertIn("--to", json.loads(r.stdout)["say"])
        to = os.path.join(self.hive, "returned")
        r = self.run_box("sync-to-hive", "--to", to, HIVE_USER="staffer")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(os.path.isfile(os.path.join(to, "2026-12-08_Test_Study", "output",
                                                    "Analysis_Report.html")))
        self.assertTrue(os.path.isfile(os.path.join(target, box_save.SYNCED)))

    def test_a_confirmed_upload_is_recorded_in_the_sync(self):
        target = self.saved("--hive-dest", self.dest())["box_folder"]
        man = load(os.path.join(target, box_save.MANIFEST))
        files = [{"path": k, "found": True, "size": v["size"], "sha1": v["sha1"]}
                 for k, v in man["files"].items()]
        p = os.path.join(self.d, "r.json")
        put(p, json.dumps({"files": files}))
        self.assertEqual(self.run_box("confirm", target, "--result", p).returncode, 0)
        r = self.run_box("sync-to-hive", HIVE_USER="staffer")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Box upload confirmed before the sync: yes",
                      read(os.path.join(target, box_save.SYNCED)))


if __name__ == "__main__":
    unittest.main()
