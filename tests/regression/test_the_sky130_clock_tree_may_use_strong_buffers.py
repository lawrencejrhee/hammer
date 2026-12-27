import pytest

from tests.utils import sky130_open_pdk as open_pdk
from tests.utils import sky130_scl_project as scl

BUFFERS = "sky130_fd_sc_hd__clkbuf_16 sky130_fd_sc_hd__clkbuf_8 sky130_fd_sc_hd__clkbuf_4"


@pytest.fixture
def clock_tree(tmp_path):
    def build(tool_name: str) -> str:
        work = scl.project(tmp_path)
        open_pdk.add_open_libraries(tmp_path / "pdk")
        driver = open_pdk.load(work, {
            "technology.sky130.stdcell_library": "sky130_fd_sc_hd",
            "vlsi.core.par_tool": f"hammer.par.{tool_name}",
            "par.innovus.version": "251",
            "par.inputs.input_files": ["chip_top.mapped.v"],
            "par.inputs.top_module": "chip_top",
        })
        assert driver.load_par_tool()
        assert driver.par_tool.clock_tree()
        return "\n".join(driver.par_tool.output)
    return build


def test_innovus_may_drive_the_clock_pin_of_an_sram_with_a_strong_buffer(clock_tree) -> None:
    assert f"set_db cts_buffer_cells {{{BUFFERS}}}" in clock_tree("innovus")


def test_openroad_starts_the_clock_tree_with_the_strongest_buffer(clock_tree) -> None:
    assert f"-root_buf sky130_fd_sc_hd__clkbuf_16 -buf_list {{ {BUFFERS} }}" in clock_tree("openroad")
