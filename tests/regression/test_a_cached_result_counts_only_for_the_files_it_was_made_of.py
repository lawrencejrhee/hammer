"""A script names a file whose name no setting and no hook code shows. The cache of the team keeps a result of syn or
par with the list of such files, and the result counts only where they are the same."""
import io
import os
import shutil
import tarfile
from pathlib import Path

import pytest

from hammer.vlsi import HammerTool, design_share, fingerprints, pd_store, rtl_check
from tests.utils.program_flow import RESULT, RESULTS, ProgramFlow


class CachedFlow(ProgramFlow):
    """Copies of one project, of which one is in use. The program copies late.tcl into its result, and the results go to
    and come from blobs."""

    def __init__(self, stage: str, tmp_path, monkeypatch, capsys) -> None:
        super().__init__(tmp_path / "mine", monkeypatch, capsys)
        self.stage, self.blobs, self.monkeypatch = stage, {}, monkeypatch
        self.sources = "late.tcl",
        self.does = RESULTS.replace("echo made", "cat \"$here/late.tcl\"")
        self.write("late.tcl", "one\n")
        monkeypatch.setenv("HAMMER_PD_CACHE", "1")
        monkeypatch.setattr(rtl_check, "digest_units", lambda *args, **kwargs: ("0" * 64, []))
        monkeypatch.setattr(pd_store, "load_stage_blob", self.blobs.get)
        monkeypatch.setattr(pd_store, "stage_blob_runtime", lambda key: (1.0, 1.0) if key in self.blobs else None)
        monkeypatch.setattr(pd_store, "store_stage_blob", lambda tag, key, data, **options: self.blobs.update(
            {key: (tag, data, 1.0, 1.0)}))

    def use(self, name: str) -> None:
        copy = self.root.parent / name
        if not copy.exists():
            shutil.copytree(self.root, copy, ignore=shutil.ignore_patterns("obj", "starts.log"))
        self.root, self.obj = copy, copy / "obj"
        self.monkeypatch.chdir(copy)

    def start_program(self, x: HammerTool) -> bool:
        self.script = "".join(f"source {os.path.normpath(self.root / name)}\n" for name in self.sources)
        return super().start_program(x)

    def go(self) -> tuple:
        """How many programs a call of the stage started, and what its result holds then."""
        started, _ = self.run(self.stage)
        return started, (self.obj / f"{self.stage}-rundir" / RESULT[self.stage]).read_text().strip()

    def forget(self, everything: bool = True) -> None:
        shutil.rmtree(self.obj if everything else self.obj / f"{self.stage}-rundir")


@pytest.fixture(params=["syn", "par"])
def flow(request, tmp_path, monkeypatch, capsys) -> CachedFlow:
    return CachedFlow(request.param, tmp_path, monkeypatch, capsys)


def test_an_edit_after_a_hit_is_noticed(flow) -> None:
    assert flow.go() == (1, "one")
    flow.forget()
    assert flow.go() == (0, "one")
    assert flow.go() == (0, "one")
    flow.write("late.tcl", "two\n")
    assert flow.go() == (1, "two")
    assert flow.go() == (0, "two")


def test_a_result_of_another_text_is_made_again(flow) -> None:
    assert flow.go() == (1, "one")
    flow.use("other")
    assert flow.go() == (0, "one")
    flow.forget()
    flow.write("late.tcl", "two\n")
    assert flow.go() == (1, "two")
    flow.use("mine")
    flow.forget()
    assert flow.go() == (1, "one")


def test_a_failed_run_of_another_text_hides_no_result_of_the_first(flow) -> None:
    assert flow.go() == (1, "one")
    does, flow.does = flow.does, "exit 1\n"
    for name in "late.tcl", "config.tcl":
        flow.write(name, "two\n")
        flow.run(flow.stage)
    flow.does = does
    flow.write("late.tcl", "one\n")
    assert flow.go() == (0, "one")
    flow.write("late.tcl", "two\n")
    assert flow.go() == (1, "two")


@pytest.mark.parametrize("text, started", [("one", 0), ("two", 1)])
def test_the_build_folders_of_two_people_may_lie_anywhere(flow, tmp_path, text, started) -> None:
    flow.obj = tmp_path / "scratch" / "mine"
    flow.obj.parent.mkdir()
    assert flow.go() == (1, "one")
    flow.use("other")
    flow.obj = tmp_path / "scratch" / "of" / "another"
    flow.obj.parent.mkdir()
    flow.write("late.tcl", f"{text}\n")
    assert [flow.go() for _ in range(2)] == [(started, text), (0, text)]
    flow.write("late.tcl", "three\n")
    assert flow.go() == (1, "three")


@pytest.mark.parametrize("text, started", [("one", 0), ("two", 1)])
def test_every_checkout_has_its_own_files_beside_the_folder_of_the_call(flow, text, started) -> None:
    flow.sources = "../tools/own.tcl",
    flow.does = RESULTS.replace("echo made", 'cat "$here/../tools/own.tcl"')
    first = flow.root
    for checkout, own, starts in (("one", "one", 1), ("another", text, started)):
        flow.root = first
        flow.use(f"{checkout}/flow")
        flow.write("../tools/own.tcl", f"{own}\n")
        assert [flow.go() for _ in range(2)] == [(starts, own), (0, own)]


def test_a_hook_may_leave_the_folder_of_the_call(flow, monkeypatch) -> None:
    start_program = flow.start_program

    def with_another_folder(x: HammerTool) -> bool:
        done = start_program(x)
        os.chdir(x.run_dir)
        return done

    def go() -> tuple:
        monkeypatch.chdir(flow.root)
        return flow.go()
    monkeypatch.setattr(flow, "steps", [HammerTool.make_step_from_function(with_another_folder)])
    flow.write("own.sdc", "# one\n")
    flow.settings["vlsi.inputs.custom_sdc_files"] = ["own.sdc"]
    assert [go() for _ in range(2)] == [(1, "one"), (0, "one")]
    flow.use("other")
    assert [go() for _ in range(2)] == [(0, "one")] * 2
    flow.write("late.tcl", "two\n")
    assert [go() for _ in range(2)] == [(1, "two"), (0, "two")]


@pytest.mark.parametrize("name", ["late.tcl", "own.sdc", "top.v"])
def test_a_result_that_was_made_during_an_edit_is_made_again(flow, monkeypatch, name) -> None:
    if flow.stage == "par" and name == "top.v":
        pytest.skip("par reads no RTL")
    monkeypatch.setattr(rtl_check, "digest_units", lambda paths, **_: (Path(paths[0]).read_text().encode().hex(), []))
    flow.write("own.sdc", "# one\n")
    flow.settings["vlsi.inputs.custom_sdc_files"] = ["own.sdc"]
    old, does = (flow.root / name).read_text(), flow.does
    flow.does = f"echo '// edited' >> \"$here/{name}\"\n{does}"
    flow.go()
    flow.does = does
    for user in ("mine", "other"):
        flow.use(user)
        flow.write(name, old)
        assert flow.go() == (int(user == "mine"), "one")


@pytest.mark.parametrize("name, counts", [("own.sdc", True), ("obj/reports/own.rpt", False), ("new.tcl", False)])
def test_only_a_source_file_can_be_edited_during_a_run(tmp_path, name, counts) -> None:
    roots = fingerprints.make_roots(None, str(tmp_path / "obj"), work_dir=str(tmp_path))
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    if name != "new.tcl":
        path.write_text("before\n")
    lines = {str(path): fingerprints.file_line(str(path), roots)}
    assert fingerprints.edited_since(lines, roots) is None
    path.write_text("after\n")
    assert fingerprints.edited_since(lines, roots) == (str(path) if counts else None)


def test_a_run_whose_input_is_gone_at_its_end_does_not_count(flow, monkeypatch) -> None:
    def no_slang(*_, **__) -> None:
        raise rtl_check.SlangNotFound("none")
    if flow.stage == "par":
        pytest.skip("par reads no RTL")
    monkeypatch.setattr(rtl_check, "digest_units", no_slang)
    does, flow.does = flow.does, flow.does + "rm \"$here/top.v\"\n"
    assert flow.go() == (1, "one")
    flow.does = does
    flow.write("top.v", "module top(input a, output b); assign b = a; endmodule\n")
    assert [flow.go() for _ in range(2)] == [(1, "one"), (0, "one")]


def test_a_result_made_with_another_value_of_a_variable_is_made_again(flow, monkeypatch) -> None:
    flow.does = RESULTS.replace("echo made", 'echo "$CHIP_EFFORT"')
    flow.write("late.tcl", "set effort $env(CHIP_EFFORT)\n")
    for user, value, started in (("mine", "low", 1), ("other", "low", 0), ("third", "high", 1), ("mine", "high", 0)):
        monkeypatch.setenv("CHIP_EFFORT", value)
        flow.use(user)
        assert flow.go() == (started, value), user


@pytest.mark.parametrize("place", ["design/obj", "scratch/build"])
def test_a_shared_design_carries_the_files_that_only_its_scripts_name(flow, tmp_path, place) -> None:
    flow.sources = "late.tcl", "../elsewhere.tcl", "made.tcl"
    flow.obj = flow.root / "obj" if place == "design/obj" else tmp_path / place
    flow.obj.parent.mkdir(exist_ok=True)
    flow.write("../elsewhere.tcl", "# not in the project\n")
    flow.write("other.tcl", "# nobody names this one\n")
    flow.does += "echo made > \"$here/made.tcl\"\n"
    assert flow.go()[0] == 1
    bundle = design_share.build_bundle("chip", str(flow.root), str(flow.obj), [], {
        "tools": [str(flow.root / "config.json")]}, "tools", None, flow.settings).manifest
    names = {f"work/{name}" for name in ("late.tcl", "other.tcl", "made.tcl")}
    assert names & set(bundle["files"]) == {"work/late.tcl"}
    assert bundle["external"] == [str(tmp_path / "elsewhere.tcl")]


def test_a_script_in_the_run_folder_comes_with_the_result(flow) -> None:
    name = f"obj/{flow.stage}-rundir/scripts/own.tcl"
    flow.write(name, "puts hi\n")
    flow.sources = "late.tcl", name
    assert flow.go() == (1, "one")
    flow.forget()
    assert [flow.go() for _ in range(2)] == [(0, "one")] * 2
    assert (flow.root / name).read_text() == "puts hi\n"
    for text in ("puts ho\n", "puts hi\n"):
        flow.write(name, text)
        assert [flow.go()[0] for _ in range(2)] == [1, 0]
        assert (flow.root / name).read_text() == text


def test_a_deleted_run_folder_comes_back_only_with_the_same_text(flow) -> None:
    assert flow.go() == (1, "one")
    flow.forget(everything=False)
    assert flow.go() == (0, "one")
    flow.use("other")
    flow.write("late.tcl", "two\n")
    assert flow.go() == (1, "two")
    flow.use("mine")
    flow.forget(everything=False)
    assert flow.go() == (1, "one")


def test_a_file_that_the_run_made_for_itself_may_be_missing(flow) -> None:
    flow.does += "echo hi > \"$here/made.tcl\"\n"
    flow.sources = "late.tcl", "made.tcl"
    for _ in range(2):
        assert flow.run(flow.stage, "--force")[0] == 1
    flow.use("other")
    (flow.root / "made.tcl").unlink()
    assert flow.go() == (0, "one")
    assert flow.go() == (0, "one")


def test_a_file_that_is_new_or_gone_counts_as_another_text(flow) -> None:
    (flow.root / "late.tcl").unlink()
    assert flow.go() == (1, "")
    flow.use("other")
    flow.write("late.tcl", "one\n")
    assert flow.go() == (1, "one")
    flow.use("mine")
    flow.forget()
    assert flow.go() == (1, "")


@pytest.mark.parametrize("kept", ["without a list", "not an archive"])
def test_a_result_without_a_list_counts_and_a_broken_one_does_not(flow, kept) -> None:
    assert flow.go() == (1, "one")
    (key, (tag, data, *times)), = flow.blobs.items()
    flow.forget()
    changed = io.BytesIO()
    if kept == "without a list":
        with tarfile.open(fileobj=io.BytesIO(data)) as old, tarfile.open(fileobj=changed, mode="w:gz") as new:
            for member in old:
                if not member.name.endswith(".pd_cache_files.json"):
                    new.addfile(member, old.extractfile(member) if member.isfile() else None)
    flow.blobs[key] = (tag, changed.getvalue(), *times)
    assert flow.go() == (0 if kept == "without a list" else 1, "one")


def test_one_file_is_read_from_an_archive(tmp_path) -> None:
    for name in ("-a", ".b", ".list", "c", "sub/.list"):
        path = tmp_path / "run" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(name)
    data = pd_store.tar_directory(tmp_path / "run")
    assert pd_store.file_in_tar(data, ".list") == b".list"
    assert pd_store.file_in_tar(data, "sub/.list") == b"sub/.list"
    assert pd_store.file_in_tar(data, "z") is None
    assert pd_store.file_in_tar(data, "sub") is None
