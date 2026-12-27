import json

import pytest

from hammer.vlsi import CLIDriver, HammerTool
from tests.utils import sky130_scl_project as scl

KEY = "drc.pegasus.exclude_io_cells"


class _SignoffDriver(CLIDriver):
    def get_extra_drc_hooks(self):
        return [HammerTool.make_removal_hook("pegasus_drc_blackbox_io_cells")]


@pytest.mark.parametrize("settings, driver, excluded", [
    ({}, CLIDriver, False),
    ({KEY: False}, CLIDriver, False),
    ({KEY: True}, CLIDriver, True),
    ({}, _SignoffDriver, False),
    ({KEY: True}, _SignoffDriver, False),
])
def test_the_pads_are_left_out_only_on_request_and_with_one_warning(tmp_path, monkeypatch, capsys, settings, driver,
                                                                    excluded):
    work = scl.project(tmp_path)
    scl.isolate(monkeypatch, work)
    config = {"drc.inputs.top_module": "chip_top", "drc.inputs.layout_file": str(work / "chip_top.gds"), **settings}
    args = ["-p", str(work / "design.yml"), "-p", str(scl.write(work / "own.json", json.dumps(config)))]
    with pytest.raises(SystemExit) as cm:
        driver().main(args=args + ["--obj_dir", str(work / "build"), "--log", str(work / "log.txt"), "drc"])
    log = capsys.readouterr().out
    assert cm.value.code == 0, log
    lines = (work / "build" / "drc-rundir" / "pegasusdrcctl").read_text().splitlines()
    assert [line for line in lines if "_io__" in line] == (["exclude_cell sky130_ef_io__*"] if excluded else [])
    assert log.count("Pegasus DRC does not check the IO cells sky130_ef_io__*: "
                     "set drc.pegasus.exclude_io_cells to false to check them") == int(excluded)
