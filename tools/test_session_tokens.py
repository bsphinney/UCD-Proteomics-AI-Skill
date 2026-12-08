"""Tests for tools/session_tokens.py: what a transcript's skill content costs, on a made-up transcript."""
import io
import json
import os
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import session_tokens as st  # noqa: E402

CPT = st.CHARS_PER_TOKEN
CACHE = "/home/u/.claude/plugins/cache/ucdavis-proteomics-core/ucdavis-proteomics-core-pipeline/2.18.0"
SECRET = "LabOfSomeone_PROT_0999"
KNOWN = {"SKILL.md", "references/de-analysis.md", "references/podcast.md", "scripts/run_search.py",
         "scripts/session.py"}


def _call(mid, ctx, tools=(), out=10):
    content = [{"type": "tool_use", "id": tid, "name": name, "input": inp} for tid, name, inp in tools]
    return {"type": "assistant", "message": {"id": mid, "content": content,
            "usage": {"input_tokens": 0, "cache_creation_input_tokens": 0,
                      "cache_read_input_tokens": ctx, "output_tokens": out}}}


def _result(tid, n_tokens):
    return {"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": tid, "content": "x" * round(n_tokens * CPT)}]}}


def _transcript():
    load = f"Base directory for this skill: {CACHE}\n\n# Proteomics Pipeline\n"
    load += "y" * (round(1000 * CPT) - len(load))
    return [
        {"type": "user", "message": {"content": "analyze my data"}},
        _call("m1", 1000, [("t1", "Skill", {"skill": "ucdavis-proteomics-core-pipeline:ucdavis-proteomics-core-pipeline"})]),
        _result("t1", 1),
        {"type": "user", "isMeta": True, "message": {"content": [{"type": "text", "text": load}]}},
        _call("m2", 2000, [("t2", "Read", {"file_path": CACHE + "/references/de-analysis.md"})]),
        _result("t2", 100),
        _call("m3", 2200, [("t3", "Bash", {"command": f"python3 {CACHE}/scripts/run_search.py --name {SECRET}"}),
                           ("t4", "Bash", {"command": f"cat {CACHE}/references/{SECRET}.md"})]),
        _result("t3", 200),
        _result("t4", 50),
        {"type": "assistant", "message": {"id": "err", "model": "<synthetic>", "content": [],
                                          "usage": {"input_tokens": 0, "output_tokens": 0}}},
        {"type": "system", "subtype": "compact_boundary"},
        _call("m4", 500),
        _call("m4", 500),  # the same message stored twice: one call
        _call("m5", 600),
    ]


class SessionTokensTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        proj = os.path.join(self.tmp.name, "projects", "-some-project")
        os.makedirs(proj)
        self.path = os.path.join(proj, "s1.jsonl")
        with open(self.path, "w", encoding="utf-8") as fh:
            for rec in _transcript():
                fh.write(json.dumps(rec) + "\n")
        with open(os.path.join(proj, "unrelated.jsonl"), "w", encoding="utf-8") as fh:
            fh.write(json.dumps(_call("z", 5)) + "\n")
        self.s = st.analyse(self.path, KNOWN)

    def item(self, name):
        (it,) = [i for i in self.s["items"] if i["item"] == name]
        return it

    def test_calls_and_input(self):
        self.assertEqual(self.s["api_calls"], 5)
        self.assertEqual(self.s["context_tokens"], 1000 + 2000 + 2200 + 500 + 600)
        self.assertEqual(self.s["compactions"], 1)
        self.assertEqual(self.s["skill_loads"], [("2.18.0", 1000)])

    def test_carried_stops_at_compaction(self):
        self.assertEqual(self.item("SKILL.md (skill load)")["carried"], 1000 * 2)  # calls m2, m3
        self.assertEqual(self.item("references/de-analysis.md")["carried"], 100 * 1)  # call m3
        self.assertEqual(self.item("output: run_search.py")["carried"], 0)  # compacted before a call read it

    def test_asking_call_is_charged_and_shared(self):
        self.assertEqual(self.item("output: run_search.py")["asked_by"], 2200 // 2)  # m3 ran two tools
        self.assertEqual(self.item("references/de-analysis.md")["asked_by"], 2000)

    def test_session_start_and_restart(self):
        self.assertEqual(self.s["base_carried"], 1000 * 3)
        self.assertEqual(self.s["restart_carried"], 500 * 2)

    def test_find_transcripts_only_those_with_the_skill(self):
        self.assertEqual(st.find_transcripts(os.path.join(self.tmp.name, "projects")), [self.path])

    def test_report_names_no_command_or_path(self):
        out = io.StringIO()
        st.report([self.s], out=out)
        text = out.getvalue()
        self.assertIn("output: run_search.py", text)
        self.assertIn("references/de-analysis.md", text)
        self.assertNotIn(SECRET, text)
        self.assertNotIn("/home/u", text)

    def test_synthetic_call_is_not_a_call(self):
        self.assertNotIn(0, self.s["call_context"])

    def test_a_name_not_in_the_skill_is_never_printed(self):
        self.assertEqual(self.item(st.UNKNOWN)["tokens"], 50)
        self.assertIsNone(st.classify("Bash", {"command": f"cat references/{SECRET}.md"}, KNOWN))

    def test_development_transcripts(self):
        self.assertTrue(st.is_development("/p/-Volumes-x-UCD-Proteomics-AI-Skill/a.jsonl"))
        self.assertTrue(st.is_development("/p/-Volumes-x-worktrees-skill-tokens/a.jsonl"))
        self.assertFalse(st.is_development("/p/-Users-x-Documents-DataAnalysis/a.jsonl"))

    def test_skill_files_are_the_real_ones(self):
        known = st.skill_files()
        self.assertIn("SKILL.md", known)
        self.assertIn("scripts/run_search.py", known)
        self.assertTrue(any(k.startswith("references/") for k in known))

    def test_classify(self):
        scripts = KNOWN
        self.assertEqual(st.classify("Read", {"file_path": "/x/ucdavis-proteomics-core-pipeline/SKILL.md"}, scripts), "SKILL.md")
        self.assertEqual(st.classify("Bash", {"command": "sed -n 1,80p references/podcast.md"}, scripts),
                         "references/podcast.md")
        self.assertEqual(st.classify("Read", {"file_path": "/s/ANALYSIS_PROMPT.md"}, scripts),
                         "analysis brief (ANALYSIS_PROMPT.md)")
        self.assertEqual(st.classify("Bash", {"command": "python3 scripts/run_search.py"}, scripts),
                         "output: run_search.py")
        self.assertIsNone(st.classify("Bash", {"command": "python3 scripts/my_own.py"}, scripts))
        self.assertIsNone(st.classify("Read", {"file_path": "/s/notes.md"}, scripts))
        self.assertEqual(st.classify("Bash", {"command": "cd /s && cat references/podcast.md"}, scripts),
                         "references/podcast.md")
        self.assertEqual(st.classify("Bash", {"command": "S=/s; source env.sh; python3 scripts/run_search.py | tail -3"},
                                     scripts), "output: run_search.py")
        self.assertEqual(st.classify("Bash", {"command": "python3 scripts/run_search.py --help | head -80"}, scripts),
                         "help: run_search.py")

    def test_a_chained_command_is_not_credited_to_one_file(self):
        scripts = KNOWN
        # the two calls behind the 2026-12-08 correction on #35
        for cmd in ("tail -c 600 /tmp/setup.log; python3 scripts/session.py init --help | head -80; "
                    "grep -n '^#' references/podcast.md | head -120",
                    "python3 scripts/session.py status | tail -5; echo ---; "
                    "python3 scripts/run_search.py raw/*.raw",
                    "sed -n 1,40p references/podcast.md\nls -la /data"):
            self.assertEqual(st.classify("Bash", {"command": cmd}, KNOWN), st.CHAINED, cmd)
        # a here-document is one part, whatever its body holds
        self.assertEqual(st.classify("Bash", {"command": "python3 scripts/session.py log-command --file - <<'EOF'\n"
                                                         "a; b && c\nEOF"}, KNOWN), "output: session.py")
        self.assertIsNone(st.classify("Bash", {"command": "ls /data; cat notes.md"}, KNOWN))
        self.assertEqual(st.classify("Bash", {"command": "head -50 scripts/run_search.py"}, scripts),
                         "scripts/run_search.py")
        self.assertEqual(st.classify(
            "Read", {"file_path": "/c/ucdavis-proteomics-core-pipeline/latest/skills/x/references/podcast.md"},
            scripts), "references/podcast.md")

    def test_calibrate_recovers_the_ratio(self):
        # Between m2 and m3 the context grew by m2's own turn (60 tokens) and the Read result (100
        # tokens, 100 * CPT characters), and by 200 in all: 140 tokens per 100 * CPT characters.
        s = json.loads(json.dumps(self.s))
        s["other"] = [o for o in s["other"] if "own turns" in o["item"]]
        s["items"] = [i for i in s["items"] if i["item"] == "references/de-analysis.md"]
        (own,) = [o for o in s["other"] if o["at"] == 2]
        own["tokens"] = 60
        for it in s["items"] + s["other"]:
            it["tokens"] *= 20  # above calibrate's minimum size
        s["call_context"] = [c * 20 for c in s["call_context"]]
        ratio = st.calibrate([s])["SKILL.md or a reference"][1]
        self.assertAlmostEqual(ratio, CPT * 100 / 140, places=6)

    def test_static_lists_skill_md_and_references(self):
        out = io.StringIO()
        names = [r[0] for r in st.static(out=out)]
        self.assertIn("SKILL.md", names)
        self.assertTrue(any(n.startswith("references/") for n in names))


if __name__ == "__main__":
    unittest.main()
