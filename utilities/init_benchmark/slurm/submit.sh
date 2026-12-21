#!/usr/bin/env bash
#
# Submit the whole measurement to Slurm as a chain of jobs, each waiting for the one before, so that
# only one runs at a time.
#
# Usage:
#   submit.sh <settings file>             print the sbatch commands, submit nothing
#   submit.sh <settings file> --submit    submit them
#
# The chain:
#   partition                     the partition config for RANKS ranks
#   for each scenario in SCENARIOS:
#     generate                    the scenario's inputs, for the check and for the timed runs
#     check                       the equivalence check on 300 catchments
#     file 1 .. REPETITIONS       timed runs of the file variant
#     params 1 .. REPETITIONS     timed runs of the params variant
#
# A job up to and including a scenario's first timed run starts only if the one before it succeeded
# (afterok). The other timed runs, and the next scenario's generate, start when the one before has
# ended whether it succeeded or not (afterany), so one failed run does not stop the rest. If a job
# with afterok after it fails, the jobs waiting on it stay pending with the reason
# DependencyNeverSatisfied; remove them with scancel.
#
# Each job's own output goes to $WORK/logs/<job name>-<job id>.out.

set -euo pipefail

if [ $# -lt 1 ] || [ $# -gt 2 ] || { [ $# -eq 2 ] && [ "$2" != "--submit" ]; }; then
    sed -n '3,23p' "$0" >&2
    exit 2
fi

SETTINGS="$(realpath "$1")"
MODE="${2:-}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$SETTINGS"

if [ "$MODE" = "--submit" ]; then
    mkdir -p "$WORK/logs"
fi

# submit <job name> <dependency, or ""> <exported variables, or ""> <script> <sbatch options ...>
# Shows the sbatch command and, when submitting, runs it. The job's id is left in JOB; in a dry run it
# is the job's name in angle brackets, so that the dependencies can be read.
JOB=""
submit() {
    local name="$1" dependency="$2" variables="$3" script="$4"
    shift 4
    local command=(sbatch --parsable "${SBATCH_COMMON[@]}" "$@" --job-name="$name"
                   --output="$WORK/logs/%x-%j.out" --export="ALL,SETTINGS=$SETTINGS${variables:+,$variables}")
    if [ -n "$dependency" ]; then
        command+=(--dependency="$dependency")
    fi
    command+=("$HERE/$script")
    echo "# $name: ${dependency:-no dependency}"
    echo "${command[*]}"
    if [ "$MODE" = "--submit" ]; then
        JOB="$("${command[@]}")"
        JOB="${JOB%%;*}"
        echo "  -> job $JOB"
    else
        JOB="<$name>"
    fi
}

submit init-partition "" "" partition.sbatch "${SBATCH_PARTITION[@]}"
DEPENDENCY="afterok:$JOB"

for SCENARIO in $SCENARIOS; do
    submit "init-$SCENARIO-generate" "$DEPENDENCY" "SCENARIO=$SCENARIO" generate.sbatch "${SBATCH_GENERATE[@]}"
    submit "init-$SCENARIO-check" "afterok:$JOB" "SCENARIO=$SCENARIO" check.sbatch "${SBATCH_CHECK[@]}"
    DEPENDENCY="afterok:$JOB"
    for VARIANT in file params; do
        for REPETITION in $(seq 1 "$REPETITIONS"); do
            submit "init-$SCENARIO-$VARIANT-$REPETITION" "$DEPENDENCY" \
                "SCENARIO=$SCENARIO,VARIANT=$VARIANT,REPETITION=$REPETITION" run.sbatch "${SBATCH_RUN[@]}"
            DEPENDENCY="afterany:$JOB"
        done
    done
done

if [ "$MODE" != "--submit" ]; then
    echo
    echo "Nothing was submitted. Run again with --submit to submit these."
fi
