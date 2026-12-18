#!/usr/bin/env python3
"""
Tooling for measuring what it costs ngen to initialize BMI modules in two ways.

``file``
    The standard way: every module instance of every catchment reads its own init config file.

``params``
    No init config file (``init_config`` is the empty string). The same values are held in tables of
    an auxiliary GeoPackage, joined onto the catchments with ``auxiliary_hydrofabric_attributes`` and
    passed to the module through ``model_params``.

The modules are ngen's test BMI modules (C, C++, Fortran, Python), run with ``TEST_BMI_INIT_BENCH``
set in the environment so that they need no forcing and report a checksum of what they were
initialized with.

Only the standard library is used, so that this runs anywhere ngen does. See README.md alongside this
file for the whole procedure.

Subcommands
-----------
subset      Cut a self-consistent hydrofabric GeoPackage for one or more VPUs out of a larger one.
generate    Write everything a scenario needs: init config files, the auxiliary GeoPackage and the
            realization configs of both variants.
run         Run ngen on a generated scenario, repeatedly, and record the timings.
check       Compare the checksums both variants reported with each other and with what was generated.
summarize   Tabulate the timings that ``run`` recorded.
"""

import argparse
import csv
import hashlib
import json
import multiprocessing
import os
import shlex
import shutil
import sqlite3
import statistics
import struct
import subprocess
import sys
import time
from collections import OrderedDict
from pathlib import Path

#: Size of the bank of generic init params each test module has (INIT_PARAM_01 .. INIT_PARAM_32).
INIT_PARAM_COUNT = 32

#: The variants of a scenario, i.e. the two ways of initializing.
VARIANTS = ("file", "params")

#: Environment variable that puts the test modules in benchmark mode.
BENCH_ENV_VAR = "TEST_BMI_INIT_BENCH"

SHARED_LIB_SUFFIX = "dylib" if sys.platform == "darwin" else "so"

#: What differs between the test modules of each language.
#:
#: ``config_values`` are the module's own init config values, ahead of the members of the init param
#: bank that fill the rest of an instance's params. ``outputs`` are all the module's output variables,
#: each of which needs an alias unique to the instance. ``checksum_output`` is the one that reports
#: the checksum in benchmark mode.
LANGUAGES = {
    "c": {
        "formulation": "bmi_c",
        "library": "test-libs/test_bmi_c/libtestbmicmodel.{suffix}",
        "config_extension": "ini",
        "config_values": ("epoch_start_time", "num_time_steps", "time_step_size"),
        "outputs": ("OUTPUT_VAR_1", "OUTPUT_VAR_2"),
        "checksum_output": "OUTPUT_VAR_2",
        "params": {"registration_function": "register_bmi"},
    },
    "cpp": {
        "formulation": "bmi_c++",
        "library": "test-libs/test_bmi_cpp/libtestbmicppmodel.{suffix}",
        "config_extension": "ini",
        "config_values": ("epoch_start_time", "num_time_steps", "time_step_size"),
        "outputs": ("OUTPUT_VAR_1", "OUTPUT_VAR_2"),
        "checksum_output": "OUTPUT_VAR_2",
        "params": {},
    },
    "fortran": {
        "formulation": "bmi_fortran",
        "library": "test-libs/test_bmi_fortran/libtestbmifortranmodel.{suffix}",
        "config_extension": "nml",
        "config_values": ("epoch_start_time", "num_time_steps", "time_step_size"),
        "outputs": ("OUTPUT_VAR_1", "OUTPUT_VAR_2", "OUTPUT_VAR_3", "GRID_VAR_2", "GRID_VAR_3", "GRID_VAR_4"),
        "checksum_output": "OUTPUT_VAR_1",
        "params": {"registration_function": "register_bmi"},
    },
    "python": {
        "formulation": "bmi_python",
        "library": None,
        "config_extension": "yml",
        "config_values": ("time_step_seconds", "initial_time"),
        "outputs": ("OUTPUT_VAR_1", "OUTPUT_VAR_2", "OUTPUT_VAR_3", "GRID_VAR_2", "GRID_VAR_3"),
        "checksum_output": "OUTPUT_VAR_2",
        "params": {"python_type": "test_bmi_py.bmi_model"},
    },
}


# ----------------------------------------------------------------------------------------------------
# Scenarios and values
# ----------------------------------------------------------------------------------------------------

def load_scenario(manifest_path, name, param_count=None):
    """
    Read one scenario from the manifest, with the manifest's defaults filled in.

    Parameters
    ----------
    manifest_path : Path
        The manifest file.
    name : str
        The scenario's name.
    param_count : int, optional
        If given, the number of params per module instance, in place of the manifest's.

    Returns
    -------
    dict
        The scenario, with ``instances`` as the list of ``(instance name, language)`` in order.
    """
    manifest = json.loads(Path(manifest_path).read_text())
    if name not in manifest["scenarios"]:
        raise SystemExit(f"No scenario '{name}' in {manifest_path}; have: {', '.join(manifest['scenarios'])}")
    scenario = dict(manifest.get("defaults", {}))
    scenario.update(manifest["scenarios"][name])
    scenario["name"] = name
    if param_count is not None:
        scenario["param_count"] = param_count

    # The extra modules go first, so that a member's last module is the formulation's last
    languages = list(scenario.get("extra_modules", []))
    languages += list(scenario.get("member_modules", [])) * int(scenario.get("members", 1))
    for language in languages:
        if language not in LANGUAGES:
            raise SystemExit(f"Scenario '{name}' names unknown module language '{language}'")
    if not languages:
        raise SystemExit(f"Scenario '{name}' has no modules")
    scenario["instances"] = [(f"i{i + 1:02d}_{language}", language) for i, language in enumerate(languages)]

    for language in set(languages):
        fill = scenario["param_count"] - len(LANGUAGES[language]["config_values"])
        if not 0 <= fill <= INIT_PARAM_COUNT:
            raise SystemExit(f"param_count {scenario['param_count']} is out of range for a {language} module")
    return scenario


def instance_values(seed, catchment_id, instance, language, param_count):
    """
    The values that one module instance of one catchment is initialized with.

    A pure function of its arguments, so that the init config files, the auxiliary GeoPackage and the
    expected checksums all agree, on any machine. Every real value is a multiple of 1/8, which is
    exact in binary floating point and in a short decimal, so however it is written, read and summed
    it comes out the same.

    Parameters
    ----------
    seed : int
        The scenario's seed.
    catchment_id : str
        The catchment's id, e.g. ``cat-123``.
    instance : str
        The instance's name, e.g. ``i03_c``.
    language : str
        The language of the instance's module.
    param_count : int
        How many values the instance gets, counting the module's own init config values.

    Returns
    -------
    OrderedDict
        Value by name, the module's own init config values first.
    """
    words = struct.unpack(
        f"<{2 + INIT_PARAM_COUNT}I",
        hashlib.shake_256(f"{seed}|{catchment_id}|{instance}".encode()).digest(4 * (2 + INIT_PARAM_COUNT)),
    )
    values = OrderedDict()
    if language == "python":
        # The model steps by this, and starts from this, so neither can vary
        values["time_step_seconds"] = 3600
        values["initial_time"] = 0
    else:
        values["epoch_start_time"] = 1448949600 + 3600 * (words[0] % 1000)
        values["num_time_steps"] = 720 + words[1] % 100
        # The model steps by this, so it cannot vary
        values["time_step_size"] = 3600
    for i in range(param_count - len(values)):
        values[f"INIT_PARAM_{i + 1:02d}"] = (words[2 + i] % 80000) / 8.0
    return values


def checksum_of(values):
    """
    The checksum a test module reports for having been initialized with the given values.

    Parameters
    ----------
    values : dict
        Value by name, as from :func:`instance_values`.

    Returns
    -------
    float
        The sum of the module's own init config values and of each member of the init param bank
        times its number.
    """
    checksum = 0.0
    for name, value in values.items():
        if name.startswith("INIT_PARAM_"):
            checksum += float(int(name[len("INIT_PARAM_"):])) * value
        else:
            checksum += float(value)
    return checksum


def render_init_config(language, values):
    """
    The text of an init config file holding the given values, in the format the module reads.

    Parameters
    ----------
    language : str
        The language of the module.
    values : dict
        Value by name.

    Returns
    -------
    str
        The file's contents.
    """
    if language in ("c", "cpp"):
        return "".join(f"{name}={value!r}\n" for name, value in values.items())
    if language == "python":
        return "".join(f"{name}: {value!r}\n" for name, value in values.items())
    if language == "fortran":
        lines = ["&test"]
        for name, value in values.items():
            if name.startswith("INIT_PARAM_"):
                # The bank is one array in the namelist
                name = f"init_param({int(name[len('INIT_PARAM_'):])})"
            lines.append(f"  {name} = {value!r}")
        lines.append("/")
        return "\n".join(lines) + "\n"
    raise ValueError(language)


def read_catchment_ids(hydrofabric, limit=None):
    """
    The ids of the catchments of a hydrofabric GeoPackage, in a fixed order.

    Parameters
    ----------
    hydrofabric : Path
        The GeoPackage.
    limit : int, optional
        If given, only this many ids are returned, spread evenly through the whole list.

    Returns
    -------
    list of str
        The ids.
    """
    connection = sqlite3.connect(f"file:{Path(hydrofabric).resolve()}?mode=ro", uri=True)
    try:
        ids = [row[0] for row in connection.execute("SELECT divide_id FROM divides ORDER BY fid")]
    finally:
        connection.close()
    if limit is not None and limit < len(ids):
        step = len(ids) / limit
        ids = [ids[int(i * step)] for i in range(limit)]
    return ids


# ----------------------------------------------------------------------------------------------------
# subset
# ----------------------------------------------------------------------------------------------------

def quote(identifier):
    """Quote an SQL identifier."""
    return '"' + identifier.replace('"', '""') + '"'


def cmd_subset(args):
    """
    Cut the divides and nexus layers of some VPUs out of a v4 hydrofabric, as a new GeoPackage.

    ngen reads a divide's downstream nexus from ``divides.flowpath_toid``. In some builds of the v4
    hydrofabric that column is stale, while ``flowpaths.flowpath_toid`` is right, so by default the
    column is rewritten from the flowpaths layer. A divide is left out if it has no downstream nexus,
    or one that the hydrofabric has no row for, since ngen requires every catchment to have one.
    The nexuses kept are exactly those that the kept divides drain to.
    """
    source = Path(args.source).resolve()
    out = Path(args.out).resolve()
    if out.exists():
        if not args.force:
            raise SystemExit(f"{out} exists; pass --force to replace it")
        out.unlink()
    out.parent.mkdir(parents=True, exist_ok=True)

    started = time.time()
    db = sqlite3.connect(out)
    db.execute("ATTACH DATABASE ? AS src", (f"file:{source}?mode=ro",))
    db.execute(f"PRAGMA application_id = {db.execute('PRAGMA src.application_id').fetchone()[0]}")
    db.execute(f"PRAGMA user_version = {db.execute('PRAGMA src.user_version').fetchone()[0]}")

    def create_like(table):
        sql = db.execute("SELECT sql FROM src.sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone()
        if sql is None:
            raise SystemExit(f"{source} has no table '{table}'")
        db.execute(sql[0])

    def columns_of(table):
        return [row[1] for row in db.execute(f"PRAGMA src.table_info({quote(table)})")]

    for table in ("gpkg_spatial_ref_sys", "gpkg_contents", "gpkg_geometry_columns", "divides", "nexus"):
        create_like(table)
    db.execute("INSERT INTO gpkg_spatial_ref_sys SELECT * FROM src.gpkg_spatial_ref_sys")

    vpus = None if args.vpu == ["all"] else args.vpu
    vpu_filter = "" if vpus is None else f"AND d.vpuid IN ({', '.join('?' for _ in vpus)})"
    vpu_params = [] if vpus is None else vpus

    divide_columns = columns_of("divides")
    if args.toid_source == "flowpaths":
        db.execute("CREATE TEMP TABLE toid AS SELECT flowpath_id, flowpath_toid FROM src.flowpaths")
        duplicates = db.execute(
            "SELECT COUNT(*) - COUNT(DISTINCT flowpath_id) FROM toid").fetchone()[0]
        if duplicates:
            raise SystemExit(f"{source}: flowpaths has {duplicates} repeated flowpath_id values")
        db.execute("CREATE INDEX temp.toid_id ON toid(flowpath_id)")
        toid_join = "LEFT JOIN temp.toid t ON t.flowpath_id = d.flowpath_id"
        toid_expression = "t.flowpath_toid"
    else:
        toid_join = ""
        toid_expression = "d.flowpath_toid"
    select_list = ", ".join(
        toid_expression if column == "flowpath_toid" else f"d.{quote(column)}" for column in divide_columns)
    db.execute("CREATE TEMP TABLE nexus_ids AS SELECT nexus_id FROM src.nexus")
    db.execute("CREATE INDEX temp.nexus_ids_id ON nexus_ids(nexus_id)")

    candidates = db.execute(
        f"SELECT COUNT(*) FROM src.divides d WHERE 1 {vpu_filter}", vpu_params).fetchone()[0]
    db.execute(
        f"INSERT INTO divides SELECT {select_list} FROM src.divides d {toid_join} "
        f"WHERE {toid_expression} IN (SELECT nexus_id FROM temp.nexus_ids) {vpu_filter} ORDER BY d.fid",
        vpu_params)
    kept = db.execute("SELECT COUNT(*) FROM divides").fetchone()[0]
    db.execute("INSERT INTO nexus SELECT * FROM src.nexus WHERE nexus_id IN (SELECT flowpath_toid FROM divides)")
    nexuses = db.execute("SELECT COUNT(*) FROM nexus").fetchone()[0]

    db.execute("INSERT INTO gpkg_contents SELECT * FROM src.gpkg_contents WHERE table_name IN ('divides', 'nexus')")
    db.execute(
        "INSERT INTO gpkg_geometry_columns SELECT * FROM src.gpkg_geometry_columns "
        "WHERE table_name IN ('divides', 'nexus')")
    db.commit()
    db.execute("DETACH DATABASE src")
    db.close()

    report = {
        "source": str(source),
        "out": str(out),
        "vpus": args.vpu,
        "toid_source": args.toid_source,
        "divides_in_vpus": candidates,
        "divides_kept": kept,
        "divides_left_out_for_no_downstream_nexus": candidates - kept,
        "nexuses_kept": nexuses,
        "seconds": round(time.time() - started, 1),
    }
    Path(str(out) + ".json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))


# ----------------------------------------------------------------------------------------------------
# generate
# ----------------------------------------------------------------------------------------------------

def write_config_chunk(job):
    """Write the init config files of one instance for a list of catchments. Runs in a worker."""
    directory, seed, instance, language, param_count, catchment_ids = job
    extension = LANGUAGES[language]["config_extension"]
    for catchment_id in catchment_ids:
        values = instance_values(seed, catchment_id, instance, language, param_count)
        with open(os.path.join(directory, f"{catchment_id}.{extension}"), "w") as config_file:
            config_file.write(render_init_config(language, values))
    return len(catchment_ids)


def write_init_configs(scenario_dir, scenario, catchment_ids, jobs):
    """
    Write an init config file for every instance of every catchment.

    Parameters
    ----------
    scenario_dir : Path
        The scenario's directory; the files go in ``configs/<instance>/<catchment id>.<extension>``.
    scenario : dict
        The scenario.
    catchment_ids : list of str
        The catchments.
    jobs : int
        How many processes to write with.

    Returns
    -------
    int
        The number of files written.
    """
    chunk_size = 2000
    work = []
    for instance, language in scenario["instances"]:
        directory = scenario_dir / "configs" / instance
        directory.mkdir(parents=True, exist_ok=True)
        for start in range(0, len(catchment_ids), chunk_size):
            work.append((str(directory), scenario["seed"], instance, language, scenario["param_count"],
                         catchment_ids[start:start + chunk_size]))
    if jobs > 1:
        with multiprocessing.Pool(jobs) as pool:
            return sum(pool.imap_unordered(write_config_chunk, work))
    return sum(write_config_chunk(job) for job in work)


def aux_table_name(instance):
    """The name of the auxiliary table holding an instance's values, in the per-instance layout."""
    return f"init_params_{instance}"


def write_aux_geopackage(path, scenario, catchment_ids, layout):
    """
    Write the GeoPackage of attributes tables that holds the values of every instance of every catchment.

    Parameters
    ----------
    path : Path
        The GeoPackage to write.
    scenario : dict
        The scenario.
    catchment_ids : list of str
        The catchments.
    layout : str
        ``per_instance`` for one table per module instance, with a column per value, or ``single_table``
        for one table with a column per value of every instance, named ``<instance>__<value>``.
    """
    if path.exists():
        path.unlink()
    db = sqlite3.connect(path)
    db.execute("PRAGMA application_id = 1196444487")  # 'GPKG'
    db.execute("PRAGMA user_version = 10300")
    db.execute("PRAGMA journal_mode = OFF")
    db.execute("PRAGMA synchronous = OFF")
    db.executescript("""
        CREATE TABLE gpkg_spatial_ref_sys (
            srs_name TEXT NOT NULL, srs_id INTEGER NOT NULL PRIMARY KEY, organization TEXT NOT NULL,
            organization_coordsys_id INTEGER NOT NULL, definition TEXT NOT NULL, description TEXT);
        INSERT INTO gpkg_spatial_ref_sys VALUES
            ('Undefined Cartesian SRS', -1, 'NONE', -1, 'undefined', 'undefined Cartesian coordinate reference system'),
            ('Undefined geographic SRS', 0, 'NONE', 0, 'undefined', 'undefined geographic coordinate reference system'),
            ('WGS 84 geodetic', 4326, 'EPSG', 4326,
             'GEOGCS["WGS 84",DATUM["WGS_1984",SPHEROID["WGS 84",6378137,298.257223563]],PRIMEM["Greenwich",0],UNIT["degree",0.0174532925199433]]',
             'longitude/latitude coordinates in decimal degrees on the WGS 84 spheroid');
        CREATE TABLE gpkg_contents (
            table_name TEXT NOT NULL PRIMARY KEY, data_type TEXT NOT NULL, identifier TEXT UNIQUE,
            description TEXT DEFAULT '', last_change DATETIME NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
            min_x DOUBLE, min_y DOUBLE, max_x DOUBLE, max_y DOUBLE, srs_id INTEGER,
            CONSTRAINT fk_gc_r_srs_id FOREIGN KEY (srs_id) REFERENCES gpkg_spatial_ref_sys(srs_id));
    """)

    def sql_type(value):
        return "INTEGER" if isinstance(value, int) else "REAL"

    def create_table(table, columns):
        column_sql = ", ".join(f"{quote(name)} {kind}" for name, kind in columns)
        db.execute(
            f"CREATE TABLE {quote(table)} (fid INTEGER PRIMARY KEY AUTOINCREMENT, divide_id TEXT NOT NULL, {column_sql})")
        db.execute(
            "INSERT INTO gpkg_contents (table_name, data_type, identifier) VALUES (?, 'attributes', ?)", (table, table))
        return (f"INSERT INTO {quote(table)} (divide_id, {', '.join(quote(name) for name, _ in columns)}) "
                f"VALUES ({', '.join('?' for _ in range(len(columns) + 1))})")

    seed = scenario["seed"]
    param_count = scenario["param_count"]
    sample_id = catchment_ids[0]
    if layout == "per_instance":
        for instance, language in scenario["instances"]:
            sample = instance_values(seed, sample_id, instance, language, param_count)
            insert = create_table(aux_table_name(instance), [(name, sql_type(value)) for name, value in sample.items()])
            db.executemany(insert, (
                [catchment_id, *instance_values(seed, catchment_id, instance, language, param_count).values()]
                for catchment_id in catchment_ids))
    elif layout == "single_table":
        columns = []
        for instance, language in scenario["instances"]:
            sample = instance_values(seed, sample_id, instance, language, param_count)
            columns += [(f"{instance}__{name}", sql_type(value)) for name, value in sample.items()]
        insert = create_table("init_params", columns)

        def rows():
            for catchment_id in catchment_ids:
                row = [catchment_id]
                for instance, language in scenario["instances"]:
                    row += instance_values(seed, catchment_id, instance, language, param_count).values()
                yield row
        db.executemany(insert, rows())
    else:
        raise ValueError(layout)
    db.commit()
    db.close()


def build_realization(scenario, scenario_dir, variant, layout, build_dir, source_dir, check):
    """
    The realization config of one variant of a scenario.

    Parameters
    ----------
    scenario : dict
        The scenario.
    scenario_dir : Path
        The scenario's directory, where the init config files and auxiliary GeoPackage are.
    variant : str
        ``file`` or ``params``.
    layout : str
        The layout of the auxiliary GeoPackage, as for :func:`write_aux_geopackage`.
    build_dir : Path
        The ngen build directory, where the test module libraries are.
    source_dir : Path
        The ngen source directory, where the Python test module is.
    check : bool
        Whether this is for checking what the modules were initialized with, in which case the
        checksum every instance reports is written as catchment output. Otherwise nothing is.

    Returns
    -------
    dict
        The realization config.
    """
    sample_id = "cat-0"
    modules = []
    checksum_aliases = []
    aux_entries = []
    if variant == "params" and layout == "single_table":
        aux_entries.append({"table": "init_params", "alias": "ip", "file": str(scenario_dir / "aux_params.gpkg"),
                            "key_column": "divide_id", "required": True})
    for instance, language in scenario["instances"]:
        spec = LANGUAGES[language]
        params = OrderedDict()
        params["model_type_name"] = instance
        if spec["library"] is not None:
            params["library_file"] = str(build_dir / spec["library"].format(suffix=SHARED_LIB_SUFFIX))
        if language == "python":
            params["module_path"] = str(source_dir / "extern")
        params.update(spec["params"])
        params["allow_exceed_end_time"] = True
        params["main_output_variable"] = spec["checksum_output"]
        params["variables_names_map"] = {output: f"{instance}_{output}" for output in spec["outputs"]}
        if variant == "file":
            params["init_config"] = str(
                scenario_dir / "configs" / instance / ("{{id}}." + spec["config_extension"]))
        else:
            params["init_config"] = ""
            names = instance_values(scenario["seed"], sample_id, instance, language, scenario["param_count"]).keys()
            if layout == "per_instance":
                alias = instance.split("_")[0]
                aux_entries.append({"table": aux_table_name(instance), "alias": alias,
                                    "file": str(scenario_dir / "aux_params.gpkg"), "key_column": "divide_id",
                                    "required": True})
                params["model_params"] = {
                    name: {"source": "hydrofabric", "from": f"{alias}.{name}"} for name in names}
            else:
                params["model_params"] = {
                    name: {"source": "hydrofabric", "from": f"ip.{instance}__{name}"} for name in names}
        modules.append({"name": spec["formulation"], "params": params})
        checksum_aliases.append(f"{instance}_{spec['checksum_output']}")

    multi_params = OrderedDict()
    multi_params["model_type_name"] = f"init_bench_{scenario['name']}"
    multi_params["init_config"] = ""
    multi_params["allow_exceed_end_time"] = True
    # This has to be an output of the last module. ngen converts it to metres, which only the C module's
    # is in, so a scenario whose last module is not C gets a warning per catchment and time step.
    multi_params["main_output_variable"] = checksum_aliases[-1]
    multi_params["modules"] = modules
    multi_params["output_variables"] = checksum_aliases
    multi_params["output_header_fields"] = [instance for instance, _ in scenario["instances"]]

    output_name = f"output_{variant}_check" if check else f"output_{variant}"
    realization = OrderedDict()
    if aux_entries:
        realization["auxiliary_hydrofabric_attributes"] = aux_entries
    realization["global"] = {
        "formulations": [{"name": "bmi_multi", "params": multi_params}],
        "forcing": {"provider": "NullForcingProvider"},
    }
    realization["time"] = {
        "start_time": "2015-12-01 00:00:00",
        "end_time": "2015-12-01 01:00:00",
        "output_interval": 3600,
    }
    realization["output"] = {
        "root": str(scenario_dir / output_name) + "/",
        "precision": 17,
        "catchment": {"enable": bool(check), "format": "csv", "grouping": "per_formulation"},
        "nexus": {"enable": False},
    }
    return realization


def git_revision(directory):
    """The git commit of a directory's checkout, or None if there is none to be had."""
    try:
        return subprocess.run(["git", "-C", str(directory), "rev-parse", "HEAD"], capture_output=True,
                              text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def cmd_generate(args):
    """Write everything that both variants of a scenario need."""
    scenario = load_scenario(args.manifest, args.scenario, args.param_count)
    scenario_dir = Path(args.out).resolve() / scenario["name"]
    build_dir = Path(args.build_dir).resolve()
    source_dir = Path(args.source_dir).resolve()
    hydrofabric = Path(args.hydrofabric).resolve()
    scenario_dir.mkdir(parents=True, exist_ok=True)

    started = time.time()
    catchment_ids = read_catchment_ids(hydrofabric, args.limit)
    (scenario_dir / "catchment_ids.txt").write_text("\n".join(catchment_ids) + "\n")
    print(f"{scenario['name']}: {len(catchment_ids)} catchments x {len(scenario['instances'])} module instances "
          f"x {scenario['param_count']} params")

    files_written = 0
    config_seconds = 0.0
    if "file" in args.variants:
        config_started = time.time()
        files_written = write_init_configs(scenario_dir, scenario, catchment_ids, args.jobs)
        config_seconds = time.time() - config_started
        print(f"  wrote {files_written} init config files in {config_seconds:.1f} s")
    aux_seconds = 0.0
    if "params" in args.variants:
        aux_started = time.time()
        write_aux_geopackage(scenario_dir / "aux_params.gpkg", scenario, catchment_ids, args.aux_layout)
        aux_seconds = time.time() - aux_started
        print(f"  wrote aux_params.gpkg ({(scenario_dir / 'aux_params.gpkg').stat().st_size / 1e6:.1f} MB) "
              f"in {aux_seconds:.1f} s")
    for variant in args.variants:
        for check in (False, True):
            name = f"realization_{variant}{'_check' if check else ''}.json"
            realization = build_realization(scenario, scenario_dir, variant, args.aux_layout, build_dir,
                                            source_dir, check)
            (scenario_dir / name).write_text(json.dumps(realization, indent=2) + "\n")

    record = {
        "scenario": scenario["name"],
        "instances": scenario["instances"],
        "param_count": scenario["param_count"],
        "seed": scenario["seed"],
        "aux_layout": args.aux_layout,
        "variants": list(args.variants),
        "hydrofabric": str(hydrofabric),
        "catchments": len(catchment_ids),
        "limit": args.limit,
        "init_config_files": files_written,
        "init_config_seconds": round(config_seconds, 1),
        "aux_geopackage_seconds": round(aux_seconds, 1),
        "build_dir": str(build_dir),
        "source_dir": str(source_dir),
        "source_revision": git_revision(source_dir),
        "command": " ".join(shlex.quote(arg) for arg in sys.argv),
        "generated": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "seconds": round(time.time() - started, 1),
    }
    (scenario_dir / "generation.json").write_text(json.dumps(record, indent=2) + "\n")


# ----------------------------------------------------------------------------------------------------
# run
# ----------------------------------------------------------------------------------------------------

def drop_caches():
    """
    Drop the page cache, dentries and inodes, so that the next run reads from storage.

    Returns
    -------
    bool
        Whether it could be done, which needs root or passwordless sudo.
    """
    subprocess.run(["sync"], check=False)
    command = ["sh", "-c", "echo 3 > /proc/sys/vm/drop_caches"]
    if os.geteuid() != 0:
        command = ["sudo", "-n"] + command
    return subprocess.run(command, capture_output=True, check=False).returncode == 0


def parse_bench_lines(text):
    """
    The phase reports in ngen's output.

    Parameters
    ----------
    text : str
        ngen's standard output.

    Returns
    -------
    list of dict
        One per ``INIT_BENCH`` line, with ``rank`` and ``phase`` and the numbers reported.
    """
    reports = []
    for line in text.splitlines():
        if not line.startswith("INIT_BENCH "):
            continue
        report = {}
        for field in line.split()[1:]:
            key, _, value = field.partition("=")
            if key == "phase":
                report[key] = value
            elif key == "wall_s":
                report[key] = float(value)
            else:
                report[key] = int(value)
        reports.append(report)
    return reports


def cmd_run(args):
    """Run ngen on both variants of a generated scenario, repeatedly, recording each run."""
    scenario_dir = Path(args.scenario_dir).resolve()
    generation = json.loads((scenario_dir / "generation.json").read_text())
    hydrofabric = Path(args.hydrofabric).resolve() if args.hydrofabric else Path(generation["hydrofabric"])
    build_dir = Path(args.build_dir).resolve() if args.build_dir else Path(generation["build_dir"])
    ngen = build_dir / "ngen"
    runs_dir = scenario_dir / "runs"
    runs_dir.mkdir(exist_ok=True)

    if generation["limit"] is None:
        catchment_subset = "all"
    else:
        catchment_subset = ",".join((scenario_dir / "catchment_ids.txt").read_text().split())

    partition = None
    if args.ranks > 1:
        partition = Path(args.partition).resolve() if args.partition else scenario_dir / f"partitions_{args.ranks}.json"
        if not partition.exists():
            command = [str(build_dir / "partitionGenerator"), str(hydrofabric), str(hydrofabric), str(partition),
                       str(args.ranks), "" if catchment_subset == "all" else catchment_subset, ""]
            print("+ " + " ".join(shlex.quote(arg) for arg in command))
            subprocess.run(command, check=True, stdout=subprocess.DEVNULL)

    environment = dict(os.environ)
    environment[BENCH_ENV_VAR] = "1"

    for variant in args.variants:
        realization = scenario_dir / f"realization_{variant}{'_check' if args.check else ''}.json"
        command = [str(ngen), str(hydrofabric), catchment_subset, str(hydrofabric), "all", str(realization)]
        if partition is not None:
            command = shlex.split(args.launcher.format(ranks=args.ranks)) + command + [str(partition)]
        for cache in args.cache:
            for repetition in range(1, args.repetitions + 1):
                dropped = None
                if cache == "cold":
                    dropped = drop_caches()
                    if not dropped:
                        print(f"  could not drop caches; skipping the cold runs of '{variant}'")
                        break
                label = f"{variant}{'_check' if args.check else ''}_r{args.ranks}_{cache}_{repetition}"
                shown = [arg if len(arg) <= 200 else arg[:60] + "..." for arg in command]
                print(f"+ {label}: " + " ".join(shlex.quote(arg) for arg in shown), flush=True)
                started = time.time()
                with open(runs_dir / f"{label}.stdout", "w") as stdout, open(runs_dir / f"{label}.stderr", "w") as stderr:
                    result = subprocess.run(command, stdout=stdout, stderr=stderr, env=environment, cwd=scenario_dir,
                                            check=False)
                elapsed = time.time() - started
                reports = parse_bench_lines((runs_dir / f"{label}.stdout").read_text())
                record = {
                    "label": label,
                    "scenario": generation["scenario"],
                    "variant": variant,
                    "check": bool(args.check),
                    "ranks": args.ranks,
                    "cache": cache,
                    "repetition": repetition,
                    "command": command,
                    "returncode": result.returncode,
                    "process_seconds": round(elapsed, 3),
                    "host": os.uname().nodename,
                    "ngen_revision": generation["source_revision"],
                    "started": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(started)),
                    "phases": reports,
                }
                (runs_dir / f"{label}.json").write_text(json.dumps(record, indent=2) + "\n")
                totals = [report["wall_s"] for report in reports if report["phase"] == "init_total"]
                summary = f"init_total max {max(totals):.2f} s over {len(totals)} rank(s)" if totals else "no timings"
                print(f"  returncode {result.returncode}, {elapsed:.1f} s, {summary}", flush=True)
                if result.returncode != 0 and not args.keep_going:
                    raise SystemExit(f"ngen failed; see {runs_dir / (label + '.stderr')}")


# ----------------------------------------------------------------------------------------------------
# check
# ----------------------------------------------------------------------------------------------------

def read_checksums(output_dir, instances):
    """
    The checksums that the instances reported, from ngen's catchment output of a check run.

    Parameters
    ----------
    output_dir : Path
        The output root of the run, searched recursively since under MPI each rank writes its own file.
    instances : list of str
        The instance names, which are the columns' headers.

    Returns
    -------
    dict
        ``{catchment id: {instance: set of the values reported}}``.
    """
    reported = {}
    for path in sorted(output_dir.rglob("*.csv")):
        with open(path, newline="") as csv_file:
            for row in csv.DictReader(csv_file):
                row = {key.strip(): value for key, value in row.items() if key is not None}
                catchment_id = row.get("catchment_id") or row.get("Catchment ID") or next(iter(row.values()))
                per_instance = reported.setdefault(catchment_id.strip(), {})
                for instance in instances:
                    per_instance.setdefault(instance, set()).add(float(row[instance]))
    return reported


def cmd_check(args):
    """Compare what the modules of both variants report having been initialized with."""
    scenario_dir = Path(args.scenario_dir).resolve()
    generation = json.loads((scenario_dir / "generation.json").read_text())
    instances = [(instance, language) for instance, language in generation["instances"]]
    names = [instance for instance, _ in instances]
    catchment_ids = (scenario_dir / "catchment_ids.txt").read_text().split()

    reported = {}
    for variant in generation["variants"]:
        output_dir = scenario_dir / f"output_{variant}_check"
        if not output_dir.is_dir():
            raise SystemExit(f"No {output_dir}; run with --check first")
        reported[variant] = read_checksums(output_dir, names)

    failures = []
    compared = 0
    for catchment_id in catchment_ids:
        for instance, language in instances:
            expected = checksum_of(
                instance_values(generation["seed"], catchment_id, instance, language, generation["param_count"]))
            for variant in generation["variants"]:
                values = reported[variant].get(catchment_id, {}).get(instance)
                compared += 1
                if values is None:
                    failures.append(f"{variant}: {catchment_id} {instance}: nothing reported")
                elif values != {expected}:
                    failures.append(f"{variant}: {catchment_id} {instance}: reported {sorted(values)}, "
                                    f"expected {expected!r}")
    for variant in generation["variants"]:
        extra = set(reported[variant]) - set(catchment_ids)
        if extra:
            failures.append(f"{variant}: output for {len(extra)} catchments that were not generated for")

    print(f"{generation['scenario']}: compared {compared} checksums "
          f"({len(catchment_ids)} catchments x {len(instances)} instances x {len(generation['variants'])} variants)")
    if failures:
        for failure in failures[:20]:
            print("  MISMATCH " + failure)
        raise SystemExit(f"{len(failures)} mismatches")
    print("  all match what was generated, so the variants initialize every instance the same")


# ----------------------------------------------------------------------------------------------------
# summarize
# ----------------------------------------------------------------------------------------------------

def cmd_summarize(args):
    """Tabulate the recorded runs: per run and rank as CSV, and per configuration as a summary."""
    records = []
    for scenario_dir in args.scenario_dirs:
        for path in sorted((Path(scenario_dir) / "runs").glob("*.json")):
            records.append(json.loads(path.read_text()))
    if not records:
        raise SystemExit("No recorded runs")

    resource_fields = ("maxrss_kb", "inblock", "oublock", "rchar", "syscr")
    if args.csv:
        with open(args.csv, "w", newline="") as csv_file:
            writer = csv.writer(csv_file)
            writer.writerow(["scenario", "variant", "ranks", "cache", "repetition", "returncode", "rank", "phase",
                             "wall_s", *resource_fields])
            for record in records:
                if record["check"]:
                    continue
                for report in record["phases"]:
                    writer.writerow([record["scenario"], record["variant"], record["ranks"], record["cache"],
                                     record["repetition"], record["returncode"], report["rank"], report["phase"],
                                     report["wall_s"], *(report[field] for field in resource_fields)])

    # A run's figure for a phase is the slowest rank's time; for memory, the sum over ranks of the peak;
    # for the read counts, the sum over ranks at the end of init. A configuration's is the median over
    # its repetitions.
    phases = ("hydrofabric_read", "config_parse", "aux_attribute_join", "formulations", "remaining_init", "init_total")
    groups = OrderedDict()
    for record in records:
        if record["check"] or record["returncode"] != 0:
            continue
        key = (record["scenario"], record["ranks"], record["cache"], record["variant"])
        run = {phase: max((r["wall_s"] for r in record["phases"] if r["phase"] == phase), default=float("nan"))
               for phase in phases}
        final = [r for r in record["phases"] if r["phase"] == "init_total"]
        run["maxrss_mb"] = sum(r["maxrss_kb"] for r in final) / 1024.0
        run["rchar_mb"] = sum(r["rchar"] for r in final) / 1e6
        run["syscr"] = sum(r["syscr"] for r in final)
        run["inblock"] = sum(r["inblock"] for r in final)
        groups.setdefault(key, []).append(run)

    columns = [*phases, "maxrss_mb", "rchar_mb", "syscr", "inblock"]
    lines = ["| scenario | ranks | cache | variant | runs | " + " | ".join(columns) + " |",
             "|---|---|---|---|---|" + "---|" * len(columns)]
    for (scenario, ranks, cache, variant), runs in groups.items():
        cells = []
        for column in columns:
            value = statistics.median(run[column] for run in runs)
            cells.append(f"{value:.2f}" if column in phases else f"{value:.0f}")
        lines.append(f"| {scenario} | {ranks} | {cache} | {variant} | {len(runs)} | " + " | ".join(cells) + " |")
    print("\n".join(lines))
    print("\nTimes are seconds of wall time, the slowest rank's, median of the runs. maxrss_mb is the sum over "
          "ranks of peak resident memory. rchar_mb, syscr and inblock are megabytes read, read system calls and "
          "block input operations by the end of init, summed over ranks.")


# ----------------------------------------------------------------------------------------------------

def main():
    here = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    subparsers = parser.add_subparsers(dest="subcommand", required=True)

    subset = subparsers.add_parser("subset", help="cut VPUs out of a v4 hydrofabric GeoPackage")
    subset.add_argument("--source", required=True, help="the hydrofabric GeoPackage to cut from")
    subset.add_argument("--out", required=True, help="the GeoPackage to write")
    subset.add_argument("--vpu", required=True, nargs="+", help="the VPU ids to keep, or 'all'")
    subset.add_argument("--toid-source", choices=("flowpaths", "divides"), default="flowpaths",
                        help="where a divide's downstream nexus is taken from (default: the flowpaths layer)")
    subset.add_argument("--force", action="store_true", help="replace the output if it exists")
    subset.set_defaults(function=cmd_subset)

    generate = subparsers.add_parser("generate", help="write the inputs of both variants of a scenario")
    generate.add_argument("--scenario", required=True, help="name of the scenario in the manifest")
    generate.add_argument("--manifest", default=str(here / "scenarios.json"), help="the scenario manifest")
    generate.add_argument("--hydrofabric", required=True, help="the hydrofabric GeoPackage to generate for")
    generate.add_argument("--out", required=True, help="directory to write the scenario's directory in")
    generate.add_argument("--build-dir", required=True, help="the ngen build directory")
    generate.add_argument("--source-dir", default=str(here.parent.parent), help="the ngen source directory")
    generate.add_argument("--limit", type=int, help="generate for only this many catchments, spread evenly")
    generate.add_argument("--param-count", type=int, help="override the scenario's params per module instance")
    generate.add_argument("--aux-layout", choices=("per_instance", "single_table"), default="per_instance",
                          help="tables of the auxiliary GeoPackage (default: one per module instance)")
    generate.add_argument("--variants", nargs="+", choices=VARIANTS, default=list(VARIANTS))
    generate.add_argument("--jobs", type=int, default=os.cpu_count() or 1,
                          help="processes to write init config files with")
    generate.set_defaults(function=cmd_generate)

    run = subparsers.add_parser("run", help="run ngen on a generated scenario and record the timings")
    run.add_argument("scenario_dir", help="the scenario's directory, as written by generate")
    run.add_argument("--ranks", type=int, default=1, help="MPI ranks; 1 runs without a launcher (default)")
    run.add_argument("--launcher", default="mpirun -n {ranks}",
                     help="what to launch an MPI run with; {ranks} is replaced (default: 'mpirun -n {ranks}')")
    run.add_argument("--partition", help="partition config for an MPI run (default: generated)")
    run.add_argument("--repetitions", type=int, default=3)
    run.add_argument("--cache", nargs="+", choices=("cold", "warm"), default=["cold", "warm"],
                     help="run with the page cache dropped first (cold), as left by earlier runs (warm), or both")
    run.add_argument("--variants", nargs="+", choices=VARIANTS, default=list(VARIANTS))
    run.add_argument("--check", action="store_true",
                     help="run the configs that write the checksums as catchment output, for the check subcommand")
    run.add_argument("--hydrofabric", help="the hydrofabric GeoPackage (default: what was generated for)")
    run.add_argument("--build-dir", help="the ngen build directory (default: what was generated for)")
    run.add_argument("--keep-going", action="store_true", help="carry on after a failed run")
    run.set_defaults(function=cmd_run)

    check = subparsers.add_parser("check", help="compare what both variants' modules were initialized with")
    check.add_argument("scenario_dir", help="the scenario's directory, after run --check")
    check.set_defaults(function=cmd_check)

    summarize = subparsers.add_parser("summarize", help="tabulate recorded runs")
    summarize.add_argument("scenario_dirs", nargs="+", help="scenario directories that have been run")
    summarize.add_argument("--csv", help="also write every phase report of every run and rank to this CSV file")
    summarize.set_defaults(function=cmd_summarize)

    args = parser.parse_args()
    args.function(args)


if __name__ == "__main__":
    main()
