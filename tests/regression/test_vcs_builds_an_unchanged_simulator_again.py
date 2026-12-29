import json
import os
import sys

import pytest

from hammer.vlsi import HammerDriver, HammerDriverOptions, submit_command

VCS = """#!/bin/sh
for a; do [ "$before" = -o ] && simv=$a; before=$a; done
if [ -e "$simv.daidir/.vcs.timestamp" ]; then echo "The design hasn't changed and need not be recompiled."; exit 0; fi
mkdir -p csrc "$simv.daidir"
touch "$simv.daidir/.vcs.timestamp"
printf '#!/bin/sh\\n' > "$simv"
chmod +x "$simv"
"""


def _build(tmp_path) -> bool:
    driver = HammerDriver(HammerDriverOptions(
        environment_configs=[], project_configs=[str(tmp_path / "project.json")],
        log_file=str(tmp_path / "log.txt"), obj_dir=str(tmp_path / "obj")))
    assert driver.load_sim_tool()
    return driver.run_sim()[0]


@pytest.mark.skipif(sys.platform == "win32", reason="runs a shell script in the place of VCS")
def test_the_same_simulation_can_run_twice_in_one_folder(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(submit_command, "OUTPUT_WAIT_SECONDS", 0.0)
    (tmp_path / "top.v").write_text("module top(input clk); endmodule\n")
    (tmp_path / "vcs").write_text(VCS)
    (tmp_path / "vcs").chmod(0o755)
    (tmp_path / "project.json").write_text(json.dumps({
        "vlsi.core.technology": "hammer.technology.nop",
        "vlsi.core.sim_tool": "hammer.sim.vcs",
        "synopsys.synopsys_home": "/nowhere",
        "synopsys.SNPSLMD_LICENSE_FILE": "",
        "synopsys.MGLS_LICENSE_FILE": "",
        "sim.vcs.vcs_bin": str(tmp_path / "vcs"),
        "sim.inputs.top_module": "top",
        "sim.inputs.input_files": [str(tmp_path / "top.v")],
        "sim.inputs.level": "rtl",
        "sim.inputs.tb_name": "bench",
        "sim.inputs.execute_sim": False,
    }))
    assert _build(tmp_path) and _build(tmp_path)
    in_use = tmp_path / "obj" / "sim-rundir" / "simv.daidir" / "in_use"
    in_use.mkdir()
    (in_use / "open_file").write_text("")
    in_use.chmod(0o500)
    try:
        assert _build(tmp_path)
        assert os.path.exists(in_use / "open_file") or os.geteuid() == 0
    finally:
        if in_use.exists():
            in_use.chmod(0o700)
