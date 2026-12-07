#!/usr/bin/env python3
"""Repeats in a search's file list are okay, but they are flagged (Brett, 2026-10-01) -- by every
route, with one rule and one wording (check_report_runs).

A staff HT plate (2026-10-01): STAN's manifest listed one run 4 times and another twice -- 100
lines for 96 files -- with every gate PASS. Fed to run_search.py, DIA-NN refused them as "inputs
share a run name ... Rename them", which does not apply to one file listed twice; Sage refused
them as sharing an mzML name; the other engines took them, so those runs would have counted 2-4
times in the experiment and the empirical library.

  * the same path listed more than once: searched ONCE, flagged on stderr and recorded with its
    count in search_provenance.json `repeated_paths`, which the analysis report shows;
  * different files sharing a run name (one name in two folders): flagged, and each searched
    under a run name of its own -- through a link in <out>/input_links/ named for the folder that
    tells it apart (plate1__s1.d; check_report_runs.unique_run_names), with the map in
    search_provenance.json `unique_run_names` (2.11, option B). Given as they are, an engine
    would merge them into one run. It stops, as before, only when no unique name can be made or
    the links cannot be;
  * a mix of both: both flags.

Every path here is synthetic, under a temporary folder.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")
sys.path.insert(0, SCRIPTS)
sys.path.insert(0, HERE)

import check_report_runs as crr  # noqa: E402
import make_analysis_html  # noqa: E402
import run_search  # noqa: E402
from job_env import job_env  # noqa: E402,F401  (every job script here runs under it)
from test_single_shot_sbatch import LIBFREE_CFG, HIGH, _Workspace  # noqa: E402
from test_sage_sbatch_conversion import _Harness  # noqa: E402
import test_sage_lfq_check as lfqfx  # noqa: E402


def twin_in(d, path, folder="rerun"):
    """The same file name in another folder: a rerun, or one name on two plates."""
    os.makedirs(os.path.join(d, folder), exist_ok=True)
    twin = os.path.join(d, folder, os.path.basename(path))
    if path.endswith(".d"):
        os.makedirs(twin, exist_ok=True)
    else:
        open(twin, "w").close()
    return twin


def label(path):
    """The folder label a file of a two-file group gets when its parent folders differ."""
    return os.path.basename(os.path.dirname(path))


class TheRule(unittest.TestCase):
    def test_one_file_once_in_first_seen_order_judged_on_the_resolved_path(self):
        with tempfile.TemporaryDirectory() as d:
            a, b = os.path.join(d, "a.d"), os.path.join(d, "b.d")
            os.makedirs(a)
            os.makedirs(b)
            link = os.path.join(d, "link_to_b.d")
            os.symlink(b, link)
            kept, repeats = crr.distinct_inputs([b, a, b + "/", link, os.path.join(d, ".", "a.d"), b])
            self.assertEqual(kept, [b, a])
            self.assertEqual(repeats, [
                {"path": b, "times": 4, "also_listed_as": sorted([b + "/", link])},
                {"path": a, "times": 2, "also_listed_as": [os.path.join(d, ".", "a.d")]}])

    def test_one_name_in_two_folders_both_kept(self):
        files = ["/plate1/s1.d", "/plate2/s1.d", "/plate1/s2.d"]
        self.assertEqual(crr.distinct_inputs(files)[0], files)
        self.assertEqual(crr.repeated_names(files),
                         [{"run_name": "s1", "paths": ["/plate1/s1.d", "/plate2/s1.d"]}])

    def test_a_mix_is_worded_both_ways(self):
        files = ["/plate1/s1.d", "/plate2/s1.d", "/plate1/s1.d", "/plate1/s2.d"]
        kept, paths = crr.distinct_inputs(files)
        names = crr.repeated_names(kept)
        self.assertEqual([(r["path"], r["times"]) for r in paths], [("/plate1/s1.d", 2)])
        self.assertEqual([r["run_name"] for r in names], ["s1"])
        text = crr.repeats_text(paths, names)
        self.assertEqual(text, [
            "1 input file(s) were listed more than once; each is searched once: /plate1/s1.d "
            "(listed 2 times)",
            "1 run name(s) are shared by different files, all kept: s1: /plate1/s1.d, /plate2/s1.d"])
        note = crr.repeats_note(paths, "x", names)
        self.assertEqual(note.count("[x] FLAG: "), 2)
        # with the names they are searched under
        self.assertEqual(
            crr.repeats_text((), names, crr.searched_run_names(kept)),
            ["1 run name(s) are shared by different files, all kept and each searched under a "
             "run name of its own: s1: /plate1/s1.d as plate1__s1, /plate2/s1.d as plate2__s1"])

    def test_the_report_check_counts_a_repeated_path_once(self):
        files = ["/x/s1.d", "/x/s2.d", "/x/s1.d"]
        ok, msg = crr.verify("report.parquet", files, parquet_runs=lambda _r: {"s1", "s2"})
        self.assertTrue(ok, msg)
        self.assertIn("all 2 runs", msg)


class TheNamingRule(unittest.TestCase):
    """check_report_runs.unique_run_names: <label>__<file name>, the label the fewest trailing
    folders that tell the group apart; only shared names change."""

    def names(self, files):
        renames, unnamed = crr.unique_run_names(files)
        self.assertEqual(unnamed, [])
        return renames

    def test_the_folder_that_differs_is_the_label(self):
        self.assertEqual(self.names(["/data/plate1/s1.d", "/data/plate2/s1.d", "/data/plate1/s2.d"]),
                         {"/data/plate1/s1.d": "plate1__s1.d", "/data/plate2/s1.d": "plate2__s1.d"})

    def test_runs_with_a_name_of_their_own_are_untouched(self):
        files = ["/data/plate1/s1.raw", "/data/plate2/s1.raw", "/data/plate1/s2.raw",
                 "/data/plate2/s3.mzML"]
        renames = self.names(files)
        self.assertEqual(sorted(renames), ["/data/plate1/s1.raw", "/data/plate2/s1.raw"])
        self.assertEqual(crr.searched_run_names(files),
                         {"/data/plate1/s1.raw": "plate1__s1", "/data/plate2/s1.raw": "plate2__s1"})
        self.assertEqual(crr.unique_run_names(["/a/s1.d", "/a/s2.d"]), ({}, []))

    def test_equal_parents_go_one_folder_further_up(self):
        self.assertEqual(self.names(["/data/A/mar25/x.raw", "/data/B/mar25/x.raw"]),
                         {"/data/A/mar25/x.raw": "A__mar25__x.raw",
                          "/data/B/mar25/x.raw": "B__mar25__x.raw"})

    def test_one_folder_two_formats_carry_the_extension(self):
        self.assertEqual(self.names(["/raw/s1.d", "/raw/s1.raw"]),
                         {"/raw/s1.d": "raw_d__s1.d", "/raw/s1.raw": "raw_raw__s1.raw"})

    def test_a_new_name_never_takes_another_inputs_run_name(self):
        renames = self.names(["/a/p/s1.d", "/b/p/s1.d", "/q/p__s1.d"])
        self.assertEqual(renames, {"/a/p/s1.d": "a__p__s1.d", "/b/p/s1.d": "b__p__s1.d"})

    def test_folder_names_are_made_safe_for_every_engine(self):
        renames = self.names(["/x/plate-1 (redo)/s1.d", "/x/plate--2/s1.d"])
        self.assertEqual(renames, {"/x/plate-1 (redo)/s1.d": "plate_1__redo___s1.d",
                                   "/x/plate--2/s1.d": "plate__2__s1.d"})
        self.assertFalse(any(crr.dashed(n) for n in renames.values()))

    def test_deterministic_whatever_the_order(self):
        files = ["/data/A/mar25/x.raw", "/data/B/mar25/x.raw", "/data/C/apr25/x.raw", "/z/y.raw"]
        self.assertEqual(self.names(files), self.names(list(reversed(files))))

    def test_folders_that_cannot_be_told_apart_are_left_unnamed(self):
        renames, unnamed = crr.unique_run_names(["/x/a b/s1.d", "/x/a_b/s1.d"])
        self.assertEqual(renames, {})
        self.assertEqual([r["run_name"] for r in unnamed], ["s1"])
        plan = crr.unique_names_plan(["/x/a b/s1.d", "/x/a_b/s1.d"], "/out")
        self.assertIn("do not tell them apart", plan["refused"])


class TheLinks(unittest.TestCase):
    def test_raw_mzml_and_d_inputs_get_links_under_unique_names(self):
        with tempfile.TemporaryDirectory() as d:
            d = os.path.realpath(d)
            files = []
            for plate in ("plate1", "plate2"):
                os.makedirs(os.path.join(d, plate, "s1.d"))
                for n in ("s2.raw", "s3.mzML"):
                    open(os.path.join(d, plate, n), "w").close()
                files += [os.path.join(d, plate, n) for n in ("s1.d", "s2.raw", "s3.mzML")]
            own = os.path.join(d, "plate1", "s4.raw")
            open(own, "w").close()
            files.append(own)
            out = os.path.join(d, "out")
            plan = crr.unique_names_plan(files, out)
            self.assertIsNone(plan["refused"])
            by = {r["original"]: r for r in plan["links"]}
            self.assertNotIn(own, by, "a run with a name of its own is not linked")
            self.assertEqual(len(by), 6)
            made = crr.make_name_links(plan["links"])
            for f, r in by.items():
                self.assertEqual(made[f], r["link"])
                self.assertEqual(os.path.dirname(r["link"]), os.path.join(out, "input_links"))
                self.assertEqual(os.path.basename(r["link"]),
                                 f"{label(f)}__{os.path.basename(f)}")
                self.assertTrue(os.path.islink(r["link"]))
                self.assertEqual(os.readlink(r["link"]), os.path.realpath(f))
                self.assertEqual(r["run_name"], crr.run_name(r["link"]))
                self.assertEqual(r["original_run_name"], crr.run_name(f))
            dlink = by[os.path.join(d, "plate2", "s1.d")]["link"]
            self.assertTrue(os.path.isdir(dlink), "a .d is a folder: the link is to the folder")
            self.assertEqual(crr.run_name(dlink), "plate2__s1")
            # again: the same links, nothing changed
            self.assertEqual(crr.make_name_links(plan["links"]), made)
            # a stale link is re-pointed; something that is not a link is never replaced
            first = plan["links"][0]
            os.unlink(first["link"])
            os.symlink(own, first["link"])
            crr.make_name_links(plan["links"])
            self.assertEqual(os.readlink(first["link"]), first["target"])
            os.unlink(first["link"])
            open(first["link"], "w").close()
            with self.assertRaises(ValueError):
                crr.make_name_links(plan["links"])

    def test_a_filesystem_that_takes_no_links_raises(self):
        with tempfile.TemporaryDirectory() as d:
            files = [twin_in(d, "s1.raw", "plate1"), twin_in(d, "s1.raw", "plate2")]
            plan = crr.unique_names_plan(files, os.path.join(d, "out"))
            with mock.patch("os.symlink", side_effect=PermissionError(1, "Operation not permitted")):
                with self.assertRaises(OSError):
                    crr.make_name_links(plan["links"])

    def test_link_target_dirs_names_where_each_link_points(self):
        with tempfile.TemporaryDirectory() as d:
            d = os.path.realpath(d)
            a, b = twin_in(d, "s1.mzML", "plate1"), twin_in(d, "s1.mzML", "plate2")
            plain = os.path.join(d, "plate1", "s2.mzML")
            open(plain, "w").close()
            plan = crr.unique_names_plan([a, b, plain], os.path.join(d, "out"))
            made = crr.make_name_links(plan["links"])
            self.assertEqual(crr.link_target_dirs([made[a], made[b], plain]),
                             [os.path.join(d, "plate1"), os.path.join(d, "plate2")])


class RunSearchDiann(unittest.TestCase):
    def prov(self, w):
        with open(os.path.join(w.out, "search_provenance.json")) as fh:
            return json.load(fh)

    def test_one_path_twice_is_searched_once_and_flagged(self):
        with tempfile.TemporaryDirectory() as d:
            w = _Workspace(d, n_runs=2)
            link = os.path.join(d, "alias_1.mzML")
            os.symlink(w.runs[1], link)
            w.runs = [w.runs[0], w.runs[1], w.runs[0], link]
            p = w.generate()
            self.assertNotIn("share a run name", p.stderr)
            self.assertIn(f"[run_search] FLAG: 2 input file(s) were listed more than once; each is "
                          f"searched once: {w.runs[0]} (listed 2 times)", p.stderr)
            self.assertIn(f"(listed 2 times, also as {link})", p.stderr)
            prov = self.prov(w)
            self.assertEqual(prov["n_files"], 2)
            self.assertEqual(prov["files"], [w.runs[0], w.runs[1]])
            self.assertEqual([(r["path"], r["times"]) for r in prov["repeated_paths"]],
                             [(w.runs[0], 2), (w.runs[1], 2)])
            self.assertEqual(prov["unique_run_names"], [])
            with open(w.search_job) as fh:
                self.assertEqual(fh.read().count(w.runs[0]), 1)

    def test_one_name_in_two_folders_is_searched_under_names_of_its_own(self):
        with tempfile.TemporaryDirectory() as d:
            d = os.path.realpath(d)
            w = _Workspace(d, n_runs=2)
            twin = twin_in(d, w.runs[0])
            w.runs = [w.runs[0], w.runs[1], twin]
            p = w.generate(*HIGH)
            mine, theirs = f"{label(w.runs[0])}__sample_0", "rerun__sample_0"
            self.assertIn(f"[run_search] FLAG: 1 run name(s) are shared by different files, all "
                          f"kept and each searched under a run name of its own: sample_0: "
                          f"{w.runs[0]} as {mine}, {twin} as {theirs}", p.stderr)
            self.assertNotIn("STOPPED", p.stderr)
            links = os.path.join(w.out, "input_links")
            # the map, in the record: the inputs as given, and the run name each was searched as
            prov = self.prov(w)
            self.assertEqual(prov["files"], w.runs)
            self.assertEqual(prov["repeated_names"],
                             [{"run_name": "sample_0", "paths": [w.runs[0], twin]}])
            self.assertEqual(
                [(r["original"], r["run_name"], r["original_run_name"], r["link"], r["target"])
                 for r in prov["unique_run_names"]],
                [(w.runs[0], mine, "sample_0", os.path.join(links, mine + ".mzML"), w.runs[0]),
                 (twin, theirs, "sample_0", os.path.join(links, theirs + ".mzML"), twin)])
            self.assertTrue(prov["unique_run_names_decision"])
            # DIA-NN is handed the links; the run whose name is its own keeps its path
            with open(w.search_job) as fh:
                job = fh.read()
            for name in (mine, theirs):
                self.assertTrue(os.path.islink(os.path.join(links, name + ".mzML")))
                self.assertIn(os.path.join(links, name + ".mzML"), job)
            self.assertIn(f"--f {w.runs[1]}", job)
            self.assertNotIn(f"--f {w.runs[0]}", job)
            self.assertNotIn(f"--f {twin}", job)
            # the report check reads the searched names: both runs present -> the job passes
            ok = w.run_job(w.search_job, FAKE_REPORT_RUNS=f"{mine},sample_1,{theirs}")
            self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
            self.assertIn("all 3", ok.stdout)
            # ...and one missing is named by its searched name
            bad = w.run_job(w.search_job, FAKE_REPORT_RUNS=f"{mine},sample_1")
            self.assertNotEqual(bad.returncode, 0)
            self.assertIn(theirs, bad.stdout + bad.stderr)

    def test_the_analysis_report_shows_the_map(self):
        with tempfile.TemporaryDirectory() as d:
            d = os.path.realpath(d)
            w = _Workspace(d, n_runs=2)
            twin = twin_in(d, w.runs[0])
            w.runs = [w.runs[0], w.runs[1], twin]
            w.generate(*HIGH)
            session = os.path.join(d, "session")
            os.makedirs(os.path.join(session, "output"))
            os.symlink(w.out, os.path.join(session, "output", "search"))
            note = make_analysis_html.search_inputs_note({}, session)
            self.assertEqual(note["kind"], "info")
            self.assertIn(f"{twin} as rerun__sample_0", note["text"])
            self.assertIn("each searched under a run name of its own", note["text"])

    def test_a_mix_flags_both_and_searches(self):
        with tempfile.TemporaryDirectory() as d:
            w = _Workspace(d, n_runs=2)
            twin = twin_in(d, w.runs[0])
            w.runs = [w.runs[0], w.runs[1], w.runs[1], twin]
            p = w.generate()
            self.assertEqual(p.stderr.count("[run_search] FLAG:"), 3)    # + the links' own flag
            self.assertIn(f"{w.runs[1]} (listed 2 times)", p.stderr)
            self.assertIn(f"{twin} as rerun__sample_0", p.stderr)
            self.assertEqual(self.prov(w)["n_files"], 3)

    def test_the_old_stop_fires_when_the_links_cannot_be_made(self):
        with tempfile.TemporaryDirectory() as d:
            w = _Workspace(d, n_runs=2)
            twin = twin_in(d, w.runs[0])
            w.runs = [w.runs[0], w.runs[1], twin]
            os.makedirs(w.out)
            open(os.path.join(w.out, "input_links"), "w").close()   # in the way: no links
            p = w.generate(check=False)
            self.assertNotEqual(p.returncode, 0)
            self.assertIn(f"STOPPED before searching: different input files share a run name -- "
                          f"sample_0: {w.runs[0]}, {twin}. They are kept in the file list and "
                          f"flagged (repeated_names)", p.stderr)
            self.assertIn("the links could not be made", p.stderr)
            self.assertIn("Nothing was submitted.", p.stderr)
            self.assertFalse(os.path.exists(w.lib_job))
            self.assertFalse(os.path.exists(w.search_job))

    def test_names_that_cannot_be_made_stop_before_anything_is_written(self):
        with tempfile.TemporaryDirectory() as d:
            w = _Workspace(d, n_runs=1)
            a, b = twin_in(d, w.runs[0], "a b"), twin_in(d, w.runs[0], "a_b")
            w.runs = [a, b]
            p = w.generate(check=False)
            self.assertNotEqual(p.returncode, 0)
            self.assertIn("STOPPED before searching", p.stderr)
            self.assertIn("do not tell them apart", p.stderr)
            self.assertFalse(os.path.exists(w.out), "nothing may be written")

    def test_diann_parallel_run_directly_follows_the_same_rule(self):
        with tempfile.TemporaryDirectory() as d:
            d = os.path.realpath(d)
            w = _Workspace(d, cfg_lines=LIBFREE_CFG + ["--window 7"], n_runs=3, ext=".d")
            out = os.path.join(d, "chain_out")
            argv = [sys.executable, os.path.join(SCRIPTS, "diann_parallel.py"), "--diann", w.diann,
                    "--fasta", w.fasta, "--out", out, "--cfg", w.cfg, "--raw"]
            p = subprocess.run(argv + w.runs + [w.runs[2]], capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertIn(f"[diann_parallel] FLAG: 1 input file(s) were listed more than once", p.stderr)
            with open(os.path.join(out, "file_list.txt")) as fh:
                self.assertEqual([ln.strip() for ln in fh if ln.strip()], w.runs)
            # one name in two folders (the 5-step chain: one .quant per array task, by run name)
            twin = os.path.join(d, "plate2", "sample_0.d")
            os.makedirs(twin)
            p = subprocess.run(argv + w.runs + [twin], capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertIn("each searched under a run name of its own", p.stderr)
            with open(os.path.join(out, "file_list.txt")) as fh:
                listed = [ln.strip() for ln in fh if ln.strip()]
            links = os.path.join(out, "input_links")
            self.assertEqual(listed, [os.path.join(links, f"{label(w.runs[0])}__sample_0.d"),
                                      w.runs[1], w.runs[2],
                                      os.path.join(links, "plate2__sample_0.d")])
            self.assertEqual(len({crr.run_name(f) for f in listed}), 4,
                             "two array tasks would write one .quant")
            self.assertTrue(all(os.path.exists(f) for f in listed), "a link that resolves")
            info = json.loads(p.stdout)
            self.assertEqual([r["original"] for r in info["unique_run_names"]], [w.runs[0], twin])

    def test_diann_parallel_keeps_the_stop_when_links_cannot_be_made(self):
        with tempfile.TemporaryDirectory() as d:
            w = _Workspace(d, cfg_lines=LIBFREE_CFG + ["--window 7"], n_runs=2, ext=".d")
            out = os.path.join(d, "chain_out")
            os.makedirs(out)
            open(os.path.join(out, "input_links"), "w").close()
            twin = twin_in(d, w.runs[0], "plate2")
            p = subprocess.run([sys.executable, os.path.join(SCRIPTS, "diann_parallel.py"),
                                "--diann", w.diann, "--fasta", w.fasta, "--out", out, "--cfg",
                                w.cfg, "--raw", *w.runs, twin], capture_output=True, text=True)
            self.assertNotEqual(p.returncode, 0)
            self.assertIn("[diann_parallel] STOPPED before searching", p.stderr)
            self.assertFalse(os.path.exists(os.path.join(out, "step4_finalpass.sbatch")))


class RunSearchFragPipe(unittest.TestCase):
    def test_fragpipe_holds_to_the_same_rule(self):
        with tempfile.TemporaryDirectory() as d:
            w = _Workspace(d, n_runs=2)
            twin = twin_in(d, w.runs[0])
            tools = os.path.join(d, "tools_fp.json")
            with open(tools, "w") as fh:
                json.dump({"fragpipe": os.path.join(d, "fake-fragpipe"),
                           "versions": {"fragpipe": "24.0"}}, fh)
            p = subprocess.run(
                [sys.executable, os.path.join(SCRIPTS, "run_search.py"), "--tools", tools,
                 "--bundle", w.bundle, "--engine", "fragpipe", "--params", w.cfg,
                 "--fasta", w.fasta, "--out", w.out, "--files", w.runs[0], twin,
                 "--threads", "4", "--sbatch", w.job], capture_output=True, text=True)
            # named apart (no stop), then refused for this fake install's own reasons
            self.assertIn(f"{twin} as rerun__sample_0", p.stderr)
            self.assertNotIn("STOPPED before searching", p.stderr)
            self.assertFalse(os.path.exists(w.out))

    def test_fragpipe_stages_each_under_its_own_name(self):
        with tempfile.TemporaryDirectory() as d:
            d = os.path.realpath(d)
            a, b = twin_in(d, "s1.mzML", "plate1"), twin_in(d, "s1.mzML", "plate2")
            plan = crr.unique_names_plan([a, b], os.path.join(d, "out"))
            made = crr.make_name_links(plan["links"])
            run_search.refuse_fragpipe_experiment_collisions([made[a], made[b]], True)
            rec = run_search.fragpipe_dda_stage([made[a], made[b]], os.path.join(d, "out"),
                                                os.path.join(d, "out", "x.fp-manifest"))
            self.assertEqual(sorted(rec["experiments"]), ["plate1__s1", "plate2__s1"])


class RunSearchSage(_Harness):
    def test_one_path_twice_is_converted_and_searched_once(self):
        once = os.path.join(self.d, "sage_once.sh")
        p = self.run_search("--sbatch", once, files=self.raws)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        twice = os.path.join(self.d, "sage_twice.sh")
        p = self.run_search("--sbatch", twice, files=[self.raws[0], self.raws[1], self.raws[0]])
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertNotIn("share a Sage run name", p.stderr)
        self.assertIn(f"FLAG: 1 input file(s) were listed more than once; each is searched once: "
                      f"{self.raws[0]} (listed 2 times)", p.stderr)
        with open(once) as a, open(twice) as b:
            self.assertEqual(b.read().count(self.raws[0]), a.read().count(self.raws[0]))
        with open(os.path.join(self.out, "search_provenance.json")) as fh:
            prov = json.load(fh)
        self.assertEqual(prov["n_files"], 2)
        self.assertEqual(prov["repeated_paths"][0], {"path": self.raws[0], "times": 2,
                                                      "also_listed_as": []})

    def test_one_name_in_two_folders_is_converted_and_searched_apart(self):
        twin = twin_in(self.d, self.raws[0])
        job = os.path.join(self.d, "sage_job.sh")
        p = self.run_search("--sbatch", job, files=[self.raws[0], self.raws[1], twin])
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.calls(), [], "nothing is converted before the job")
        links = os.path.join(self.out, "input_links")
        with open(job) as fh:
            text = fh.read()
        for name in ("raw__HeLa_1", "rerun__HeLa_1"):
            self.assertIn(f"-i={os.path.join(links, name + '.raw')}", text)
            self.assertIn(os.path.join(self.out, "mzml", name + ".mzML"), text)
        self.assertIn(f"-i={self.raws[1]}", text, "a run with a name of its own keeps its path")
        r = subprocess.run(["bash", job], capture_output=True, text=True, timeout=180,
                           env=self.env(), cwd=self.d)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        sage = [c for c in self.calls() if c["tool"] == "sage"][0]
        self.assertEqual(sage["missing"], [])
        self.assertEqual(sorted(os.path.basename(f) for f in sage["argv"] if f.endswith(".mzML")),
                         ["HeLa_2.mzML", "raw__HeLa_1.mzML", "rerun__HeLa_1.mzML"])

    @unittest.skipUnless(lfqfx.HAVE_ARROW, "pyarrow is needed to write the Sage fixtures")
    def test_inline_the_report_names_each_run_apart(self):
        twin = twin_in(self.d, self.raws[0])
        p = self.run_search("--allow-inline", files=[self.raws[0], self.raws[1], twin],
                            env=self.env(FAKE_SAGE_OFFSET="0.6", FAKE_SAGE_PEAKS="350"))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        import pyarrow.parquet as pq
        runs = set(pq.read_table(os.path.join(self.out, "report.parquet"),
                                 columns=["Run"]).column("Run").to_pylist())
        self.assertEqual(runs, {"raw__HeLa_1", "HeLa_2", "rerun__HeLa_1"})

    def test_a_dotd_pair_is_converted_in_the_container_with_link_and_target_bound(self):
        d1 = os.path.join(self.d, "plate1", "S1.d")
        d2 = os.path.join(self.d, "plate2", "S1.d")
        for x in (d1, d2):
            os.makedirs(x)
        sif = os.path.join(self.d, "pwiz.sif")
        open(sif, "w").close()
        job = os.path.join(self.d, "sage_job.sh")
        p = self.run_search("--sbatch", job, "--pwiz-sif", sif, files=[d1, d2])
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        with open(job) as fh:
            text = fh.read()
        links = os.path.join(self.out, "input_links")
        for folder in (links, os.path.dirname(d1), os.path.dirname(d2)):
            self.assertIn(f"--bind {folder}:{folder}:ro", text)
        for name in ("plate1__S1", "plate2__S1"):
            self.assertIn(os.path.join(links, name + ".d"), text)
            self.assertIn(os.path.join(self.out, "mzml", name + ".mzML"), text)


class RadiantBinds(unittest.TestCase):
    def test_the_array_binds_the_link_folder_and_each_target(self):
        with tempfile.TemporaryDirectory() as d:
            d = os.path.realpath(d)
            a, b = twin_in(d, "s1.mzML", "plate1"), twin_in(d, "s1.mzML", "plate2")
            own = os.path.join(d, "plate1", "s2.mzML")
            open(own, "w").close()
            listing = os.path.join(d, "files.txt")
            with open(listing, "w") as fh:
                fh.write("\n".join([a, b, own]) + "\n")
            for n in ("search.fasta", "lib.tsv", "c.radiantConfig"):
                open(os.path.join(d, n), "w").close()
            out = os.path.join(d, "out")
            p = subprocess.run(
                [sys.executable, os.path.join(SCRIPTS, "radiant_parallel.py"), "--runtime",
                 "apptainer", "--image", os.path.join(d, "radiant.sif"), "--raw-list", listing,
                 "--fasta", os.path.join(d, "search.fasta"), "--library",
                 os.path.join(d, "lib.tsv"), "--config", os.path.join(d, "c.radiantConfig"),
                 "--out", out, "--partition", "high", "--account", "x"],
                capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertIn("each searched under a run name of its own", p.stderr)
            with open(os.path.join(out, "radiant_parallel", "step2_search.sbatch")) as fh:
                job = fh.read()
            links = os.path.join(out, "input_links")
            self.assertRegex(job, rf"--bind {links}:/mnt/in\d+")
            for target in (os.path.join(d, "plate1"), os.path.join(d, "plate2")):
                self.assertIn(f"--bind {target}:{target}", job)
            with open(os.path.join(out, "radiant_parallel", "file_list_container.txt")) as fh:
                names = sorted(os.path.basename(x.strip()) for x in fh if x.strip())
            self.assertEqual(names, ["plate1__s1.mzML", "plate2__s1.mzML", "s2.mzML"])


    def test_the_single_job_binds_the_link_folder_and_each_target(self):
        with tempfile.TemporaryDirectory() as d:
            d = os.path.realpath(d)
            a, b = twin_in(d, "s1.mzML", "plate1"), twin_in(d, "s1.mzML", "plate2")
            for n in ("search.fasta", "lib.tsv", "c.radiantConfig"):
                open(os.path.join(d, n), "w").close()
            out = os.path.join(d, "out")
            made = crr.make_name_links(crr.unique_names_plan([a, b], out)["links"])
            tools = {"radiant": "apptainer exec", "radiant_runtime": "apptainer",
                     "radiant_image": os.path.join(d, "radiant.sif")}
            job = os.path.join(d, "radiant_job.sh")
            run_search.run_radiant(tools, os.path.join(d, "c.radiantConfig"), [made[a], made[b]],
                                   os.path.join(d, "search.fasta"), out, 4, job,
                                   library=os.path.join(d, "lib.tsv"),
                                   queue={"partition": "high", "account": "x"})
            with open(job) as fh:
                text = fh.read()
            self.assertRegex(text, rf"--bind {os.path.join(out, 'input_links')}:/mnt/in\d+")
            for target in (os.path.join(d, "plate1"), os.path.join(d, "plate2")):
                self.assertIn(f"--bind {target}:{target}", text)
            self.assertRegex(text, r"/mnt/in\d+/plate1__s1\.mzML /mnt/in\d+/plate2__s1\.mzML")


class LaterStepsFindTheRunsSearched(unittest.TestCase):
    def test_skyline_imports_the_link_the_engine_read(self):
        import skyline_peaks
        prov = {"files": ["/p1/s1.d", "/p2/s1.d", "/p1/s2.d", "/x--y/s3.d"],
                "unique_run_names": [
                    {"original": "/p1/s1.d", "link": "/o/input_links/p1__s1.d"},
                    {"original": "/p2/s1.d", "link": "/o/input_links/p2__s1.d"}],
                "input_links": [{"original": "/x--y/s3.d", "link": "/o/input_links/s3.d"}]}
        self.assertEqual(skyline_peaks.raw_files_of(prov, None),
                         ["/o/input_links/p1__s1.d", "/o/input_links/p2__s1.d", "/p1/s2.d",
                          "/o/input_links/s3.d"])


class TheReportSaysSo(unittest.TestCase):
    def test_the_analysis_report_shows_the_flag(self):
        with tempfile.TemporaryDirectory() as session:
            search = os.path.join(session, "output", "search")
            os.makedirs(search)
            rec = {"engine": "diann", "repeated_paths": [{"path": "/x/s1.d", "times": 4,
                                                          "also_listed_as": []}]}
            with open(os.path.join(search, "search_provenance.json"), "w") as fh:
                json.dump(rec, fh)
            note = make_analysis_html.search_inputs_note({}, session)
            self.assertEqual(note["kind"], "info")
            self.assertEqual(note["text"], "1 input file(s) were listed more than once; each is "
                                           "searched once: /x/s1.d (listed 4 times).")
            with open(os.path.join(search, "search_provenance.json"), "w") as fh:
                json.dump({"engine": "diann", "repeated_paths": []}, fh)
            self.assertIsNone(make_analysis_html.search_inputs_note({}, session))

    def test_a_shared_name_without_its_own_run_name_on_the_record_is_a_warning(self):
        with tempfile.TemporaryDirectory() as session:
            search = os.path.join(session, "output", "search")
            os.makedirs(search)
            with open(os.path.join(search, "search_provenance.json"), "w") as fh:
                json.dump({"engine": "diann", "repeated_names": [
                    {"run_name": "s1", "paths": ["/p1/s1.d", "/p2/s1.d"]}]}, fh)
            note = make_analysis_html.search_inputs_note({}, session)
            self.assertEqual(note["kind"], "warning")


class ConditionsUseTheSearchedNames(unittest.TestCase):
    def test_validate_points_a_file_name_at_the_searched_names(self):
        with tempfile.TemporaryDirectory() as d:
            report = os.path.join(d, "report.tsv")
            with open(report, "w") as fh:
                fh.write("Run\tProtein.Group\n")
                for r in ("plate1__s1", "plate2__s1", "s2", "s3"):
                    fh.write(f"{r}\tP1\n")
            meta = os.path.join(d, "conditions.csv")
            with open(meta, "w") as fh:
                fh.write("File.Name,Group\ns1,a\ns2,a\ns3,b\nplate2__s1,b\n")
            p = subprocess.run([sys.executable, os.path.join(SCRIPTS, "collect_conditions.py"),
                                "--validate", meta, "--against", report],
                               capture_output=True, text=True)
            self.assertNotEqual(p.returncode, 0)
            self.assertIn("s1 -> plate1__s1, plate2__s1", p.stdout + p.stderr)


if __name__ == "__main__":
    unittest.main()
