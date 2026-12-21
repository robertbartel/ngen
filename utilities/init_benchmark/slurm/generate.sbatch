#!/usr/bin/env bash
#
# Write the inputs of both variants of one scenario: for 300 catchments under $WORK/check, for the
# equivalence check, and for the whole hydrofabric under $WORK/bench, for the timed runs.
# Submitted by submit.sh, which sets SETTINGS and SCENARIO.

set -euo pipefail
source "$SETTINGS"
setup_environment

TOOL="$NGEN_SOURCE/utilities/init_benchmark/init_bench.py"
JOBS="${SLURM_CPUS_PER_TASK:-1}"
SCRATCH=()
if [ -n "$AUX_SCRATCH" ]; then SCRATCH=(--aux-scratch "$AUX_SCRATCH"); fi

set -x
python3 "$TOOL" generate --scenario "$SCENARIO" --hydrofabric "$HYDROFABRIC" --out "$WORK/check" \
    --build-dir "$MPI_BUILD" --limit 300 --jobs "$JOBS" ${SCRATCH[@]+"${SCRATCH[@]}"}
python3 "$TOOL" generate --scenario "$SCENARIO" --hydrofabric "$HYDROFABRIC" --out "$WORK/bench" \
    --build-dir "$MPI_BUILD" --jobs "$JOBS" ${SCRATCH[@]+"${SCRATCH[@]}"}
