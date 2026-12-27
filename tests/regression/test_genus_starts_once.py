import json
from pathlib import Path
from typing import Callable, List, Tuple

import pytest

from hammer.config import HammerJSONEncoder
from hammer.synthesis import genus
from hammer.vlsi import HammerDriver, HammerTool, HammerToolHookAction, HammerToolStep

STEPS = ["init_environment", "predict_floorplan", "syn_generic", "syn_map", "add_tieoffs", "write_regs",
         "generate_reports", "write_outputs"]
STOPS = {
    "whole run": ([], STEPS),
    "to_step syn_map": ([HammerTool.make_post_pause_hook("syn_map")], STEPS[:4]),
    "until_step syn_map": ([HammerTool.make_pre_pause_hook("syn_map")], STEPS[:3]),
    "only_step syn_map": ([HammerTool.make_pre_resume_hook("syn_map"), HammerTool.make_post_pause_hook("syn_map")],
                          ["syn_map"]),
    "from_step syn_map": ([HammerTool.make_pre_resume_hook("syn_map")], STEPS[3:]),
}
starts = []  # type: List[Tuple[str, List[str]]]


def _stub(name: str):
    def step(self) -> bool:
        self.append("# step " + name)
        return True
    step.__name__ = name
    return step


def _record(self, args: List[str], cwd: str = "") -> str:
    starts.append((args[0], [line[len("# step "):] for line in self.output if line.startswith("# step ")]))
    return ""


def site_genus(x: HammerTool) -> bool:
    x.run_executable(["site_genus", "-site_option"])
    return True


def failing_genus(x: HammerTool) -> bool:
    x.run_executable(["failing_genus"])
    return False


def copy_reports(x: HammerTool) -> bool:
    x.append("# step copy_reports")
    return True


def _site_step(action: Callable[[HammerTool], bool]) -> Callable[[HammerTool], bool]:
    def site_step(x: HammerTool) -> bool:
        return action(x)
    return site_step


class SiteGenus(genus.Genus):
    def run_genus(self) -> bool:
        return site_genus(self)


class CopyingGenus(genus.Genus):
    @property
    def steps(self) -> List[HammerToolStep]:
        return super().steps + [HammerTool.make_step_from_function(copy_reports)]


@pytest.fixture
def driver(tmp_path: Path, monkeypatch) -> HammerDriver:
    starts.clear()
    for name in STEPS:
        monkeypatch.setattr(genus.Genus, name, _stub(name))
    monkeypatch.setattr(genus.Genus, "run_executable", _record)
    (tmp_path / "top.v").write_text("module top; endmodule\n")
    (tmp_path / "project.json").write_text(json.dumps({
        "vlsi.core.technology": "hammer.technology.nop",
        "vlsi.core.synthesis_tool": "hammer.synthesis.genus",
        "synthesis.inputs.top_module": "top",
        "synthesis.inputs.input_files": [str(tmp_path / "top.v")],
        "synthesis.genus.genus_bin": "genus",
    }, cls=HammerJSONEncoder))
    return HammerDriver(HammerDriver.get_default_driver_options()._replace(
        project_configs=[str(tmp_path / "project.json")], obj_dir=str(tmp_path / "obj"),
        log_file=str(tmp_path / "log.txt")))


def _run(driver: HammerDriver, *hooks: HammerToolHookAction) -> bool:
    assert driver.syn_tool is not None or driver.load_synthesis_tool()
    return driver.run_synthesis(hook_actions=list(hooks))[0]


@pytest.mark.parametrize("stop", STOPS)
def test_genus_starts_once_with_the_chosen_steps(driver, stop) -> None:
    hooks, steps = STOPS[stop]
    assert _run(driver, *hooks)
    assert starts == [("genus", steps)]


@pytest.mark.parametrize("stop", STOPS)
def test_only_the_replacement_of_run_genus_starts_genus(driver, stop) -> None:
    hooks, steps = STOPS[stop]
    assert _run(driver, HammerTool.make_replacement_hook("run_genus", site_genus), *hooks)
    assert starts == [("site_genus", steps)]


@pytest.mark.parametrize("stop", STOPS)
def test_only_the_overriding_run_genus_of_a_subclass_starts_genus(driver, monkeypatch, stop) -> None:
    monkeypatch.setattr(genus, "tool", SiteGenus)
    hooks, steps = STOPS[stop]
    assert _run(driver, *hooks)
    assert starts == [("site_genus", steps)]


@pytest.mark.parametrize("stop", STOPS)
def test_a_removed_run_genus_never_starts_genus(driver, stop) -> None:
    assert _run(driver, HammerTool.make_removal_hook("run_genus"), *STOPS[stop][0])
    assert starts == []


def test_the_last_of_two_replacements_starts_genus(driver) -> None:
    assert _run(driver, HammerTool.make_replacement_hook("run_genus", copy_reports),
                HammerTool.make_replacement_hook("copy_reports", site_genus), *STOPS["to_step syn_map"][0])
    assert starts == [("site_genus", STEPS[:4])]


def test_another_replacement_with_the_same_name_does_not_run_after_a_stop(driver) -> None:
    assert _run(driver, HammerTool.make_replacement_hook("write_outputs", _site_step(copy_reports)),
                HammerTool.make_replacement_hook("run_genus", _site_step(site_genus)), *STOPS["to_step syn_map"][0])
    assert starts == [("site_genus", STEPS[:4])]


@pytest.mark.parametrize("stop", [
    [HammerTool.make_pre_resume_hook("copy_reports"), HammerTool.make_post_pause_hook("copy_reports")],
    [HammerTool.make_post_resume_hook("run_genus")],
], ids=["only_step", "after_step"])
def test_steps_after_run_genus_alone_do_not_start_genus(driver, stop) -> None:
    assert _run(driver, HammerTool.make_post_insertion_hook("run_genus", copy_reports), *stop)
    assert starts == []


def test_a_step_that_a_subclass_adds_after_run_genus_does_not_run_after_a_stop(driver, monkeypatch) -> None:
    monkeypatch.setattr(genus, "tool", CopyingGenus)
    assert _run(driver, *STOPS["to_step syn_map"][0])
    assert starts == [("genus", STEPS[:4])]


@pytest.mark.parametrize("stop", [HammerTool.make_pre_pause_hook, HammerTool.make_post_pause_hook],
                         ids=["until_step", "to_step"])
def test_a_stop_at_run_genus_starts_genus_once(driver, stop) -> None:
    assert _run(driver, HammerTool.make_post_insertion_hook("run_genus", copy_reports), stop("run_genus"))
    assert starts == [("genus", STEPS)]


def test_every_run_of_the_same_tool_starts_genus_once(driver) -> None:
    stop, replace = STOPS["to_step syn_map"][0], HammerTool.make_replacement_hook("run_genus", site_genus)
    for hooks, expected in ((stop, "genus"), ([replace, *stop], "site_genus"), (stop, "genus"), ([], "genus")):
        starts.clear()
        assert _run(driver, *hooks)
        assert [name for name, _ in starts] == [expected]
    assert driver.syn_tool is not None and driver.syn_tool.steps_after_pause == []


def test_a_replacement_that_fails_fails_a_run_with_a_stop_option(driver) -> None:
    with pytest.raises(AssertionError, match="failing_genus failed"):
        _run(driver, HammerTool.make_replacement_hook("run_genus", failing_genus), *STOPS["to_step syn_map"][0])
