#!/usr/bin/env python3
"""run_search.py --engine spectronaut: the job it writes, what it refuses, the record it keeps, and that nothing picks it unasked.

Brett, 2026-12-18: "I want the skill to search with spectronaut as an option". The skill already
READ Spectronaut's report (spectronaut_report.py); this runs the search too, on the Core's install
only, the way the HIVE job tested in December 2026 ran it (spectronaut_search.py): a job step held
to 32 CPUs, --preventOverthreading, a wait while another search holds the install, then the report
converted and every run checked. Spectronaut runs only when asked for and only on DIA data.

Fakes only: a made-up install in a temp folder (SPECTRONAUT_ROOT / tools.json), stub srun, .NET and
sleep; nothing touches /quobyte, nothing is submitted.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")
sys.path.insert(0, SCRIPTS)
sys.path.insert(0, HERE)

import engine_choice  # noqa: E402
import spectronaut_search as sn  # noqa: E402
from job_env import job_env  # noqa: E402

PY = sys.executable
FORBIDDEN = re.compile(r"licen[cs]", re.IGNORECASE)     # never in a delivered record (Ruling 107.1)


def _write(path, text, mode=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write(text)
    if mode:
        os.chmod(path, mode)
    return path


def fake_install(root, version=sn.VERSION):
    """A made-up install laid out like the Core's: the DLL, an executable .NET, the settings folder."""
    inst = sn.install(root, version)
    _write(inst["dll"], "not a real DLL\n")
    _write(inst["dotnet"], "#!/bin/sh\nexit 0\n", 0o755)
    os.makedirs(inst["config_home"], exist_ok=True)
    return inst


def tools_json(d, root, version=sn.VERSION):
    inst = sn.install(root, version)
    return _write(os.path.join(d, "tools.json"), json.dumps({
        "spectronaut": sn.command(inst), "spectronaut_install": {"root": root, "version": version},
        "versions": {"spectronaut": version}, "notes": []}))


def bundle_json(d, acquisition="DIA", engine="spectronaut"):
    b = {"engine": {"name": engine, "version": sn.VERSION if engine == "spectronaut" else "2.7.0"}}
    if acquisition:
        b["acquisition"] = acquisition
    return _write(os.path.join(d, "bundle.json"), json.dumps(b))


def runs(d, names=("S-01.a", "S-02.a", "S-03.a")):
    out = []
    for n in names:
        p = os.path.join(d, "raw", n + ".d")
        os.makedirs(p, exist_ok=True)
        out.append(p)
    return out


def run_search(d, tools, bundle, files, *extra, params=sn.PARAMS_FACTORY, sbatch=True, env=None):
    fasta = _write(os.path.join(d, "db.fasta"), ">sp|P00001|X_HUMAN Protein X OS=Homo sapiens "
                                                "GN=G1\nPEPTIDEK\n")
    env = env or job_env(d, PATH=os.pathsep.join([os.path.dirname(PY), "/usr/bin", "/bin"]),
                         HPCCF_SLURM_BIN=os.path.join(d, "no_slurm"),
                         UCD_HPC_CLUSTER_CONF=os.path.join(d, "no_cluster_file"))
    job = os.path.join(d, "sn_job.sh")
    cmd = [PY, os.path.join(SCRIPTS, "run_search.py"), "--tools", tools, "--bundle", bundle,
           "--params", params, "--fasta", fasta, "--out", os.path.join(d, "out"),
           "--files", *files, "--engine", "spectronaut", "--no-record",
           "--account", "publicgrp", "--partition", "low", *extra]
    if sbatch:
        cmd += ["--sbatch", job]
    p = subprocess.run(cmd, capture_output=True, text=True, env=env, cwd=d, timeout=240)
    return p, job, os.path.join(d, "out")


class Generated(unittest.TestCase):
    """The job script and the record of a search generated on a fake install."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        d = cls.d = cls._tmp.name
        cls.root = os.path.join(d, "spectronaut")
        fake_install(cls.root)
        cls.files = runs(d)
        cls.p, cls.job, cls.out = run_search(d, tools_json(d, cls.root), bundle_json(d), cls.files)
        assert cls.p.returncode == 0, cls.p.stdout + cls.p.stderr
        with open(cls.job) as fh:
            cls.script = fh.read()
        with open(os.path.join(cls.out, "search_provenance.json")) as fh:
            cls.prov = json.load(fh)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_the_script_parses(self):
        r = subprocess.run(["bash", "-n", self.job], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_explicit_slurm_settings_and_no_exclusive(self):
        s = self.script
        for line in ("#SBATCH --account=publicgrp", "#SBATCH --partition=low",
                     "#SBATCH --time=14:00:00", "#SBATCH --mem=128G",
                     "#SBATCH --cpus-per-task=32"):
            self.assertIn(line, s)
        self.assertRegex(s, r'#SBATCH --output=".*_%j\.log"')
        self.assertNotIn("--exclusive", s)

    def test_spectronaut_runs_in_a_job_step_held_to_32_cores(self):
        step = "srun --exact --nodes=1 --ntasks=1 --cpus-per-task=32 --cpu-bind=cores"
        self.assertIn(f'{step} "$_SN_DOTNET" "$_SN_DLL" "$@"', self.script)
        # the step's reach is checked before the search starts
        self.assertIn(f'_sn_cores=$({step} "$_py" -c', self.script)
        self.assertIn('[ "$_sn_cores" = 32 ] ||', self.script)

    def test_the_search_command_is_directdia_with_the_tested_flags(self):
        m = re.search(r"^_sn_seat search (.*)$", self.script, re.M)
        self.assertTrue(m, self.script)
        line = m.group(1)
        self.assertIn("--setXICExportDirectory", line.split(" direct ")[0])
        self.assertIn(" direct -n out -o ", line)
        for f in self.files:
            self.assertIn(f"-r {f}", line)
        for flag in ("-fasta ", '-setTemp "${TMPDIR:-/tmp}"', "--terminateAfterError",
                     "--preventOverthreading"):
            self.assertIn(flag, line)
        self.assertIn('"$_SN_DLL" --noXICDump', self.script)
        self.assertIn("export DOTNET_ROOT=", self.script)
        self.assertIn("DOTNET_CLI_TELEMETRY_OPTOUT=1", self.script)
        self.assertIn(f"XDG_CONFIG_HOME={sn.install(self.root)['config_home']}", self.script)

    def test_a_taken_install_is_waited_for_and_tried_again(self):
        self.assertIn(f"for try in $(seq 1 {sn.SEAT_TRIES}); do", self.script)
        self.assertIn(f"grep -qE '{sn.SEAT_TAKEN}'", self.script)
        self.assertIn(f"sleep {sn.SEAT_WAIT_S}; continue", self.script)
        self.assertEqual((sn.SEAT_TRIES, sn.SEAT_WAIT_S), (12, 180))

    def test_the_job_converts_the_report_and_checks_every_run(self):
        s = self.script
        self.assertIn("spectronaut_report.py --report", s)
        self.assertIn(f"--out {os.path.join(self.out, 'report.parquet')}", s)
        self.assertIn(f"--summary {os.path.join(self.out, sn.CONVERSION)}", s)
        self.assertIn("check_report_runs.py --report", s)
        listing = os.path.join(self.out, sn.RUNS_LIST)
        self.assertIn(f"--files-list {listing}", s)
        with open(listing) as fh:
            self.assertEqual([ln.strip() for ln in fh], self.files)
        # conversion after the search, the run check after the conversion
        self.assertLess(s.index("_sn_seat search"), s.index("spectronaut_report.py"))
        self.assertLess(s.index("spectronaut_report.py"), s.index("check_report_runs.py"))

    def test_the_record_names_spectronaut_its_pinned_version_and_how_it_ran(self):
        p = self.prov
        self.assertEqual(p["engine"], "spectronaut")
        self.assertEqual(p["version"], sn.VERSION)
        ev = p["engine_version"]
        self.assertEqual((ev["value"], ev["tools_json"], ev["manifest_pin"], ev["mismatch"]),
                         (sn.VERSION, sn.VERSION, sn.VERSION, False))
        self.assertEqual(p["params_file"], sn.PARAMS_FACTORY)
        self.assertEqual(p["threads"], sn.CPUS)
        self.assertEqual((p["job_mem"], p["job_time"]), ("128G (default)", "14h (default)"))
        rec = p["spectronaut"]
        self.assertEqual((rec["version"], rec["workflow"], rec["settings"]),
                         (sn.VERSION, "directDIA", "BGS Factory Settings"))
        self.assertEqual(rec["flags"], ["--terminateAfterError", "--preventOverthreading"])
        self.assertEqual(rec["job_step"]["cpus"], 32)
        self.assertEqual(rec["n_runs"], 3)
        self.assertEqual(p["result"]["engine"], "spectronaut")
        self.assertEqual(p["cpu_hours_reserved"], 32 * 14)

    def test_the_record_names_no_licence(self):
        with open(os.path.join(self.out, "search_provenance.json")) as fh:
            self.assertIsNone(FORBIDDEN.search(fh.read()))

    def test_threads_other_than_32_are_said_and_not_used(self):
        self.assertIn("a Spectronaut job takes 32 CPUs", self.p.stderr)


class Refused(unittest.TestCase):
    """Every case it cannot run is refused before anything is written or submitted."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.d = self._tmp.name
        self.root = os.path.join(self.d, "spectronaut")

    def tearDown(self):
        self._tmp.cleanup()

    def refused(self, p, job, out, words):
        self.assertNotEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("REFUSED -- nothing was written or submitted", p.stderr)
        for w in words:
            self.assertIn(w, p.stderr)
        self.assertFalse(os.path.exists(job))
        self.assertFalse(os.path.exists(os.path.join(out, "search_provenance.json")))

    def test_dda_is_refused(self):
        fake_install(self.root)
        p, job, out = run_search(self.d, tools_json(self.d, self.root),
                                 bundle_json(self.d, "DDA"), runs(self.d))
        self.refused(p, job, out, ["DIA data only", "acquisition is DDA"])

    def test_a_bundle_with_no_acquisition_is_refused(self):
        fake_install(self.root)
        p, job, out = run_search(self.d, tools_json(self.d, self.root),
                                 bundle_json(self.d, None), runs(self.d))
        self.refused(p, job, out, ["DIA data only", "names no acquisition"])

    def test_a_missing_install_is_refused_naming_what_is_missing(self):
        os.makedirs(self.root)                  # the folder is there; nothing in it
        p, job, out = run_search(self.d, tools_json(self.d, self.root), bundle_json(self.d),
                                 runs(self.d))
        self.refused(p, job, out, ["Spectronaut cannot run here", "SpectronautCMD.dll",
                                   sn.install(self.root)["dll"], "dotnet"])
        self.assertIsNone(FORBIDDEN.search(p.stderr))

    def test_a_tools_json_without_spectronaut_is_refused(self):
        tools = _write(os.path.join(self.d, "tools.json"), json.dumps({"diann": "/bin/true"}))
        p, job, out = run_search(self.d, tools, bundle_json(self.d), runs(self.d))
        self.refused(p, job, out, ["tools.json names no Spectronaut install",
                                   "PIN_ENGINE=spectronaut"])

    def test_without_sbatch_it_is_refused(self):
        fake_install(self.root)
        p, job, out = run_search(self.d, tools_json(self.d, self.root), bundle_json(self.d),
                                 runs(self.d), sbatch=False)
        self.refused(p, job, out, ["only as a SLURM job", "--sbatch"])

    def test_settings_other_than_the_factory_ones_are_refused(self):
        fake_install(self.root)
        cfg = _write(os.path.join(self.d, "diann.cfg"), "--qvalue 0.01\n")
        p, job, out = run_search(self.d, tools_json(self.d, self.root), bundle_json(self.d),
                                 runs(self.d), params=cfg)
        self.refused(p, job, out, ["factory settings", "--params factory"])


class NeverChosenUnasked(unittest.TestCase):
    """engine_choice: Spectronaut is in no route, so it is never a default or a fallback."""

    def test_no_route_names_it(self):
        for row in list(engine_choice.ROUTES.values()) + list(
                engine_choice.NONSPECIFIC_ROUTES.values()):
            self.assertNotIn("spectronaut", row)

    def test_no_default_or_fallback_is_spectronaut(self):
        # every engine unavailable but the route's last: the fallbacks are taken, never Spectronaut
        none_here = {"engines": {e: {"available": False, "note": "not here"}
                                 for e in ("diann", "fragpipe", "radiant")},
                     "os": "linux", "arch": "x86_64"}
        for (acq, fam) in engine_choice.ROUTES:
            for enzyme in (None, "none"):
                for env, ft in ((None, None), (none_here, {"licensed": False, "why": "x"})):
                    try:
                        sel, _ = engine_choice.choose(acq, fam, env=env, fp_tools=ft,
                                                      enzyme=enzyme)
                    except engine_choice.Refused:
                        continue
                    self.assertNotEqual(sel["engine"], "spectronaut", (acq, fam, enzyme, env))

    def test_asked_for_on_dia_it_is_honoured_and_said(self):
        sel, _ = engine_choice.choose("DIA", "timstof", "spectronaut")
        self.assertEqual((sel["engine"], sel["how"]), ("spectronaut", "requested"))
        self.assertEqual(sel["sentence"], "Spectronaut was chosen for this analysis instead of "
                                          "DIA-NN, the pipeline's default search engine for "
                                          "timsTOF dia-PASEF data.")

    def test_asked_for_on_dda_it_is_refused(self):
        with self.assertRaises(engine_choice.Refused) as c:
            engine_choice.choose("DDA", "orbitrap", "spectronaut")
        self.assertIn("DIA data only", str(c.exception))

    def test_run_search_without_engine_never_picks_it(self):
        import run_search

        class A:
            engine = None
        for acq in ("DIA", "DDA"):
            for cls in ("timstof", "orbitrap_astral", "orbitrap_exploris", None):
                b = {"acquisition": acq, "instrument_class": cls}
                self.assertNotEqual(run_search.pick_engine(A(), b, {}), "spectronaut")


class StepFour(unittest.TestCase):
    """resolve_defaults.py --engine spectronaut: pinned, no parameters estimated, DIA only."""

    def resolve(self, d, *args):
        return subprocess.run([PY, os.path.join(SCRIPTS, "resolve_defaults.py"),
                               "--instrument", "timsTOF HT", "--dest", os.path.join(d, "wf"),
                               *args], capture_output=True, text=True, timeout=120)

    def test_dia_manifest_pins_it_and_estimates_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            r = self.resolve(d, "--acquisition", "DIA", "--engine", "spectronaut")
            self.assertEqual(r.returncode, 0, r.stderr)
            with open(os.path.join(d, "wf", "workflow.manifest.json")) as fh:
                m = json.load(fh)
        self.assertEqual(m["engine"]["name"], "spectronaut")
        self.assertEqual(m["engine"]["version"], sn.VERSION)
        self.assertFalse(m["search"]["estimate_params"])
        self.assertIsNone(m["search"]["params_file"])
        self.assertIsNone(m["search"]["ms1_ppm"])
        self.assertIn("factory settings", m["search"]["ppm_source"])
        self.assertEqual(m["de"]["method"], "dpc")

    def test_dda_is_refused_at_step_four(self):
        with tempfile.TemporaryDirectory() as d:
            r = self.resolve(d, "--acquisition", "DDA", "--engine", "spectronaut")
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("DIA data only", r.stderr)
            self.assertFalse(os.path.exists(os.path.join(d, "wf", "workflow.manifest.json")))

    def test_without_engine_the_default_is_unchanged(self):
        with tempfile.TemporaryDirectory() as d:
            r = self.resolve(d, "--acquisition", "DIA")
            self.assertEqual(r.returncode, 0, r.stderr)
            with open(os.path.join(d, "wf", "workflow.manifest.json")) as fh:
                self.assertEqual(json.load(fh)["engine"]["name"], "diann")


class Citation(unittest.TestCase):
    def test_one_citation_text(self):
        import run_search
        import spectronaut_report
        self.assertEqual(run_search.CITE["spectronaut"], spectronaut_report.CITATION)
        self.assertIn("10.1074/mcp.M114.044305", run_search.CITE["spectronaut"])


def _has_bash():
    return shutil.which("bash") is not None


def _have_pyarrow():
    try:
        import pyarrow  # noqa: F401
        return True
    except ImportError:
        return False


# srun: drop its options, answer the core check with 32, run the rest. dotnet: the first search
# finds the install taken (Spectronaut's message), the second writes a results folder with the
# report and its settings record; --noXICDump is logged. sleep: no waiting in a test.
FAKE_SRUN = """#!/bin/bash
while [ "${1#--}" != "$1" ]; do shift; done
if [ "$2" = "-c" ]; then echo 32; exit 0; fi
exec "$@"
"""
FAKE_DOTNET = """#!/bin/bash
shift   # the DLL
echo "$*" >> "$SN_CALLS"
case " $* " in
  *" --noXICDump "*) exit 0 ;;
esac
if [ ! -f "$SN_STATE/taken_once" ]; then
  touch "$SN_STATE/taken_once"
  echo "ERROR: Could not acquire a session: the session token is in use"; exit 1
fi
out=""; while [ $# -gt 0 ]; do [ "$1" = -o ] && out="$2"; shift; done
dir="$out/20261218_120000_out"; mkdir -p "$dir"
cp "$SN_REPORT" "$dir/out_Report_BGS Factory Report (Normal).tsv"
cp "$SN_SETUP" "$dir/out_ExperimentSetupOverview_BGS Factory Settings.txt"
echo "done"
"""


@unittest.skipUnless(_has_bash() and _have_pyarrow(), "needs bash and pyarrow")
class JobRuns(unittest.TestCase):
    """The generated job, run with stub srun/.NET: it waits for the install, then converts."""

    def run_job(self, names):
        import spectronaut_fixture as snf
        d = self.d
        root = os.path.join(d, "spectronaut")
        fake_install(root)
        _write(sn.install(root)["dotnet"], FAKE_DOTNET, 0o755)
        b = os.path.join(d, "stubs")
        _write(os.path.join(b, "srun"), FAKE_SRUN, 0o755)
        _write(os.path.join(b, "sleep"), "#!/bin/sh\nexec /bin/sleep 0.05\n", 0o755)
        files = runs(d, names)
        p, job, out = run_search(d, tools_json(d, root), bundle_json(d), files)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        report = os.path.join(d, "sn_report.tsv")
        snf.write_report(report)
        setup = _write(os.path.join(d, "setup.txt"), snf.SETUP)
        os.makedirs(os.path.join(d, "state"))
        env = job_env(d, PATH=os.pathsep.join([b, os.path.dirname(PY), "/usr/bin", "/bin"]),
                      SN_CALLS=os.path.join(d, "calls.txt"), SN_STATE=os.path.join(d, "state"),
                      SN_REPORT=report, SN_SETUP=setup, TMPDIR=d,
                      PROTEOMICS_PIPELINE_HOME=os.path.join(d, "no_env"))
        r = subprocess.run(["bash", job], capture_output=True, text=True, env=env, timeout=240)
        return r, out

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.d = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def test_it_waits_for_the_install_then_converts_and_checks_the_runs(self):
        import spectronaut_fixture as snf
        r, out = self.run_job(snf.RUNS)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("another search holds the install; trying again", r.stdout)
        self.assertTrue(os.path.isfile(os.path.join(out, "spectronaut_search_try1.log")))
        self.assertTrue(os.path.isfile(os.path.join(out, "spectronaut_search_try2.log")))
        with open(os.path.join(self.d, "calls.txt")) as fh:
            calls = fh.read().splitlines()
        self.assertEqual(len(calls), 3)                          # taken, searched, --noXICDump
        self.assertIn("--preventOverthreading", calls[1])
        self.assertEqual(calls[2], "--noXICDump")
        self.assertIn("OK: report holds all 9 runs", r.stdout + r.stderr)
        import pyarrow.parquet as pq
        meta = pq.read_schema(os.path.join(out, "report.parquet")).metadata
        self.assertEqual(meta[b"delimp.quantity.engine"], b"spectronaut")
        with open(os.path.join(out, sn.CONVERSION)) as fh:
            self.assertEqual(json.load(fh)["runs"], 9)

    def test_a_run_missing_from_the_report_fails_the_job(self):
        import spectronaut_fixture as snf
        r, out = self.run_job(snf.RUNS + ["S-10.a"])
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("the report holds 9 of 10 runs", r.stderr)
        self.assertIn("S-10.a", r.stderr)


@unittest.skipUnless(_have_pyarrow(), "needs pyarrow")
class AdaptOnly(unittest.TestCase):
    """--adapt-only converts a finished search again and checks its runs, like the job."""

    def test_adapt_only(self):
        import spectronaut_fixture as snf
        with tempfile.TemporaryDirectory() as d:
            root = os.path.join(d, "spectronaut")
            fake_install(root)
            p, _job, out = run_search(d, tools_json(d, root), bundle_json(d), runs(d, snf.RUNS))
            self.assertEqual(p.returncode, 0, p.stderr)
            res = os.path.join(out, sn.RESULTS, "20261218_120000_out")
            os.makedirs(res)
            snf.write_report(os.path.join(res, "out_Report_BGS Factory Report (Normal).tsv"))
            r, _j, _o = run_search(d, tools_json(d, root), bundle_json(d), runs(d, snf.RUNS),
                                   "--adapt-only", sbatch=False)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("report holds all 9 runs", r.stdout)
            self.assertTrue(os.path.isfile(os.path.join(out, "report.parquet")))
            self.assertTrue(os.path.isfile(os.path.join(out, sn.CONVERSION)))


class Methods(unittest.TestCase):
    """The Methods read a Spectronaut search from its own records, never a DIA-NN cfg."""

    def test_the_search_paragraph(self):
        import make_methods as mm
        with tempfile.TemporaryDirectory() as d:
            root = os.path.join(d, "spectronaut")
            fake_install(root)
            p, _job, out = run_search(d, tools_json(d, root), bundle_json(d), runs(d))
            self.assertEqual(p.returncode, 0, p.stderr)
            _write(os.path.join(out, sn.CONVERSION), json.dumps({"declared": {
                "version": sn.VERSION,
                "setup": json.dumps({"Precursor Qvalue Cutoff": "0.01",
                                     "Protein Qvalue Cutoff (Experiment)": "0.01",
                                     "Quantity MS Level": "MS2"}),
                "setup_file": "x_ExperimentSetupOverview_BGS Factory Settings.txt"}}))
            # a DIA-NN cfg in the session must not be read as Spectronaut's settings
            cfg = _write(os.path.join(d, "params.cfg"), "--qvalue 0.01\n--mass-acc 15\n")
            rec = mm.search_record(cfg, os.path.join(out, "search_provenance.json"))
            text = mm.search_paragraph(rec)
        self.assertIn(f"Raw data were processed with Spectronaut {sn.VERSION} (directDIA, with "
                      f"Spectronaut's factory settings (BGS Factory Settings)).", text)
        self.assertIn("x_ExperimentSetupOverview_BGS Factory Settings.txt", text)
        self.assertIn("Precursor Qvalue Cutoff 0.01", text)
        self.assertNotIn("Quantity MS Level", text)
        self.assertIn("Bruderer et al. 2015", text)
        self.assertNotIn("DIA-NN", text)
        self.assertNotIn("15 ppm", text)
        self.assertIsNone(FORBIDDEN.search(text))


class Acquire(unittest.TestCase):
    """acquire_tools.sh names Spectronaut only when asked, and only where the install is."""

    def acquire(self, d, **extra):
        from test_acquire_tools_versions import AcquireHarness
        h = AcquireHarness("run")
        h.setUp()
        self.addCleanup(h.tearDown)
        os.symlink(PY, os.path.join(h.bin, "python3"))
        return h.acquire("hpc", extra_env=dict({"SPECTRONAUT_ROOT": os.path.join(d, "sn")},
                                               **extra))

    def test_asked_for_and_present(self):
        with tempfile.TemporaryDirectory() as d:
            fake_install(os.path.join(d, "sn"))
            t = self.acquire(d, PIN_ENGINE="spectronaut", PIN_VERSION=sn.VERSION)
        self.assertEqual(t["versions"]["spectronaut"], sn.VERSION)
        self.assertEqual(t["spectronaut_install"], {"root": os.path.join(d, "sn"),
                                                    "version": sn.VERSION})
        self.assertIn("SpectronautCMD.dll", t["spectronaut"])

    def test_asked_for_and_absent_says_what_is_missing(self):
        with tempfile.TemporaryDirectory() as d:
            t = self.acquire(d, ACQUIRE_SPECTRONAUT="1")
        self.assertNotIn("spectronaut", t)
        self.assertNotIn("spectronaut", t["versions"])
        self.assertTrue(any("SpectronautCMD.dll" in n for n in t["notes"]), t["notes"])

    def test_not_asked_for_leaves_tools_json_as_it_was(self):
        with tempfile.TemporaryDirectory() as d:
            fake_install(os.path.join(d, "sn"))
            t = self.acquire(d)
        self.assertNotIn("spectronaut", t)
        self.assertNotIn("spectronaut_install", t)
        self.assertEqual(sorted(t["versions"]), ["alphadia", "diann", "fragpipe", "radiant",
                                                 "sage"])
        self.assertFalse(any("Spectronaut" in n for n in t["notes"]))


if __name__ == "__main__":
    unittest.main()
