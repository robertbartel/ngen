#!/usr/bin/env bash
#
# Generate, check and time one or more scenarios, serially and under MPI.
#
# Usage:
#   run_all.sh <hydrofabric.gpkg> <work dir> <scenario> [<scenario> ...]
#
# Settings, from the environment:
#   SERIAL_BUILD   ngen build directory without MPI   (default: /tmp/ipb-serial)
#   MPI_BUILD      ngen build directory with MPI      (default: /tmp/ipb-mpi)
#   RANKS          rank counts to run at, in order; 1 is a serial run with the serial build, anything
#                  else an MPI run with the MPI build  (default: "1 8")
#   LAUNCHER       MPI launcher, {ranks} is replaced  (default: "mpirun -n {ranks}")
#   REPETITIONS    runs of each configuration         (default: 3)
#   CACHE          "warm", "cold" or "cold warm"      (default: "warm")
#   DROP_CACHES    how the page cache gets dropped for cold runs: "prompt" asks at the terminal for
#                  it to be done by hand, "direct" does it from here and needs root (default: "prompt")
#   CHECK_LIMIT    catchments in the equivalence check (default: 300; 0 to skip the check)
#   JOBS           processes writing init configs     (default: all cores)
#   REUSE          1 to keep a scenario's generated inputs if they are there already, e.g. to add cold
#                  runs or another rank count to runs made earlier (default: 0, always regenerate)
#
# The scenario's inputs are written under <work dir>/bench/<scenario>, those of the equivalence check
# under <work dir>/check/<scenario>. See README.md.

set -euo pipefail

if [ $# -lt 3 ]; then
    sed -n '3,24p' "$0" >&2
    exit 2
fi

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TOOL="$HERE/init_bench.py"
HYDROFABRIC="$1"
WORK="$2"
shift 2

SERIAL_BUILD="${SERIAL_BUILD-/tmp/ipb-serial}"
MPI_BUILD="${MPI_BUILD-/tmp/ipb-mpi}"
RANKS="${RANKS-1 8}"
LAUNCHER="${LAUNCHER-mpirun -n {ranks}}"
REPETITIONS="${REPETITIONS-3}"
CACHE="${CACHE-warm}"
DROP_CACHES="${DROP_CACHES-prompt}"
CHECK_LIMIT="${CHECK_LIMIT-300}"
JOBS="${JOBS-$(nproc)}"
REUSE="${REUSE-0}"

for SCENARIO in "$@"; do
    echo "=== $SCENARIO"

    if [ "$REUSE" = 1 ] && [ -f "$WORK/bench/$SCENARIO/generation.json" ]; then
        echo "keeping the inputs already in $WORK/bench/$SCENARIO"
    else
        if [ "$CHECK_LIMIT" -gt 0 ]; then
            python3 "$TOOL" generate --scenario "$SCENARIO" --hydrofabric "$HYDROFABRIC" --out "$WORK/check" \
                --build-dir "$SERIAL_BUILD" --limit "$CHECK_LIMIT" --jobs "$JOBS"
            python3 "$TOOL" run "$WORK/check/$SCENARIO" --check --repetitions 1 --cache warm
            python3 "$TOOL" check "$WORK/check/$SCENARIO"
        fi
        python3 "$TOOL" generate --scenario "$SCENARIO" --hydrofabric "$HYDROFABRIC" --out "$WORK/bench" \
            --build-dir "$SERIAL_BUILD" --jobs "$JOBS"
    fi

    for COUNT in $RANKS; do
        if [ "$COUNT" = 1 ]; then BUILD="$SERIAL_BUILD"; else BUILD="$MPI_BUILD"; fi
        # shellcheck disable=SC2086
        python3 "$TOOL" run "$WORK/bench/$SCENARIO" --build-dir "$BUILD" --ranks "$COUNT" \
            --launcher "$LAUNCHER" --repetitions "$REPETITIONS" --cache $CACHE --drop-caches "$DROP_CACHES"
    done
done

DIRS=()
for SCENARIO in "$@"; do DIRS+=("$WORK/bench/$SCENARIO"); done
python3 "$TOOL" summarize "${DIRS[@]}" --csv "$WORK/bench/timings.csv" | tee "$WORK/bench/summary.md"
