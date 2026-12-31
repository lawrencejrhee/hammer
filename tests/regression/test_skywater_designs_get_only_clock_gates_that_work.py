import json
import re
from pathlib import Path
from typing import Any, Dict, List

import pytest

from hammer.tech.specialcells import CellType
from hammer.vlsi import HammerDriver, HammerDriverOptions, submit_command
from tests.utils import sky130_scl_project as scl

def _hd_pdk(pdk: Path) -> Dict[str, Any]:
    hd = pdk / "sky130A" / "libs.ref" / "sky130_fd_sc_hd"
    scl.write(hd / "lib" / "sky130_fd_sc_hd__tt_025C_1v80.lib", "library (sky130_fd_sc_hd__tt_025C_1v80) { }\n")
    tlef = (pdk / "sky130_scl" / "sky130_scl_9T_tech" / "lef" / "sky130_scl_9T.tlef").read_text()
    for corner in ("nom", "min"):
        scl.write(hd / "techlef" / f"sky130_fd_sc_hd__{corner}.tlef", tlef)
    scl.write(hd / "lef" / "sky130_fd_sc_hd.lef", "VERSION 5.7 ;\nEND LIBRARY\n")
    scl.write(hd / "cdl" / "sky130_fd_sc_hd.cdl", "* cells\n")
    scl.write(hd / "verilog" / "sky130_fd_sc_hd.v", "// cells\n")
    scl.write(hd / "verilog" / "primitives.v", "// primitives\n")
    return {"technology.sky130.sky130A": str(pdk / "sky130A"), "technology.sky130.stdcell_library": "sky130_fd_sc_hd"}


def _driver(work: Path, settings: Dict[str, Any]) -> HammerDriver:
    scl.write(work / "tools.yml", json.dumps(settings))
    return HammerDriver(HammerDriverOptions(
        environment_configs=[], project_configs=[str(work / "design.yml"), str(work / "tools.yml")],
        log_file=str(work / "log.txt"), obj_dir=str(work / "build")))


def _genus_script(work: Path, settings: Dict[str, Any]) -> List[str]:
    """The script Genus gets with the technology's hooks."""
    driver = _driver(work, {"vlsi.core.synthesis_tool": "hammer.synthesis.genus",
                            "synthesis.genus.generate_only": True, **settings})
    assert driver.load_synthesis_tool()
    tool = driver.syn_tool
    assert tool is not None and driver.tech is not None
    Path(tool.run_dir).mkdir(parents=True)
    assert tool.run_steps(tool.steps, driver.tech.get_tech_syn_hooks(tool.name))
    return (Path(tool.run_dir) / "syn.tcl").read_text().splitlines()


@pytest.fixture
def work(tmp_path, monkeypatch) -> Path:
    path = scl.project(tmp_path)
    scl.isolate(monkeypatch, path)
    monkeypatch.setattr(submit_command, "OUTPUT_WAIT_SECONDS", 0.0)
    return path


def _joules_script(work: Path, settings: Dict[str, Any]) -> List[str]:
    """The script Joules gets with the technology's hooks."""
    driver = _driver(work, {"vlsi.core.power_tool": "hammer.power.joules",
                            "power.joules.joules_bin": "true",
                            "vlsi.inputs.power_spec_mode": "auto",
                            "vlsi.inputs.power_spec_type": "cpf",
                            "power.inputs": {"level": "rtl", "top_module": "chip_top", "tb_name": "tb", "tb_dut": "dut",
                                             "input_files": ["src/chip_top.v"], "waveforms": []}, **settings})
    assert driver.load_power_tool()
    tool = driver.power_tool
    assert tool is not None and driver.tech is not None
    Path(tool.run_dir).mkdir(parents=True)
    assert tool.run_steps(tool.steps, driver.tech.get_tech_power_hooks(tool.name))
    return next(Path(tool.run_dir).glob("joules-*.tcl")).read_text().splitlines()


def test_genus_may_use_the_clock_gates_with_and_without_a_scan_enable(tmp_path, work) -> None:
    script = "\n".join(_genus_script(work, _hd_pdk(tmp_path / "pdk")))
    found = re.search(r"set_db cts_clock_gating_cells \{([^}]*)\}", script)
    assert found
    assert sorted(found.group(1).split()) == sorted(
        f"sky130_fd_sc_hd__{kind}_{size}" for kind in ("dlclkp", "sdlclkp") for size in (1, 2, 4))
    assert "lp_insert_clock_gating  true" in script and "lp_insert_clock_gating false" not in script


@pytest.mark.parametrize("mode", ["auto", "empty"])
def test_genus_leaves_the_clock_gate_of_cadences_library_switched_off(work, mode) -> None:
    script = _genus_script(work, {"synthesis.clock_gating_mode": mode})
    asked = [line for line in script if "lp_insert_clock_gating" in line and not line.startswith("puts")]
    assert asked[-1] == "set_db / .lp_insert_clock_gating false"
    assert script.index(asked[-1]) < script.index("syn_generic")
    assert "ICG" not in "\n".join(script) and "cts_clock_gating_cells" not in "\n".join(script)


def test_the_clock_tree_gets_no_clock_gate_from_cadences_library(work) -> None:
    tech = _driver(work, {}).tech
    assert tech is not None
    assert tech.get_special_cell_by_type(CellType.CTSBuffer) and not tech.get_special_cell_by_type(CellType.CTSGate)


def test_joules_inserts_no_clock_gates_with_cadences_library(work) -> None:
    script = _joules_script(work, {})
    asked = [line for line in script if "lp_insert_clock_gating" in line and not line.startswith("puts")]
    assert asked[-1] == "set_db / .lp_insert_clock_gating false" and "ICG" not in "\n".join(script)
    assert script.index(asked[-1]) < script.index("syn_power -effort medium")


def test_joules_inserts_clock_gates_with_skywaters_library(tmp_path, work) -> None:
    script = "\n".join(_joules_script(work, _hd_pdk(tmp_path / "pdk")))
    assert "lp_insert_clock_gating true" in script and "lp_insert_clock_gating false" not in script
