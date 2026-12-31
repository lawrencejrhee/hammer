import errno
import json
import os
import stat
import threading
from pathlib import Path

import pytest

from hammer.config import HammerDatabase, config_src
from hammer.vlsi import CLIDriver, HammerDriver, HammerTool, legacy_hammer, rtl_check

STAGES = ("syn", "par", "drc", "lvs")
CONFIG = {"my.width": 4, "synthesis.a": 1, "par.a": 1, "drc.a": 1, "lvs.a": 1}


def _start(stage: str, master: Path, force: bool = False, **changes) -> HammerDatabase:
    """The stage's check as an action makes it before its tool starts; commit_master_database ends the run."""
    db = HammerDatabase()
    db.update_project([dict(CONFIG, **changes)])
    assert db.stage_change_check(stage, str(master), force=force)
    return db


def _skips(stage: str, master: Path, **changes) -> bool:
    db = HammerDatabase()
    db.update_project([dict(CONFIG, **changes)])
    return not db.stage_change_check(stage, str(master))


def _marks(master: Path) -> dict:
    record = json.loads(master.read_text())
    return {stage: bool(record.get(f"{stage}.needsToRerun")) for stage in STAGES}


@pytest.fixture
def master(tmp_path) -> Path:
    """The record of a design whose four stages are up to date."""
    path = tmp_path / "obj" / "master_database.json"
    path.parent.mkdir()
    for stage in STAGES:
        _start(stage, path).commit_master_database()
    assert _marks(path) == dict.fromkeys(STAGES, False)
    return path


@pytest.mark.parametrize("first,second", [("drc", "lvs"), ("lvs", "drc")])
def test_both_stages_are_up_to_date_after_running_side_by_side(master, first, second) -> None:
    for changes in ({"drc.a": 2, "lvs.a": 2}, {"my.width": 6}):
        runs = {stage: _start(stage, master, **changes) for stage in ("drc", "lvs")}
        for stage in (first, second):
            runs[stage].commit_master_database()
        assert _skips("drc", master, **changes) and _skips("lvs", master, **changes)
        upstream = "my.width" in changes
        assert _marks(master) == {"syn": upstream, "par": upstream, "drc": False, "lvs": False}
        for stage in STAGES:
            _start(stage, master, force=True).commit_master_database()


@pytest.mark.parametrize("failed,done", [("drc", "lvs"), ("lvs", "drc")])
def test_a_failed_stage_keeps_its_mark_when_the_other_one_finishes_later(master, failed, done) -> None:
    runs = {stage: _start(stage, master, force=True) for stage in (failed, done)}
    runs[failed].revert_rerun(failed, str(master))
    runs[done].commit_master_database()
    assert _marks(master)[failed] is True and _marks(master)[done] is False
    assert not _skips(failed, master) and _skips(done, master)


def test_a_stage_that_ran_with_an_older_setting_runs_again_with_the_new_one(master) -> None:
    lvs = _start("lvs", master, force=True)
    _start("drc", master, **{"my.width": 6}).commit_master_database()
    lvs.commit_master_database()
    assert not _skips("lvs", master, **{"my.width": 6})
    assert _marks(master)["drc"] is True


def test_a_run_records_the_settings_that_it_was_checked_with(master) -> None:
    run = _start("lvs", master, **{"my.width": 6})
    run.update_project([dict(CONFIG, **{"my.width": 8})])
    run.commit_master_database()
    assert _skips("lvs", master, **{"my.width": 6})


def test_the_end_of_a_run_waits_for_a_stage_that_changes_the_record(master) -> None:
    run = _start("lvs", master, force=True)
    lock = master.with_name("master_database.json.lock")
    lock.write_text("")
    thread = threading.Thread(target=run.commit_master_database)
    thread.start()
    thread.join(0.3)
    waited = thread.is_alive()
    master.write_text(json.dumps(dict(json.loads(master.read_text()), **{"drc.needsToRerun": True})))
    lock.unlink()
    thread.join()
    assert waited and _marks(master) == {"syn": False, "par": False, "drc": True, "lvs": False}


def test_a_single_run_writes_what_its_check_announced(master, capsys) -> None:
    for stage in STAGES:
        run = _start(stage, master, **{"my.width": 6, "par.a": None, "my.new": [1]})
        announced = run._pending_master_db[1]
        run.revert_rerun(stage, str(master), reason="pending")
        assert _marks(master)[stage] is True
        capsys.readouterr()
        run.commit_master_database()
        assert capsys.readouterr().out == f"Updated Database exported to {master}\n"
        assert master.read_text() == announced


def test_the_record_is_replaced_in_one_step_and_nothing_stays_beside_it(master, monkeypatch) -> None:
    os.chmod(master, 0o660)
    link = master.parent / "linked" / "master_database.json"
    link.parent.mkdir()
    link.symlink_to(master)
    replaced = []
    real = os.replace
    monkeypatch.setattr(config_src.os, "chown", None)
    monkeypatch.setattr(config_src.os, "replace", lambda a, b: (replaced.append(json.loads(Path(a).read_text())),
                                                               real(a, b))[1])
    run = _start("lvs", link, force=True)
    run.revert_rerun("lvs", str(link))
    run.commit_master_database()
    run.mark_from_stage("par", str(link))
    assert [r["lvs.needsToRerun"] for r in replaced] == [True, False, True]
    assert link.is_symlink() and stat.S_IMODE(master.stat().st_mode) == 0o660
    assert sorted(p.name for p in master.parent.rglob("*")) == ["linked", "master_database.json",
                                                                "master_database.json"]


def test_the_record_keeps_its_group(master) -> None:
    mine = os.stat(master).st_gid
    others = [group for group in os.getgroups() if group != mine] or [mine + 1] * (os.geteuid() == 0)
    try:
        os.chown(master, -1, others[0])
    except (IndexError, OSError):
        pytest.skip("this user can give a file no other group")
    os.chmod(master, 0o660)
    HammerDatabase().revert_rerun("lvs", str(master))
    assert _marks(master)["lvs"] is True
    assert (os.stat(master).st_gid, stat.S_IMODE(os.stat(master).st_mode)) == (others[0], 0o660)


@pytest.mark.parametrize("reason", [errno.EPERM, errno.EINVAL])
def test_a_record_of_a_group_that_this_user_cannot_give_is_written_in_place(master, monkeypatch, reason) -> None:
    def refused(path, user, group):
        raise OSError(reason, os.strerror(reason), path)

    real = Path.stat
    monkeypatch.setattr(config_src.os, "chown", refused)
    monkeypatch.setattr(Path, "stat", lambda path, **kwargs: os.stat_result(
        [*real(path, **kwargs)[:5], 0 if path == Path(os.path.realpath(master)) else 1, *real(path, **kwargs)[6:]]))
    inode = os.stat(master).st_ino
    HammerDatabase().revert_rerun("lvs", str(master))
    assert _marks(master)["lvs"] is True and os.stat(master).st_ino == inode


def test_a_full_disk_leaves_the_old_record(master, monkeypatch) -> None:
    def full(path, text):
        with open(path, "w") as f:
            f.write(text[:9])
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC), str(path))

    before = master.read_text()
    monkeypatch.setattr(Path, "write_text", full)
    with pytest.raises(OSError):
        HammerDatabase().revert_rerun("lvs", str(master))
    assert master.read_text() == before and [p.name for p in master.parent.iterdir()] == ["master_database.json"]


def test_a_record_in_a_folder_that_cannot_be_written_is_updated(master) -> None:
    run = _start("lvs", master, force=True)
    os.chmod(master.parent, 0o555)
    try:
        run.revert_rerun("lvs", str(master))
        failed = _marks(master)
        run.commit_master_database()
    finally:
        os.chmod(master.parent, 0o755)
    assert failed["lvs"] is True and _marks(master)["lvs"] is False


def test_a_record_that_cannot_be_replaced_is_written_in_place(master, monkeypatch) -> None:
    def refused(source, target):
        raise PermissionError(1, "Operation not permitted", source)

    monkeypatch.setattr(config_src.os, "replace", refused)
    HammerDatabase().revert_rerun("lvs", str(master))
    assert _marks(master)["lvs"] is True
    assert os.listdir(master.parent) == ["master_database.json"]


@pytest.mark.parametrize("way,stages", [("revert_rerun", STAGES), ("mark_from_stage", ("drc", "lvs")),
                                        ("forget_stage_records", STAGES)])
def test_marks_set_at_the_same_moment_all_stay(master, way, stages) -> None:
    for _ in range(20):
        start = threading.Barrier(len(stages))

        def mark(stage: str) -> None:
            db = HammerDatabase()
            start.wait()
            if way == "forget_stage_records":
                legacy_hammer.forget_stage_records(None, stage, str(master.parent), str(master))
            else:
                getattr(db, way)(stage, str(master))

        threads = [threading.Thread(target=mark, args=(stage,)) for stage in stages]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert _marks(master) == {stage: stage in stages for stage in STAGES}
        master.write_text(json.dumps({f"{stage}.needsToRerun": False for stage in STAGES}))


def test_a_lock_left_by_a_killed_stage_holds_up_one_write_only(master, monkeypatch) -> None:
    monkeypatch.setattr(config_src, "RECORD_LOCK_SECONDS", 0.1)
    lock = master.with_name("master_database.json.lock")
    lock.write_text("")
    HammerDatabase().revert_rerun("lvs", str(master))
    assert _marks(master)["lvs"] is True
    assert not lock.exists()


def _digest(paths, include_dirs=(), defines=(), top_module=None):
    return "0" * 64, []


class SideBySide(CLIDriver):
    """lvs during which a whole drc action runs, as make -j2 drc lvs and an Airflow run start them."""
    drc_args: list = []
    drc_works = True

    def get_extra_lvs_hooks(self):
        return [HammerTool.make_persistent_hook(drc_meanwhile)]


def drc_meanwhile(x: HammerTool) -> bool:
    if SideBySide.drc_args:
        with pytest.raises(SystemExit) as cm:
            SideBySide().main(args=SideBySide.drc_args)
        assert (cm.value.code == 0) == SideBySide.drc_works
    return True


@pytest.mark.parametrize("drc_works", [True, False])
def test_drc_that_ran_during_lvs_is_skipped_only_after_a_success(tmp_path, monkeypatch, capsys, drc_works) -> None:
    monkeypatch.setattr(rtl_check, "digest_units", _digest)
    monkeypatch.setattr(rtl_check, "digest_files", _digest)
    for name in ("HAMMER_PD_CACHE", "HAMMER_AIRFLOW_DESIGN", "HAMMER_SUBSTEP_RESUME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HAMMER_DB_CHECKPOINTS", "0")
    run_drc = HammerDriver.run_drc

    def drc_tool(driver, hooks):
        ok, output = run_drc(driver, hooks)
        return ok and SideBySide.drc_works, output

    monkeypatch.setattr(HammerDriver, "run_drc", drc_tool)
    (tmp_path / "top.v").write_text("module dummy(input a, output b); assign b = a; endmodule\n")
    (tmp_path / "dummy.gds").write_text("gds\n")
    (tmp_path / "config.json").write_text(json.dumps({
        "vlsi.core.technology": "hammer.technology.nop",
        "vlsi.core.drc_tool": "hammer.drc.mockdrc",
        "vlsi.core.lvs_tool": "hammer.lvs.mocklvs",
        "vlsi.inputs.hierarchical.config_source": "none",
        "synthesis.inputs.top_module": "dummy",
        "synthesis.inputs.input_files": [str(tmp_path / "top.v")],
        "drc.inputs.top_module": "dummy",
        "drc.inputs.layout_file": str(tmp_path / "dummy.gds"),
        "lvs.inputs.top_module": "dummy",
        "lvs.inputs.layout_file": str(tmp_path / "dummy.gds"),
        "lvs.inputs.schematic_files": [str(tmp_path / "top.v")],
    }))

    def args(action: str, *more: str) -> list:
        return [action, "-p", str(tmp_path / "config.json"), "-o", str(tmp_path / f"{action}.json"),
                "--obj_dir", str(tmp_path / "obj"), "--log", str(tmp_path / "log.txt"), *more]

    def run(action: str, *more: str) -> str:
        capsys.readouterr()
        with pytest.raises(SystemExit) as cm:
            SideBySide().main(args=args(action, *more))
        out = capsys.readouterr().out
        assert cm.value.code == 0, out
        return out

    monkeypatch.setattr(SideBySide, "drc_args", [])
    monkeypatch.setattr(SideBySide, "drc_works", True)
    run("drc")
    run("lvs")
    assert "can skip drc" in run("drc") and "can skip lvs" in run("lvs")
    monkeypatch.setattr(SideBySide, "drc_args", args("drc", "--force"))
    monkeypatch.setattr(SideBySide, "drc_works", drc_works)
    run("lvs", "--force")
    monkeypatch.setattr(SideBySide, "drc_works", True)
    assert ("can skip drc" in run("drc")) == drc_works
    assert "can skip lvs" in run("lvs")
