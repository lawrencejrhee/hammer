import importlib
from pathlib import Path

import pytest

from hammer.par.nop import NopPlaceAndRoute
from hammer.synthesis.mocksynth import MockSynth
from hammer.technology.nop import NopTechnology
from hammer.vlsi import CLIDriver, HammerTool, rtl_check, substep_resume
from tests.regression.test_a_failed_run_is_resumed_only_while_its_files_are_unchanged import FAILS, ResumableFlow
from tests.utils.program_flow import RESULTS
from tests.utils.step_databases import STEPS, SynFlow


class HookedFlow(SynFlow):
    """syn with a hook of the project after step2 that saves a database of its own name, and without step4."""

    def __init__(self, root: Path, monkeypatch) -> None:
        super().__init__(root, monkeypatch)
        self.hooks = [HammerTool.make_post_insertion_hook("step2", self.step("own_step", saves="eco")),
                      HammerTool.make_removal_hook("step4")]
        monkeypatch.setattr(CLIDriver, "get_extra_synthesis_hooks", lambda _: list(self.hooks))

    def step(self, name: str, saves: str = ""):
        def run(tool: HammerTool) -> bool:
            self.runs[-1].append(name)
            if saves:
                self.save(saves, self.made_with)
            return self.dies_in != name
        run.__name__ = name
        return run


@pytest.fixture(params=["run", "run[1]"])
def flow(request, tmp_path, monkeypatch) -> HookedFlow:
    (tmp_path / request.param).mkdir()
    return HookedFlow(tmp_path / request.param, monkeypatch)


ALL = [*STEPS[:2], "own_step", STEPS[2]]

HOOKS = """from hammer.vlsi import HammerTool


def added(x: HammerTool) -> bool:
    return x.come_to_added()


def hooks(*args):
    return [HammerTool.make_post_insertion_hook("step2", added)]
"""


@pytest.mark.parametrize("dies_in, again", [("own_step", ALL[2:]), ("step3", ALL[3:]), ("step2", ALL[1:])])
def test_a_failed_run_goes_on_from_the_last_step_of_the_tool_or_of_a_hook(flow, dies_in, again) -> None:
    flow.dies_in = dies_in
    assert flow.syn() == 1
    flow.dies_in = ""
    assert (flow.rundir / "pre_eco").exists() is (dies_in != "step2")
    assert flow.syn() == 0
    assert flow.runs[-1] == again


def test_a_resumed_run_that_saves_only_a_database_of_a_hook_is_not_resumed_again(flow) -> None:
    flow.dies_in = "own_step"
    assert flow.syn() == 1 and flow.syn() == 1
    assert flow.runs == [ALL[:3], ["own_step"]]
    flow.dies_in = ""
    assert flow.syn() == 0
    assert flow.runs[-1] == ALL


@pytest.mark.parametrize("flag, step", [("--after_step", "step2"), ("--after_step", "own_step"),
                                        ("--from_step", "step3"), ("--after_step", "step3")])
def test_a_run_from_a_chosen_step_is_resumed_where_it_failed(flow, flag, step) -> None:
    flow.hooks.pop()
    flow.dies_in = "step4"
    assert flow.syn() == 1 and flow.syn(flag, step) == 1
    flow.dies_in = ""
    assert flow.syn() == 0
    order = [*ALL, "step4"]
    assert flow.runs == [order, order[order.index(step) + (flag == "--after_step"):], ["step4"]]


def test_a_database_that_a_hook_names_after_the_step_it_replaces_is_no_start_step(flow) -> None:
    flow.hooks = [HammerTool.make_replacement_hook("step2", flow.step("my_step2", saves="step2"))]
    flow.dies_in = "my_step2"
    assert flow.syn() == 1
    flow.dies_in = ""
    assert flow.syn() == 0
    assert flow.runs == [["step1", "my_step2"], ["my_step2", "step3", "step4"]]


def test_the_noted_steps_are_those_before_which_the_tool_saves_a_database(flow) -> None:
    flow.hooks += [HammerTool.make_pre_insertion_hook("own_step", flow.step("before_own_step")),
                   HammerTool.make_replacement_hook("step3", flow.step("my_step3")),
                   HammerTool.make_persistent_hook(flow.step("lasting")),
                   HammerTool.make_post_persistent_hook("step2", flow.step("lasting_after_step2")),
                   HammerTool.make_pre_insertion_hook("lasting", flow.step("before_lasting"))]
    assert flow.syn() == 0
    steps = substep_resume.read_marker(str(flow.rundir))["steps"]
    assert steps == ["step1", "step2", "before_own_step", "own_step", "my_step3", "dummy_step"]
    assert {path.name for path in flow.rundir.glob("pre_*")} == {f"pre_{name}" for name in [*steps[1:], "eco"]}


@pytest.mark.parametrize("stage", ["syn", "par"])
@pytest.mark.parametrize("whose", ["tool", "technology", "project"])
def test_a_failed_run_goes_on_from_a_step_of_every_hook(tmp_path, monkeypatch, capsys, stage, whose) -> None:
    monkeypatch.setattr(rtl_check, "digest_units", lambda *args, **kwargs: ("0" * 64, []))
    flow = ResumableFlow(stage, tmp_path / "design", monkeypatch, capsys)
    monkeypatch.setattr(HammerTool, "come_to_added", lambda x: flow.come_to("added", Path(x.run_dir)) is None,
                        raising=False)
    # In a file of its own, as this one names the script of the program that the test edits.
    module = f"hooks_of_{whose}_for_{stage}"
    (tmp_path / f"{module}.py").write_text(HOOKS)
    monkeypatch.syspath_prepend(str(tmp_path))
    owner, getter = {"tool": (MockSynth if stage == "syn" else NopPlaceAndRoute, "get_tool_hooks"),
                     "technology": (NopTechnology, f"get_tech_{stage}_hooks"),
                     "project": (CLIDriver, "get_extra_synthesis_hooks" if stage == "syn" else "get_extra_par_hooks"),
                     }[whose]
    monkeypatch.setattr(owner, getter, importlib.import_module(module).hooks)
    flow.does = FAILS
    assert flow.go(code=1) == ["step1", "step2", "added"]
    flow.does = RESULTS
    assert flow.go() == ["added"]


def test_only_databases_of_steps_are_there_to_upload_and_to_start_from(flow) -> None:
    flow.dies_in = "own_step"
    assert flow.syn() == 1
    assert substep_resume.own_checkpoints(str(flow.rundir)) == ["step2", "own_step"]
    found, said = substep_resume.ensure_step_checkpoint(None, "synthesis", str(flow.rundir), "step3")
    assert not found and "Type one of these steps instead: own_step, step2." in said


def test_the_logs_are_found_in_a_folder_with_brackets_in_its_name(tmp_path) -> None:
    folder = tmp_path / "run[1]"
    folder.mkdir()
    (folder / "genus.log").write_text("Finished exporting design database to file 'pre_step2'\n")
    assert substep_resume.announced_order(str(folder)) == ["step2"]
    assert substep_resume._newest_log(str(folder), "genus.log") == str(folder / "genus.log")
