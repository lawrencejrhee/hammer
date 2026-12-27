import json
from pathlib import Path

import pytest

from hammer.par.innovus import Innovus
from hammer.vlsi import HammerDriver, HammerDriverOptions

TCL = ["connect_global_net VDD -type pg_pin -pin_base_name VDD -all",
       "connect_global_net VSS -type pg_pin -pin_base_name VSS -all",
       "connect_global_net VDD -type pg_pin -pin_base_name VCORE -all"]
PYTHON = ["connect_global_net('VDD', type='pg_pin', pin_base_name='VDD', all=True)",
          "connect_global_net('VSS', type='pg_pin', pin_base_name='VSS', all=True)",
          "connect_global_net('VDD', type='pg_pin', pin_base_name='VCORE', all=True)"]


def _tool(tmp_path, settings):
    (tmp_path / "top.v").write_text("module top(input a, output b); assign b = a; endmodule\n")
    (tmp_path / "config.json").write_text(json.dumps({
        "vlsi.core.technology": "hammer.technology.nop",
        "vlsi.core.par_tool": "hammer.par.innovus",
        "vlsi.inputs.hierarchical.config_source": "none",
        "vlsi.inputs.power_spec_type": "cpf",
        "vlsi.inputs.power_spec_mode": "auto",
        "vlsi.inputs.power_spec_contents": "set_cpf_version 1.0e",
        "vlsi.inputs.supplies.power": [{"name": "VDD", "pins": ["VDD", "VCORE"]},
                                       {"name": "VPWR", "pins": ["VPWR"], "tie": "VDD"}],
        "vlsi.inputs.supplies.ground": [{"name": "VSS", "pins": ["VSS"]}],
        "vlsi.technology.extra_macro_sizes": [],
        "par.inputs.input_files": [str(tmp_path / "top.v")],
        "par.inputs.top_module": "top",
        "par.innovus.version": "251",
        "par.innovus.floorplan_mode": "blank",
        **settings,
    }))
    driver = HammerDriver(HammerDriverOptions(environment_configs=[], project_configs=[str(tmp_path / "config.json")],
                                              log_file=str(tmp_path / "log.txt"), obj_dir=str(tmp_path / "obj")))
    assert driver.load_par_tool()
    tool = driver.par_tool
    assert isinstance(tool, Innovus)
    (tmp_path / "obj/par-rundir").mkdir(parents=True)
    return tool


def _power_straps(tmp_path, mode, spec="auto", use_python=False, **settings):
    """The lines of the step that places the power straps."""
    tool = _tool(tmp_path, {"vlsi.inputs.hierarchical.mode": mode, "vlsi.inputs.power_spec_mode": spec,
                            "par.innovus.use_python": use_python, **settings})
    assert tool.power_straps()
    return [line.strip() for line in "\n".join(tool.output).splitlines()]


@pytest.mark.parametrize("mode", ["hierarchical", "top"])
@pytest.mark.parametrize("spec", ["auto", "empty"])
@pytest.mark.parametrize("use_python, expected", [(False, TCL), (True, PYTHON)])
def test_the_power_pins_of_the_blocks_get_the_main_nets(tmp_path, mode, spec, use_python, expected) -> None:
    lines = _power_straps(tmp_path, mode, spec, use_python)
    straps = next(i for i, line in enumerate(lines) if "power_straps." in line and not line.startswith("#"))
    assert [line for line in lines[:straps] if line.startswith("connect_global_net")] == expected
    assert not any("connect_global_net" in line for line in lines[straps:])


def test_a_block_pin_goes_to_the_net_that_names_it_and_else_to_the_net_of_its_name(tmp_path) -> None:
    lines = _power_straps(tmp_path, "top", **{
        "vlsi.inputs.supplies.power": [{"name": "VDD", "pins": ["VPWR"]}, {"name": "VCORE", "pins": ["VSRAM", "VIO"]},
                                       {"name": "VIO"}]})
    pairs = {line.split()[5]: line.split()[1] for line in lines if line.startswith("connect_global_net")}
    assert pairs == {"VDD": "VDD", "VPWR": "VDD", "VCORE": "VCORE", "VSRAM": "VCORE", "VIO": "VCORE", "VSS": "VSS"}


@pytest.mark.parametrize("mode, spec", [("flat", "auto"), ("leaf", "auto"), ("top", "manual")])
def test_a_design_without_blocks_and_a_power_specification_of_the_project_stay_as_they_are(
        tmp_path, mode, spec) -> None:
    assert not [line for line in _power_straps(tmp_path, mode, spec) if "connect_global_net" in line]


LEF = """MACRO top
  PIN a
    DIRECTION INPUT ;
    USE SIGNAL ;
  END a
  PIN VDD
    DIRECTION INOUT ;
    USE POWER ;
  END VDD
  PIN VSS
    DIRECTION INOUT ;
    USE GROUND ;
  END VSS
END top
"""


def _netlist_for_the_parent(tmp_path, netlist, lef=LEF):
    tool = _tool(tmp_path, {"vlsi.inputs.hierarchical.mode": "leaf"})
    run_dir = tmp_path / "obj/par-rundir"
    data = run_dir / "topILMDir/mmmc/ilm_data/top"
    data.mkdir(parents=True)
    (data / "top_postRoute.v.gz").write_bytes(b"")
    (run_dir / "top.lvs.v").write_text(netlist, errors="surrogateescape")
    if lef is not None:
        (run_dir / "topILM.lef").write_text(lef)
    tool.ran_write_ilm = True
    assert tool.fill_outputs()
    ilm, = tool.output_ilms
    assert (run_dir / "top.lvs.v").read_text(errors="surrogateescape") == netlist
    return ilm.netlist, run_dir


@pytest.mark.parametrize("ports, expected", [
    ("a, \n\t\\b[0] , \n\tc", "a, \n\t\\b[0] , \n\tc,\n\tVDD,\n\tVSS"),
    ("", "\n\tVDD,\n\tVSS"),
    ("a, \n\tVDD", "a, \n\tVDD,\n\tVSS"),
    ("VSS, VDD", "VSS, VDD"),
])
def test_the_parent_gets_the_netlist_with_the_power_pins_of_the_lef(tmp_path, ports, expected) -> None:
    head = "/*\n#  Command: write_netlist top.lvs.v -top_module top;\n#  User: Jos\udce9\n*/\n"
    head += "module top_1 (a);\n   input a;\nendmodule\n"
    rest = "\n   input a;\n   wire VSS;\n   buf_1 u1 (.A(a), .VGND(VSS));\nendmodule\nmodule last (a);\nendmodule\n"
    path, run_dir = _netlist_for_the_parent(tmp_path, f"{head}module top (\n\t{ports});{rest}")
    new = "".join(f"\n   inout {name};" for name in ("VDD", "VSS") if name not in ports)
    assert path == str(run_dir / "topILM.lvs.v")
    assert Path(path).read_text(errors="surrogateescape") == f"{head}module top (\n\t{expected});{new}{rest}"


@pytest.mark.parametrize("lef", [None, "MACRO top\n  PIN a\n    USE SIGNAL ;\n  END a\nEND top\n"])
def test_a_block_without_power_pins_hands_its_netlist_on_as_it_is(tmp_path, lef) -> None:
    path, run_dir = _netlist_for_the_parent(tmp_path, "module top (a);\nendmodule\n", lef=lef)
    assert path == str(run_dir / "top.lvs.v")
