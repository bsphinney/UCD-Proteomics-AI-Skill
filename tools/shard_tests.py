#!/usr/bin/env python3
"""Split the skill's test files into shards that CI runs in parallel, and run one shard.

Usage:
    python3 tools/shard_tests.py --of 6 --list 0     the test modules of shard 0 (one per line)
    python3 tools/shard_tests.py --of 6 --run 0      run shard 0 with unittest (exit 1 on failure)
    python3 tools/shard_tests.py --of 6 --check      assert the shards together hold every test file

The split is by test file and deterministic: files are sorted, then dealt out greedily, largest
first, to the lightest shard (a file's weight is its size, tripled for the modules listed in
tests/SLOW_MODULES.txt). It depends only on the files in the folder, so every CI job computes the
same split. A new test file lands in some shard by itself; nothing to register. Standard library
only.
"""
import argparse
import glob
import os
import subprocess
import sys

sys.dont_write_bytecode = True
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TESTS = os.path.join(REPO, "skill", "ucdavis-proteomics-core-pipeline", "tests")
SLOW_FACTOR = 3


def test_modules(tests=TESTS):
    """Every test module name (no .py) that unittest discover would load, sorted."""
    return sorted(os.path.basename(p)[:-3] for p in glob.glob(os.path.join(tests, "test*.py")))


def slow_modules(tests=TESTS):
    path = os.path.join(tests, "SLOW_MODULES.txt")
    if not os.path.isfile(path):
        return set()
    with open(path, encoding="utf-8") as fh:
        return {ln.strip() for ln in fh if ln.strip() and not ln.lstrip().startswith("#")}


def shards(n, tests=TESTS):
    """A list of n lists of module names: greedy by weight, ties broken by name."""
    slow = slow_modules(tests)

    def weight(m):
        w = os.path.getsize(os.path.join(tests, m + ".py"))
        return w * SLOW_FACTOR if m in slow else w

    out = [[] for _ in range(n)]
    load = [0] * n
    for m in sorted(test_modules(tests), key=lambda m: (-weight(m), m)):
        i = min(range(n), key=lambda k: (load[k], k))
        out[i].append(m)
        load[i] += weight(m)
    return [sorted(s) for s in out]


def check(n, tests=TESTS):
    """Raise AssertionError unless the shards hold every test module exactly once."""
    allm = test_modules(tests)
    parts = shards(n, tests)
    flat = [m for s in parts for m in s]
    assert sorted(flat) == allm, "shards differ from the test files: " + str(
        sorted(set(allm) ^ set(flat)))
    assert len(flat) == len(set(flat)), "a test file is in two shards"
    assert all(parts), "an empty shard: use fewer shards"
    return parts


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--of", type=int, required=True, help="number of shards")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--list", type=int, metavar="I")
    g.add_argument("--run", type=int, metavar="I")
    g.add_argument("--check", action="store_true")
    a = ap.parse_args()
    parts = check(a.of)
    if a.check:
        print(f"{sum(len(s) for s in parts)} test files in {a.of} shards: "
              + ", ".join(str(len(s)) for s in parts))
        return 0
    i = a.list if a.list is not None else a.run
    if not 0 <= i < a.of:
        sys.exit(f"shard index must be 0..{a.of - 1}")
    if a.list is not None:
        print("\n".join(parts[i]))
        return 0
    print(f"shard {i} of {a.of}: {len(parts[i])} test files", flush=True)
    # Run the shard as `unittest discover -s <tests>` runs the whole suite: from the repository
    # root, with the environment unchanged, the tests folder added to sys.path of this runner
    # process only. Setting PYTHONPATH instead leaks into every Python the tests start, and an
    # empty PYTHONPATH made it "<tests>:" -- a trailing empty entry, which Python reads as the
    # current folder, so test_notes' "imports nothing from its working folder" check failed.
    code = ("import sys, unittest; sys.path.insert(0, sys.argv[1]); "
            "unittest.main(module=None, argv=['unittest', '-v'] + sys.argv[2:])")
    return subprocess.call([sys.executable, "-c", code, TESTS] + parts[i], cwd=REPO)


if __name__ == "__main__":
    sys.exit(main())
