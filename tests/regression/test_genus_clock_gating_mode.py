import json
from pathlib import Path

import pytest

from hammer.config import HammerJSONEncoder
from hammer.synthesis.genus import Genus
from hammer.vlsi import HammerDriver


@pytest.mark.parametrize("mode, expected", [
    ("auto", ["set_db lp_clock_gating_infer_enable  true", "set_db lp_clock_gating_prefix  {CLKGATE}",
              "set_db lp_insert_clock_gating  true", "set_db lp_clock_gating_register_aware true"]),
    ("empty", []),
])
def test_only_the_auto_mode_sets_clock_gating_attributes(tmp_path: Path, monkeypatch, mode, expected) -> None:
    (tmp_path / "top.v").write_text("module top; endmodule\n")
    (tmp_path / "project.json").write_text(json.dumps({
        "vlsi.core.technology": "hammer.technology.nop",
        "vlsi.core.synthesis_tool": "hammer.synthesis.genus",
        "synthesis.inputs.top_module": "top",
        "synthesis.inputs.input_files": [str(tmp_path / "top.v")],
        "synthesis.clock_gating_mode": mode,
    }, cls=HammerJSONEncoder))
    driver = HammerDriver(HammerDriver.get_default_driver_options()._replace(
        project_configs=[str(tmp_path / "project.json")], obj_dir=str(tmp_path / "obj"),
        log_file=str(tmp_path / "log.txt")))
    assert driver.load_synthesis_tool()
    tool = driver.syn_tool
    assert isinstance(tool, Genus)
    Path(tool.run_dir).mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(tool, "generate_mmmc_script", lambda: "")
    assert tool.init_environment()
    assert [line for line in tool.output if line.startswith("set_db") and "clock_gating" in line] == expected
