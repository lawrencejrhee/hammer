import json

import pytest

from hammer.vlsi import CLIDriver, HammerDriver

CLOCKS = {"vlsi.inputs.clocks": [{"name": "clk", "period": "10ns"}], "vlsi.inputs.clocks_meta": "append"}
DELAYS = {"vlsi.inputs.delays": [{"name": "in", "clock": "clk", "delay": "1ns", "direction": "input"}]}
SDC = {"vlsi.inputs.custom_sdc_files": ["own.sdc"], "vlsi.inputs.custom_sdc_files_meta": "prependlocal"}


class Build:
    """Two levels on tools that do nothing, where every stage reads only the output of the stage before it."""

    def __init__(self, tmp_path, monkeypatch, constraints) -> None:
        self.tmp, self.obj, self.runs = tmp_path, tmp_path / "obj", []
        for block in ("leaf", "top"):
            (tmp_path / f"{block}.v").write_text(f"module {block}(input clk, input in); endmodule\n")
        (tmp_path / "project").mkdir()
        (tmp_path / "project" / "own.sdc").write_text("")
        (tmp_path / "project" / "project.json").write_text(json.dumps({
            "vlsi.core.technology": "hammer.technology.nop",
            "vlsi.core.build_system": "make",
            **{f"vlsi.core.{tool}_tool": f"hammer.{tool}.nop" for tool in ("synthesis", "par", "drc", "lvs")},
            "vlsi.technology.extra_macro_sizes": [],
            "synthesis.inputs.top_module": "top",
            "synthesis.inputs.input_files": [str(tmp_path / f"{block}.v") for block in ("leaf", "top")],
            "vlsi.inputs.hierarchical.mode": "hierarchical",
            "vlsi.inputs.hierarchical.top_module": "top",
            "vlsi.inputs.hierarchical.config_source": "manual",
            "vlsi.inputs.hierarchical.manual_modules": [{"top": ["leaf"]}],
            "vlsi.inputs.hierarchical.manual_placement_constraints": [],
            "vlsi.inputs.hierarchical.constraints": constraints,
        }))
        for name, stage in (("run_synthesis", "syn"), ("run_par", "par"), ("run_drc", "drc"), ("run_lvs", "lvs")):
            def spy(driver, *args, _real=getattr(HammerDriver, name), _stage=stage, **kwargs):
                self.runs.append((f"{_stage}-{getattr(driver, _stage + '_tool').top_module}",
                                  driver.database.get_setting("vlsi.inputs.clocks"),
                                  driver.database.get_setting("vlsi.inputs.delays"),
                                  driver.database.get_setting("vlsi.inputs.custom_sdc_files")))
                return _real(driver, *args, **kwargs)
            monkeypatch.setattr(HammerDriver, name, spy)

    def _cli(self, action, config, out="out.json") -> None:
        with pytest.raises(SystemExit) as end:
            CLIDriver().main([action, "-p", str(config), "-o", str(self.tmp / out), "--obj_dir", str(self.obj),
                              "--log", str(self.tmp / "log.txt")])
        assert end.value.code == 0, action

    def run(self):
        """Every stage of both blocks; the tools that were started, with their clocks, delays and constraint files."""
        before = len(self.runs)
        for block, first in ("leaf", "project/project.json"), ("top", "syn-top-input.json"):
            if block == "top":
                self._cli("hier-par-to-syn", self.obj / "par-leaf" / "par-output-full.json", first)
            self._cli(f"syn-{block}", self.tmp / first)
            for stage, earlier in ("par", "syn"), ("drc", "par"), ("lvs", "par"):
                made = f"{stage}-{block}-input.json"
                output = self.obj / f"{earlier}-{block}" / f"{earlier}-output-full.json"
                self._cli(f"{earlier}-to-{stage}", output, made)
                self._cli(f"{stage}-{block}", self.tmp / made)
        return self.runs[before:]


@pytest.mark.parametrize("constraints", [
    [{"leaf": {**CLOCKS, **DELAYS, **SDC}}, {"top": dict(CLOCKS)}],
    [{"leaf": [{key: value} for key, value in {**CLOCKS, **DELAYS, **SDC}.items()]}, {"top": [dict(CLOCKS)]}],
    [{"leaf": [dict(CLOCKS), {**DELAYS, **SDC}]}, {"top": [dict(CLOCKS)]}],
], ids=["dict", "list", "short list"])
def test_a_finished_design_runs_nothing_again(tmp_path, monkeypatch, constraints) -> None:
    build = Build(tmp_path, monkeypatch, constraints)
    ran = build.run()
    assert [name for name, *_ in ran] == [
        f"{stage}-{block}" for block in ("leaf", "top") for stage in ("syn", "par", "drc", "lvs")]
    assert all(clocks == CLOCKS["vlsi.inputs.clocks"] for _, clocks, _, _ in ran)
    assert [bool(delays) for _, _, delays, _ in ran] == [True] * 4 + [False] * 4
    assert [files for *_, files in ran] == [[str(tmp_path / "project" / "own.sdc")]] * 4 + [[]] * 4
    assert build.run() == []
