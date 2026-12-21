# Settings for the Slurm jobs in this directory.
#
# Copy this file, edit every line marked EDIT, and give the copy's path to submit.sh. The copy is
# sourced by submit.sh and, through the SETTINGS variable that submit.sh exports, by every job.

NGEN_SOURCE=/path/to/ngen                        # EDIT: checkout of the exp/init-params-benchmark branch
MPI_BUILD=/path/to/build-mpi                     # EDIT: MPI build of that checkout
WORK=/path/on/lustre/ngen_init_io_testing        # EDIT: on the filesystem being measured

# The hydrofabric that everything is generated for and run on, as written by
#   python3 $NGEN_SOURCE/utilities/init_benchmark/init_bench.py subset --source <full> --out $HYDROFABRIC --vpu all
HYDROFABRIC=$WORK/hydrofabric/superconus_all.gpkg

SCENARIOS="single ensemble"                      # EDIT: scenarios to run, in order
RANKS=256                                        # EDIT: MPI ranks of the timed runs
REPETITIONS=3                                    # timed runs of each variant
CHECK_RANKS=4                                    # MPI ranks of the 300-catchment equivalence check
SRUN="srun"                                      # EDIT if ngen is launched with more, e.g. "srun --mpi=pmix"

# Where the auxiliary GeoPackage is written before being copied into place. Set this to node-local
# storage (e.g. /tmp) if the filesystem of WORK does not support file locking; leave empty otherwise.
AUX_SCRATCH=""

# sbatch options, one per array element. SBATCH_COMMON goes on every job.
SBATCH_COMMON=(--account=EDIT --partition=EDIT)
SBATCH_PARTITION=(--nodes=1 --ntasks=1 --time=00:30:00)
SBATCH_GENERATE=(--nodes=1 --ntasks=1 --cpus-per-task=32 --time=06:00:00)     # EDIT: cores to write files with
SBATCH_CHECK=(--nodes=1 --ntasks="$CHECK_RANKS" --time=00:30:00)
SBATCH_RUN=(--nodes=EDIT --ntasks="$RANKS" --exclusive --time=02:00:00)       # EDIT: nodes for RANKS ranks

# Run at the start of every job: whatever ngen was built with and runs in.
setup_environment() {
    # EDIT, e.g.:
    #   module load gcc mpich netcdf
    #   source /path/to/venv/bin/activate
    ulimit -n "$(ulimit -Hn)"
}
