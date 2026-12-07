#!/usr/bin/env bash
# =============================================================================
# build_diann_docker.sh  --  Build a DIA-NN Docker image from DIA-NN's OWN
# official recipe, so macOS users (no native DIA-NN build exists) can run DIA
# searches without hand-assembling anything. Uses only the free academic
# "Academia-Linux" release + the Dockerfile it ships — no third-party images.
#
# Requires Docker to be installed and running. If it isn't, this prints the one
# step the user must take (install Docker Desktop or Colima) and exits non-zero.
#
# The image is built for linux/amd64: DIA-NN ships x86-64 Linux only, and an arm64 build
# on Apple silicon fails at `apt-get install dotnet-runtime-8.0` (Microsoft publishes no
# arm64 package for it). The legacy docker builder ignores DOCKER_DEFAULT_PLATFORM, so
# the build needs buildx: Docker Desktop ships it; with Homebrew's docker it is
# `brew install docker-buildx`, which this script does when Homebrew is present.
#
#   Usage: bash build_diann_docker.sh [version]
#          version defaults to the workflow's pinned DIA-NN version, else latest.
#
# On success: writes the image tag to ~/.proteomics-pipeline/diann_docker_image
# (activate.sh exports it as DIANN_DOCKER_IMAGE, which acquire_tools.sh uses).
# =============================================================================
set -uo pipefail

PP_HOME="${PP_HOME:-$HOME/.proteomics-pipeline}"
VER="${1:-${PIN_VERSION:-latest}}"
TAG="proteomics-pipeline/diann:${VER}"
WORK="$PP_HOME/diann_build"
mkdir -p "$WORK"

# On an Apple-silicon Mac with no docker engine answering, set one up now: this script runs
# only when a DIA-NN search on a Mac needs it, so Colima's VM is never started for anyone
# who searches with Sage or only runs the statistics. setup_colima.sh installs what is missing
# with Homebrew, starts Colima, or leaves a running engine alone, and says what it did.
if [ "$(uname -s)" = Darwin ] && [ "$(uname -m)" = arm64 ] && ! docker info >/dev/null 2>&1 \
   && [ -f "$(dirname "$0")/setup_colima.sh" ]; then
  bash "$(dirname "$0")/setup_colima.sh" || true
fi

if ! command -v docker >/dev/null 2>&1; then
  cat >&2 <<'MSG'
[diann-docker] Docker is not installed.

DIA-NN has no native macOS build, so DIA searches on a Mac need Docker.
ONE step to fix it:

  1. Install Docker Desktop (free):  https://docs.docker.com/desktop/setup/install/mac-install/
  2. Open Docker Desktop once so it finishes setup (whale icon in the menu bar).
  3. Re-run the analysis — the AI will pick up from here automatically.

(DDA data via Sage, and all the differential-expression steps, do NOT need
Docker — only DIA-NN does.)
MSG
  exit 3
fi

if ! docker info >/dev/null 2>&1; then
  echo "[diann-docker] Docker is installed but not running. Open Docker Desktop, wait for the whale icon to go steady, then re-run." >&2
  exit 4
fi

# reuse an already-built image
if docker image inspect "$TAG" >/dev/null 2>&1; then
  echo "$TAG" > "$PP_HOME/diann_docker_image"
  echo "[diann-docker] image already built: $TAG"; exit 0
fi

# Resolve the Academia-Linux zip (free academic build) for the requested version.
# Shared with acquire_tools.sh -- see diann_release.sh for why resolution is by
# asset filename and never by release tag.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "$SCRIPT_DIR/diann_release.sh"
URL="$(diann_asset_url "$VER" Linux)"
if [ -z "$URL" ]; then
  echo "[diann-docker] No DIA-NN Academia-Linux build named '$VER' exists." >&2
  echo "  Check the version against https://github.com/vdemichev/DiaNN/releases (free for academics)," >&2
  echo "  or download the zip manually, unzip it into $WORK, then re-run this script." >&2
  exit 5
fi
# Tag the image with the version we actually resolved, so "latest" does not
# produce an image whose tag says nothing about what is inside it.
GOT="$(printf '%s' "$URL" | sed -nE 's#.*/DIA-NN-([0-9][0-9.]*)-Academia-.*#\1#p')"
if [ -n "$GOT" ] && [ "$GOT" != "$VER" ]; then
  echo "[diann-docker] '$VER' resolved to DIA-NN $GOT"
  VER="$GOT"; TAG="proteomics-pipeline/diann:${VER}"
  if docker image inspect "$TAG" >/dev/null 2>&1; then
    echo "$TAG" > "$PP_HOME/diann_docker_image"
    echo "[diann-docker] image already built: $TAG"; exit 0
  fi
fi

echo "[diann-docker] downloading $URL"
curl -fsSL "$URL" -o "$WORK/diann.zip" && (cd "$WORK" && unzip -oq diann.zip)

# DIA-NN's zip ships a Dockerfile (and make_docker.sh). Build from it directly.
DF="$(find "$WORK" -iname Dockerfile -type f | head -n1)"
if [ -z "$DF" ]; then
  echo "[diann-docker] No Dockerfile found in the DIA-NN zip. Check $WORK; the layout may have changed." >&2
  exit 6
fi
CTX="$(dirname "$DF")"
# --platform needs buildx. Install it when Homebrew is there (and say so), else say how.
if ! docker buildx version >/dev/null 2>&1; then
  if command -v brew >/dev/null 2>&1; then
    echo "[diann-docker] docker buildx is missing: installing it with 'brew install docker-buildx' ..."
    brew install docker-buildx >&2 || true
    bp="$(brew --prefix 2>/dev/null)/opt/docker-buildx/bin/docker-buildx"
    if [ -x "$bp" ]; then
      mkdir -p "$HOME/.docker/cli-plugins"
      ln -sfn "$bp" "$HOME/.docker/cli-plugins/docker-buildx"
      echo "[diann-docker] linked $bp -> ~/.docker/cli-plugins/docker-buildx"
    fi
  fi
  if ! docker buildx version >/dev/null 2>&1; then
    cat >&2 <<'MSG'
[diann-docker] docker buildx is not available, and the image must be built for linux/amd64.
  Fix (either one):
    brew install docker-buildx
    mkdir -p ~/.docker/cli-plugins && ln -sfn "$(brew --prefix)/opt/docker-buildx/bin/docker-buildx" ~/.docker/cli-plugins/docker-buildx
  or use Docker Desktop, which ships buildx. Then re-run this script.
MSG
    exit 8
  fi
fi
echo "[diann-docker] building $TAG from $DF (this takes a few minutes the first time)..."
if docker build --platform linux/amd64 -t "$TAG" -f "$DF" "$CTX"; then
  echo "$TAG" > "$PP_HOME/diann_docker_image"
  echo "[diann-docker] built $TAG  ->  recorded in $PP_HOME/diann_docker_image"
  echo "[diann-docker] re-source activate.sh so DIANN_DOCKER_IMAGE is exported."
else
  echo "[diann-docker] docker build failed. See the output above." >&2
  exit 7
fi
