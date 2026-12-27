import json
from pathlib import Path

import pytest

import hammer.config as hammer_config
from hammer.technology.sky130 import SKY130Tech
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


@pytest.fixture
def lvs(tmp_path, monkeypatch, capsys):
    """Run Pegasus LVS on a chip with SRAM netlists; give its log, its control file and the lines that hooks added."""
    work = scl.project(tmp_path)
    scl.isolate(monkeypatch, work)
    folder = tmp_path / ("sram22_64x32m4w8_" + "x" * 100)
    netlists = [scl.write(folder / f"{name}.spice", "* netlist\n")
                for name in ["chip", "sram22", "sram22_64x32m4w8_wrapper"] + NAMES]

    def run(settings, driver=CLIDriver):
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
        return log, lines, [line for line in lines[end + 1:] if line]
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
    assert log.count("Pegasus LVS compares the IO cells by name only: "
                     "set technology.sky130.lvs_blackbox_io_cells to false to compare them fully") == int(pads)


@pytest.mark.parametrize("pads", [None, True, False])
def test_drivers_can_attach_hooks_to_both_steps(lvs, pads):
    _, _, boxes = lvs({SRAMS_KEY: True, PADS_KEY: pads}, _HookDriver)
    assert boxes == SRAMS + ["// after the SRAMs"] + ([] if pads is False else PADS) + ["// after the pads"]


def test_a_driver_can_remove_the_step_that_boxes_the_pads(lvs):
    log, _, boxes = lvs({SRAMS_KEY: True}, _RemovalDriver)
    assert boxes == SRAMS and "by name only" not in log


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
