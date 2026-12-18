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
| `init_bench.py` | All the tooling, as subcommands: `subset`, `generate`, `run`, `check`, `summarize`. Standard library only. |
| `scenarios.json` | The scenarios: which module instances each catchment's formulation has. |
| `run_all.sh` | Generates, checks and times scenarios, serially and under MPI, by calling `init_bench.py`. |
| `run_all.sbatch` | Template for running `run_all.sh` under Slurm. |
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
- **Cold and warm.** Each configuration is run with the page cache dropped first (`cold`) and as
  earlier runs left it (`warm`), where dropping it is possible.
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
- **`model_end_time` in the C and C++ config readers** is assigned to the time step size (an
  existing slip in the test modules). The generated configs do not use it.

## Procedure

Everything below is run from the ngen source directory. `$WORK` is a directory on the filesystem
being measured; the init config files are written there.

### 1. Build

Two Release builds, the same flags apart from MPI:

```bash
FLAGS="-DCMAKE_BUILD_TYPE=Release -DNGEN_WITH_BMI_C=ON -DNGEN_WITH_BMI_FORTRAN=ON -DNGEN_WITH_PYTHON=ON \
  -DNGEN_WITH_ROUTING=ON -DNGEN_WITH_UDUNITS=ON -DUDUNITS_QUIET=ON -DNGEN_WITH_SQLITE=ON \
  -DNGEN_WITH_NETCDF=ON -DNGEN_WITH_TESTS=ON"
TARGETS="ngen partitionGenerator testbmicmodel testbmicppmodel testbmifortranmodel"

git submodule update --init extern/pybind11 extern/bmi-cxx test/googletest extern/netcdf-cxx4/netcdf-cxx4

cmake -S . -B /tmp/ipb-serial $FLAGS -DNGEN_WITH_MPI=OFF
cmake --build /tmp/ipb-serial --target $TARGETS -- -j 8

cmake -S . -B /tmp/ipb-mpi $FLAGS -DNGEN_WITH_MPI=ON
cmake --build /tmp/ipb-mpi --target $TARGETS -- -j 8
```

The Python test module needs `numpy`, `pandas`, `pyyaml` and `bmipy` in the Python that ngen is built
against. If CMake picks a Python without NumPy, name the right one with
`-DPython_EXECUTABLE=/path/to/python3`.

To confirm the module changes, build and run the BMI test suites from the build directory:

```bash
cmake --build /tmp/ipb-serial --target test_bmi_c test_bmi_cpp test_bmi_fortran test_bmi_python test_bmi_multi -- -j 8
cd /tmp/ipb-serial && for t in test_bmi_c test_bmi_cpp test_bmi_fortran test_bmi_python test_bmi_multi; do ./test/$t; done
```

### 2. Prepare the hydrofabric

Cut the divides and nexus layers of the VPUs wanted out of the full hydrofabric, with a consistent
divide-to-nexus linkage. `--vpu all` does the same for every VPU.

```bash
python3 utilities/init_benchmark/init_bench.py subset \
    --source /path/to/superconus_ngen_conus_subset.gpkg \
    --out $WORK/hydrofabric/superconus_vpu10U.gpkg --vpu 10U
```

A report of what was kept is written next to the output, as `<out>.json`.

### 3. Run a scenario end to end

```bash
utilities/init_benchmark/run_all.sh $WORK/hydrofabric/superconus_vpu10U.gpkg $WORK single ensemble
```

For each scenario this does steps 3a to 3d below, then 3e over all of them. Settings come from the
environment (`SERIAL_BUILD`, `MPI_BUILD`, `RANKS`, `LAUNCHER`, `REPETITIONS`, `CACHE`,
`CHECK_LIMIT`, `JOBS`); see the top of the script. Under Slurm, edit and submit `run_all.sbatch`.

The steps can also be run one at a time:

**3a. Equivalence check on a sample.** Generates both variants for 300 catchments spread through the
hydrofabric, runs each once with the checksums written as catchment output, and compares them with
each other and with what was generated.

```bash
T=utilities/init_benchmark/init_bench.py
python3 $T generate --scenario ensemble --hydrofabric $HF --out $WORK/check --build-dir /tmp/ipb-serial --limit 300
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
python3 $T generate --scenario ensemble --hydrofabric $HF --out $WORK/bench --build-dir /tmp/ipb-serial
```

**3c. Timed serial runs.** Each variant, cold then warm, three times each.

```bash
python3 $T run $WORK/bench/ensemble --repetitions 3 --cache cold warm
```

**3d. Timed MPI runs.** The partition config is made with ngen's `partitionGenerator` if not given.

```bash
python3 $T run $WORK/bench/ensemble --build-dir /tmp/ipb-mpi --ranks 8 --repetitions 3 --cache cold warm
```

Every run leaves `runs/<label>.stdout`, `.stderr` and `.json` in the scenario's directory. The JSON
has the exact command, host, revision, return code and every rank's phase reports.

**3e. Summarize.**

```bash
python3 $T summarize $WORK/bench/single $WORK/bench/ensemble --csv $WORK/bench/timings.csv
```

Prints a Markdown table with one row per scenario, rank count, cache state and variant, and writes
every phase report of every run and rank to the CSV. In the table, a phase's time is the slowest
rank's, and the figure for a configuration is the median of its runs.

### Notes on running elsewhere

- **Cold runs need root** (or passwordless `sudo`) to drop the page cache. Where that is not
  possible `run` says so and skips them. On a parallel filesystem the client's cache is not the only
  one in play anyway; generating in one job and running in a later one, on another node, is a closer
  approximation of cold.
- **The realization configs hold absolute paths** to the init config files, the auxiliary
  GeoPackage, the test module libraries and the Python test module, so they are regenerated per
  machine, not copied.
- **The test module libraries come from the build named to `generate`.** The MPI runs use the MPI
  build's `ngen` and `partitionGenerator` with those same libraries, which have nothing MPI-specific
  in them.
- **Scale.** The `file` variant needs one small file per module instance per catchment: for the
  whole superconus hydrofabric (about 540,000 catchments), 2.2 million files for `single` and 7
  million for `ensemble`.

## Local runs

Machine: a Docker sandbox on an Apple Silicon Mac. 8 cores, 11 GB of memory, Ubuntu 26.04, GCC 15.2,
Open MPI, Python 3.14. `$WORK` is on the sandbox's bind mount of the host filesystem (virtiofs),
which is slow for small-file work. Dropping caches in the sandbox clears the guest's page cache but
not the host's, so "cold" here is colder than warm but not fully cold.

Results are added below as the runs are done.
