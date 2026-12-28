#!/usr/bin/env python3
"""spectronaut_search.py -- write the SLURM job lines that run a Spectronaut directDIA search on the Core's install and convert its report for the DE, and say whether that install is here.

The ONE place that knows where the Core's Spectronaut is, which release it is, and how a search
with it runs. run_search.py --engine spectronaut calls job_lines() / refusal() / record();
acquire_tools.sh calls the `tools` command; resolve_defaults.py pins VERSION.

  python3 spectronaut_search.py tools [--pin 21.3.261130]   # for acquire_tools.sh: key=value lines
  python3 spectronaut_search.py check                       # the install's problems, JSON

What a search is (measured on HIVE, December 2026; Biognosys support BRKR-2094776, issue #38):
  * Spectronaut 21.3.261130's SpectronautCMD.dll, run with the install's own .NET 10
    (DOTNET_ROOT), its settings folder as XDG_CONFIG_HOME, telemetry off.
  * `direct` (directDIA, library-free) with Biognosys' factory settings: nothing is changed.
    --terminateAfterError and --preventOverthreading; --setXICExportDirectory before `direct`,
    and --noXICDump once the search has ended, as the tested job did.
  * Spectronaut runs inside a job step held to CPUS cores (srun --exact ... --cpu-bind=cores).
    Without the step and --preventOverthreading the search took 3.8-8.2 h on 32 CPUs; with
    both, 2.0 h, with the same identifications. --preventOverthreading matters most.
  * The install runs one search at a time: a second fails with a "session ... token" message.
    The job then waits SEAT_WAIT_S and tries again, at most SEAT_TRIES times.
  * After the search: spectronaut_report.py converts the BGS Factory Report (Normal) into the
    report.parquet the DE reads, declared as Spectronaut's; check_report_runs.py fails the job
    unless every input run is in it.

Spectronaut is never downloaded: it runs only where the install is (HIVE, the Core's group
storage). Elsewhere a search is refused, naming what is missing. Stdlib only; Python 3.9.
"""
import argparse
import json
import os
import re
import shlex
import sys

# The release the Core installed (December 2026). resolve_defaults.ENGINE_VERSIONS pins this.
VERSION = "21.3.261130"
# The Core's install on HIVE: <root>/<VERSION>/binaries/Spectronaut/bin/SpectronautCMD.dll, its
# .NET in <root>/dotnet10, its settings folder <root>/config21. Another site, or a test, points
# the same logic at its own folder with ROOT_ENV.
CORE_ROOT = "/quobyte/proteomics-grp/spectronaut"
ROOT_ENV = "SPECTRONAUT_ROOT"

# The job: CPUs held by the job step, memory and wall time (the tested job's).
CPUS = 32
MEM_GB = 128
HOURS = 14
STEP = ("srun", "--exact", "--nodes=1", "--ntasks=1", f"--cpus-per-task={CPUS}",
        "--cpu-bind=cores")
FLAGS = ("--terminateAfterError", "--preventOverthreading")
STEP_WHY = ("Spectronaut is held to its CPUs by a job step and runs with --preventOverthreading: "
            "measured on HIVE (December 2026), without them a search took 3.8-8.2 h on 32 CPUs, "
            "with both 2.0 h, with the same identifications (Biognosys support's advice)")
# One search at a time: what the second one prints, and how long the job waits for the first.
SEAT_TAKEN = "session.* token"
SEAT_TRIES = 12
SEAT_WAIT_S = 180
SEAT_WHY = ("the install runs one search at a time; a search started while another runs fails "
            "with a 'session ... token' message, so the job waits and tries again")

WORKFLOW = "directDIA"
SETTINGS = "BGS Factory Settings"
# Spectronaut's long-format report, which spectronaut_report.py reads (found in the results folder).
REPORT_NAME = "*BGS Factory Report (Normal)*.tsv"
# Files the job writes in the search folder.
RUNS_LIST = "spectronaut_runs.txt"
CONVERSION = "spectronaut_conversion.json"
RESULTS = "results"
XIC_EXPORT = "xic_export"
# How --params names the settings: the only ones this skill runs.
PARAMS_FACTORY = "factory"


def root_dir(root=None):
    return root or os.environ.get(ROOT_ENV) or CORE_ROOT


def install(root=None, version=VERSION):
    """The install's paths, for `version` under `root` (default: ROOT_ENV, else CORE_ROOT)."""
    r = root_dir(root)
    return {"root": r, "version": version,
            "dll": os.path.join(r, version, "binaries", "Spectronaut", "bin", "SpectronautCMD.dll"),
            "dotnet_root": os.path.join(r, "dotnet10"),
            "dotnet": os.path.join(r, "dotnet10", "dotnet"),
            "config_home": os.path.join(r, "config21")}


def problems(inst):
    """What is missing or unusable in `inst` for this account, one line each ([] = usable)."""
    out = []
    if not os.path.isfile(inst["dll"]) or not os.access(inst["dll"], os.R_OK):
        out.append(f"SpectronautCMD.dll {inst['version']} is not readable at {inst['dll']}")
    if not os.path.isfile(inst["dotnet"]) or not os.access(inst["dotnet"], os.X_OK):
        out.append(f"the install's .NET runtime is not executable at {inst['dotnet']}")
    if not os.path.isdir(inst["config_home"]) or not os.access(
            inst["config_home"], os.R_OK | os.W_OK | os.X_OK):
        out.append(f"Spectronaut's settings folder {inst['config_home']} is not there or not "
                   f"writable by this account")
    return out


def command(inst):
    """The command tools.json records for Spectronaut: the install's .NET and the DLL."""
    return f"{shlex.quote(inst['dotnet'])} {shlex.quote(inst['dll'])}"


def install_from_tools(tools):
    """The install tools.json names (acquire_tools.sh `spectronaut_install`), or None."""
    rec = (tools or {}).get("spectronaut_install")
    if not isinstance(rec, dict) or not rec.get("root") or not rec.get("version"):
        return None
    return install(rec["root"], rec["version"])


def refusal(acquisition, tools, sbatch, params):
    """Why a Spectronaut search cannot be generated here, or None. Checked before anything is
    written or submitted."""
    acq = str(acquisition or "").strip().upper()
    if acq == "DDA":
        return ("Spectronaut searches DIA data only (directDIA), and this bundle's acquisition "
                "is DDA. Search DDA with Sage or FragPipe (step 4's DDA route).")
    if acq != "DIA":
        return ("Spectronaut searches DIA data only (directDIA), and the bundle names no "
                "acquisition. Make the bundle with resolve_defaults.py --acquisition DIA.")
    inst = install_from_tools(tools)
    if not (tools or {}).get("spectronaut") or inst is None:
        notes = [n for n in (tools or {}).get("notes") or [] if "Spectronaut" in str(n)]
        return ("tools.json names no Spectronaut install. Spectronaut runs only where the "
                f"Core's install is (HIVE, {CORE_ROOT}); there, re-run: PIN_ENGINE=spectronaut "
                f"PIN_VERSION={VERSION} bash scripts/acquire_tools.sh hpc"
                + ("".join(f"\n  tools.json note: {n}" for n in notes)))
    missing = problems(inst)
    if missing:
        return ("Spectronaut cannot run here: " + "; ".join(missing) + ". It runs only where "
                f"the Core's Spectronaut {inst['version']} install is (HIVE, {CORE_ROOT}).")
    if not sbatch:
        return ("a Spectronaut search runs only as a SLURM job (its job step holds it to "
                f"{CPUS} CPUs): add --sbatch <job script>, then submit what it prints.")
    if params != PARAMS_FACTORY:
        return (f"--params {params}: a Spectronaut search runs with Spectronaut's own factory "
                f"settings ({SETTINGS}), and no other settings file is supported here. Pass "
                f"--params {PARAMS_FACTORY}.")
    return None


def experiment_name(out):
    """Spectronaut's -n: the search folder's name, kept to letters, digits, '.', '_' and '-'."""
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", os.path.basename(os.path.abspath(out))).strip("._-")
    return name or "spectronaut_search"


def _q(s):
    return shlex.quote(str(s))


def job_lines(inst, out, files, fasta, py_line, scripts_dir, slurm_bin):
    """The job's bash lines (after emit_sbatch's `set -euo pipefail` and `cd <out>`): check the
    step is held to CPUS cores, run the search in that step (waiting while another search holds
    the install), --noXICDump, then convert the report and check every run is in it.
    `py_line`: run_search._job_python() (sets $_py, a python with pyarrow)."""
    out = os.path.abspath(out)
    name = experiment_name(out)
    results = os.path.join(out, RESULTS)
    runs_list = os.path.join(out, RUNS_LIST)
    report = os.path.join(out, "report.parquet")
    step = " ".join(STEP)
    run_args = " ".join(f"-r {_q(f)}" for f in files)
    flags = " ".join(FLAGS)
    log = lambda tag: os.path.join(out, f"spectronaut_{tag}")       # noqa: E731
    lines = [
        f"# Spectronaut {inst['version']} {WORKFLOW} search, {SETTINGS} (spectronaut_search.py).",
        f"# {STEP_WHY}.",
        f"export DOTNET_ROOT={_q(inst['dotnet_root'])} DOTNET_CLI_TELEMETRY_OPTOUT=1 "
        f"XDG_CONFIG_HOME={_q(inst['config_home'])}",
        f"_SN_DOTNET={_q(inst['dotnet'])}",
        f"_SN_DLL={_q(inst['dll'])}",
        f'command -v srun >/dev/null 2>&1 || export PATH="$PATH:"{_q(slurm_bin)}',
        py_line,
        "# the step must be unable to leave its CPUs: ask for all of the node's and see what it gets",
        f"_sn_cores=$({step} \"$_py\" -c 'import os, contextlib\n"
        "with contextlib.suppress(OSError): os.sched_setaffinity(0, range(os.cpu_count()))\n"
        "print(len(os.sched_getaffinity(0)))')",
        f'[ "$_sn_cores" = {CPUS} ] || {{ echo "[spectronaut] FAILED: the job step can reach '
        f'$_sn_cores cores, not {CPUS}: stopping before the search" >&2; exit 3; }}',
        f'echo "[spectronaut] job step: $_sn_cores cores; node $(hostname); start $(date \'+%F %T\')"',
        f"while IFS= read -r _sn_f; do [ -e \"$_sn_f\" ] || {{ echo \"[spectronaut] FAILED: input "
        f"missing: $_sn_f\" >&2; exit 2; }}; done < {_q(runs_list)}",
        f"mkdir -p {_q(results)} {_q(os.path.join(out, XIC_EXPORT))}",
        "# the node's load every 5 minutes, beside the search (the overthreading evidence)",
        f"( while sleep 300; do echo \"$(date '+%F %T') $(cat /proc/loadavg)\"; done ) "
        f"> {_q(log('node_load.log'))} 2>&1 &",
        "_sn_load=$!",
        "trap 'kill $_sn_load 2>/dev/null || true' EXIT",
        "# GNU time's report (peak memory, CPU time) where it is there",
        "_SN_TIME=(); /usr/bin/time -v true >/dev/null 2>&1 && _SN_TIME=(/usr/bin/time -v)",
        "_sn_seat() {   # one Spectronaut command in the job step, waiting while another search holds the install",
        "  local tag=$1; shift; local rc=0 try",
        f"  for try in $(seq 1 {SEAT_TRIES}); do",
        f"    local _log={_q(log(''))}\"${{tag}}_try${{try}}.log\" _time={_q(log(''))}\"${{tag}}_time.txt\"",
        "    echo \"[spectronaut] $tag try $try: start $(date '+%F %T')\"",
        "    rc=0",
        f"    ${{_SN_TIME[@]+\"${{_SN_TIME[@]}}\"}} {step} \"$_SN_DOTNET\" \"$_SN_DLL\" \"$@\" "
        "> \"$_log\" 2> \"$_time\" || rc=$?",
        "    echo \"[spectronaut] $tag try $try: exit $rc  $(date '+%F %T')\"",
        f"    if [ \"$rc\" -ne 0 ] && grep -qE {_q(SEAT_TAKEN)} \"$_log\" \"$_time\" 2>/dev/null "
        f"&& [ \"$try\" -lt {SEAT_TRIES} ]; then",
        f"      echo \"[spectronaut] another search holds the install; trying again in "
        f"{SEAT_WAIT_S} s\"",
        f"      sleep {SEAT_WAIT_S}; continue",
        "    fi",
        "    break",
        "  done",
        "  grep -E 'Maximum resident|Elapsed|User time|System time' \"$_time\" 2>/dev/null || true",
        "  return \"$rc\"",
        "}",
        "_sn_rc=0",
        f"_sn_seat search --setXICExportDirectory {_q(os.path.join(out, XIC_EXPORT))} direct "
        f"-n {_q(name)} -o {_q(results)} {run_args} -fasta {_q(fasta)} "
        f"-setTemp \"${{TMPDIR:-/tmp}}\" {flags} || _sn_rc=$?",
        "sleep 60",
        f"\"$_SN_DOTNET\" \"$_SN_DLL\" --noXICDump > {_q(log('noxicdump.log'))} 2>&1 "
        "|| echo \"[spectronaut] note: --noXICDump exited $?\"",
        f'if [ "$_sn_rc" -ne 0 ]; then echo "[spectronaut] FAILED: Spectronaut exited $_sn_rc; '
        f'its log: {log("search_try*.log")}" >&2; exit "$_sn_rc"; fi',
        f"_sn_dir=$(ls -dt {_q(results)}/*/ 2>/dev/null | head -n 1 || true)",
        f'[ -n "$_sn_dir" ] || {{ echo "[spectronaut] FAILED: Spectronaut wrote no results folder '
        f'in {results}" >&2; exit 4; }}',
        f"_sn_reports=(); while IFS= read -r _sn_r; do _sn_reports+=(\"$_sn_r\"); done "
        f"< <(find \"$_sn_dir\" -maxdepth 2 -type f -name {_q(REPORT_NAME)} | sort)",
        f'if [ "${{#_sn_reports[@]}}" -ne 1 ]; then echo "[spectronaut] FAILED: expected one '
        f'{REPORT_NAME} in $_sn_dir, found ${{#_sn_reports[@]}}" >&2; ls -la "$_sn_dir" >&2; '
        "exit 4; fi",
        f"\"$_py\" {_q(os.path.join(scripts_dir, 'spectronaut_report.py'))} --report "
        f"\"${{_sn_reports[0]}}\" --out {_q(report)} --fasta {_q(fasta)} --summary "
        f"{_q(os.path.join(out, CONVERSION))}",
        f"\"$_py\" {_q(os.path.join(scripts_dir, 'check_report_runs.py'))} --report {_q(report)} "
        f"--files-list {_q(runs_list)}",
        f'echo "[spectronaut] done: {report} $(date \'+%F %T\')"',
    ]
    return lines


def record(inst, out, files):
    """search_provenance.json `spectronaut`: what the job runs and why, as generated."""
    out = os.path.abspath(out)
    return {"version": inst["version"], "install": inst["root"], "dll": inst["dll"],
            "dotnet_root": inst["dotnet_root"], "config_home": inst["config_home"],
            "workflow": WORKFLOW, "settings": SETTINGS,
            "settings_changed": "none: Spectronaut's factory settings, as Biognosys ships them",
            "experiment_name": experiment_name(out), "results": os.path.join(out, RESULTS),
            "runs_list": os.path.join(out, RUNS_LIST), "n_runs": len(files),
            "flags": list(FLAGS), "xic_export": os.path.join(out, XIC_EXPORT),
            "after_search": "--noXICDump",
            "job_step": {"command": " ".join(STEP), "cpus": CPUS, "why": STEP_WHY},
            "session_wait": {"tries": SEAT_TRIES, "wait_s": SEAT_WAIT_S, "why": SEAT_WHY},
            "report": f"the {REPORT_NAME} Spectronaut writes in {RESULTS}/<its folder>/",
            "conversion": {"script": "spectronaut_report.py",
                           "out": os.path.join(out, "report.parquet"),
                           "summary": os.path.join(out, CONVERSION)},
            "run_check": "check_report_runs.py: the job fails unless every input run is in "
                         "report.parquet"}


def find_report(out):
    """The BGS Factory Report (Normal) .tsv in the newest results folder, or None."""
    import glob
    res = os.path.join(out, RESULTS)
    dirs = sorted((d for d in glob.glob(os.path.join(glob.escape(res), "*", ""))),
                  key=os.path.getmtime, reverse=True)
    for d in dirs[:1]:
        hits = sorted(glob.glob(os.path.join(glob.escape(d), REPORT_NAME))
                      + glob.glob(os.path.join(glob.escape(d), "*", REPORT_NAME)))
        if len(hits) == 1:
            return hits[0]
    return None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0].split(" -- ", 1)[1])
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("tools", help="key=value lines for acquire_tools.sh: command, version, "
                                     "install (JSON), note")
    t.add_argument("--pin", default=None, help="the version asked for (PIN_VERSION)")
    sub.add_parser("check", help="the install and its problems, as JSON")
    a = ap.parse_args(argv)
    if a.cmd == "check":
        inst = install()
        print(json.dumps(dict(inst, problems=problems(inst)), indent=2))
        return 0
    if a.pin and a.pin != VERSION:
        print(f"note=Spectronaut: {a.pin} was asked for, but this skill runs only the Core's "
              f"Spectronaut {VERSION}; tools.json names no Spectronaut.")
        return 0
    inst = install()
    missing = problems(inst)
    if missing:
        print("note=Spectronaut: not usable here (" + "; ".join(missing) + "). It runs only "
              f"where the Core's install is (HIVE, {CORE_ROOT}).")
        return 0
    print(f"command={command(inst)}")
    print(f"version={inst['version']}")
    print("install=" + json.dumps({"root": inst["root"], "version": inst["version"]}))
    print(f"note=Spectronaut {inst['version']}: the Core's install at {inst['root']} "
          f"({WORKFLOW}, {SETTINGS}).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
