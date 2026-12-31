import json
from pathlib import Path

import pytest

import hammer.config as hammer_config
from hammer.technology.sky130 import SKY130Tech, pegasus_lvs_blackbox, pegasus_lvs_blackbox_srams
from hammer.vlsi import CLIDriver, HammerTool
from tests.utils import sky130_scl_project as scl

SRAMS_KEY, PADS_KEY = "technology.sky130.lvs_blackbox_srams", "technology.sky130.lvs_blackbox_io_cells"
NAMES = SKY130Tech.sky130_sram_names()
SRAMS = [f"lvs_black_box {name} -gray" for name in NAMES]
PADS = """lvs_black_box simple_por -gray
lvs_black_box sky130_ef_io__* -black
lvs_black_box sky130_fd_io__* -black
lvs_black_box sky130_ef_io__vssio_hvc_clamped_pad -black
lvs_black_box sky130_ef_io__vssa_hvc_clamped_pad -black
lvs_black_box sky130_ef_io__vssd_lvc_clamped3_pad -black
lvs_black_box sky130_ef_io__vdda_hvc_clamped_pad -black
lvs_black_box sky130_ef_io__vccd_lvc_clamped3_pad -black
lvs_black_box sky130_ef_io__vssd_lvc_clamped_pad -black
lvs_black_box sky130_ef_io__vccd_lvc_clamped_pad -black
lvs_black_box sky130_ef_io__vddio_hvc_clamped_pad -black
lvs_discard_pins yes
lvs_report_max -all""".splitlines()
# How a deck says where the ports of black boxes are
PORTS = "lvs_black_box_port met1_in met1_pin met1\n"
SRAM, PAD = "sram22_64x32m4w8", "sky130_ef_io__vssa_hvc_clamped_pad"
MESSAGE = "Pegasus LVS compares only the ports of the IO cells: " \
          "set technology.sky130.lvs_blackbox_io_cells to false to compare them fully"


def _append(tool: HammerTool, line: str) -> bool:
    with open(tool.lvs_ctl_file, "a") as f:
        f.write("\n" + line)
    return True


def after_srams(tool: HammerTool) -> bool:
    return _append(tool, "// after the SRAMs")


def after_pads(tool: HammerTool) -> bool:
    return _append(tool, "// after the pads")


class _HookDriver(CLIDriver):
    def get_extra_lvs_hooks(self):
        return [HammerTool.make_post_insertion_hook("pegasus_lvs_blackbox_srams", after_srams),
                HammerTool.make_post_insertion_hook("pegasus_lvs_blackbox", after_pads)]


class _RemovalDriver(CLIDriver):
    def get_extra_lvs_hooks(self):
        return [HammerTool.make_removal_hook("pegasus_lvs_blackbox")]


class _OwnStepDriver(CLIDriver):
    def get_extra_lvs_hooks(self):
        return [HammerTool.make_post_insertion_hook("generate_lvs_ctl_file", pegasus_lvs_blackbox)]


class _OwnLineDriver(CLIDriver):
    def get_extra_lvs_hooks(self):
        def box_a_pad(tool: HammerTool) -> bool:
            return _append(tool, "  lvs_black_box  sky130_fd_io__top_gpiov2 -gray")
        return [HammerTool.make_post_insertion_hook("generate_lvs_ctl_file", box_a_pad)]


class _OwnSramStepDriver(CLIDriver):
    def get_extra_lvs_hooks(self):
        return [HammerTool.make_post_insertion_hook("generate_lvs_ctl_file", pegasus_lvs_blackbox_srams)]


def _subckt(name: str, *ports: str) -> str:
    return f".SUBCKT {name} {ports[0]}\n+ {' '.join(ports[1:])}\nX0 {ports[0]} n sky130_fd_pr__nfet_01v8 w=1\n.ENDS\n"


@pytest.fixture
def lvs(tmp_path, monkeypatch, capsys):
    """Run Pegasus LVS on a chip with SRAM netlists; give its log, its control file and the lines that hooks added."""
    work = scl.project(tmp_path)
    scl.isolate(monkeypatch, work)
    folder = tmp_path / ("sram22_64x32m4w8_" + "x" * 100)
    netlists = [scl.write(folder / f"{name}.spice", "* netlist\n")
                for name in ["chip", "sram22", "sram22_64x32m4w8_wrapper"] + NAMES]

    def run(settings, driver=CLIDriver, deck=PORTS):
        scl.write(tmp_path / "pdk" / "sky130_cds" / "Sky130_LVS" / "sky130.lvs.v0.0_1.1.pvl", deck)
        config = json.loads((work / "signoff.yml").read_text())
        config["lvs.inputs.schematic_files"] += [str(path) for path in netlists]
        config.update({"lvs.pegasus.add_130a_primitives": False, **settings})
        args = ["-p", str(work / "design.yml"), "-p", str(scl.write(work / "own.json", json.dumps(config)))]
        capsys.readouterr()
        with pytest.raises(SystemExit) as cm:
            driver().main(args=args + ["--obj_dir", str(work / "build"), "--log", str(work / "log.txt"), "lvs"])
        log = capsys.readouterr().out
        assert cm.value.code == 0, log
        lines = (work / "build" / "lvs-rundir" / "pegasuslvsctl").read_text().splitlines()
        end = next(i for i, line in enumerate(lines) if line.startswith("lvs_report_file"))
        return log, lines, [line for line in lines[end + 1:] if line and not line.startswith("schematic_path")]
    return run


@pytest.mark.parametrize("settings, srams, pads", [
    ({}, False, False),
    ({SRAMS_KEY: True}, True, True),
    ({SRAMS_KEY: True, PADS_KEY: False}, True, False),
    ({SRAMS_KEY: True, PADS_KEY: True}, True, True),
    ({PADS_KEY: True}, False, True),
])
def test_each_setting_boxes_its_own_cells(lvs, settings, srams, pads):
    log, lines, boxes = lvs(settings)
    assert boxes == (SRAMS if srams else []) + (PADS if pads else [])
    paths = [Path(line.split('"')[1]) for line in lines if line.startswith("schematic_path")]
    netlists = [path.stem for path in paths if path.suffix == ".spice"]
    assert netlists == (["chip", "sram22_64x32m4w8_wrapper"] if srams
                        else ["chip", "sram22", "sram22_64x32m4w8_wrapper"] + NAMES)
    assert ("lvs_power_name VDD VPWR vdd VPB VPWR vdd1v8 VCCD VCCHIB VCCD1;" in lines) is pads
    assert log.count(MESSAGE) == int(pads)


@pytest.mark.parametrize("settings, boxed", [
    ({}, True), ({PADS_KEY: None}, True), ({PADS_KEY: True}, True), ({PADS_KEY: False}, False),
])
def test_the_pads_of_a_design_are_boxed_unless_the_setting_says_no(tmp_path, lvs, settings, boxed):
    netlist = scl.write(tmp_path / "ring.v", f"module chip_top (VSSA);\n  {PAD} pad (.VSSA(VSSA));\nendmodule\n")
    log, _, boxes = lvs({**settings, "lvs.inputs.schematic_files": [str(netlist)]})
    assert boxes == (PADS if boxed else []) and log.count(MESSAGE) == int(boxed)


@pytest.mark.parametrize("cell, boxed", [(PAD, True), ("sky130_fd_io__top_gpiov2", True), ("my_cell", False)])
def test_only_a_design_with_pads_gets_boxes_by_itself(tmp_path, lvs, cell, boxed):
    netlist = scl.write(tmp_path / "ring.v", f"module chip_top (VSSA);\n  {cell} pad (.VSSA(VSSA));\nendmodule\n")
    _, _, boxes = lvs({"lvs.inputs.schematic_files": [str(netlist)]})
    assert boxes == (PADS if boxed else [])


@pytest.mark.parametrize("cell", [PAD, "sky130_fd_io__top_gpiov2", SRAM, "my_cell"])
@pytest.mark.parametrize("setting, boxed", [(None, True), (True, True), (False, False)])
def test_a_driver_can_insert_the_step_that_boxes_srams_and_pads_itself(tmp_path, lvs, cell, setting, boxed):
    netlist = scl.write(tmp_path / "ring.v", f"module chip_top (VSSA);\n  {cell} pad (.VSSA(VSSA));\nendmodule\n")
    log, _, boxes = lvs({PADS_KEY: setting, "lvs.inputs.schematic_files": [str(netlist)]}, _OwnStepDriver)
    assert boxes == SRAMS + (PADS if boxed else []) and log.count(MESSAGE) == int(boxed)
    assert "Pegasus LVS compares the contents of the SRAMs" not in log


@pytest.mark.parametrize("setting, own", [(None, True), (True, False)])
def test_a_project_can_box_its_pads_with_lines_of_its_own(tmp_path, lvs, setting, own):
    netlist = scl.write(tmp_path / "ring.v", f"module chip_top (VSSA);\n  {PAD} pad (.VSSA(VSSA));\nendmodule\n")
    log, _, boxes = lvs({PADS_KEY: setting, "lvs.inputs.schematic_files": [str(netlist)]}, _OwnLineDriver)
    assert boxes == ["  lvs_black_box  sky130_fd_io__top_gpiov2 -gray"] + ([] if own else PADS)
    assert log.count(MESSAGE) == int(not own)


@pytest.mark.parametrize("cell, boxed, hints", [(SRAM, False, 1), (SRAM, True, 0), ("my_cell", False, 0)])
def test_a_design_with_srams_hears_of_the_setting_that_boxes_them(tmp_path, lvs, cell, boxed, hints):
    netlist = scl.write(tmp_path / "chip.v", f"module chip_top (clk);\n  {cell} mem (.clk(clk));\nendmodule\n")
    log, _, boxes = lvs({SRAMS_KEY: boxed, "lvs.inputs.schematic_files": [str(netlist)]})
    assert log.count(f"set {SRAMS_KEY} to true to compare only their ports") == hints
    assert boxes == (SRAMS + PADS if boxed else [])


@pytest.mark.parametrize("line", ["lvs_black_box my_macro -gray", f"// lvs_black_box {SRAM} -gray"])
def test_only_the_box_of_an_sram_stops_that_message(tmp_path, lvs, line):
    class OneLineDriver(CLIDriver):
        def get_extra_lvs_hooks(self):
            def add_the_line(tool: HammerTool) -> bool:
                return _append(tool, line)
            return [HammerTool.make_post_insertion_hook("generate_lvs_ctl_file", add_the_line)]
    netlist = scl.write(tmp_path / "chip.v", f"module chip_top (clk);\n  {SRAM} mem (.clk(clk));\nendmodule\n")
    log, _, boxes = lvs({"lvs.inputs.schematic_files": [str(netlist)]}, OneLineDriver)
    assert boxes == [line] and log.count(f"set {SRAMS_KEY} to true to compare only their ports") == 1


@pytest.mark.parametrize("pads", [False, True])
def test_a_driver_can_insert_the_step_that_boxes_the_srams_itself(tmp_path, lvs, pads):
    pad = f"  {PAD} pad (.VSSA(clk));\n" if pads else ""
    netlist = scl.write(tmp_path / "chip.v", f"module chip_top (clk);\n{pad}  {SRAM} mem (.clk(clk));\nendmodule\n")
    log, _, boxes = lvs({"lvs.inputs.schematic_files": [str(netlist)]}, _OwnSramStepDriver)
    assert boxes == SRAMS + PADS * pads and "Pegasus LVS compares the contents of the SRAMs" not in log


def test_a_boxed_cell_keeps_its_ports_and_nothing_else(tmp_path, lvs):
    pads = scl.write(tmp_path / "pads" / "sky130_ef_io.cdl", "* pads\n" + _subckt(PAD, "VSSA", "VDDA", "P_PAD"))
    srams = [scl.write(tmp_path / "srams" / name, _subckt("inner_cell", "a", "b") + _subckt(SRAM, "vdd", "vss", "clk"))
             for name in (f"{SRAM}.spice", "sram22.spice")]
    cells = scl.write(tmp_path / "cells.cdl", _subckt("my_cell", "in", "out"))
    _, lines, boxes = lvs({SRAMS_KEY: True,
                           "lvs.inputs.schematic_files": [str(path) for path in [cells, pads] + srams]})
    assert boxes == SRAMS + PADS
    read = [Path(line.split('"')[1]) for line in lines if line.startswith("schematic_path")]
    assert cells in read and not {pads, *srams} & set(read)
    copies = [path.read_text() for path in read if path.parent.name == "lvs-rundir"]
    assert sorted(copies) == [f".SUBCKT {PAD} VSSA\n+ VDDA P_PAD\n.ends\n", f".SUBCKT {SRAM} vdd\n+ vss clk\n.ends\n"]


@pytest.mark.parametrize("pads", [None, True, False])
def test_drivers_can_attach_hooks_to_both_steps(lvs, pads):
    _, _, boxes = lvs({SRAMS_KEY: True, PADS_KEY: pads}, _HookDriver)
    assert boxes == SRAMS + ["// after the SRAMs"] + ([] if pads is False else PADS) + ["// after the pads"]


LAYERS = "layer_def li1_in\t1023\nlayer_def li1_label\t1115\n  layer_def met5_in 1035\nlayer_def met4_inner 7\n"


@pytest.mark.parametrize("deck, layers", [
    ("// lvs_black_box_port met1_in met1_pin met1\n" + LAYERS, ["li1", "met5"]), (LAYERS + "  " + PORTS, [])])
def test_a_deck_without_ports_for_boxes_gets_them_for_its_metal_layers(lvs, deck, layers):
    _, _, boxes = lvs({SRAMS_KEY: True}, deck=deck)
    assert boxes == SRAMS + PADS + [f"lvs_black_box_port {layer}_in {layer}_label {layer}" for layer in layers]


def test_a_driver_can_remove_the_step_that_boxes_the_pads(tmp_path, lvs):
    netlist = scl.write(tmp_path / "ring.v", f"module chip_top (VSSA);\n  {PAD} pad (.VSSA(VSSA));\nendmodule\n")
    log, _, boxes = lvs({SRAMS_KEY: True, "lvs.inputs.schematic_files": [str(netlist)]}, _RemovalDriver)
    assert boxes == SRAMS and MESSAGE not in log


def test_the_setting_of_the_pads_accepts_only_a_bool_or_null():
    def value(project):
        db = hammer_config.HammerDatabase()
        db.update_technology(*hammer_config.load_config_from_defaults("hammer.technology.sky130", types=True))
        db.update_project([project])
        return db.get_setting(PADS_KEY)

    assert [value(project) for project in ({}, {PADS_KEY: None}, {PADS_KEY: True}, {PADS_KEY: False})] == \
        [None, None, True, False]
    with pytest.raises(TypeError):
        value({PADS_KEY: "false"})
