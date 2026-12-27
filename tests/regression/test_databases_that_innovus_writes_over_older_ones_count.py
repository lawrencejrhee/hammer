"""Innovus replaces a database: it writes pre_<step>.tmp, deletes the older pre_<step> and renames the new one."""
import os
import shutil

import pytest

from hammer.vlsi import pd_cache, substep_resume


class Par:
    """par with a stand-in for Innovus. A run fails after the databases of steps, or in the write of half at a point."""

    def __init__(self, rundir, monkeypatch) -> None:
        self.rundir = rundir
        self.now = 1000000
        for name, value in (("PD_CACHE", "0"), ("DB_CHECKPOINTS", "0"), ("SUBSTEP_RESUME", "1")):
            monkeypatch.setenv(f"HAMMER_{name}", value)
        monkeypatch.setattr(substep_resume, "_stage_key", lambda driver, tag: self.key)

    def run(self, key, *steps, half=None, point=None, latest=None) -> None:
        self.key = key
        substep_resume.record_attempt(None, "par", str(self.rundir), None, log_name="innovus.log")
        self.log = self.rundir / f"innovus.log{len(list(self.rundir.glob('innovus.log*'))) or ''}"
        self.log.write_text(f"started at {self.now}\n")

        def tool() -> tuple:
            for step in steps:
                self.write_db(f"pre_{step}")
                self.link(f"pre_{step}")
            if half:
                self.write_db(f"pre_{half}", point)
            if latest:
                self.link(latest)
            return False, {}

        assert pd_cache.cache_or_run(None, "par", str(self.rundir), "par-output.json", tool) == (False, {})

    def write_db(self, name, point="renamed") -> None:
        old = self.rundir / name
        new = self.rundir / f"{name}.tmp" if old.exists() else old
        with open(self.log, "a") as f:
            f.write(f"Writing Binary DB to {new.name}/top.v.bin in single-threaded mode...\n")
        new.mkdir(exist_ok=True)
        (new / "top.v.bin").write_text(f"made with {self.key}")
        self.stamp(new / "top.v.bin")
        self.stamp(self.log)
        if new != old and point != "written":
            shutil.rmtree(old)
            if point != "deleted":
                new.rename(old)

    def link(self, name) -> None:
        latest = self.rundir / "latest"
        if latest.is_symlink():
            latest.unlink()
        latest.symlink_to(name)
        self.stamp(latest)

    def stamp(self, path) -> None:
        self.now += 10
        os.utime(path, (self.now, self.now), follow_symlinks=False)

    def next_start(self):
        """The step that the next run goes on from, and what its database was made with."""
        plan = substep_resume.plan_resume(None, "par", str(self.rundir), "par-output.json", "innovus.log")
        return plan and (plan["step"], (self.rundir / f"pre_{plan['step']}" / "top.v.bin").read_text())


@pytest.fixture
def par(tmp_path, monkeypatch) -> Par:
    par = Par(tmp_path, monkeypatch)
    par.run("K1", "place", "clock", "route")
    assert par.next_start() == ("route", "made with K1")
    return par


def test_a_failed_run_goes_on_from_a_database_that_replaced_an_older_one(par) -> None:
    par.run("K2", "place", "clock")
    assert par.next_start() == ("clock", "made with K2")


def test_a_repeated_run_goes_on_from_a_database_that_replaced_its_own(par) -> None:
    par.run("K1", "place", "clock")
    assert par.next_start() == ("clock", "made with K1")


def test_a_run_that_was_told_to_stop_goes_on_from_its_last_step(par) -> None:
    par.run("K2", "place", "clock", latest="post_clock")
    assert par.next_start() == ("clock", "made with K2")


@pytest.mark.parametrize("point", ["written", "deleted", "renamed"])
def test_a_database_counts_only_when_its_write_has_ended(par, point) -> None:
    par.run("K2", "place", half="clock", point=point)
    assert par.next_start() == ("place", "made with K2")


@pytest.mark.parametrize("point", ["written", "deleted", "renamed"])
def test_an_older_database_never_counts_when_the_first_write_was_cut_off(par, point) -> None:
    par.run("K2", half="place", point=point)
    assert par.next_start() is None
