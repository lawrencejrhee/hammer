import json
from pathlib import Path

import pytest

from hammer.config import HammerJSONEncoder
from hammer.vlsi import HammerDriver, HammerTool, submit_command


@pytest.mark.parametrize("settings, release", [
    ({}, "DDI231_ISR2"),
    ({"power.joules.version": "231"}, "DDI231"),
    ({"power.joules.version": "251_ISR3"}, "DDI251_ISR3"),
])
def test_joules_starts_from_the_bin_folder_of_its_release(tmp_path: Path, monkeypatch, settings, release) -> None:
    monkeypatch.setattr(submit_command, "OUTPUT_WAIT_SECONDS", 0.0)
    joules = tmp_path / "cadence" / "DDI" / release / "bin" / "joules"
    joules.parent.mkdir(parents=True)
    joules.write_text('#!/bin/sh\necho "$0" >> started\n')
    joules.chmod(0o755)
    (tmp_path / "top.v").write_text("module top; endmodule\n")
    (tmp_path / "project.json").write_text(json.dumps({
        "vlsi.core.technology": "hammer.technology.nop",
        "vlsi.core.power_tool": "hammer.power.joules",
        "cadence.cadence_home": str(tmp_path / "cadence"),
        "power.inputs.level": "rtl",
        "power.inputs.top_module": "top",
        "power.inputs.tb_name": "tb",
        "power.inputs.tb_dut": "dut",
        "power.inputs.input_files": [str(tmp_path / "top.v")],
        **settings,
    }, cls=HammerJSONEncoder))
    driver = HammerDriver(HammerDriver.get_default_driver_options()._replace(
        project_configs=[str(tmp_path / "project.json")], obj_dir=str(tmp_path / "obj"),
        log_file=str(tmp_path / "log.txt")))
    run_dir = tmp_path / "power-rundir"
    assert driver.load_power_tool(run_dir=str(run_dir))
    steps = [HammerTool.make_removal_hook(step) for step in ("init_design", "synthesize_design", "report_power")]
    driver.run_power(hook_actions=steps)
    assert (run_dir / "started").read_text().splitlines() == [str(joules)]
