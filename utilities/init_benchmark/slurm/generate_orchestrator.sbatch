#!/usr/bin/env bash
#
# Generate one scenario's inputs for runs made with the ensemble orchestrator, in ONE job on ONE node:
#
#   1. generate everything on the node's local /tmp (fast for millions of small files)
#   2. archive the init config files from there, straight to shared storage
#   3. copy the whole scenario directory to shared storage
#   4. count what arrived
#
# It all has to be one job because the node's /tmp does not outlive the job.
#
# Review, edit the lines marked EDIT (and the #SBATCH lines), then:
#
#   sbatch utilities/init_benchmark/slurm/generate_orchestrator.sbatch
#
# This is separate from submit.sh and settings.sh, which are for runs made without the orchestrator.
#
# Leaves, under $WORK:
#   $SCENARIO/                    init config files, aux_params.gpkg, realization configs and
#                                 orchestrator/ (the realization templates and aux_attributes.yaml)
#   bmi_configs_$SCENARIO.tar     the init config files, laid out as the orchestrator's
#                                 build-bmi-tarball would: base/<instance>/<catchment id>.<ext>

#SBATCH --job-name=init_io_generate
#SBATCH --account=ohd
#SBATCH --partition=u1-compute
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=192
#SBATCH --mem=0
#SBATCH --time=04:00:00

set -euo pipefail

NGEN_SOURCE=/path/to/ngen                        # EDIT: checkout of the exp/init-params-benchmark branch
BUILD=/scratch3/NCEPDEV/ohd/Robert.Bartel/ngen_work/cmake_builds/ngen_build_init_params_benchmark   # EDIT if the build is elsewhere
WORK=/scratch3/NCEPDEV/ohd/Robert.Bartel/ngen_work/init_io_testing                                  # where everything ends up
HYDROFABRIC=/scratch4/NCEPDEV/ohd/Austin.Raney/hfv4/fix_divides_flowpath_toid/superconus_ngen_conus_subset_fixed_flowpath_toid_replaced_missing_nexues_with_tnx-4.gpkg
SCENARIO=ensemble

TOOL="$NGEN_SOURCE/utilities/init_benchmark/init_bench.py"
JOBS="${SLURM_CPUS_PER_TASK:-4}"
LOCAL="/tmp/${SLURM_JOB_ID:?run this with sbatch}/init_io"      # node-local, gone when the job ends
ARCHIVE="$WORK/bmi_configs_$SCENARIO.tar"

# Refuse to write over an earlier generation: the runs are only comparable if they all read one.
if [ -e "$WORK/$SCENARIO" ] || [ -e "$ARCHIVE" ]; then
    echo "ERROR: $WORK/$SCENARIO or $ARCHIVE already exists; move or remove it first" >&2
    exit 1
fi

mkdir -p "$LOCAL" "$WORK"

echo "== node $(hostname), $(date -Is): /tmp and memory before"
df -h /tmp
df -i /tmp
free -g

# --- 1. Generate on node-local /tmp ---
# --deploy-dir: the realization configs and templates name paths under $WORK, where step 3 puts the
# files, not under /tmp where they are written.
set -x
python3 "$TOOL" generate --scenario "$SCENARIO" --hydrofabric "$HYDROFABRIC" \
    --out "$LOCAL" --deploy-dir "$WORK" --build-dir "$BUILD" --source-dir "$NGEN_SOURCE" \
    --orchestrator-templates --jobs "$JOBS"
set +x

# What millions of small files take in /tmp, which is what a run that stages them there is charged
echo "== $(date -Is): /tmp and memory after generating"
df -h /tmp
df -i /tmp
free -g

# --- 2. Archive the init config files, from /tmp straight to shared storage ---
# The orchestrator expects its base config directory under base/ in the archive. Its own
# build-bmi-tarball gets that with a link named base and tar -h, so this does the same.
# Written under a temporary name and renamed, so an interrupted job leaves no partial archive.
mkdir "$LOCAL/archive_layout"
ln -s "$LOCAL/$SCENARIO/configs" "$LOCAL/archive_layout/base"
set -x
tar -c -h -f "$ARCHIVE.partial" -C "$LOCAL/archive_layout" base
mv "$ARCHIVE.partial" "$ARCHIVE"
set +x
echo "== $(date -Is): archive written"
ls -l "$ARCHIVE"

# --- 3. Copy the scenario directory to shared storage ---
# Everything but the init config files first; they are few and small.
mkdir -p "$WORK/$SCENARIO/configs"
for item in "$LOCAL/$SCENARIO"/*; do
    if [ "$(basename "$item")" != "configs" ]; then
        cp -r "$item" "$WORK/$SCENARIO/"
    fi
done

# Then the init config files, one copy per instance directory, all at once
copies=()
for directory in "$LOCAL/$SCENARIO/configs"/*; do
    cp -r "$directory" "$WORK/$SCENARIO/configs/" &
    copies+=($!)
done
for copy in "${copies[@]}"; do
    wait "$copy"
done
echo "== $(date -Is): copy finished"

# --- 4. Count what arrived ---
# Directory entries only (ls -f does not stat each file), per instance: generated, then copied.
# The two numbers on each line must be equal. Each is the catchment count plus 2 (the entries
# . and .. are counted).
echo "== init config files per instance: in /tmp, on shared storage"
status=0
for directory in "$LOCAL/$SCENARIO/configs"/*; do
    instance="$(basename "$directory")"
    generated="$(ls -f "$directory" | wc -l)"
    copied="$(ls -f "$WORK/$SCENARIO/configs/$instance" | wc -l)"
    echo "$instance $generated $copied"
    if [ "$generated" != "$copied" ]; then status=1; fi
done
ls -l "$WORK/$SCENARIO" "$WORK/$SCENARIO/orchestrator"

rm -rf "$LOCAL"
echo "== $(date -Is): done, status $status"
exit "$status"
