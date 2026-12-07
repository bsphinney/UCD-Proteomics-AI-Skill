#!/usr/bin/env python3
"""
The session-start update notice (skill_version.update_notice, run by the plugin's SessionStart hook
as `skill_version.py --update-notice`): a plugin copy behind the latest release gets the two update
commands, /reload-plugins and the new version's CHANGELOG summary; up to date, offline and unknown
say nothing; the 12 h cache; a git checkout is told how far behind origin/main it is.
No network: the "GitHub" files are local files read through file:// URLs, and the home is a temp dir.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(SKILL, "scripts"))
import skill_version as sv  # noqa: E402

CHANGELOG = """# Changelog

## [Skill 2.18.0] — 2026-12-08

2.18.0 makes sure new releases reach the people using the skill.
It also does a second thing.

### What the client sees
- nothing

## [Skill 2.17.0] — 2026-12-07

2.17.0 saves results to Box.
"""


def run_git(cwd, *args):
    return subprocess.run(["git", "-C", cwd, "-c", "user.name=t", "-c", "user.email=t@t"]
                          + list(args), check=True, capture_output=True, text=True).stdout.strip()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.t = os.path.realpath(self.tmp.name)
        self.cache = os.path.join(self.t, "cache")
        self.market = os.path.join(self.t, "marketplace.json")
        self.clog = os.path.join(self.t, "CHANGELOG.md")
        self.plugins = os.path.join(self.t, "installed_plugins.json")
        self._env = {k: os.environ.get(k) for k in (
            sv.LATEST_URL_ENV, sv.CHANGELOG_URL_ENV, sv.CACHE_DIR_ENV, sv.INSTALLED_PLUGINS_ENV)}
        os.environ[sv.LATEST_URL_ENV] = "file://" + self.market
        os.environ[sv.CHANGELOG_URL_ENV] = "file://" + self.clog
        os.environ[sv.CACHE_DIR_ENV] = self.cache
        os.environ[sv.INSTALLED_PLUGINS_ENV] = self.plugins
        self.addCleanup(self.restore)
        self.write_latest("2.18.0")
        with open(self.clog, "w", encoding="utf-8") as fh:
            fh.write(CHANGELOG)

    def restore(self):
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def write_latest(self, v):
        with open(self.market, "w") as fh:
            json.dump({"name": "ucdavis-proteomics-core", "version": v}, fh)

    def make_copy(self, name, version):
        """A plugin-cache style copy (no .git) at <t>/<name>; returns its scripts dir."""
        root = os.path.join(self.t, name)
        os.makedirs(os.path.join(root, "scripts"))
        os.makedirs(os.path.join(root, ".claude-plugin"))
        with open(os.path.join(root, ".claude-plugin", "plugin.json"), "w") as fh:
            json.dump({"name": "x", "version": version}, fh)
        return os.path.join(root, "scripts")

    def record(self, entries):
        with open(self.plugins, "w") as fh:
            json.dump({"version": 2, "plugins": {sv.PLUGIN_ID: entries}}, fh)

    def notice(self, here, **kw):
        kw.setdefault("claude_on_path", True)
        return sv.update_notice(here=here, **kw)


class PluginCopy(Base):
    def test_behind_prints_commands_summary_and_run_instruction(self):
        here = self.make_copy("old", "2.15.1")
        self.record([{"scope": "user", "installPath": os.path.dirname(here), "version": "2.15.1",
                      "gitCommitSha": "a" * 40}])
        n = self.notice(here)
        self.assertIn("2.15.1", n)
        self.assertIn("2.18.0", n)
        self.assertIn("claude plugin marketplace update ucdavis-proteomics-core\n", n)
        self.assertIn("claude plugin update ucdavis-proteomics-core-pipeline@ucdavis-proteomics-core", n)
        self.assertIn("/reload-plugins", n)
        # the first paragraph of the 2.18.0 entry only, on one line
        self.assertIn("2.18.0 makes sure new releases reach the people using the skill. "
                      "It also does a second thing.", n)
        self.assertNotIn("2.17.0 saves", n)
        self.assertNotIn("What the client sees", n)
        self.assertIn("run those two commands yourself", n)

    def test_without_claude_cli_the_agent_is_not_told_to_run_them(self):
        here = self.make_copy("old", "2.15.1")
        n = self.notice(here, claude_on_path=False)
        self.assertIn("claude plugin update", n)
        self.assertNotIn("run those two commands yourself", n)

    def test_up_to_date_and_newer_are_silent(self):
        self.assertEqual(self.notice(self.make_copy("cur", "2.18.0")), "")
        self.assertEqual(self.notice(self.make_copy("dev", "2.19.0-dev"), cache_dir=self.cache), "")

    def test_update_installed_but_not_loaded_says_only_reload(self):
        here = self.make_copy("old", "2.15.1")
        self.record([{"installPath": "/elsewhere", "version": "2.18.0", "gitCommitSha": "b" * 40}])
        n = self.notice(here)
        self.assertIn("/reload-plugins", n)
        self.assertNotIn("claude plugin update", n)

    def test_every_notice_says_to_reload_after_the_running_analysis(self):
        """A reload mid-analysis would run the later steps on the new version; every notice that
        asks for /reload-plugins says to wait for the analysis in that session to finish."""
        self.assertIn("after it finishes", sv.RELOAD_TIMING)
        here = self.make_copy("old2", "2.15.1")
        self.record([{"installPath": "/elsewhere", "version": "2.18.0", "gitCommitSha": "b" * 40}])
        self.assertIn(sv.RELOAD_TIMING.strip(), self.notice(here))

    def test_unknown_running_version_is_silent(self):
        root = os.path.join(self.t, "bare")
        os.makedirs(os.path.join(root, "scripts"))
        self.assertEqual(self.notice(os.path.join(root, "scripts")), "")

    def test_main_never_raises_and_exits_0(self):
        # A copy in a plugin-style folder (no .git): run from the repository itself, the notice
        # rightly reports the checkout as behind origin/main whenever it is (as on a pull
        # request's CI checkout), which is not what this test is about.
        here = self.make_copy("cli", "2.15.1")
        shutil.copy(os.path.join(SKILL, "scripts", "skill_version.py"), here)
        env = dict(os.environ, HOME=self.t)
        env[sv.LATEST_URL_ENV] = "file://" + os.path.join(self.t, "missing.json")
        r = subprocess.run([sys.executable, os.path.join(here, "skill_version.py"),
                            "--update-notice"], capture_output=True, text=True, env=env, timeout=30)
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout.strip(), "")


class Offline(Base):
    def test_offline_is_silent_and_quick_and_retried_after_an_hour(self):
        here = self.make_copy("old", "2.15.1")
        os.remove(self.market)
        t0 = time.time()
        self.assertEqual(self.notice(here, now=1000.0), "")
        self.assertLess(time.time() - t0, 3)
        with open(os.path.join(self.cache, "update_check.json")) as fh:
            self.assertFalse(json.load(fh)["ok"])
        # GitHub comes back: not asked again within the hour, asked after it
        self.write_latest("2.18.0")
        self.assertEqual(self.notice(here, now=1000.0 + 600), "")
        self.assertIn("2.18.0", self.notice(here, now=1000.0 + 3700))

    def test_stale_answer_is_used_when_the_refresh_fails(self):
        here = self.make_copy("old", "2.15.1")
        self.assertIn("2.18.0", self.notice(here, now=1000.0))
        os.remove(self.market)
        n = self.notice(here, now=1000.0 + 13 * 3600)       # stale, refresh fails
        self.assertIn("2.18.0", n)


class Cache(Base):
    def test_fresh_cache_is_not_fetched_again_stale_is(self):
        here = self.make_copy("old", "2.15.1")
        self.assertIn("2.18.0", self.notice(here, now=1000.0))
        self.write_latest("2.19.0")
        self.assertIn("2.18.0", self.notice(here, now=1000.0 + 11 * 3600))   # fresh: cached
        n = self.notice(here, now=1000.0 + 13 * 3600)                          # stale: refetched
        self.assertIn("2.19.0", n)
        self.assertNotIn("2.18.0 makes", n)          # 2.19.0 has no CHANGELOG entry: no summary

    def test_changelog_is_fetched_only_for_a_new_version(self):
        here = self.make_copy("old", "2.15.1")
        self.assertIn("It also does a second thing", self.notice(here, now=1000.0))
        os.remove(self.clog)
        # same version, stale cache, changelog gone: the cached summary is kept
        self.assertIn("It also does a second thing", self.notice(here, now=1000.0 + 13 * 3600))


class Checkout(Base):
    def make_checkout(self):
        origin = os.path.join(self.t, "origin")
        os.makedirs(origin)
        run_git(origin, "init", "-q", "-b", "main")
        sk = os.path.join(origin, "scripts")
        os.makedirs(sk)
        os.makedirs(os.path.join(origin, ".claude-plugin"))
        with open(os.path.join(origin, ".claude-plugin", "plugin.json"), "w") as fh:
            json.dump({"name": "x", "version": "2.15.1"}, fh)
        with open(os.path.join(sk, "a.py"), "w") as fh:
            fh.write("print(1)\n")
        run_git(origin, "add", ".")
        run_git(origin, "commit", "-q", "-m", "one")
        clone = os.path.join(self.t, "clone")
        subprocess.run(["git", "clone", "-q", origin, clone], check=True, capture_output=True)
        return origin, clone

    def test_checkout_behind_origin_says_how_far_and_the_pull(self):
        origin, clone = self.make_checkout()
        for i in (2, 3):
            with open(os.path.join(origin, "f%d" % i), "w") as fh:
                fh.write("x")
            run_git(origin, "add", ".")
            run_git(origin, "commit", "-q", "-m", "c%d" % i)
        n = self.notice(os.path.join(clone, "scripts"))
        self.assertIn("2 commits behind origin/main", n)
        self.assertIn("git -C %s pull --ff-only" % clone, n)
        self.assertIn("latest release 2.18.0", n)
        self.assertNotIn("claude plugin update", n)

    def test_checkout_up_to_date_is_silent(self):
        _, clone = self.make_checkout()
        self.assertEqual(self.notice(os.path.join(clone, "scripts")), "")

    def test_checkout_offline_uses_what_was_last_fetched(self):
        origin, clone = self.make_checkout()
        os.remove(self.market)
        with open(os.path.join(origin, "f"), "w") as fh:
            fh.write("x")
        run_git(origin, "add", ".")
        run_git(origin, "commit", "-q", "-m", "two")
        run_git(clone, "fetch", "-q", "origin", "main")      # fetched earlier
        n = self.notice(os.path.join(clone, "scripts"))
        self.assertIn("1 commit behind origin/main", n)
        self.assertNotIn("latest release", n)


class HookRegistered(unittest.TestCase):
    def test_session_start_hook_runs_the_notice_through_the_plugin_root(self):
        with open(os.path.join(SKILL, "hooks", "hooks.json")) as fh:
            hooks = json.load(fh)["hooks"]
        cmds = [h["command"] for g in hooks["SessionStart"] for h in g["hooks"]]
        self.assertTrue(cmds and all(
            "${CLAUDE_PLUGIN_ROOT}/scripts/skill_version.py" in c and "--update-notice" in c
            for c in cmds))
        self.assertIn("Stop", hooks)


class StaffUpdateUnasked(Base):
    """The director's run-don't-ask rule is for Core staff. Anyone else who installed the public
    skill is asked before their version changes; staff confirmed by staff.core_staff() in the
    last 30 days are not."""

    def behind(self):
        return self.make_copy("old", "2.15.1")

    def test_nobody_confirmed_is_asked_first(self):
        n = self.notice(self.behind())
        self.assertIn("ask the person", n)
        self.assertNotIn("without asking", n)

    def test_confirmed_staff_update_without_being_asked(self):
        sv.record_staff_confirmed("stafflogin", "on the Core staff list")
        n = self.notice(self.behind())
        self.assertIn("without asking", n)
        self.assertNotIn("ask the person", n)

    def test_a_confirmation_older_than_30_days_is_asked_again(self):
        old = time.time() - 31 * 86400
        sv.record_staff_confirmed("stafflogin", "on the Core staff list", now=old)
        self.assertIn("ask the person", self.notice(self.behind()))

    def test_an_unreadable_record_is_asked(self):
        os.makedirs(self.cache, exist_ok=True)
        with open(sv.staff_confirmed_path(), "w") as fh:
            fh.write("not json")
        self.assertIn("ask the person", self.notice(self.behind()))

    def test_core_staff_records_each_confirmation(self):
        import staff
        from unittest import mock
        with mock.patch.object(staff, "_core_staff_checked",
                               return_value=("stafflogin", "on the Core staff list", None)):
            self.assertEqual(staff.core_staff()[0], "stafflogin")
        self.assertTrue(sv.staff_confirmed())

    def test_a_refusal_records_nothing(self):
        import staff
        from unittest import mock
        with mock.patch.object(staff, "_core_staff_checked",
                               return_value=(None, None, "not on the list")):
            staff.core_staff()
        self.assertFalse(sv.staff_confirmed())


if __name__ == "__main__":
    unittest.main()
