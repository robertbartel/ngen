#!/usr/bin/env bash
#
# The equivalence check of one scenario: run both variants on 300 catchments with the modules'
# checksums written as catchment output, then compare the checksums with each other and with what
# was generated. Fails, so that nothing after it runs, if any differ.
# Submitted by submit.sh, which sets SETTINGS and SCENARIO.

set -euo pipefail
source "$SETTINGS"
setup_environment

TOOL="$NGEN_SOURCE/utilities/init_benchmark/init_bench.py"

set -x
python3 "$TOOL" run "$WORK/check/$SCENARIO" --check --repetitions 1 --build-dir "$MPI_BUILD" \
    --ranks "$CHECK_RANKS" --launcher "$SRUN -n {ranks}"
python3 "$TOOL" check "$WORK/check/$SCENARIO"
