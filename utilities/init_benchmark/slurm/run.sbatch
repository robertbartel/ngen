#!/usr/bin/env bash
#
# One timed ngen run of one variant of one scenario, on the whole hydrofabric.
# Submitted by submit.sh, which sets SETTINGS, SCENARIO, VARIANT (file or params) and REPETITION.
#
# Leaves in $WORK/bench/$SCENARIO/runs:
#   <label>.info     the job, its nodes, start and finish times and the ngen revision
#   <label>.stdout   ngen's standard output, with an INIT_BENCH line per phase of init per rank
#   <label>.stderr   ngen's standard error

set -euo pipefail
source "$SETTINGS"
setup_environment

SCENARIO_DIR="$WORK/bench/$SCENARIO"
PARTITIONS="$WORK/hydrofabric/partitions_$RANKS.json"
LABEL="${VARIANT}_r${RANKS}_${REPETITION}"

mkdir -p "$SCENARIO_DIR/runs"
cd "$SCENARIO_DIR"
{
    echo "job=${SLURM_JOB_ID:-}"
    echo "nodes=${SLURM_JOB_NODELIST:-}"
    echo "ngen_revision=$(git -C "$NGEN_SOURCE" rev-parse HEAD)"
    echo "started=$(date -Is)"
} > "runs/$LABEL.info"

# Puts the test BMI modules in benchmark mode: no input variables, and a checksum of their init values
export TEST_BMI_INIT_BENCH=1

set -x
$SRUN -n "$RANKS" "$MPI_BUILD/ngen" "$HYDROFABRIC" all "$HYDROFABRIC" all "realization_$VARIANT.json" "$PARTITIONS" \
    > "runs/$LABEL.stdout" 2> "runs/$LABEL.stderr"
set +x

echo "finished=$(date -Is)" >> "runs/$LABEL.info"
python3 "$NGEN_SOURCE/utilities/init_benchmark/init_bench.py" phases "runs/$LABEL.stdout"
