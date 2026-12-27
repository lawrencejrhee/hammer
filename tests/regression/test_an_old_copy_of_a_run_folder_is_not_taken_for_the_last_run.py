"""People put an old copy of a run folder, or of a record, back by hand, or a stored result with studio. A stage is
skipped only where the result of its last run is, with the settings and files of that run."""
import shutil
from typing import Callable, Dict, Tuple

import pytest

from hammer.shell import pd_store_cli
from hammer.vlsi import HammerTool, pd_store, rtl_check
from tests.utils.program_flow import RESULT, RESULTS, ProgramFlow

MADE = "{ cat \"$here/late.tcl\"; grep -o 'knob .*' run.tcl; }"


class KnobFlow(ProgramFlow):
    """One stage. Its result holds a setting and the text of late.tcl, a file that only its script names."""

    def __init__(self, stage: str, *args) -> None:
        super().__init__(*args)
        self.stage, self.folder = stage, self.obj / f"{stage}-rundir"
        self.does = RESULTS.replace("echo made", MADE)
        self.settings["my.knob"] = 1
        self.write("late.tcl", "one\n")

    def start_program(self, x: HammerTool) -> bool:
        self.script = f"source {self.root}/late.tcl\nset knob {x.get_setting('my.knob')}\n"
        return super().start_program(x)

    def go(self) -> Tuple[int, str]:
        """How many programs a call of the stage started, and what its result holds then."""
        starts, self.out = self.run(self.stage)
        return starts, " ".join((self.folder / RESULT[self.stage]).read_text().split())

    def change(self, what: str) -> str:
        """Change the setting or the file. Returns what a result then holds."""
        if what == "setting":
            self.settings["my.knob"] = 2
            return "one knob 2"
        self.write("late.tcl", "two\n")
        return "two knob 1"


@pytest.fixture(params=["syn", "par", "drc", "lvs"])
def flow(request, tmp_path, monkeypatch, capsys) -> KnobFlow:
    monkeypatch.setattr(rtl_check, "digest_units", lambda *args, **kwargs: ("0" * 64, []))
    return KnobFlow(request.param, tmp_path / "design", monkeypatch, capsys)


@pytest.mark.parametrize("what", ["setting", "file"])
def test_an_old_copy_of_a_run_folder_is_made_again(flow, what) -> None:
    assert flow.go() == (1, "one knob 1")
    old = shutil.copytree(flow.folder, flow.root / "old")
    expected = flow.change(what)
    assert flow.go() == (1, expected)
    shutil.rmtree(flow.folder)
    old.rename(flow.folder)
    assert flow.go() == (1, expected)
    assert (f"{flow.stage} is unchanged, but {flow.folder} holds another run than the last one; "
            f"running {flow.stage}.") in flow.out
    assert flow.go() == (0, expected)


def test_a_copy_of_a_failed_run_is_made_again(flow) -> None:
    assert flow.go() == (1, "one knob 1")
    expected = flow.change("setting")
    does, flow.does = flow.does, "exit 1\n"
    assert flow.go() == (1, "one knob 1")
    failed = shutil.copytree(flow.folder, flow.root / "failed")
    flow.does = does
    assert flow.go() == (1, expected)
    shutil.rmtree(flow.folder)
    failed.rename(flow.folder)
    assert [flow.go() for _ in range(2)] == [(1, expected), (0, expected)]


def test_a_copy_of_the_last_run_counts(flow, monkeypatch) -> None:
    assert flow.go() == (1, "one knob 1")
    copy = shutil.copytree(flow.folder, flow.root / "copy")
    shutil.rmtree(flow.folder)
    copy.rename(flow.folder)
    assert flow.go() == (0, "one knob 1")
    flow.root = shutil.copytree(flow.root, flow.root.parent / "another")
    flow.obj = flow.root / "obj"
    flow.folder = flow.obj / flow.folder.name
    monkeypatch.chdir(flow.root)
    assert flow.go() == (0, "one knob 1")


def test_an_old_record_does_not_hide_the_last_run(flow) -> None:
    assert flow.go() == (1, "one knob 1")
    record = flow.obj / "master_database.json"
    old = record.read_text()
    assert flow.go() == (0, "one knob 1")
    flow.settings["my.knob"] = 2
    assert flow.go() == (1, "one knob 2")
    record.write_text(old)
    flow.settings["my.knob"] = 1
    assert flow.go() == (1, "one knob 1")
    assert f"{flow.stage} is unchanged by its record, but its last run had other settings" in flow.out
    assert flow.go() == (0, "one knob 1")


def test_an_archive_leaves_out_what_its_run_folder_notes(flow) -> None:
    assert flow.go() == (1, "one knob 1")
    note = f".{flow.stage}-last-run.json"
    data = pd_store.tar_directory(flow.folder)
    assert (flow.folder / note).exists() and pd_store.file_in_tar(data, note) is None
    assert pd_store.file_in_tar(data, RESULT[flow.stage]) == (flow.folder / RESULT[flow.stage]).read_bytes()
    pd_store.untar_to_directory(data, flow.obj, as_name=flow.folder.name)
    assert not (flow.folder / note).exists()
    assert flow.go() == (0, "one knob 1")


@pytest.fixture
def studio(flow, monkeypatch) -> Callable[..., None]:
    """studio stage-push and stage-pull for syn and par, with a store of their own."""
    if flow.stage not in ("syn", "par"):
        pytest.skip("only syn and par have stored results that a run uses")
    blobs: Dict[str, bytes] = {}
    monkeypatch.setattr(pd_store, "store_stage_blob", lambda tag, key, data: blobs.update({key: data}))
    monkeypatch.setattr(pd_store, "load_stage_blob", lambda key: ("", blobs[key], None, None))

    def command(name: str, *flags: str) -> None:
        tag = "synthesis" if flow.stage == "syn" else flow.stage
        assert pd_store_cli.main([name, tag, "--rundir", str(flow.folder), "--master",
                                  str(flow.obj / "master_database.json"), *flags]) == 0
    return command


def test_a_pulled_result_counts_only_with_its_own_settings(flow, studio) -> None:
    def with_the_next_stage(knob: int) -> Tuple[int, str]:
        """A call of the stage with this value, and one of the stage after it, which is always given 5."""
        flow.settings["my.knob"] = knob
        done = flow.go()
        flow.settings["my.knob"] = 5
        assert flow.run("par" if flow.stage == "syn" else "drc")[0] == 1
        flow.settings["my.knob"] = knob
        return done
    assert with_the_next_stage(1) == (1, "one knob 1")
    studio("stage-push")
    assert with_the_next_stage(2) == (1, "one knob 2")
    studio("stage-pull", "--overwrite")
    assert "knob 1" in (flow.folder / RESULT[flow.stage]).read_text()
    assert flow.go() == (1, "one knob 2")


@pytest.mark.parametrize("name", ["other.json", "obj/other.json"])
def test_a_result_that_was_pulled_with_another_record_is_not_the_last_run(flow, studio, name) -> None:
    assert flow.go() == (1, "one knob 1")
    studio("stage-push")
    other = shutil.copy(flow.obj / "master_database.json", flow.root / name)
    flow.settings["my.knob"] = 2
    assert flow.go() == (1, "one knob 2")
    studio("stage-pull", "--overwrite", "--master", str(other))
    assert flow.go() == (1, "one knob 2")


def test_a_result_that_was_pulled_with_its_record_counts(flow, studio) -> None:
    assert flow.go() == (1, "one knob 1")
    record = flow.obj / "master_database.json"
    old = record.read_text()
    studio("stage-push")
    flow.settings["my.knob"] = 2
    assert flow.go() == (1, "one knob 2")
    record.write_text(old)
    studio("stage-pull", "--overwrite")
    flow.settings["my.knob"] = 1
    assert flow.go() == (0, "one knob 1")
