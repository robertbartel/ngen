# Init benchmark: init config files versus framework-passed parameters

This directory, and the branch it is on, exist to answer one question: how much of ngen's
initialization time goes to BMI modules reading per-catchment init config files, and what would be
gained if the framework passed those values to the modules itself?

Two ways of initializing are compared, on otherwise identical runs.

| Variant | How a module instance gets its values |
|---|---|
| `file` | The standard BMI way. `init_config` names a file per catchment (`.../{{id}}.ini`), which the module opens and parses in `Initialize`. |
| `params` | `init_config` is `""`, so no file is opened. The values are columns of tables in an auxiliary GeoPackage, joined onto the catchments by `auxiliary_hydrofabric_attributes` and passed to the module with `SetValue` through `model_params` (`"source": "hydrofabric"`), as is done for calibration. |

The branch is `exp/init-params-benchmark`, off master at `8ccd19bf26`. It is a throwaway branch for
this measurement and is not meant to be merged.

## Contents

| File | What it is |
|---|---|
| `init_bench.py` | All the tooling, as subcommands: `preflight`, `subset`, `generate`, `run`, `check`, `summarize`, `phases`. Standard library only, Python 3.8 or later. |
| `scenarios.json` | The scenarios: which module instances each catchment's formulation has. |
| `run_all.sh` | Generates, checks and times scenarios, serially and under MPI, by calling `init_bench.py`. |
| `slurm/` | For a cluster: a settings file, one small batch script per step, and `submit.sh`, which submits them as a chain. See "On a Slurm cluster". Also `generate_orchestrator.sbatch`, for runs made with the ensemble orchestrator; see "With the ensemble orchestrator". |
| `README.md` | This record. |

## What the branch changes in ngen

Each is its own commit.

1. **`src/bmi/Bmi_Adapter.cpp`: an empty `init_config` means no init config file.** The adapter base
   class checked that `init_config` named a readable file, in its constructor and again in
   `Initialize()`. Both checks are skipped for an empty string, which is passed on to the model's
   `Initialize`. `init_config` stays a required key. This covers all four languages' adapters.
2. **`src/NGen.cpp`: phase timers.** At the end of each phase of init, every rank writes a line

   ```
   INIT_BENCH rank=0 phase=formulations wall_s=1.5 maxrss_kb=... inblock=... oublock=... rchar=... syscr=...
   ```

   `wall_s` is that phase's wall time. The rest are totals for the process so far: peak resident set
   size and block input and output counts from `getrusage()`, and bytes read and read system calls
   from `/proc/self/io`. The phases, in order:

   | Phase | What it covers |
   |---|---|
   | `hydrofabric_read` | Reading the nexus and divides layers. |
   | `config_parse` | Parsing the realization config. |
   | `aux_attribute_join` | Joining the auxiliary tables onto the catchments (`params` only; near zero for `file`). |
   | `formulations` | `Formulation_Manager::read`: for every catchment, resolving `model_params` against its feature, constructing every module, `Initialize`, and `SetValue` of the `model_params`. |
   | `remaining_init` | Everything else up to the start of the simulation. |
   | `init_total` | All of the above; the same span as the existing `NGen::init` timing. |

3. **The test BMI modules (`extern/test_bmi_c`, `test_bmi_cpp`, `test_bmi_fortran`, `test_bmi_py`),
   one commit each.** The same three things in each language:

   - **No init config file.** `Initialize("")` reads nothing and leaves defaults in place.
   - **More init values, all settable.** A bank of 32 generic double params, `INIT_PARAM_01` ..
     `INIT_PARAM_32`, which do nothing but be initialized. Each can be given in the init config file
     or set with `SetValue`. The modules' existing init config values are settable by name too:
     `epoch_start_time`, `num_time_steps`, `time_step_size` and `model_end_time` in C, C++ and
     Fortran; `time_step_seconds` and `initial_time` in Python. Setting one keeps what `Initialize`
     derives from it in step.
   - **Benchmark mode**, when `TEST_BMI_INIT_BENCH` is set in the environment. The module advertises
     no input variables, so a run needs no forcing. One output variable reports a checksum of the
     init values (the existing config values, plus each bank member times its number), which is how
     the two variants are shown to initialize the same state. It is `OUTPUT_VAR_2`, except in Fortran
     where that is single precision and `OUTPUT_VAR_1` is used.

   Without the environment variable, and with a config file, the modules behave as before; the
   existing BMI test suites pass unchanged. Each adapter test file gained tests of the new behaviour.

   Per language, the init config file's form:

   | Language | File | Bank entries |
   |---|---|---|
   | C, C++ | `key=value` lines | `INIT_PARAM_07=12.5` |
   | Fortran | namelist `&test` | `init_param(7) = 12.5` (one array) |
   | Python | YAML | `INIT_PARAM_07: 12.5` |

## Design decisions

These were settled before any code was written.

- **Where the result has to hold.** The slowness that prompted this was seen on another machine with
  a different kind of filesystem. Per-catchment file cost is mostly filesystem metadata work, so
  numbers from one filesystem do not transfer to another. Everything here is therefore parameterized
  and regenerates its own inputs, so that the same experiment runs anywhere; the local numbers are a
  first data point, not the conclusion.
- **Base.** Local master, which has the auxiliary attribute join and the v4 hydrofabric readers.
- **Hydrofabric.** The v4 "superconus" hydrofabric, or one with the same catchments.
- **Params per module.** 25 values per module instance by default, about what CFE takes: the
  module's own config values plus enough of the bank to make 25. It is a `generate` option
  (`--param-count`), not a build setting, so one build serves any count up to 35 (34 for Python).
- **Numeric values only.** `model_params` passes integers and reals, not strings. Real modules also
  take strings (scheme names, file paths). That is a gap in the mechanism, noted and not worked
  around.
- **Scenarios.** `single` is one formulation of four modules (C++, Fortran, C, C). `ensemble` is
  three conceptual members of those four, plus one Python module: 13 module instances per catchment
  in one `bmi_multi` formulation, each with its own init config file and its own auxiliary table.
  How the members' modules are linked to each other is not replicated, since it does not bear on
  init. `all_c`, `all_cpp`, `all_fortran` and `all_python` are 13 instances of one language, to see
  what each language's reader costs.
- **Auxiliary GeoPackage layout.** One table per module instance, all in one GeoPackage separate
  from the hydrofabric. That is how per-module parameter tables would arrive in practice, and it is
  the most join work, so the `params` variant is not flattered. `--aux-layout single_table` puts
  everything in one wide table instead, as a sensitivity check.
- **Values.** A pure function of the seed, catchment id and instance name, so the config files, the
  auxiliary tables and the expected checksums agree on any machine and nothing needs copying
  between machines. They vary per catchment. Every real is a multiple of 1/8, exact in binary and in
  a short decimal, so the checksum is exact however the values are written, parsed and summed.
- **What is kept out of the measurement.** No forcing (`NullForcingProvider`; the modules advertise
  no inputs), no catchment or nexus output files, no routing. The simulation is two time steps.
- **Measures.** Wall time of init with the phase breakdown, peak memory, and read counts.
- **Cold and warm.** Each configuration is run with the page cache as earlier runs left it (`warm`)
  and, where it can be arranged, with it dropped before every run (`cold`). Dropping it needs root.
  The tooling never uses `sudo`: for a cold run it stops and asks at the terminal for the cache to
  be dropped by hand, and checks that it shrank. (`--drop-caches direct` does it without asking, for
  when the tool itself is run as root.)
- **Serial and MPI.** Both; the rank count is a parameter.

## Things found along the way that affect the measurement

- **The `file` variant's framework overhead.** For every module instance the adapter checks the
  init config file is readable twice (constructor and `Initialize()`), before the module itself
  opens it. The C module opens it twice more (once to count lines, once to parse). These are part of
  what the `file` variant costs.
- **The auxiliary join reads whole tables.** `join_attributes` runs `SELECT * FROM <table>` and
  matches rows to catchments in memory. Under MPI every rank reads every row of every table, not
  just its partition's.
- **Stale `divides.flowpath_toid` in the superconus build.** In the Aug 28 2026 build that column
  disagrees with `flowpaths.flowpath_toid`, which is the correct one, and ngen's v4.0 reader uses
  the divides column. `init_bench.py subset` rewrites the column from the flowpaths layer by
  default, and leaves out divides with no downstream nexus (ngen requires each catchment to have
  one). For VPU 10U that leaves out 975 of 53,460 divides.
- **Unit conversion warnings.** ngen converts a formulation's main output variable to metres, and it
  has to be an output of the last module. Only the C module's checksum output is in metres, so the
  scenarios are ordered to end with a C module. `all_cpp`, `all_fortran` and `all_python` cannot be,
  and write a warning per catchment and time step to standard error during the simulation (not
  during init).
- **The C test module leaked a file descriptor per instance.** Its config reader never closed the
  file, so a run with more C module instances than the open file limit (4,096 where this was
  found) failed part way through creating formulations with "Too many open files". Fixed on this
  branch in its own commit; master has the leak.
- **Memory.** Every module instance of every catchment is its own object with its own adapter and
  variable bookkeeping, and under MPI every rank also reads the whole nexus layer. Peak memory is
  what limits the scale a machine can run; `summarize` reports it so that a small run can be
  extrapolated before a large one is tried.
- **`model_end_time` in the C and C++ config readers** is assigned to the time step size (an
  existing slip in the test modules). The generated configs do not use it.

## Procedure

Everything below is run from the ngen source directory, in a shell with whatever environment ngen
is built and run in (compiler and MPI modules, Python virtual environment). These are used
throughout:

```bash
T=utilities/init_benchmark/init_bench.py
WORK=/path/on/the/filesystem/to/measure     # init config files are written and read here
SERIAL_BUILD=/path/to/build-serial          # ngen build directories; anywhere
MPI_BUILD=/path/to/build-mpi
SOURCE_HF=/path/to/superconus_ngen_conus_subset.gpkg
export SERIAL_BUILD MPI_BUILD               # run_all.sh reads these
```

### 0. Preflight

```bash
python3 $T preflight --work $WORK --hydrofabric $SOURCE_HF
```

Reports the machine's cores and memory, open file limit, tool versions, the filesystem `$WORK` is on
with its free space and inodes, a quick small-file timing on it, and what the hydrofabric holds
(including whether `divides.flowpath_toid` agrees with the flowpaths layer and how many files each
scenario would need for all of it). It is also written to `$WORK/preflight.json`, as part of the
record. It changes nothing else. Run it again with `--build-dir $SERIAL_BUILD $MPI_BUILD` after
building to confirm the builds have what is needed.

### 1. Build

Two Release builds, the same flags apart from MPI:

```bash
FLAGS="-DCMAKE_BUILD_TYPE=Release -DNGEN_WITH_BMI_C=ON -DNGEN_WITH_BMI_FORTRAN=ON -DNGEN_WITH_PYTHON=ON \
  -DNGEN_WITH_ROUTING=ON -DNGEN_WITH_UDUNITS=ON -DUDUNITS_QUIET=ON -DNGEN_WITH_SQLITE=ON \
  -DNGEN_WITH_NETCDF=ON -DNGEN_WITH_TESTS=ON"
TARGETS="ngen partitionGenerator testbmicmodel testbmicppmodel testbmifortranmodel"

git submodule update --init extern/pybind11 extern/bmi-cxx test/googletest extern/netcdf-cxx4/netcdf-cxx4

cmake -S . -B $SERIAL_BUILD $FLAGS -DNGEN_WITH_MPI=OFF
cmake --build $SERIAL_BUILD --target $TARGETS -- -j 8

cmake -S . -B $MPI_BUILD $FLAGS -DNGEN_WITH_MPI=ON
cmake --build $MPI_BUILD --target $TARGETS -- -j 8
```

The Python test module needs `numpy`, `pandas`, `pyyaml` and `bmipy` in the Python that ngen is built
against. If CMake picks a Python without NumPy, name the right one with
`-DPython_EXECUTABLE=/path/to/python3`.

To confirm the module changes, build and run the BMI test suites from the build directory:

```bash
cmake --build $SERIAL_BUILD --target test_bmi_c test_bmi_cpp test_bmi_fortran test_bmi_python test_bmi_multi -- -j 8
(cd $SERIAL_BUILD && for t in test_bmi_c test_bmi_cpp test_bmi_fortran test_bmi_python test_bmi_multi; do ./test/$t; done)
```

### 2. Prepare the hydrofabric

Cut the divides and nexus layers of the VPUs wanted out of the full hydrofabric, with a consistent
divide-to-nexus linkage. `--vpu all` does the same for every VPU.

```bash
HF=$WORK/hydrofabric/superconus_vpu10U.gpkg
python3 $T subset --source $SOURCE_HF --out $HF --vpu 10U
```

A report of what was kept is written next to the output, as `<out>.json`.

### 3. Run a scenario end to end

```bash
RANKS="1 8 16" utilities/init_benchmark/run_all.sh $HF $WORK single ensemble 2>&1 | tee $WORK/run_all.log
```

For each scenario this does steps 3a to 3d below, then 3e over all of them. Settings come from the
environment (`SERIAL_BUILD`, `MPI_BUILD`, `RANKS`, `LAUNCHER`, `REPETITIONS`, `CACHE`,
`DROP_CACHES`, `CHECK_LIMIT`, `JOBS`, `REUSE`); see the top of the script. By default the runs are
warm only, so it can be left unattended. On a cluster, see "On a Slurm cluster" below instead.

The steps can also be run one at a time:

**3a. Equivalence check on a sample.** Generates both variants for 300 catchments spread through the
hydrofabric, runs each once with the checksums written as catchment output, and compares them with
each other and with what was generated.

```bash
python3 $T generate --scenario ensemble --hydrofabric $HF --out $WORK/check --build-dir $SERIAL_BUILD --limit 300
python3 $T run $WORK/check/ensemble --check --repetitions 1 --cache warm
python3 $T check $WORK/check/ensemble
```

**3b. Generate the full scenario.** Writes, under `$WORK/bench/<scenario>/`:

| Path | What |
|---|---|
| `configs/<instance>/<catchment id>.<ext>` | The init config files of the `file` variant. |
| `aux_params.gpkg` | The auxiliary GeoPackage of the `params` variant. |
| `realization_file.json`, `realization_params.json` | The realization configs that are timed. |
| `realization_*_check.json` | The same with the checksums as catchment output. |
| `catchment_ids.txt` | The catchments generated for. |
| `generation.json` | What was generated, from what, by which command and revision. |

```bash
python3 $T generate --scenario ensemble --hydrofabric $HF --out $WORK/bench --build-dir $SERIAL_BUILD
```

**3c. Timed serial runs.** Each variant three times, warm.

```bash
python3 $T run $WORK/bench/ensemble --repetitions 3
```

**3d. Timed MPI runs.** The partition config is made with ngen's `partitionGenerator` if not given.

```bash
python3 $T run $WORK/bench/ensemble --build-dir $MPI_BUILD --ranks 8 --repetitions 3
```

Every run leaves `runs/<label>.stdout`, `.stderr` and `.json` in the scenario's directory. The JSON
has the exact command, host, revision, return code and every rank's phase reports.

**3e. Summarize.**

```bash
python3 $T summarize $WORK/bench/single $WORK/bench/ensemble --csv $WORK/bench/timings.csv
```

Prints a Markdown table with one row per scenario, catchment count, rank count, cache state and
variant, and writes every phase report of every run and rank to the CSV. In the table, a phase's
time is the slowest rank's, and the figure for a configuration is the median of its runs. Runs
accumulate in a scenario's `runs/` directory, so the table covers everything run so far.

**3f. Cold runs.** Done at a terminal, since each one waits for the page cache to be dropped by hand.
Before every cold run the tool prints the command to run in another terminal,

```bash
sync; echo 3 | sudo tee /proc/sys/vm/drop_caches
```

waits for Enter, and checks that the cache shrank. Typing `skip` leaves out the rest of that
variant's cold runs.

```bash
python3 $T run $WORK/bench/ensemble --cache cold --repetitions 2
python3 $T run $WORK/bench/ensemble --cache cold --repetitions 2 --build-dir $MPI_BUILD --ranks 8
```

### Notes on running elsewhere

- **Cold runs need someone with root** to drop the page cache by hand (step 3f). Where nobody can,
  leave them out. On a parallel filesystem the client's cache is not the only one in play anyway;
  generating in one job and running in a later one, on another node, is a closer approximation of
  cold (`REUSE=1` keeps the generated inputs).
- **Check the open file limit** (`ulimit -n`; `preflight` reports it). With the C module's leak fixed
  nothing here holds files open, but a real formulation's modules might.
- **Memory decides the scale.** Run a VPU first and extrapolate from the `maxrss_mb` column before
  generating for the whole hydrofabric.
- **The realization configs hold absolute paths** to the init config files, the auxiliary
  GeoPackage, the test module libraries and the Python test module, so they are regenerated per
  machine, not copied.
- **The test module libraries come from the build named to `generate`.** The MPI runs use the MPI
  build's `ngen` and `partitionGenerator` with those same libraries, which have nothing MPI-specific
  in them.
- **Scale.** The `file` variant needs one small file per module instance per catchment: for the
  whole superconus hydrofabric (about 540,000 catchments), 2.2 million files for `single` and 7
  million for `ensemble`.

## On a Slurm cluster

On a cluster the steps are separate jobs, so that each can be looked at on its own, and a timed run
is a batch script whose body is one `srun ngen ...` line. Everything is in `slurm/`:

| File | What it does |
|---|---|
| `settings.example.sh` | Every site-specific setting: paths, scenarios, rank count, `sbatch` options, environment set-up. Copy and edit. |
| `partition.sbatch` | Runs `partitionGenerator` once, for the rank count of the timed runs. |
| `generate.sbatch` | `init_bench.py generate` for one scenario: for 300 catchments (the check) and for the whole hydrofabric. |
| `check.sbatch` | The equivalence check: both variants on the 300 catchments, then `init_bench.py check`. Fails if any checksum differs. |
| `run.sbatch` | One timed `ngen` run of one variant. Leaves `<variant>_r<ranks>_<n>.stdout`, `.stderr` and `.info` (job id, nodes, times, revision) in the scenario's `runs/`. |
| `submit.sh` | Submits all of the above as a chain with `--dependency`, so that only one job runs at a time. Without `--submit` it only prints the `sbatch` commands. |

Only an MPI build is needed. There are no cold runs: the page cache cannot be dropped on a compute
node, and on a parallel filesystem the servers have caches of their own. Repetitions are separate
jobs, and each records the nodes it ran on, since a repeat on nodes that have just read the files
is not the same as a first read.

### Before anything is submitted

Things to look at by hand, in place of `preflight`:

```bash
lfs quota -h -u $USER $WORK        # file count quota: `ensemble` needs 13 files per catchment
lfs getstripe -d $WORK             # stripe count; whether small files are kept on the metadata target
mount | grep -i lustre             # flock or localflock among the options? (see AUX_SCRATCH)
sinfo -o "%P %D %c %m %l"          # partitions: nodes, cores and memory per node, time limit
srun -n 1 bash -c 'ulimit -n; nproc; free -g | head -2'
```

### Steps

1. Build the MPI configuration and run the BMI test suites (Procedure, step 1).
2. Write the hydrofabric for all VPUs. It reads the whole source file, so do it in an allocation
   or a job, not on a login node:

   ```bash
   python3 utilities/init_benchmark/init_bench.py subset --source $SOURCE_HF \
       --out $WORK/hydrofabric/superconus_all.gpkg --vpu all
   ```

3. Copy `slurm/settings.example.sh` to somewhere outside the checkout and edit every line marked
   `EDIT`.
4. Print what would be submitted, and read it:

   ```bash
   utilities/init_benchmark/slurm/submit.sh /path/to/settings.sh
   ```

5. Submit:

   ```bash
   utilities/init_benchmark/slurm/submit.sh /path/to/settings.sh --submit
   squeue -u $USER -o "%.10i %.28j %.10T %.20E %R"
   ```

6. As jobs finish, each one's output is in `$WORK/logs/<job name>-<job id>.out`. A timed run's ends
   with its row of the results table. For all runs of a scenario together:

   ```bash
   python3 utilities/init_benchmark/init_bench.py phases $WORK/bench/ensemble/runs/*.stdout
   ```

To run a single step by hand in an allocation instead, set the variables `submit.sh` would have
exported and run the script with `bash`:

```bash
SETTINGS=/path/to/settings.sh SCENARIO=ensemble VARIANT=file REPETITION=1 \
    bash utilities/init_benchmark/slurm/run.sbatch
```

## With the ensemble orchestrator

On a system where ngen is normally run through the ensemble orchestrator, the timed runs can be made
with it instead of with `slurm/run.sbatch`, so that they go through the same job script, node-local
staging and resource requests as production runs. `generate` and `phases` are still used; `subset`,
`partition.sbatch`, `check.sbatch`, `run.sbatch` and `submit.sh` are not. The orchestrator's configs
for a set of such runs are kept with the orchestrator, not here.

The orchestrator can read a run's inputs from shared storage or stage them on every node first, so
each variant has two placements, and `generate --orchestrator-templates` writes a realization
template for each of the four in the scenario's `orchestrator/` directory:

| Template | Variant | Where the values are read from | What the orchestrator's config needs |
|---|---|---|---|
| `template_file_shared.json` | `file` | The init config files where they are. | Nothing more. |
| `template_file_local.json` | `file` | The copy untarred on each node (`local_configs/base/<instance>/{{id}}.<ext>`, relative to the job's directory). | `ngen.bmi_config_paths` with `stage_local: true`, `base` the scenario's `configs` directory, and `tarball` an archive of it. |
| `template_params_shared.json` | `params` | The auxiliary GeoPackage where it is; the template declares the tables. | Nothing more. |
| `template_params_local.json` | `params` | The copy of the auxiliary GeoPackage on each node. The template declares no tables. | The contents of `orchestrator/aux_attributes.yaml` under each member, since the orchestrator only stages a GeoPackage its own config declares. |

The templates use the orchestrator's variables for what it decides: `${NGEN_LIB_PATH}` (set
`ngen.lib_path` to the build's `test-libs` directory), `${START_TIME}`, `${END_TIME}` and
`${OUTPUT_ROOT}`. They keep `NullForcingProvider` and the `output` block that turns catchment and
nexus output off. The test modules are not among the models the orchestrator knows, so the init
config paths and the `model_params` are written out in the templates and not left to its config.

`slurm/generate_orchestrator.sbatch` generates a scenario for this in one job: on the node's local
`/tmp`, where millions of small files are quick to write and to archive, then an archive of the init
config files (in the layout the orchestrator's `build-bmi-tarball` gives) and a copy of everything on
shared storage. `generate --deploy-dir` is what makes the realization configs and templates name the
paths the files are copied to and not the ones they were written at.

Benchmark mode has to reach ngen: the orchestrator submits with `--export=ALL`, so
`export TEST_BMI_INIT_BENCH=1` in the shell the orchestrator is run from. A job's standard output
is `<run>/<member>/stdout-<job id>.log`, which `phases` reads:

```bash
python3 utilities/init_benchmark/init_bench.py phases /path/to/runs/<run>/*/stdout-*.log
```

The orchestrator's job copies the hydrofabric to each node before ngen starts, in every variant, and
does its staging before ngen starts too, so neither is in the phase times; compare the job's elapsed
time with ngen's own to see what staging costs.

## Runs

### Sandbox (pipeline development only)

A Docker sandbox on an Apple Silicon Mac: 8 cores, 11 GB of memory, no swap, Ubuntu 26.04, GCC 15.2,
Open MPI, Python 3.14. The branch was developed and the pipeline proven here. It is too small for the
measurement itself: a full VPU 10U `ensemble` would not fit in memory, and the first full VPU 10U
`single` run is what found the C module's descriptor leak. No full-scale timings were taken.

What was run:

- The BMI test suites (`test_bmi_c`, `_cpp`, `_fortran`, `_python`, `_multi`), in serial builds with
  and without NetCDF. All pass.
- The equivalence check on 300 catchments, for `single` and `ensemble`, serially and under MPI. All
  checksums match.
- The whole of `run_all.sh` on VPU 06 (10,023 catchments), with the tooling run under Python 3.8, as a
  last test of the pipeline before moving. One repetition, warm, with the work directory on the
  container's overlay filesystem (local, fast):

| scenario | catchments | ranks | variant | aux_attribute_join | formulations | init_total | maxrss_mb |
|---|---|---|---|---|---|---|---|
| single | 10023 | 1 | file | 0.00 | 2.31 | 2.58 | 415 |
| single | 10023 | 1 | params | 0.36 | 11.92 | 12.93 | 723 |
| single | 10023 | 4 | file | 0.00 | 1.23 | 1.32 | 648 |
| single | 10023 | 4 | params | 0.12 | 3.71 | 3.97 | 959 |
| ensemble | 10023 | 1 | file | 0.00 | 17.67 | 18.08 | 1126 |
| ensemble | 10023 | 1 | params | 1.04 | 86.70 | 89.86 | 2099 |
| ensemble | 10023 | 4 | file | 0.00 | 10.51 | 10.66 | 1487 |
| ensemble | 10023 | 4 | params | 0.44 | 32.02 | 33.20 | 2464 |

These are single runs and not a result, but two things in them shape the plan for larger machines:

- **With files that are cheap to read, `params` is several times slower than `file`**, and the time
  is in `formulations`, not in the join. That is processor time in the framework: about 25
  microseconds per parameter per module instance. It has not been profiled. The likely place is the
  per-catchment handling of `model_params` (the formulation's config is copied and rebuilt as
  `JSONProperty` and property tree objects for every catchment, and it now holds an entry per
  parameter). So what `params` saves in file access has to be set against that, and on a
  filesystem where small files are slow the balance may still go the other way. It also means the
  mechanism as it stands is not what a real implementation would use at scale.
- **Memory per catchment**, less the fixed cost of the hydrofabric: about 0.035 MB (`file`) and 0.065
  MB (`params`) for `single`, and 0.105 MB and 0.2 MB for `ensemble`. For the whole superconus
  hydrofabric (541,914 catchments) that is about 20 and 36 GB for `single`, and 57 and 110 GB for
  `ensemble`, before the hydrofabric itself and, under MPI, every rank's copy of the nexus layer.

### Dev workstation

2 x Intel Xeon E5-2667 v3 (32 logical cores), 125 GB of memory. Work directory
`/mnt/disk2/ngen_init_io_testing`, hydrofabric
`/mnt/disk2/data/hydrofabric/v4_0/superconus_ngen_conus_subset.gpkg`. Neither the filesystem nor the
paths are those of the system where the slowness was first seen; this is the second data point and a
rehearsal of deploying there.

Plan, in order:

1. Preflight, build both configurations, run the BMI test suites.
2. VPU 10U, all six scenarios, at 1, 8 and 16 ranks, three repetitions, warm (unattended).
3. VPU 10U cold runs of `single` and `ensemble` at 1 and 16 ranks, two repetitions (attended).
4. From the memory measured in step 2, decide what of the whole hydrofabric fits: `single` should;
   `ensemble` is marginal for `params`.
5. Profile a `params` run with `perf` to see where its time in `formulations` goes.

Results are added below as the runs are done.
