#!/usr/bin/env bash
# =============================================================================
# diann_docker.sh  --  Run DIA-NN's Linux build in a container on a Mac, taking the
# same arguments as diann-linux, so a search command reads the same on a Mac as on HIVE.
#
# DIA-NN has no macOS build. build_diann_docker.sh builds an image from DIA-NN's own
# Dockerfile; this script runs it:
#   - as linux/amd64 (DIA-NN ships x86-64 Linux only; on Apple silicon the container
#     runs through Rosetta when the container runtime has it enabled, else QEMU);
#   - with every folder the arguments name mounted at the SAME path inside the
#     container, so absolute paths (--f, --fasta, --lib, --out, --temp, --cfg) mean the
#     same thing on both sides, and the working directory too;
#   - after checking that each of those folders is visible inside the container. Colima
#     shares only the home folder by default, and a folder it does not share appears
#     EMPTY in the container with no error: a search would then find no files. This
#     script stops with exit 3 and names the folder and the fix instead.
#
#   Usage: diann_docker.sh [diann-linux arguments ...]
#   Image: $DIANN_DOCKER_IMAGE, else the tag in ~/.proteomics-pipeline/diann_docker_image.
#   Exit:  2 no image or no docker; 3 a folder is not shared with the container runtime;
#          otherwise DIA-NN's own exit status.
# =============================================================================
set -u
PP_HOME="${PROTEOMICS_PIPELINE_HOME:-$HOME/.proteomics-pipeline}"
IMAGE="${DIANN_DOCKER_IMAGE:-}"
[ -z "$IMAGE" ] && [ -f "$PP_HOME/diann_docker_image" ] && IMAGE="$(head -n1 "$PP_HOME/diann_docker_image")"
if [ -z "$IMAGE" ]; then
  echo "[diann-docker] no DIA-NN image: run build_diann_docker.sh first." >&2; exit 2
fi
# No engine answering on an Apple-silicon Mac (Colima stops when the Mac restarts): start one,
# here and only here, when a DIA-NN search needs it. setup_colima.sh leaves a running engine
# alone and says what it did.
if [ "$(uname -s)" = Darwin ] && [ "$(uname -m)" = arm64 ] && ! docker info >/dev/null 2>&1 \
   && [ -f "$(dirname "$0")/setup_colima.sh" ]; then
  bash "$(dirname "$0")/setup_colima.sh" >&2 || true
fi
if ! command -v docker >/dev/null 2>&1 || ! docker info >/dev/null 2>&1; then
  echo "[diann-docker] docker is not running. Start it (Colima: 'colima start'; or open Docker Desktop)." >&2; exit 2
fi
PLATFORM="${DIANN_DOCKER_PLATFORM:-linux/amd64}"

# The folders to mount: the working directory, and for every argument that is an
# absolute path, the folder itself (an existing directory) or its parent. An output
# whose parent does not exist yet is created first, as diann-linux would expect it to be.
dirs=("$PWD")
for a in "$@"; do
  case "$a" in
    /*)
      if [ -d "$a" ]; then d="$a"; else d="$(dirname "$a")"; mkdir -p "$d" 2>/dev/null || true; fi
      dirs+=("$d") ;;
  esac
done
# One mount per folder; drop folders already inside another mounted one.
sorted=$(printf '%s\n' "${dirs[@]}" | awk 'NF' | sort -u)
mounts=()
while IFS= read -r d; do
  [ -z "$d" ] && continue
  covered=0
  for m in "${mounts[@]:-}"; do
    [ -n "$m" ] && case "$d/" in "$m"/*) covered=1 ;; esac
  done
  [ "$covered" = 0 ] && mounts+=("$d")
done <<EOF
$sorted
EOF

# Visibility check: a folder the runtime does not share shows up empty inside.
vargs=()
for m in "${mounts[@]}"; do vargs+=(-v "$m:$m"); done
for m in "${mounts[@]}"; do
  probe="$m/.diann_docker_probe.$$"
  if ! ( : > "$probe" ) 2>/dev/null; then
    # A read-only folder: check that something we can see on the Mac is seen inside.
    first="$(ls -A "$m" 2>/dev/null | head -n1)"
    [ -z "$first" ] && continue
    probe="$m/$first"; made=0
  else
    made=1
  fi
  if ! docker run --rm --platform "$PLATFORM" -v "$m:$m" --entrypoint /bin/sh "$IMAGE" \
       -c 'test -e "$1"' sh "$probe" >/dev/null 2>&1; then
    [ "$made" = 1 ] && rm -f "$probe"
    echo "[diann-docker] $m is not visible inside the container (it would look empty to DIA-NN)." >&2
    if command -v colima >/dev/null 2>&1 && colima status >/dev/null 2>&1; then
      echo "  Colima shares only the folders it was started with. Restart it sharing this one:" >&2
      echo "    colima stop && colima start --mount \"$HOME:w\" --mount \"$m\" [your other --mount, --cpu, --memory flags]" >&2
      echo "  (a plain --mount is read-only, right for raw-data folders; use --mount \"$m:w\" for a folder DIA-NN writes to.)" >&2
    else
      echo "  Share the folder with Docker (Docker Desktop: Settings > Resources > File sharing)." >&2
    fi
    exit 3
  fi
  [ "$made" = 1 ] && rm -f "$probe"
done

exec docker run --rm --platform "$PLATFORM" "${vargs[@]}" -w "$PWD" \
  --entrypoint /bin/sh "$IMAGE" -c 'exec /diann-*/diann-linux "$@"' diann "$@"
