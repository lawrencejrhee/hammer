import json
from pathlib import Path

import pytest

from hammer.par.nop import NopPlaceAndRoute
from hammer.synthesis.nop import NopSynth
from hammer.vlsi import CLIDriver, HammerTool, rtl_check

TOOLS = {"syn": (NopSynth, "genus.log", "Finished exporting design database to file 'pre_second'\n"),
         "par": (NopPlaceAndRoute, "innovus.log", "Writing Binary DB to pre_second/ in single-threaded mode...\n")}


@pytest.mark.parametrize("stage", list(TOOLS))
def test_auto_resumes_only_the_block_that_failed(tmp_path: Path, monkeypatch, stage: str) -> None:
    tool, log, line = TOOLS[stage]
    ran, fails = [], [True]

    def first(self) -> bool:
        ran.append((self.top_module, "first"))
        rundir = Path(self.run_dir)
        (rundir / "pre_second").mkdir(exist_ok=True)
        (rundir / "pre_second" / "db").write_text("design")
        (rundir / log).write_text(line)
        (rundir / "latest").symlink_to("pre_second")
        return True

    def second(self) -> bool:
        ran.append((self.top_module, "second"))
        return not fails[0]

    def digest(paths, include_dirs=(), defines=(), top_module=None):
        return "0" * 64, []

    for name in ("digest_units", "digest_files"):
        monkeypatch.setattr(rtl_check, name, digest)
    for name, value in (("HAMMER_PD_CACHE", "0"), ("HAMMER_PD_CACHE_LEDGER", "0"), ("HAMMER_SUBSTEP_RESUME", "1"),
                        ("HAMMER_DB_CHECKPOINTS", "0"), ("HAMMER_CHECKPOINT_STREAM", "0")):
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(tool, "steps", property(lambda t: HammerTool.make_steps_from_methods(
        [first.__get__(t), second.__get__(t)])))
    for block in ("leaf", "top"):
        (tmp_path / f"{block}.v").write_text(f"module {block}; endmodule\n")
    (tmp_path / "project.json").write_text(json.dumps({
        "vlsi.core.technology": "hammer.technology.nop",
        "vlsi.core.build_system": "sledgehammer",
        "vlsi.core.synthesis_tool": "hammer.synthesis.nop",
        "vlsi.core.par_tool": "hammer.par.nop",
        "vlsi.technology.extra_macro_sizes": [],
        "synthesis.inputs.top_module": "top",
        "synthesis.inputs.input_files": [str(tmp_path / f"{block}.v") for block in ("leaf", "top")],
        "vlsi.inputs.hierarchical": {
            "config_source": "manual", "top_module": "top", "mode": "hierarchical", "constraints": [],
            "manual_modules": [{"top": ["leaf"]}], "manual_placement_constraints": []}}))

    def auto() -> int:
        with pytest.raises(SystemExit) as done:
            CLIDriver().main(["auto", "-p", str(tmp_path / "project.json"), "-o", str(tmp_path / "out.json"),
                              "--obj_dir", str(tmp_path / "obj"), "--log", str(tmp_path / "log.txt")])
        return done.value.code

    assert auto() != 0
    assert ran == [("leaf", "first"), ("leaf", "second")]
    ran.clear()
    fails[0] = False
    assert auto() == 0
    assert ran == [("leaf", "second"), ("top", "first"), ("top", "second")]
