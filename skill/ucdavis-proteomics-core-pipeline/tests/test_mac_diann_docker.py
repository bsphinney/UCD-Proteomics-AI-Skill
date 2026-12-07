#!/usr/bin/env python3
"""
The Mac route for DIA-NN (issue #43): diann_docker.sh, build_diann_docker.sh, setup_colima.sh,
acquire_tools.sh's mac branch and run_search.dotnet_env_for, all against a FAKE `docker` on PATH
that records its arguments. No real Docker, Colima or Rosetta is needed, so these run on GitHub's
Linux runners.

What is pinned:
  * diann_docker.sh mounts every folder an absolute-path argument names at the SAME path (a file's
    parent, an existing directory itself, nothing twice), sets -w $PWD, runs linux/amd64, and passes
    the arguments on; a folder the runtime does not show inside the container is exit 3 with the
    Colima fix, and the fix suggests a plain --mount, not only ':w'.
  * build_diann_docker.sh builds with `--platform linux/amd64`, and says how to get buildx when it
    is missing.
  * setup_colima.sh leaves a running daemon alone, and otherwise starts Colima with vz + Rosetta.
  * acquire_tools.sh's mac branch points DIANN_CMD at diann_docker.sh.
  * run_search.dotnet_env_for exports DOTNET_ROOT only for a folder that exists.
"""
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")
sys.path.insert(0, SCRIPTS)

# A docker that answers `info` and `buildx version` (unless FAKE_NO_BUILDX), records every other
# call, one per line, in $FAKE_LOG, and makes the visibility probe (`run ... --entrypoint /bin/sh
# IMAGE -c 'test -e ...'`) fail when FAKE_HIDE is set.
FAKE_DOCKER = r"""#!/bin/sh
case "$1" in
  info) [ -n "$FAKE_NO_DAEMON" ] && exit 1; exit 0 ;;
  buildx) [ -n "$FAKE_NO_BUILDX" ] && exit 1; exit 0 ;;
  image) exit 1 ;;
esac
echo "$*" >> "$FAKE_LOG"
case "$*" in
  *"test -e"*) [ -n "$FAKE_HIDE" ] && exit 1; exit 0 ;;
esac
exit 0
"""


def _exe(path, text):
    with open(path, "w") as fh:
        fh.write(text)
    os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)


class Harness(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.d = os.path.realpath(self._tmp.name)
        self.bin = os.path.join(self.d, "bin")
        self.home = os.path.join(self.d, "home")
        os.makedirs(self.bin)
        os.makedirs(self.home)
        self.work = os.path.join(self.d, "work")      # the working directory, apart from the data
        os.makedirs(self.work)
        self.data = os.path.join(self.d, "data")
        os.makedirs(self.data)
        self.log = os.path.join(self.d, "docker.log")
        open(self.log, "w").close()
        _exe(os.path.join(self.bin, "docker"), FAKE_DOCKER)

    def tearDown(self):
        self._tmp.cleanup()

    def env(self, **extra):
        e = {"PATH": f"{self.bin}:/usr/bin:/bin", "HOME": self.home, "FAKE_LOG": self.log,
             "PROTEOMICS_PIPELINE_HOME": os.path.join(self.home, "pp"),
             "PP_HOME": os.path.join(self.home, "pp"),
             "DIANN_DOCKER_IMAGE": "proteomics-pipeline/diann:2.7.0"}
        e.update(extra)
        return e

    def calls(self):
        with open(self.log) as fh:
            return fh.read().splitlines()


class DiannDockerTests(Harness):
    def run_wrapper(self, args, cwd=None, **extra):
        return subprocess.run(["bash", os.path.join(SCRIPTS, "diann_docker.sh")] + args,
                              capture_output=True, text=True, env=self.env(**extra),
                              cwd=cwd or self.work, timeout=60)

    def test_mounts_each_named_folder_once_at_the_same_path(self):
        raw = os.path.join(self.data, "raw"); out = os.path.join(self.data, "out")
        os.makedirs(raw)
        fasta = os.path.join(self.data, "db", "human.fasta")
        os.makedirs(os.path.dirname(fasta)); open(fasta, "w").close()
        r = self.run_wrapper(["--f", os.path.join(raw, "a.raw"), "--f", os.path.join(raw, "b.raw"),
                              "--fasta", fasta, "--out", os.path.join(out, "report.parquet"),
                              "--threads", "4", "--relative"])
        self.assertEqual(r.returncode, 0, r.stderr)
        run = [c for c in self.calls() if c.startswith("run") and "test -e" not in c][-1]
        self.assertIn("--platform linux/amd64", run)
        self.assertIn("-w " + self.work, run)
        for folder in (raw, os.path.dirname(fasta), out):
            self.assertIn(f"-v {folder}:{folder}", run)
        self.assertEqual(run.count(f"-v {raw}:{raw}"), 1)           # two files, one mount
        self.assertTrue(os.path.isdir(out))                         # an output folder is made
        # the arguments reach diann-linux unchanged and in order
        self.assertIn("--threads 4 --relative", run)
        self.assertLess(run.index("--f"), run.index("--fasta"))

    def test_a_folder_inside_another_mount_is_not_mounted_again(self):
        sub = os.path.join(self.data, "raw", "sub"); os.makedirs(sub)
        r = self.run_wrapper(["--f", os.path.join(self.data, "raw", "a.raw"), "--f", os.path.join(sub, "b.raw")])
        self.assertEqual(r.returncode, 0, r.stderr)
        run = [c for c in self.calls() if c.startswith("run") and "test -e" not in c][-1]
        self.assertNotIn(f"-v {sub}:{sub}", run)

    def test_a_folder_the_runtime_does_not_share_is_exit_3_with_the_fix(self):
        os.makedirs(os.path.join(self.data, "raw"))
        _exe(os.path.join(self.bin, "colima"), "#!/bin/sh\nexit 0\n")   # `colima status` answers
        r = self.run_wrapper(["--f", os.path.join(self.data, "raw", "a.raw")], FAKE_HIDE="1")
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertIn(os.path.join(self.data, "raw") + " is not visible", r.stderr)
        self.assertIn("colima start", r.stderr)
        self.assertIn('--mount "' + os.path.join(self.data, "raw") + '"', r.stderr)   # plain, read-only
        self.assertFalse([c for c in self.calls() if "diann" in c and "exec /diann" in c])

    def test_no_image_is_exit_2(self):
        r = self.run_wrapper(["--version"], DIANN_DOCKER_IMAGE="")
        self.assertEqual(r.returncode, 2)
        self.assertIn("build_diann_docker.sh", r.stderr)


class BuildTests(Harness):
    def build(self, **extra):
        """Run build_diann_docker.sh with a stub curl that lists one release and serves a zip
        holding a Dockerfile, so the script reaches the docker build."""
        import zipfile
        z = os.path.join(self.d, "diann.zip")
        with zipfile.ZipFile(z, "w") as zf:
            zf.writestr("diann/Dockerfile", "FROM scratch\n")
        listing = ('[{"assets":[{"browser_download_url":'
                   '"https://x/DIA-NN-2.7.0-Academia-Linux.zip"}]}]')
        _exe(os.path.join(self.bin, "curl"), "#!/bin/sh\no=\"\"\n"
             "while [ $# -gt 0 ]; do case \"$1\" in -o) o=\"$2\"; shift;; esac; shift; done\n"
             "if [ -n \"$o\" ]; then cp \"$FAKE_ZIP\" \"$o\"; else echo '" + listing + "'; fi\nexit 0\n")
        real = shutil.which("unzip")
        if not real:
            self.skipTest("unzip is not installed")
        os.symlink(real, os.path.join(self.bin, "unzip"))
        return subprocess.run(["bash", os.path.join(SCRIPTS, "build_diann_docker.sh"), "2.7.0"],
                              capture_output=True, text=True, timeout=60,
                              env=self.env(FAKE_ZIP=z, **extra))

    def test_missing_buildx_says_how_to_get_it_and_does_not_build(self):
        if shutil.which("brew", path="/usr/bin:/bin"):
            self.skipTest("a brew on the base PATH would install it")
        r = self.build(FAKE_NO_BUILDX="1")
        self.assertEqual(r.returncode, 8, r.stdout + r.stderr)
        self.assertIn("brew install docker-buildx", r.stderr)
        self.assertFalse([c for c in self.calls() if c.startswith("build")])

    def test_the_build_is_for_linux_amd64(self):
        r = self.build()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        builds = [c for c in self.calls() if c.startswith("build")]
        self.assertEqual(len(builds), 1, self.calls())
        self.assertIn("--platform linux/amd64", builds[0])
        self.assertIn("-t proteomics-pipeline/diann:2.7.0", builds[0])


class ColimaTests(Harness):
    def run_setup(self, **extra):
        return subprocess.run(["bash", os.path.join(SCRIPTS, "setup_colima.sh"), "/Volumes/Data"],
                              capture_output=True, text=True, timeout=60,
                              env=self.env(COLIMA_SETUP_FORCE="1", **extra))

    def fakes(self, rosetta=True):
        _exe(os.path.join(self.bin, "colima"), '#!/bin/sh\necho "colima $*" >> "$FAKE_LOG"\nexit 0\n')
        _exe(os.path.join(self.bin, "sysctl"),
             '#!/bin/sh\ncase "$2" in hw.ncpu) echo 18;; hw.memsize) echo 68719476736;; esac\n')
        _exe(os.path.join(self.bin, "arch"), "#!/bin/sh\nexit %d\n" % (0 if rosetta else 1))

    def test_a_running_daemon_is_left_alone(self):
        self.fakes()
        r = self.run_setup()
        self.assertEqual(r.returncode, 0)
        self.assertFalse([c for c in self.calls() if c.startswith("colima")])

    def test_starts_colima_with_vz_rosetta_and_the_data_folder(self):
        self.fakes()
        _exe(os.path.join(self.bin, "docker"), "#!/bin/sh\n[ \"$1\" = info ] && exit 1\nexit 0\n")
        r = self.run_setup()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        start = [c for c in self.calls() if c.startswith("colima start")][0]
        for part in ("--vm-type vz", "--vz-rosetta", "--arch aarch64", "--cpu 16", "--memory 48",
                     f"--mount {self.home}:w", "--mount /Volumes/Data:w"):
            self.assertIn(part, start)

    def test_without_rosetta_it_names_the_command_and_starts_without_it(self):
        self.fakes(rosetta=False)
        _exe(os.path.join(self.bin, "docker"), "#!/bin/sh\n[ \"$1\" = info ] && exit 1\nexit 0\n")
        r = self.run_setup()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("softwareupdate --install-rosetta --agree-to-license", r.stdout)
        start = [c for c in self.calls() if c.startswith("colima start")][0]
        self.assertNotIn("--vz-rosetta", start)


class AcquireMacTest(Harness):
    def test_mac_branch_points_at_the_wrapper(self):
        with open(os.path.join(SCRIPTS, "acquire_tools.sh")) as fh:
            src = fh.read()
        mac = src[src.index("    mac)"):src.index("linux native (or fallback)")]
        self.assertIn('DIANN_CMD="$SCRIPT_DIR/diann_docker.sh"', mac)
        self.assertNotIn("docker run", mac.split("NOTES")[0])
        self.assertTrue(os.access(os.path.join(SCRIPTS, "diann_docker.sh"), os.X_OK))


class DotnetRootTests(unittest.TestCase):
    def test_only_an_existing_folder_is_exported(self):
        import run_search
        with tempfile.TemporaryDirectory() as t:
            with mock.patch.object(run_search.subprocess, "check_output",
                                   return_value=os.path.join(t, "nope") + "\n"):
                self.assertEqual(run_search.dotnet_env_for(["a.raw"]), "")
            with mock.patch.object(run_search.subprocess, "check_output", return_value=t + "\n"):
                out = run_search.dotnet_env_for(["a.raw"])
                self.assertIn("export DOTNET_ROOT=", out)
                self.assertIn(t, out)
            self.assertEqual(run_search.dotnet_env_for(["a.mzML"]), "")



class ColimaOnlyWhenDiannNeedsIt(Harness):
    """Colima's VM (sized for DIA-NN: most of the memory) starts only when a DIA-NN search on an
    Apple-silicon Mac needs a docker engine: build_diann_docker.sh and diann_docker.sh call
    setup_colima.sh when none answers; setup.sh never does, so a Sage-only Mac gets no VM."""

    def copy_with_stub(self, script):
        d = os.path.join(self.d, "scripts")
        os.makedirs(d, exist_ok=True)
        shutil.copy(os.path.join(SCRIPTS, script), d)
        self.marker = os.path.join(self.d, "colima_called")
        _exe(os.path.join(d, "setup_colima.sh"), f"#!/bin/sh\necho called >> {self.marker}\n")
        _exe(os.path.join(self.bin, "uname"),
             '#!/bin/sh\ncase "$1" in -s) echo Darwin ;; -m) echo arm64 ;; *) echo Darwin ;; esac\n')
        return os.path.join(d, script)

    def run_wrapper(self, **extra):
        w = self.copy_with_stub("diann_docker.sh")
        env = self.env(DIANN_DOCKER_IMAGE="proteomics-pipeline/diann:2.7.0", **extra)
        # job_env: not a search job -- a copy of the Mac wrapper with a fake docker and uname
        return subprocess.run(["bash", w, "--version"], capture_output=True, text=True,
                              env=env, cwd=self.work, timeout=60)

    def test_no_engine_answering_starts_colima_for_the_search(self):
        self.run_wrapper(FAKE_NO_DAEMON="1")
        self.assertTrue(os.path.exists(self.marker))

    def test_a_running_engine_is_used_as_it_is(self):
        r = self.run_wrapper()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(os.path.exists(self.marker))

    def test_the_build_starts_colima_when_no_engine_answers(self):
        b = self.copy_with_stub("build_diann_docker.sh")
        # job_env: not a search job -- a copy of the image build with a fake docker and uname
        subprocess.run(["bash", b, "2.7.0"], capture_output=True, text=True,
                       env=self.env(FAKE_NO_DAEMON="1"), cwd=self.work, timeout=60)
        self.assertTrue(os.path.exists(self.marker))

    def test_setup_never_starts_colima(self):
        with open(os.path.join(SCRIPTS, "setup.sh"), encoding="utf-8") as fh:
            code = [l for l in fh if not l.lstrip().startswith("#")]
        self.assertFalse([l for l in code if "setup_colima.sh" in l and "bash" in l])

if __name__ == "__main__":
    unittest.main()
