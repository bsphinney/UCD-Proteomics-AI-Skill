#!/usr/bin/env bash
# =============================================================================
# setup_colima.sh  --  Give an Apple-silicon Mac a running Docker engine that can run
# DIA-NN's linux/amd64 image fast, from the terminal, with no licence terms: Colima
# (a Lima VM) with Apple's virtualization framework (vz) and Rosetta. build_diann_docker.sh
# and diann_docker.sh call it, only when a DIA-NN search needs a docker engine; setup.sh does
# not, so a Mac that runs only Sage or the statistics never starts the VM.
#
# What it does, in order, and only what is missing (safe to run again):
#   1. Not macOS on Apple silicon: does nothing (exit 0).
#   2. A docker daemon already answers (Docker Desktop, or Colima already running): uses it
#      as it is, changes nothing (exit 0). It never restarts a running Colima.
#   3. Installs colima, docker and docker-buildx with Homebrew when they are missing and
#      Homebrew is present (buildx is linked into ~/.docker/cli-plugins). With no
#      Homebrew it says so and exits 4.
#   4. Rosetta: `arch -x86_64 /usr/bin/true`. Missing -> prints the one command only the
#      person can run (it needs the administrator password) and still starts Colima; the
#      containers then run under QEMU, several times slower (exit 0, noted).
#   5. Starts Colima: --vm-type vz --vz-rosetta --arch aarch64, CPUs = cores - 2 (at
#      least 2), memory = three quarters of the RAM in GB (at least 4), and the home folder
#      plus every data folder named in PP_DATA_DIRS (colon-separated) or on the command
#      line, shared as `--mount <dir>:w`.
#   6. Appends what it did to $PP_HOME/colima_setup.log and prints each line.
#
#   Usage: setup_colima.sh [data_folder ...]
#   Exit:  0 done or nothing to do; 4 no Homebrew and tools missing; 5 Colima would not start.
# Test hook: COLIMA_SETUP_FORCE=1 skips the macOS/arm64 test.
# =============================================================================
set -u
PP_HOME="${PP_HOME:-$HOME/.proteomics-pipeline}"
mkdir -p "$PP_HOME"
LOG="$PP_HOME/colima_setup.log"
say() { printf '[colima] %s\n' "$*"; printf '%s [colima] %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >> "$LOG" 2>/dev/null || true; }
have() { command -v "$1" >/dev/null 2>&1; }

if [ "${COLIMA_SETUP_FORCE:-}" != 1 ]; then
  [ "$(uname -s)" = "Darwin" ] && [ "$(uname -m)" = "arm64" ] || exit 0
fi

if have docker && docker info >/dev/null 2>&1; then
  say "a docker daemon already answers; using it as it is."
  exit 0
fi

# 3. tools
missing=""
have colima || missing="$missing colima"
have docker || missing="$missing docker"
docker buildx version >/dev/null 2>&1 || missing="$missing docker-buildx"
if [ -n "$missing" ]; then
  if have brew; then
    say "installing with Homebrew:$missing"
    # shellcheck disable=SC2086
    brew install $missing >&2 || say "brew install$missing reported an error; continuing with what is there."
    if ! docker buildx version >/dev/null 2>&1; then
      bp="$(brew --prefix 2>/dev/null)/opt/docker-buildx/bin/docker-buildx"
      if [ -x "$bp" ]; then
        mkdir -p "$HOME/.docker/cli-plugins"
        ln -sfn "$bp" "$HOME/.docker/cli-plugins/docker-buildx"
        say "linked docker-buildx into ~/.docker/cli-plugins"
      fi
    fi
  else
    say "missing:$missing, and Homebrew is not installed. Install Homebrew (https://brew.sh) or Docker Desktop, then run the DIA-NN search again."
    exit 4
  fi
fi
have colima || { say "colima is still not available after the install."; exit 4; }

# 4. Rosetta
ROSETTA=true
if ! arch -x86_64 /usr/bin/true >/dev/null 2>&1; then
  ROSETTA=false
  say "Rosetta is not installed. Only the person at the Mac can fix that (it needs the administrator password): softwareupdate --install-rosetta --agree-to-license"
  say "Starting Colima without Rosetta: DIA-NN's amd64 image will run under QEMU, several times slower."
fi

# 5. start
ncpu="$(sysctl -n hw.ncpu 2>/dev/null || echo 4)"
mem_b="$(sysctl -n hw.memsize 2>/dev/null || echo 17179869184)"
cpu=$((ncpu - 2)); [ "$cpu" -lt 2 ] && cpu=2
mem=$((mem_b / 1073741824 * 3 / 4)); [ "$mem" -lt 4 ] && mem=4
args=(--vm-type vz --arch aarch64 --cpu "$cpu" --memory "$mem" --mount "$HOME:w")
$ROSETTA && args+=(--vz-rosetta)
dirs=""
[ -n "${PP_DATA_DIRS:-}" ] && dirs="$PP_DATA_DIRS"
for a in "$@"; do dirs="$dirs:$a"; done
oldifs="$IFS"; IFS=':'
for d in $dirs; do
  [ -z "$d" ] && continue
  case "$d" in "$HOME"|"$HOME"/*) continue ;; esac   # the home folder is already shared
  args+=(--mount "$d:w")
done
IFS="$oldifs"
say "starting: colima start ${args[*]}"
if colima start "${args[@]}" >&2; then
  say "Colima is running: $cpu CPUs, $mem GB, Rosetta=$ROSETTA."
else
  say "colima start failed; see the output above."; exit 5
fi
exit 0
