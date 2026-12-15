"""Tests for tools/suite_replay.py: which recorded commands are re-run, how they are rewritten, and the exit codes."""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
import unittest.mock

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import suite_replay as sr  # noqa: E402


# A stand-in for run_de.R: it writes the DE table and the provenance from its arguments.
FAKE_DE = '''import json, os, sys
a = sys.argv[1:]
out = a[a.index("--outdir") + 1]
os.makedirs(out, exist_ok=True)
open(os.path.join(out, "Expression_Matrix.csv"), "w").write("Protein.Group,r1\\nP1,1\\nP2,2\\n")
open(os.path.join(out, "DE_dpc_B.A.csv"), "w").write(
    "Protein.Group,logFC,adj.P.Val\\nP1,1.0,0.001\\nP2,%s,0.001\\n" % SIGN)
json.dump({"skill_version": "x", "adjp": 0.05, "method": "dpc", "contrasts": ["B-A"]},
          open(os.path.join(out, "de_provenance.json"), "w"))
'''
FAKE_CHECK = '''import sys
a = sys.argv[1:]
if a[0] == "run":
    sys.exit(3)
by = a[a.index("--by") + 1]
open("logs/decided_by.txt", "w").write(by)
'''


def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text if isinstance(text, str) else json.dumps(text))


class ReplayTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.session = os.path.join(self.tmp.name, "old", "sessions", "2026-01-01_demo")
        self.scripts = os.path.join(self.tmp.name, "scripts")
        self.work = os.path.join(self.tmp.name, "new")
        s = self.session
        _write(os.path.join(s, "input/conditions.csv"), "File.Name,Group\nr1,A\nr2,B\n")
        _write(os.path.join(s, "output/search/report.parquet"), "stored search")
        _write(os.path.join(s, "output/search/lib.predicted.speclib"), "large")
        _write(os.path.join(s, "output/search/quant/r1.quant"), "large")
        _write(os.path.join(s, "logs/normalization_check.staff.json"),
               {"entries": [{"event": "decide", "by": "jdoe"}]})
        _write(os.path.join(s, "logs/commands.log"), "\n".join([
            f"2026-01-01T10:00:00Z python3 scripts/run_de.py --input x --outdir {s}/output/early",
            "2026-01-01T10:00:01Z python3 /cache/2.0/scripts/run_search.py --out output/search",
            "2026-01-01T10:30:00Z python3 scripts/collect_conditions.py --map input/conditions.csv",
            "2026-01-01T10:30:01Z python3 /cache/2.0/scripts/normalization_check.py run --session "
            f"{s} # exit 3",
            "2026-01-01T10:30:02Z python3 scripts/normalization_check.py decide --by <login> "
            "--reason '<their words>'",
            f"2026-01-01T10:30:03Z python3 /cache/2.0/scripts/run_de.py --input {s}/output/search/"
            "report.parquet --outdir output/tables",
            "2026-01-01T10:30:04Z python3 scripts/make_analysis_html.py --session " + s,
            "not a command line at all 'unbalanced",
        ]) + "\n")
        self._fake_de("1.0")
        _write(os.path.join(self.scripts, "normalization_check.py"), FAKE_CHECK)
        # the recorded result the re-run is compared with
        _write(os.path.join(s, "output/tables/Expression_Matrix.csv"), "Protein.Group,r1\nP1,1\nP2,2\n")
        _write(os.path.join(s, "output/tables/DE_dpc_B.A.csv"),
               "Protein.Group,logFC,adj.P.Val\nP1,1.0,0.001\nP2,1.0,0.001\n")
        _write(os.path.join(s, "output/tables/de_provenance.json"),
               {"skill_version": "2.0", "adjp": 0.05, "method": "dpc", "contrasts": ["B-A"]})
        patch = unittest.mock.patch.object(sr, "REPLAYED", ("collect_conditions.py", "run_de.py",
                                                            "normalization_check.py"))
        patch.start()
        self.addCleanup(patch.stop)

    def _fake_de(self, sign):
        _write(os.path.join(self.scripts, "run_de.py"), FAKE_DE.replace("SIGN", repr(sign)))

    def _main(self, *extra):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = sr.main([self.session, "--work", self.work, "--scripts", self.scripts, *extra])
        return code, out.getvalue()

    def test_a_line_gives_its_environment_command_and_output_file(self):
        env, argv, out = sr.parse_line(
            "2026-01-01T10:00:00Z PIN=1 python3 scripts/x.py 'a b' > input/a.json # a note")
        self.assertEqual((env, argv, out), ({"PIN": "1"}, ["python3", "scripts/x.py", "a b"], "input/a.json"))
        self.assertIsNone(sr.parse_line("# only a note"))
        self.assertIsNone(sr.parse_line("2026-01-01T10:00:00Z echo 'unbalanced"))

    def test_only_the_steps_after_the_last_search_are_planned_with_the_tested_scripts(self):
        steps = sr.plan(self.session, self.work, self.scripts)
        self.assertEqual([os.path.basename(argv[1]) for _, argv, _ in steps],
                         ["normalization_check.py", "normalization_check.py", "run_de.py"])
        for _, argv, _ in steps:
            self.assertEqual(os.path.dirname(argv[1]), self.scripts)
        # collect_conditions.py is re-run only as --validate; the report step is the agent's

    def test_paths_into_the_old_session_point_into_the_new_folder(self):
        run_step, _, de_step = sr.plan(self.session, self.work, self.scripts)
        self.assertEqual(run_step[1][-1], self.work)
        self.assertIn(os.path.join(self.work, "output/search/report.parquet"), de_step[1])
        self.assertNotIn(self.session, " ".join(de_step[1]))

    def test_a_redacted_login_comes_from_the_staff_record(self):
        _, decide, _ = sr.plan(self.session, self.work, self.scripts)
        self.assertEqual(decide[1][decide[1].index("--by") + 1], "jdoe")
        self.assertEqual(sr.with_login(["--by", "asmith", "--reason", "x"], "jdoe")[1], "asmith")

    def test_the_same_scripts_give_no_differences_and_exit_0(self):
        code, out = self._main()
        self.assertEqual(code, 0, out)
        self.assertIn("No differences.", out)
        self.assertIn("it stops to ask", out)
        with open(os.path.join(self.work, "logs/decided_by.txt")) as fh:
            self.assertEqual(fh.read(), "jdoe")
        # the stored search was copied without its libraries and sub-folders; the old session is as it was
        self.assertEqual(sorted(os.listdir(os.path.join(self.work, "output/search"))), ["report.parquet"])
        self.assertFalse(os.path.exists(os.path.join(self.session, "logs/decided_by.txt")))

    def test_a_changed_result_is_listed_and_exits_1(self):
        self._fake_de("-1.0")
        code, out = self._main()
        self.assertEqual(code, 1, out)
        self.assertIn("| differential.tables.DE_dpc_B.A.csv.up | 2 | 1 |", out)

    def test_a_step_that_fails_exits_2_and_names_the_step(self):
        _write(os.path.join(self.scripts, "run_de.py"), "import sys\nsys.exit('broken')\n")
        code, out = self._main()
        self.assertEqual(code, 2, out)
        self.assertIn("1 step(s) failed: 3. run_de.py", out)
        with open(os.path.join(self.work, "logs/replay_03_run_de.py.log")) as fh:
            self.assertIn("broken", fh.read())

    def _with_detection_log(self):
        """The session was set up twice; only the second set-up's detection is replayed."""
        raw = os.path.join(self.tmp.name, "raw")
        for name in ("b.raw", "a.raw"):
            _write(os.path.join(raw, name), "spectra")
        log = os.path.join(self.session, "logs/commands.log")
        with open(log, encoding="utf-8") as fh:
            rest = fh.read()
        _write(log, "\n".join([
            "2026-01-01T09:00:00Z python3 scripts/detect_acquisition.py /first/place/*.raw > input/acquisition.json",
            "2026-01-01T09:30:00Z python3 scripts/session.py init --name demo",
            f"2026-01-01T09:30:01Z python3 scripts/detect_acquisition.py {raw}/*.raw > input/acquisition.json",
            "2026-01-01T09:30:02Z python3 scripts/fetch_fasta.py fetch --out input/search.fasta",
        ]) + "\n" + rest)
        _write(os.path.join(self.scripts, "detect_acquisition.py"),
               "import json, os, sys\nprint(json.dumps({'overall': os.environ.get('KIND', 'unknown'), "
               "'files': [{'file': f} for f in sys.argv[1:]]}))\n")
        _write(os.path.join(self.session, "input/acquisition.json"),
               {"overall": "DIA", "files": [{"file": f"{raw}/a.raw"}, {"file": f"{raw}/b.raw"}]})
        return raw

    def test_detection_is_not_replayed_unless_asked(self):
        self._with_detection_log()
        names = [os.path.basename(argv[1]) for _, argv, _ in sr.plan(self.session, self.work, self.scripts)]
        self.assertNotIn("detect_acquisition.py", names)

    def test_with_detection_replays_the_last_set_up_on_the_files_the_pattern_names(self):
        raw = self._with_detection_log()
        steps = sr.plan(self.session, self.work, self.scripts, detection=True)
        self.assertEqual([os.path.basename(argv[1]) for _, argv, _ in steps][:2],
                         ["detect_acquisition.py", "normalization_check.py"])
        _, argv, out = steps[0]
        self.assertEqual(argv[2:], [f"{raw}/a.raw", f"{raw}/b.raw"])
        self.assertEqual(out, "input/acquisition.json")

    def test_a_changed_detection_is_listed_and_the_env_file_reaches_the_steps(self):
        self._with_detection_log()
        code, out = self._main("--with-detection")
        self.assertEqual(code, 1, out)
        self.assertIn("| acquisition.overall | DIA | unknown |", out)
        env = os.path.join(self.tmp.name, "env.sh")
        _write(env, "# what the steps need\nexport KIND=D$(printf I)A\n")
        self.work += "2"
        code, out = self._main("--with-detection", "--env-file", env)
        self.assertEqual(code, 0, out)

    def test_list_prints_the_commands_and_creates_nothing(self):
        code, out = self._main("--list")
        self.assertEqual(code, 0)
        self.assertEqual(len(out.strip().splitlines()), 3)
        self.assertFalse(os.path.exists(self.work))

    def test_the_steps_can_come_from_a_file_when_the_session_logged_none(self):
        os.remove(os.path.join(self.session, "logs/commands.log"))
        steps = os.path.join(self.tmp.name, "steps.txt")
        _write(steps, "# from the job script\npython3 scripts/run_de.py --input output/search/report.parquet "
                      "--outdir output/tables\n")
        code, out = self._main("--commands", steps)
        self.assertEqual(code, 0, out)
        self.assertIn("1. run_de.py: ok", out)

    def test_a_folder_with_files_in_it_is_refused(self):
        _write(os.path.join(self.work, "keep.txt"), "mine")
        with self.assertRaises(SystemExit) as e:
            self._main()
        self.assertIn("not empty", str(e.exception))

    def test_a_session_without_a_command_log_or_a_search_says_so(self):
        os.remove(os.path.join(self.session, "logs/commands.log"))
        with self.assertRaises(SystemExit) as e:
            self._main()
        self.assertIn("recorded no commands", str(e.exception))


if __name__ == "__main__":
    unittest.main()
