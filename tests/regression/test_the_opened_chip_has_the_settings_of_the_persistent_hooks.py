import json
import os

import pytest

from hammer.vlsi import HammerDriver, HammerDriverOptions, HammerTool

PYTHON = {"par.innovus.version": "251", "par.innovus.use_python": True}


def my_setting(tool: HammerTool) -> bool:
    tool.append("set_db my_setting 1")  # type: ignore
    return True


def work(tool: HammerTool) -> bool:
    tool.append("puts work")  # type: ignore
    return True


def _run(tmp_path, hooks, **settings):
    """The lines of the script that opens the chip, and those of the script that Innovus got."""
    (tmp_path / "top.mapped.v").write_text("module top(input clk); endmodule\n")
    (tmp_path / "project.json").write_text(json.dumps({
        "vlsi.core.technology": "hammer.technology.nop",
        "vlsi.core.node": 130,
        "vlsi.core.max_threads": 3,
        "vlsi.core.par_tool": "hammer.par.innovus",
        "vlsi.inputs.hierarchical.config_source": "none",
        "par.innovus.innovus_bin": "/bin/true",
        "par.inputs.top_module": "top",
        "par.inputs.input_files": [str(tmp_path / "top.mapped.v")],
        **settings,
    }))
    driver = HammerDriver(HammerDriverOptions(
        environment_configs=[], project_configs=[str(tmp_path / "project.json")],
        log_file=str(tmp_path / "log.txt"), obj_dir=str(tmp_path / "obj")))
    assert driver.load_par_tool()
    tool = driver.par_tool
    os.makedirs(tool.run_dir, exist_ok=True)
    assert tool.run_steps([HammerTool.make_step_from_function(work)], tool.get_tool_hooks() + hooks)
    opened = (tmp_path / "obj" / "par-rundir" / "generated-scripts" / "open_chip.tcl").read_text().splitlines()
    script = tmp_path / "obj" / "par-rundir" / ("par.py" if settings else "par.tcl")
    return [line for line in opened if line and not line.startswith(("#", "puts "))], script.read_text().splitlines()


def test_the_opened_chip_has_the_settings_of_the_persistent_hooks(tmp_path) -> None:
    opened, script = _run(tmp_path, [HammerTool.make_persistent_hook(my_setting)])
    assert opened == ["set_db design_process_node 130", "set_multi_cpu_usage -local_cpu 3", "set_db my_setting 1",
                      "read_db latest"]
    assert script.index("set_db my_setting 1") < script.index("puts work") < script.index("exit")


@pytest.mark.parametrize("settings", [{}, PYTHON])
def test_the_opened_chip_has_the_common_settings(tmp_path, settings) -> None:
    opened, _ = _run(tmp_path, [], **settings)
    assert opened == ["set_db design_process_node 130", "set_multi_cpu_usage -local_cpu 3", "read_db latest"]
