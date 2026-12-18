#!/usr/bin/env bash
#
# Generate, check and time one or more scenarios, serially and under MPI.
#
# Usage:
#   run_all.sh <hydrofabric.gpkg> <work dir> <scenario> [<scenario> ...]
#
# Settings, from the environment:
#   SERIAL_BUILD   ngen build directory without MPI   (default: /tmp/ipb-serial)
#   MPI_BUILD      ngen build directory with MPI      (default: /tmp/ipb-mpi; empty to skip MPI runs)
#   RANKS          MPI ranks                          (default: 8)
#   LAUNCHER       MPI launcher, {ranks} is replaced  (default: "mpirun -n {ranks}")
#   REPETITIONS    runs of each configuration         (default: 3)
#   CACHE          "cold", "warm" or "cold warm"      (default: "cold warm")
#   CHECK_LIMIT    catchments in the equivalence check (default: 300; 0 to skip the check)
#   JOBS           processes writing init configs     (default: all cores)
#
# The scenario's inputs are written under <work dir>/bench/<scenario>, those of the equivalence check
# under <work dir>/check/<scenario>. See README.md.

set -euo pipefail

if [ $# -lt 3 ]; then
    sed -n '3,20p' "$0" >&2
    exit 2
fi

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TOOL="$HERE/init_bench.py"
HYDROFABRIC="$1"
WORK="$2"
shift 2

SERIAL_BUILD="${SERIAL_BUILD-/tmp/ipb-serial}"
MPI_BUILD="${MPI_BUILD-/tmp/ipb-mpi}"
RANKS="${RANKS-8}"
LAUNCHER="${LAUNCHER-mpirun -n {ranks}}"
REPETITIONS="${REPETITIONS-3}"
CACHE="${CACHE-cold warm}"
CHECK_LIMIT="${CHECK_LIMIT-300}"
JOBS="${JOBS-$(nproc)}"

for SCENARIO in "$@"; do
    echo "=== $SCENARIO"

    if [ "$CHECK_LIMIT" -gt 0 ]; then
        python3 "$TOOL" generate --scenario "$SCENARIO" --hydrofabric "$HYDROFABRIC" --out "$WORK/check" \
            --build-dir "$SERIAL_BUILD" --limit "$CHECK_LIMIT" --jobs "$JOBS"
        python3 "$TOOL" run "$WORK/check/$SCENARIO" --check --repetitions 1 --cache warm
        python3 "$TOOL" check "$WORK/check/$SCENARIO"
    fi

    python3 "$TOOL" generate --scenario "$SCENARIO" --hydrofabric "$HYDROFABRIC" --out "$WORK/bench" \
        --build-dir "$SERIAL_BUILD" --jobs "$JOBS"
    # shellcheck disable=SC2086
    python3 "$TOOL" run "$WORK/bench/$SCENARIO" --repetitions "$REPETITIONS" --cache $CACHE
    if [ -n "$MPI_BUILD" ]; then
        # shellcheck disable=SC2086
        python3 "$TOOL" run "$WORK/bench/$SCENARIO" --build-dir "$MPI_BUILD" --ranks "$RANKS" \
            --launcher "$LAUNCHER" --repetitions "$REPETITIONS" --cache $CACHE
    fi
done

DIRS=()
for SCENARIO in "$@"; do DIRS+=("$WORK/bench/$SCENARIO"); done
python3 "$TOOL" summarize "${DIRS[@]}" --csv "$WORK/bench/timings.csv" | tee "$WORK/bench/summary.md"
