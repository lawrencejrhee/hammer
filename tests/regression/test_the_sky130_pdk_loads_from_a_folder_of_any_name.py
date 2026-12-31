from pathlib import Path
from typing import List

import pytest

from tests.utils import sky130_open_pdk, sky130_scl_project as scl


def _libraries(tmp_path: Path, stdcell_library: str, pdk: str = "sky130A", cadence: str = "sky130_scl") -> List[str]:
    """The library entries of the technology when the PDK and Cadence's library are in folders with these names."""
    work = scl.project(tmp_path)
    root = tmp_path / "pdk"
    sky130_open_pdk.add_open_libraries(root)
    (root / "sky130A").rename(root / pdk)
    if cadence != "sky130_scl":
        (root / "sky130_scl").rename(root / cadence)
    tech = sky130_open_pdk.load(work, {"technology.sky130.sky130A": str(root / pdk),
                                       "technology.sky130.sky130_scl": str(root / cadence),
                                       "technology.sky130.stdcell_library": stdcell_library}).tech
    assert tech is not None
    names = {str(root / cadence): "CADENCE", str(root / pdk): "PDK", str(work): "PROJECT"}
    libraries = [library.model_dump_json() for library in tech.config.libraries]
    for path, name in names.items():
        libraries = [library.replace(path, name) for library in libraries]
    return libraries


@pytest.mark.parametrize("stdcell_library", ["sky130_fd_sc_hd", "sky130_scl"])
@pytest.mark.parametrize("folders", [{"pdk": "open_pdks"}, {"pdk": "sky130A_with_sky130_fd_io"},
                                     {"cadence": "sky130A/sky130_scl_for_sky130_fd_io"}])
def test_the_names_of_the_pdk_folders_do_not_change_the_libraries(tmp_path, stdcell_library, folders) -> None:
    libraries = _libraries(tmp_path / "usual", stdcell_library)
    assert any("sky130_ef_io__vssa_hvc_clamped_pad" in library for library in libraries)
    assert _libraries(tmp_path / "other", stdcell_library, **folders) == libraries
