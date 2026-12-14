"""Tests for tools/suite_run.py: reading the suite list and the summary over several sessions."""
import contextlib
import io
import os
import sys
import tempfile
import unittest
import unittest.mock

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import suite_run  # noqa: E402


class SuiteRunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.list = os.path.join(self.tmp.name, "suite.tsv")
        self.work = os.path.join(self.tmp.name, "work")

    def _list(self, text):
        with open(self.list, "w", encoding="utf-8") as fh:
            fh.write(text)

    def test_the_list_gives_names_folders_and_options(self):
        self._list("# the suite\n\none\t/data/s 1\ntwo\t/data/s2\t--with-detection --env-file '/a b/env.sh'\n")
        self.assertEqual(suite_run.read_list(self.list), [
            ("one", "/data/s 1", []),
            ("two", "/data/s2", ["--with-detection", "--env-file", "/a b/env.sh"])])

    def test_a_bad_line_a_repeated_name_and_an_empty_list_are_refused(self):
        for text, want in (("one /data/s1\n", "need a name"), ("a\t/x\na\t/y\n", "must be unique"),
                           ("a/b\t/x\n", "must be unique"), ("# nothing\n", "lists no session")):
            self._list(text)
            with self.assertRaises(SystemExit) as e:
                suite_run.read_list(self.list)
            self.assertIn(want, str(e.exception))

    def test_each_session_gets_a_report_and_the_worst_result_is_the_exit_code(self):
        self._list("same\t/s/same\nchanged\t/s/changed\t--with-detection\nmissing\t/s/missing\n")
        calls = []

        def fake(argv):
            calls.append(argv)
            if argv[0] == "/s/missing":
                raise SystemExit("suite_replay: /s/missing/logs/commands.log is missing")
            if argv[0] == "/s/changed":
                print("3 difference(s).\n\n| What | recorded | re-run |")
                return 1
            print("No differences.")
            return 0

        with unittest.mock.patch.object(suite_run.suite_replay, "main", fake), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            code = suite_run.main([self.list, "--work", self.work, "--scripts", "/branch/scripts"])
        self.assertEqual(code, 2)
        self.assertIn("same: no differences", out.getvalue())
        self.assertIn("changed: DIFFERS (3 rows)", out.getvalue())
        self.assertIn("missing: A STEP FAILED", out.getvalue())
        self.assertEqual(calls[1], ["/s/changed", "--work", os.path.join(self.work, "changed"),
                                    "--scripts", "/branch/scripts", "--with-detection"])
        with open(os.path.join(self.work, "missing.report.txt")) as fh:
            self.assertIn("commands.log is missing", fh.read())


if __name__ == "__main__":
    unittest.main()
