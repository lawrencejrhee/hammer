import json
import os
import re
import shutil
import subprocess
import sys
import types
from pathlib import Path

import pytest

from hammer.vlsi import CLIDriver, HammerDriver, HammerDriverOptions
from hammer.vlsi.hammer_build_systems import StageConfigError, build_airflow_dag, build_makefile
from tests.utils.program_flow import ProgramFlow

TO_PAR = ["syn", "syn-to-par", "par"]
# What each target runs, as (action, where its activity or simulation comes from), when nothing has run before.
NETLIST = {
    "power-rtl": ["sim rtl", "sim-to-power rtl", "power rtl"],
    "power-syn": ["syn", "syn-to-sim", "sim syn", "sim-to-power syn", "syn-to-power", "power syn"],
    "power-par": [*TO_PAR, "par-to-sim", "sim par", "sim-to-power par", "par-to-power", "power par"],
    "sim-syn": ["syn", "syn-to-sim", "sim syn"],
    "sim-par": [*TO_PAR, "par-to-sim", "sim par"],
}
RTL = {**NETLIST,
       "power-syn": ["sim rtl", "rtl-activity-to-power-syn rtl", "syn", "syn-to-power", "power syn"],
       "power-par": ["sim rtl", "rtl-activity-to-power-par rtl", *TO_PAR, "par-to-power", "power par"]}
CASES = [(source, target) for source in (None, "rtl") for target in NETLIST]
ACTIVITY = ("sim-to-power", "rtl-activity-to-power-syn", "rtl-activity-to-power-par")


def _driver(tmp_path, source, blocks, more=(), **settings) -> HammerDriver:
    (tmp_path / "top.v").write_text("module Block(input a); endmodule\nmodule Top(input a); Block b(a); endmodule\n")
    (tmp_path / "config.json").write_text(json.dumps({
        "vlsi.core.technology": "hammer.technology.nop",
        "vlsi.inputs.hierarchical.config_source": "manual" if blocks else "none",
        "vlsi.inputs.hierarchical.top_module": "Top",
        "vlsi.inputs.hierarchical.manual_modules": [{"Top": ["Block"]}],
        "vlsi.inputs.hierarchical.manual_placement_constraints": [],
        "vlsi.inputs.hierarchical.constraints": [],
        "synthesis.inputs.top_module": "Top",
        "synthesis.inputs.input_files": [str(tmp_path / "top.v")],
        **({"power.inputs.activity_from": source} if source else {}),
        **settings,
    }))
    return HammerDriver(HammerDriverOptions(
        environment_configs=[], project_configs=[str(tmp_path / "config.json"), *more],
        log_file=str(tmp_path / "log.txt"), obj_dir=str(tmp_path / "obj")))


def _what_ran(command) -> str:
    """The action of a hammer command, with the simulation that it runs or takes its activity from."""
    action = re.sub("-(Top|Block)$", "", command[-1])
    value = {"sim": "--sim_rundir", "power": "--power_rundir", **dict.fromkeys(ACTIVITY, "-p")}.get(action)
    if value is None:
        return action
    return f"{action} " + re.search("(?:sim|power)-(rtl|syn|par)", command[command.index(value) + 1])[1]


# --------------------------------------------------------------------------- make

@pytest.mark.skipif(sys.platform == "win32" or shutil.which("make") is None, reason="needs make")
@pytest.mark.parametrize("blocks", [False, True])
@pytest.mark.parametrize("source, target", CASES)
def test_make_runs_the_simulation_that_the_power_takes_its_activity_from(tmp_path, blocks, source, target) -> None:
    driver = _driver(tmp_path, source, blocks)
    build_makefile(driver, lambda error: pytest.fail(error))
    said = subprocess.run(["make", "-n", "-f", f"{driver.obj_dir}/hammer.d", target + ("-Block" if blocks else "")],
                          capture_output=True, text=True, check=True).stdout
    commands = [line.split() for line in said.splitlines() if "--obj_dir" in line]
    assert sorted(map(_what_ran, commands)) == sorted((RTL if source else NETLIST)[target])
    level = target.split("-")[1]
    outputs = [command[command.index("-o") + 1] for command in commands if command[-1] in ACTIVITY]
    assert outputs == ([f"{driver.obj_dir}/power-sim-{level}{'-Block' if blocks else ''}-input.json"]
                       if target.startswith("power") else [])


# --------------------------------------------------------------------------- Airflow

class _Node:
    def __init__(self, function, options, args):
        self.function, self.args = function, args
        self.rule = options.get("trigger_rule", "all_success")
        self.task_id = options.get("task_id", function.__name__)
        self.group, self.upstream_list, self.downstream_list = _Group.current, [], []
        if self.group:
            self.task_id = f"{self.group.name}.{self.task_id}"
            taken = [node.task_id for node in self.group.nodes]
            if self.task_id in taken:
                self.task_id += f"__{sum(re.sub('__[0-9]+$', '', name) == self.task_id for name in taken)}"
            self.group.nodes.append(self)

    def __rshift__(self, other):
        return _link(self, other)

    def __rrshift__(self, other):
        return _link(other, self)


class _Group:
    current = None

    def __init__(self, group_id):
        self.name, self.nodes = group_id, []

    def __enter__(self):
        _Group.current = self
        return self

    def __exit__(self, *_):
        _Group.current = None

    __rshift__, __rrshift__ = _Node.__rshift__, _Node.__rrshift__


def _link(before, after):
    def nodes(of, side):
        if isinstance(of, _Group):
            return [node for node in of.nodes if not any(near.group is of for near in getattr(node, side))]
        return [node for one in of for node in nodes(one, side)] if isinstance(of, list) else [of]
    for first in nodes(before, "downstream_list"):
        for second in nodes(after, "upstream_list"):
            first.downstream_list.append(second)
            second.upstream_list.append(first)
    return after


class _Task:
    def __init__(self, function, **options):
        self.function, self.options = function, options

    def override(self, **options):
        return _Task(self.function, **{**self.options, **options})

    def __call__(self, *args, **kwargs):
        node = _Node(self.function, self.options, (args, kwargs))
        _Task.nodes.append(node)
        return node


class _Skip(Exception):
    pass


@pytest.fixture
def airflow(monkeypatch):
    """A small Airflow: run(dag text, conf) calls the tasks in order and returns the hammer commands."""
    context = {}
    _Task.nodes = []

    def module(name, **attributes):
        made = types.ModuleType(name)
        made.__dict__.update(attributes)
        monkeypatch.setitem(sys.modules, name, made)

    module("pendulum", datetime=lambda *a, **k: None)
    module("airflow")
    module("airflow.decorators", dag=lambda *a, **k: (lambda function: function),
           task=lambda function=None, **options: _Task(function) if function else lambda f: _Task(f, **options))
    module("airflow.models", Param=lambda *a, **k: None)
    module("airflow.utils")
    module("airflow.utils.task_group", TaskGroup=_Group)
    module("airflow.utils.trigger_rule", TriggerRule=types.SimpleNamespace(ALL_DONE="done", NONE_FAILED="not failed"))
    module("airflow.exceptions", AirflowFailException=RuntimeError, AirflowSkipException=_Skip)
    module("airflow.sdk", get_current_context=lambda: context)
    from hammer.shell import hammer_vlsi
    from hammer.vlsi import pd_notify
    monkeypatch.setattr(hammer_vlsi, "_resolve_workspace_obj_dir", lambda *a, **k: None)
    monkeypatch.setattr(pd_notify, "record_stage_outcome", lambda *a, **k: None)

    def run(text, conf):
        commands, space, states = [], {}, {}
        exec(compile(text, "hammer_dag.py", "exec"), space)
        space["subprocess"] = types.SimpleNamespace(
            run=lambda command, **k: commands.append(command) or types.SimpleNamespace(returncode=0), DEVNULL=-3)
        waiting = [node for node in _Task.nodes if node.rule == "all_success"]
        while waiting:
            node = next(node for node in waiting if all(near not in waiting for near in node.upstream_list))
            waiting.remove(node)
            context.clear()
            context.update(dag_run=types.SimpleNamespace(conf={"stage_mails": False, **conf}, dag_id="d", run_id="r"),
                           ti=types.SimpleNamespace(task_id=node.task_id), task=node, params={})
            args, kwargs = node.args
            try:
                if all(states[near] for near in node.upstream_list):
                    node.function(*args, **kwargs, **context)
                    states[node] = True
            except _Skip:
                pass
            states.setdefault(node, False)
        return commands
    return run


@pytest.mark.parametrize("blocks", [False, True])
@pytest.mark.parametrize("source, target", CASES)
def test_airflow_runs_the_same_actions_as_make(tmp_path, monkeypatch, airflow, blocks, source, target) -> None:
    monkeypatch.setenv("HAMMER_DAGS_FOLDER", str(tmp_path / "dags"))
    driver = _driver(tmp_path, source, blocks)
    build_airflow_dag(driver, lambda error: pytest.fail(error))
    commands = airflow((Path(driver.obj_dir) / "hammer_dag.py").read_text(),
                       {target.replace("-", "_"): True, "modules": ["Block"] if blocks else ["all"]})
    ran = [_what_ran(command) for command in commands if command[-1] != "hier-par-to-syn"]
    assert sorted(ran) == sorted((RTL if source else NETLIST)[target])
    level = target.split("-")[1]
    outputs = [os.path.basename(command[command.index("-o") + 1]) for command in commands
               if command[-1] in ACTIVITY]
    assert outputs == ([f"power-sim-{level}{'-Block' if blocks else ''}-input.json"]
                       if target.startswith("power") else [])


# --------------------------------------------------------------------------- the inputs of the power tool

def _convert(tmp_path, action, config, code=0) -> dict:
    (tmp_path / "in.json").write_text(json.dumps({
        "vlsi.core.technology": "hammer.technology.nop", "vlsi.inputs.hierarchical.config_source": "none", **config}))
    with pytest.raises(SystemExit) as end:
        CLIDriver().main(args=[action, "-p", str(tmp_path / "in.json"), "-o", str(tmp_path / "out.json"),
                               "--obj_dir", str(tmp_path / "obj"), "--log", str(tmp_path / "log.txt")])
    assert end.value.code == code
    return json.loads((tmp_path / "out.json").read_text()) if code == 0 else {}


def _simulated(level, source=None) -> dict:
    return {"sim.outputs.waveforms": [], "sim.outputs.saifs": ["/sim/ucli.saif"],
            "sim.outputs.output_top_module": "Top", "sim.outputs.output_tb_name": "bench",
            "sim.outputs.output_tb_dut": "dut", "sim.outputs.output_level": level,
            "power.inputs.activity_from": source}


@pytest.mark.parametrize("source, simulated, action, level", [
    (None, "par", "sim-to-power", "par"), ("rtl", "rtl", "sim-to-power", "rtl"),
    ("rtl", "rtl", "rtl-activity-to-power-syn", "syn"), ("rtl", "rtl", "rtl-activity-to-power-par", "par")])
def test_the_activity_names_the_level_of_the_netlist(tmp_path, source, simulated, action, level) -> None:
    activity = _convert(tmp_path, action, _simulated(simulated, source))
    assert activity["power.inputs.saifs"] == ["/sim/ucli.saif"] and activity["power.inputs.tb_dut"] == "dut"
    assert activity["power.inputs.level"] == level


@pytest.mark.parametrize("level", ["syn", "par"])
def test_a_build_that_still_uses_sim_rtl_fails_and_says_what_to_do(tmp_path, capfd, level) -> None:
    _convert(tmp_path, f"rtl-activity-to-power-{level}", _simulated("rtl", None), code=1)
    said = capfd.readouterr().out
    assert "takes the activity of sim-rtl, but power.inputs.activity_from is not rtl. Set it, or delete hammer.d in " \
           f"{tmp_path / 'obj'} and run buildfile again." in said
    assert not (tmp_path / "out.json").exists()


@pytest.mark.parametrize("simulated, environment, works", [
    ({}, {}, False), ({"power.inputs.activity_from": None}, {}, False),
    ({"power.inputs.activity_from": "rtl"}, {}, True), ({}, {"power.inputs.activity_from": "rtl"}, True),
    ({"vlsi.builtins.is_complete": False}, {}, True)])
@pytest.mark.parametrize("last", [False, True])
def test_a_simulation_from_before_the_setting_has_to_run_again(tmp_path, capfd, simulated, environment, works,
                                                               last) -> None:
    files = {"sim": {**{k: v for k, v in _simulated("rtl").items() if k != "power.inputs.activity_from"}, **simulated},
             "env": environment, "project": {
                 "vlsi.core.technology": "hammer.technology.nop", "vlsi.inputs.hierarchical.config_source": "none",
                 **({} if environment else {"power.inputs.activity_from": "rtl"})}}
    for name, config in files.items():
        (tmp_path / f"{name}.json").write_text(json.dumps(config))
    configs = [str(tmp_path / f"{name}.json") for name in (("project", "sim") if last else ("sim", "project"))]
    if last and simulated.get("power.inputs.activity_from", "") is None:
        configs.append(configs[0])
    with pytest.raises(SystemExit) as end:
        CLIDriver().main(args=["rtl-activity-to-power-par", "-e", str(tmp_path / "env.json"),
                               *(word for path in configs for word in ("-p", path)), "-o", str(tmp_path / "out.json"),
                               "--obj_dir", str(tmp_path / "obj"), "--log", str(tmp_path / "log.txt")])
    assert (end.value.code == 0) == works == (tmp_path / "out.json").exists()
    assert ("sim-rtl ran without power.inputs.activity_from: rtl" in capfd.readouterr().out) != works


OTHER = "power.inputs.activity_from is {}, but this activity is from sim-{}. To use sim-rtl, set it to rtl in a config"
OLD = "power.inputs.activity_from is rtl, so no stage makes these files again. Name those of sim-rtl in the power " \
      "config instead: {}"
WAVES = ["obj/sim-syn-rundir/out.fsdb", "obj/sim-rtl-rundir/out.fsdb", "obj/sim-par-Block/out.fsdb"]


@pytest.mark.parametrize("level, simulated, source, files, warning", [
    ("par", "par", "rtl", [], OTHER.format("rtl", "par")),
    ("syn", "syn", "rtl", [], OTHER.format("rtl", "syn")),
    ("syn", "syn", "sim-rtl", [], OTHER.format("sim-rtl", "syn")),
    ("par", "rtl", None, [], OTHER.format("not set", "rtl")),
    ("syn", "rtl", "rtl", WAVES, OLD.format(f"{WAVES[2]}, {WAVES[0]}")),
    ("syn", "rtl", "rtl", WAVES[1:2], None),
    ("syn", "syn", None, WAVES, None),
    ("par", None, None, [], None),
    ("par", None, "rtl", [], None),
    ("rtl", "rtl", None, [], None),
    ("rtl", "rtl", "rtl", [], None)])
def test_the_power_stage_says_when_it_gets_other_activity(tmp_path, monkeypatch, capfd, level, simulated, source, files,
                                                          warning) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "top.v").write_text("module Top; endmodule\n")
    (tmp_path / "in.json").write_text(json.dumps({
        "vlsi.core.technology": "hammer.technology.nop", "vlsi.inputs.hierarchical.config_source": "none",
        "vlsi.inputs.power_spec_mode": "empty", "vlsi.core.power_tool": "hammer.power.joules",
        "power.inputs.top_module": "Top", "power.inputs.input_files": ["top.v"], "power.inputs.level": level,
        "power.inputs.waveforms": files[:1],
        "power.inputs.report_configs": [{"waveform_path": file} for file in files[1:]],
        "power.inputs.activity_from": source, **(_simulated(simulated, source) if simulated else {})}))
    with pytest.raises(SystemExit):
        CLIDriver().main(args=["power", "-p", "in.json", "--obj_dir", "obj", "--log", "log.txt"])
    said = [line for line in capfd.readouterr().out.splitlines() if "power.inputs.activity_from" in line]
    assert len(said) == bool(warning) and (warning or "") in "".join(said)


@pytest.mark.parametrize("folder, level, source, stops", [
    ("sim-rtl-rundir", "par", "rtl", True), ("sim-rtl-Block", "syn", "rtl", True),
    ("sim-rtl-rundir", "rtl", "rtl", False), ("sim-par-rundir", "par", "rtl", False),
    ("sim-rtl-rundir", "par", None, False)])
def test_sim_rtl_stops_when_make_gives_it_the_config_of_another_simulation(tmp_path, capfd, folder, level, source,
                                                                           stops) -> None:
    (tmp_path / "in.json").write_text(json.dumps({
        "vlsi.core.technology": "hammer.technology.nop", "vlsi.inputs.hierarchical.config_source": "none",
        "vlsi.core.sim_tool": "hammer.sim.mocksim", "sim.inputs.top_module": "Top", "sim.inputs.level": level,
        "sim.inputs.input_files": ["/dev/null"], "power.inputs.activity_from": source}))
    with pytest.raises(SystemExit) as end:
        CLIDriver().main(args=["sim", "-p", str(tmp_path / "in.json"), "--obj_dir", str(tmp_path / "obj"),
                               "--sim_rundir", str(tmp_path / "obj" / folder), "--log", str(tmp_path / "log.txt")])
    assert (end.value.code != 0) == stops == (f"type: make sim-rtl power-{level}" in capfd.readouterr().out)


# --------------------------------------------------------------------------- the simulators

@pytest.mark.parametrize("tool, level, source, arrays", [
    ("vcs", "rtl", "rtl", True), ("vcs", "rtl", None, False), ("vcs", "par", "rtl", False),
    ("xcelium", "rtl", "rtl", True), ("xcelium", "rtl", None, False), ("xcelium", "par", "rtl", False)])
@pytest.mark.parametrize("mode", ["full", "time"])
def test_the_rtl_simulation_records_registers_in_arrays_too(tmp_path, monkeypatch, tool, level, source, arrays,
                                                            mode) -> None:
    driver = _driver(tmp_path, source, False, **{
        "vlsi.core.sim_tool": f"hammer.sim.{tool}", "sim.inputs.level": level, "sim.inputs.top_module": "Top",
        "sim.inputs.input_files": [str(tmp_path / "top.v")], "sim.inputs.tb_name": "bench", "sim.inputs.tb_dut": "dut",
        "sim.inputs.execute_sim": True, "sim.inputs.saif.mode": mode, "sim.inputs.saif.start_time": "10ns",
        "sim.inputs.saif.end_time": "90ns", f"sim.{tool}.{tool}_bin": sys.executable})
    assert driver.load_sim_tool()
    sim = driver.sim_tool
    os.makedirs(sim.run_dir, exist_ok=True)
    if tool == "xcelium":
        commands = [line for line in sim.generate_saif_tcl_cmd().splitlines() if "-scope" in line]
        assert commands and all(("-scope bench.dut -internal -memories" in line) == arrays for line in commands)
        assert all(("-memories" in line) == arrays for line in commands)
        return
    monkeypatch.setattr(sim, "run_executable", lambda *args, **kwargs: "")
    Path(sim.simulator_executable_path).write_text("")
    sim.run_simulation()
    commands = [line for line in Path(sim.run_tcl_path).read_text().splitlines() if line.startswith("power ")]
    first = {True: ["power -gate_level rtl_on mda"], False: ["power -gate_level on"] if level == "par" else []}[arrays]
    assert commands == [*first, "power dut", "power -report ucli.saif 1e-9 dut"]


# --------------------------------------------------------------------------- the setting

@pytest.mark.parametrize("build", [build_makefile, build_airflow_dag])
def test_a_source_that_does_not_exist_fails_the_build(tmp_path, monkeypatch, build) -> None:
    monkeypatch.setenv("HAMMER_DAGS_FOLDER", str(tmp_path / "dags"))
    with pytest.raises(StageConfigError, match="power.inputs.activity_from is 'syn'. Set it to rtl or leave it out."):
        build(_driver(tmp_path, "syn", False), lambda error: None)


@pytest.mark.parametrize("build", [build_makefile, build_airflow_dag])
@pytest.mark.parametrize("source, own, works", [(None, "rtl", False), ("rtl", "null", False), ("rtl", "rtl", True),
                                                (None, "null", True)])
@pytest.mark.parametrize("given", [False, True])
def test_a_source_that_only_one_stage_reads_fails_the_build(tmp_path, monkeypatch, build, source, own, works,
                                                            given) -> None:
    monkeypatch.setenv("HAMMER_DAGS_FOLDER", str(tmp_path / "dags"))
    (tmp_path / "power.yml").write_text(f"power.inputs:\n  activity_from: {own}\n")
    driver = _driver(tmp_path, source, False, [str(tmp_path / "power.yml")] if given else [],
                     **{"vlsi.core.stage_configs.power_par": [str(tmp_path / "power.yml")]})
    if works:
        build(driver, lambda error: pytest.fail(error))
        return
    with pytest.raises(StageConfigError, match=f"Only power_par reads {tmp_path}/power.yml. Set power.inputs.activity_"
                                               "from in a config that every stage gets."):
        build(driver, lambda error: None)


def test_settings_of_the_power_run_no_other_stage_again(tmp_path, monkeypatch, capsys) -> None:
    flow = ProgramFlow(tmp_path / "design", monkeypatch, capsys)
    stages = ("syn", "par", "drc", "lvs")
    assert [flow.run(stage)[0] for stage in stages] == [1] * 4
    flow.settings.update({"power.inputs.activity_from": "rtl", "power.voltus.analyses": ["average"]})
    assert [flow.run(stage)[0] for stage in stages] == [0] * 4
