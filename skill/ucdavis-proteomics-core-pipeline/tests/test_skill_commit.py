#!/usr/bin/env python3
"""
skill_commit(): the git commit of the copy of the skill that ran, for skill.txt, run_manifest.json
and the run record. Covers a git checkout (clean and dirty), a plugin-cache copy with a fake
installed_plugins.json, and the unknown case. Never reads the real home.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
import skill_version as sv  # noqa: E402


def make_copy(root, repository="https://example.org/skill"):
    os.makedirs(os.path.join(root, "scripts"))
    os.makedirs(os.path.join(root, ".claude-plugin"))
    with open(os.path.join(root, ".claude-plugin", "plugin.json"), "w") as fh:
        json.dump({"name": "x", "version": "1.2.3", "repository": repository}, fh)
    with open(os.path.join(root, "scripts", "a.py"), "w") as fh:
        fh.write("print(1)\n")
    return os.path.join(root, "scripts")


def run_git(cwd, *args):
    return subprocess.run(
        ["git", "-C", cwd, "-c", "user.name=t", "-c", "user.email=t@t"] + list(args),
        check=True, capture_output=True, text=True).stdout.strip()


class SkillCommit(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tmp_root = os.path.realpath(self.tmp.name)

    def test_git_checkout_clean_then_dirty(self):
        repo = os.path.join(self.tmp_root, "repo")
        scripts = make_copy(os.path.join(repo, "skill"))
        none = os.path.join(self.tmp_root, "none.json")
        run_git(repo, "init", "-q")
        run_git(repo, "add", "-A")
        run_git(repo, "commit", "-q", "-m", "c")
        head = run_git(repo, "rev-parse", "HEAD")
        info = sv.skill_commit(scripts, plugins_file=none)
        self.assertEqual((info["commit"], info["short"], info["dirty"], info["source"]),
                         (head, head[:7], False, "git checkout"))
        self.assertEqual(info["repository"], "https://example.org/skill")
        with open(os.path.join(scripts, "a.py"), "a") as fh:
            fh.write("print(2)\n")
        info = sv.skill_commit(scripts, plugins_file=none)
        self.assertTrue(info["dirty"])
        self.assertEqual(sv.commit_label(info), head[:7] + ", uncommitted changes")

    def test_plugin_cache_copy_uses_install_record(self):
        cache = os.path.join(self.tmp_root, "plugins", "cache", "m", "p", "1.2.3")
        scripts = make_copy(cache)
        other = os.path.join(self.tmp_root, "plugins", "cache", "m", "q", "9.9.9")
        rec = os.path.join(self.tmp_root, "installed_plugins.json")
        sha = "a" * 40
        with open(rec, "w") as fh:
            json.dump({"version": 2, "plugins": {
                "q@m": [{"installPath": other, "gitCommitSha": "b" * 40}],
                "p@m": [{"installPath": cache, "gitCommitSha": sha}]}}, fh)
        info = sv.skill_commit(scripts, plugins_file=rec)
        self.assertEqual((info["commit"], info["short"], info["source"], info["dirty"]),
                         (sha, "aaaaaaa", "plugin install record", None))
        os.environ[sv.INSTALLED_PLUGINS_ENV] = rec          # the env override works too
        self.addCleanup(os.environ.pop, sv.INSTALLED_PLUGINS_ENV, None)
        self.assertEqual(sv.skill_commit(scripts)["commit"], sha)

    def test_unknown_never_fails(self):
        scripts = make_copy(os.path.join(self.tmp_root, "loose"))
        rec = os.path.join(self.tmp_root, "installed_plugins.json")
        with open(rec, "w") as fh:
            fh.write("not json")
        for pf in (rec, os.path.join(self.tmp_root, "missing.json")):
            info = sv.skill_commit(scripts, plugins_file=pf)
            self.assertEqual((info["commit"], info["source"], info["dirty"]),
                             ("unknown", "unknown", None))
            self.assertIn("reason", info)
            self.assertEqual(sv.commit_label(info), "commit unknown")


class RecordedInBundle(unittest.TestCase):
    def test_skill_txt_and_manifest_carry_the_commit(self):
        scripts = os.path.join(os.path.dirname(HERE), "scripts")
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "repro")
            r = subprocess.run([sys.executable, os.path.join(scripts, "provenance.py"),
                                "--outdir", out, "--engine", "diann", "--acquisition", "DIA",
                                "--instrument", "timsTOF HT", "--organism-taxid", "10090"],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            with open(os.path.join(out, "run_manifest.json")) as fh:
                c = json.load(fh)["skill"]["commit"]
            self.assertIn(c["source"], ("git checkout", "plugin install record", "unknown"))
            with open(os.path.join(out, "environment", "skill.txt")) as fh:
                txt = fh.read()
            self.assertIn("Commit:      " + c["commit"], txt)
            self.assertIn("Commit from: " + c["source"], txt)


if __name__ == "__main__":
    unittest.main()
