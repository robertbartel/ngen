#!/usr/bin/env bash
#SBATCH --job-name=ngen-init-bench
#SBATCH --nodes=1
#SBATCH --ntasks=8
#SBATCH --time=04:00:00
#SBATCH --output=ngen-init-bench-%j.out
#
# Template for running run_all.sh under Slurm. Set the lines marked EDIT, and the #SBATCH lines above,
# for the machine; --ntasks is the number of MPI ranks.
#
# Submit from anywhere:
#   sbatch run_all.sbatch
#
# Dropping the page cache needs root, which a batch job will not have, so this runs "warm" only. Since
# the first run of each variant comes straight after its inputs were generated, even that one reads
# from a cache that is as warm as the node's memory allows. To approximate a cold run, generate in one
# job and run in a later one on a different node: submit this again with REUSE=1, which keeps the
# inputs that are there (see README.md).

set -euo pipefail

# EDIT: load whatever the ngen builds were made with
# module load gnu openmpi netcdf boost python

NGEN_SOURCE=/path/to/ngen                        # EDIT: checkout of the exp/init-params-benchmark branch
HYDROFABRIC=/path/to/hydrofabric.gpkg            # EDIT: as written by `init_bench.py subset`
WORK=/path/on/the/filesystem/to/measure          # EDIT: where init configs are written and read from

export SERIAL_BUILD=/path/to/build-serial        # EDIT
export MPI_BUILD=/path/to/build-mpi              # EDIT
export RANKS="1 $SLURM_NTASKS"                   # a serial run, then one at every task
export LAUNCHER="srun -n {ranks}"                # EDIT if MPI jobs are launched some other way
export REPETITIONS=3
export CACHE="warm"
export REUSE="${REUSE:-0}"
export JOBS="${SLURM_CPUS_ON_NODE:-8}"

"$NGEN_SOURCE/utilities/init_benchmark/run_all.sh" "$HYDROFABRIC" "$WORK" single ensemble
