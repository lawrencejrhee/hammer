import json

import pytest

from hammer.formal.conformal import Conformal
from hammer.vlsi import HammerDriver, HammerDriverOptions


@pytest.mark.parametrize("defines, options", [
    ([], ["SYNTHESIS"]),
    (None, ["SYNTHESIS"]),
    (["NO_SYNTHESIS"], ["NO_SYNTHESIS", "SYNTHESIS"]),
    (["DATA_WIDTH=32", "SRAM_NAME=ram_64x32", "FAST"], ["DATA_WIDTH=32", "SRAM_NAME=ram_64x32", "FAST", "SYNTHESIS"]),
    (["SYNTHESIS=1", "NO_SYNTHESIS"], ["SYNTHESIS=1", "NO_SYNTHESIS"]),
])
def test_both_sides_get_the_defines_and_the_include_folders(tmp_path, monkeypatch, defines, options) -> None:
    monkeypatch.chdir(tmp_path)
    for name in ("top.v", "top.mapped.v"):
        (tmp_path / name).write_text("module top(input a, output b); assign b = a; endmodule\n")
    (tmp_path / "formal.json").write_text(json.dumps({
        "vlsi.core.technology": "hammer.technology.nop",
        "vlsi.core.formal_tool": "hammer.formal.conformal",
        "vlsi.inputs.hierarchical.config_source": "none",
        "synthesis.inputs.defines": defines,
        "synthesis.inputs.include_dirs": ["rtl/include", "/shared/include"] if defines else [],
        "formal.inputs.top_module": "top",
        "formal.inputs.reference_files": [str(tmp_path / "top.v")],
        "formal.inputs.input_files": [str(tmp_path / "top.mapped.v")],
    }))
    driver = HammerDriver(HammerDriverOptions(environment_configs=[], project_configs=[str(tmp_path / "formal.json")],
                                              log_file=str(tmp_path / "log.txt"), obj_dir=str(tmp_path / "obj")))
    assert driver.load_formal_tool()
    tool = driver.formal_tool
    assert isinstance(tool, Conformal)
    assert tool.setup_designs()
    assert driver.database.get_setting("synthesis.inputs.defines") == defines
    commands = [line for line in "\n".join(tool.output).splitlines() if line.startswith(("read_design ", "add_search"))]
    defines_text = " ".join(f"-define {option}" for option in options)
    folders = [f"add_search_path {folder} -design -both" for folder in (f"{tmp_path}/rtl/include", "/shared/include")]
    assert commands == (folders if defines else []) + [
        f"read_design {tmp_path}/top.v {defines_text} -sva -golden",
        f"read_design {tmp_path}/top.mapped.v {defines_text} -sva -revised"]
