from pathlib import Path
from typing import List, Tuple

import pytest

from hammer.logging import HammerVLSILogging, Level
from tests.utils import sky130_open_pdk, sky130_scl_project as scl
from tests.utils.sky130_open_pdk import CORE_PORTS

OTHER_RECT = "1.000 -2.000 24.000 30.000"


def _load(tmp_path: Path, io_lef: str) -> Tuple[str, List[str]]:
    """Load the technology and return the pads that the tools read, and the warnings about their ports."""
    work = scl.project(tmp_path)
    pdk = sky130_open_pdk.add_open_libraries(tmp_path / "pdk")
    source = scl.write(pdk / "libs.ref" / "sky130_fd_io" / "lef" / "sky130_ef_io.lef", io_lef)
    said = []
    HammerVLSILogging.add_callback(lambda message: said.append(message))
    tech = sky130_open_pdk.load(work, {}).tech
    assert tech is not None
    warnings = [entry.message for entry in said if entry.level == Level.WARNING and " port of " in entry.message]
    assert all(str(source) in warning for warning in warnings)
    assert any("validation passed" in entry.message for entry in said) == (warnings == [])
    return (Path(tech.cache_dir) / "sky130_ef_io.lef").read_text(), warnings


def test_the_usual_pads_load_without_a_warning(tmp_path) -> None:
    cached, warnings = _load(tmp_path, sky130_open_pdk.io_lef())
    assert cached.count("CLASS CORE ;") == 2 * len(CORE_PORTS)
    assert warnings == []


@pytest.mark.parametrize("pad, pin, rect", CORE_PORTS)
def test_a_port_with_another_shape_is_connected_to_the_core_and_named_in_a_warning(tmp_path, pad, pin, rect) -> None:
    cached, warnings = _load(tmp_path, sky130_open_pdk.io_lef().replace(f"RECT {rect} ;", f"RECT {OTHER_RECT} ;"))
    assert cached.count(f"PORT\n      CLASS CORE ;\n      LAYER met3 ;\n        RECT {OTHER_RECT} ;") == 2
    assert len(warnings) == 1
    assert f"The {pin} port of {pad} has an unexpected shape" in warnings[0] and f"RECT {rect})" in warnings[0]


def test_a_pad_is_named_also_when_only_its_own_port_has_another_shape(tmp_path) -> None:
    pad, _, rect = CORE_PORTS[0]
    lef = sky130_open_pdk.io_lef().replace(f"RECT {rect} ;", f"RECT {OTHER_RECT} ;", 1)
    warnings = _load(tmp_path, lef)[1]
    assert len(warnings) == 1 and pad in warnings[0]


def test_pads_without_a_port_to_the_core_are_named_in_warnings(tmp_path) -> None:
    cached, warnings = _load(tmp_path, sky130_open_pdk.io_lef().replace("LAYER met3 ;", "LAYER met4 ;"))
    assert "CLASS CORE" not in cached
    assert len(warnings) == len(CORE_PORTS)
    assert all(pad in warning and pin in warning for (pad, pin, _), warning in zip(CORE_PORTS, warnings))
