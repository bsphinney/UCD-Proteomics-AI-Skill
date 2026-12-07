"""Tests for tools/shard_tests.py: the CI shards must cover every test file, once."""
import os
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import shard_tests  # noqa: E402

N = 6  # keep in step with the matrix in .github/workflows/skill-checks.yml


class ShardTests(unittest.TestCase):
    def test_union_of_shards_is_every_test_file(self):
        parts = shard_tests.check(N)
        self.assertEqual(sorted(m for s in parts for m in s), shard_tests.test_modules())
        self.assertGreater(len(shard_tests.test_modules()), 100)

    def test_workflow_matrix_matches_N(self):
        wf = os.path.join(shard_tests.REPO, ".github", "workflows", "skill-checks.yml")
        with open(wf, encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn(f"--of {N}", text)
        self.assertIn("shard: [" + ", ".join(str(i) for i in range(N)) + "]", text)

    def test_deterministic(self):
        self.assertEqual(shard_tests.shards(N), shard_tests.shards(N))

    def test_balanced_and_no_duplicates_on_synthetic_folder(self):
        with tempfile.TemporaryDirectory() as d:
            for i in range(20):
                with open(os.path.join(d, f"test_m{i:02d}.py"), "w") as fh:
                    fh.write("x = 1\n" * (i + 1) * 10)
            with open(os.path.join(d, "helper.py"), "w") as fh:
                fh.write("y = 2\n")
            parts = shard_tests.check(4, d)
            self.assertEqual(sum(len(s) for s in parts), 20)
            sizes = [sum(os.path.getsize(os.path.join(d, m + ".py")) for m in s) for s in parts]
            self.assertLess(max(sizes) - min(sizes), 200)

    def test_check_catches_an_empty_shard(self):
        with tempfile.TemporaryDirectory() as d:
            open(os.path.join(d, "test_a.py"), "w").close()
            with self.assertRaises(AssertionError):
                shard_tests.check(2, d)


if __name__ == "__main__":
    unittest.main()
