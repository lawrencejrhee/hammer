import json

import pytest

from tests.utils import sky130_open_pdk, sky130_scl_project as scl


@pytest.mark.parametrize("library", ["sky130_fd_sc_hd", "sky130_scl"])
@pytest.mark.parametrize("exists", [True, False])
def test_lvs_gets_the_netlist_when_the_pdk_has_it(tmp_path, monkeypatch, capsys, library, exists) -> None:
    work = scl.project(tmp_path)
    scl.isolate(monkeypatch, work)
    io = sky130_open_pdk.add_open_libraries(tmp_path / "pdk") / "libs.ref" / "sky130_fd_io"
    for name in ("cdl/sky130_ef_io.cdl", "spice/sky130_fd_io.spice"):
        scl.write(io / name, "* pads\n")
    analog = io / "spice" / "sky130_ef_io__analog.spice"
    if exists:
        scl.write(analog, "* analog pads\n")
    own = scl.write(work / "own.json", json.dumps({"technology.sky130.stdcell_library": library}))
    control = scl.lvs_control_file(work, work / "build", capsys, ["-p", str(own)])
    assert control.splitlines().count(f'schematic_path "{analog}" spice;') == int(exists)
