import json

import pytest

from tests.utils import sky130_open_pdk, sky130_scl_project as scl

RULE = "lvs_filter_device D(DIODE_PW2ND_05V5) -prop a -lege 0.43 0.44 -open -layout;"


@pytest.mark.parametrize("library, times", [("sky130_fd_sc_hd", 1), ("sky130_scl", 0)])
def test_only_the_library_whose_antenna_cell_has_that_diode_gets_the_rule(
        tmp_path, monkeypatch, capsys, library, times) -> None:
    work = scl.project(tmp_path)
    scl.isolate(monkeypatch, work)
    io = sky130_open_pdk.add_open_libraries(tmp_path / "pdk") / "libs.ref" / "sky130_fd_io"
    for name in ("cdl/sky130_ef_io.cdl", "spice/sky130_fd_io.spice", "spice/sky130_ef_io__analog.spice"):
        scl.write(io / name, "* pads\n")
    own = scl.write(work / "own.json", json.dumps({"technology.sky130.stdcell_library": library}))
    control = scl.lvs_control_file(work, work / "build", capsys, ["-p", str(own)])
    assert control.splitlines().count(RULE) == times
