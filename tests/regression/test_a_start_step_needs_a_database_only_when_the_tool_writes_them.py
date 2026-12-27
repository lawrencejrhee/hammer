"""--from_step, --start_before_step and --only_step on tools that write a pre_<step> database before each step, as Genus
and Innovus do, and on tools that write none."""
import importlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from hammer.config import HammerJSONEncoder
from hammer.par.innovus import Innovus
from hammer.par.mockpar import MockPlaceAndRoute
from hammer.synthesis.mocksynth import MockSynth
from hammer.vlsi import CLIDriver, pd_store, rtl_check, substep_resume
from tests.utils import fake_checkpoint_db as team

STEPS = ["step1", "step2", "step3", "step4"]


@pytest.fixture(autouse=True)
def _no_database_is_set_up(tmp_path, monkeypatch):
    for name in ("HAMMER_SUBSTEP_RESUME", "HAMMER_DB_CHECKPOINTS", "HAMMER_PD_CACHE", "HAMMER_AIRFLOW_RUN_ID",
                 "HAMMER_AIRFLOW_DESIGN", "AIRFLOW_CTX_DAG_RUN_ID", "AIRFLOW__DATABASE__SQL_ALCHEMY_CONN",
                 "HAMMER_PG_HOST", "HAMMER_PG_PORT", "HAMMER_PG_DB", "HAMMER_PG_USER", "HAMMER_PG_PASSWORD",
                 "PGPASSWORD", "PGPASSFILE", "PGHOSTADDR", "PGSERVICE", "SLEDGE_PG_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AIRFLOW_HOME", str(tmp_path / "airflow"))
    monkeypatch.setenv("SLEDGE_SECRETS_FILE", str(tmp_path / "secrets" / "airflow-secrets.env.gpg"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(pd_store, "psycopg2", None)
    for name in ("digest_units", "digest_files"):
        monkeypatch.setattr(rtl_check, name, lambda *args, **kwargs: ("0" * 64, []))


class Flow:
    """A project whose syn is mocksynth and whose par is mockpar. ran lists the steps of the last stage."""

    def __init__(self, root: Path, monkeypatch) -> None:
        self.root = root
        self.ran: list = []
        for tool, steps in ((MockSynth, STEPS), (MockPlaceAndRoute, ["power_straps", "get_ilms"])):
            for step in steps:
                monkeypatch.setattr(tool, step, self._noted(step, getattr(tool, step)))
        (root / "top.v").write_text("module top; endmodule\n")
        (root / "mock").mkdir()

    def _noted(self, name, real):
        def step(tool) -> bool:
            self.ran.append(name)
            return real(tool)
        step.__name__ = name
        return step

    def run(self, action: str, *flags: str, build_system: str = "make") -> int:
        (self.root / "config.json").write_text(json.dumps({
            "vlsi.core.technology": "hammer.technology.nop",
            "vlsi.core.build_system": build_system,
            "vlsi.core.synthesis_tool": "hammer.synthesis.mocksynth",
            "vlsi.core.par_tool": "hammer.par.mockpar",
            "vlsi.inputs.hierarchical.config_source": "none",
            "vlsi.technology.extra_macro_sizes": [],
            "synthesis.inputs.top_module": "top",
            "synthesis.inputs.input_files": [str(self.root / "top.v")],
            "synthesis.mocksynth.temp_folder": str(self.root / "mock"),
            "par.inputs.top_module": "top",
            "par.inputs.input_files": [str(self.root / "top.v")],
        }, cls=HammerJSONEncoder))
        self.ran.clear()
        with pytest.raises(SystemExit) as done:
            CLIDriver().main(args=[action, *flags, "-p", str(self.root / "config.json"),
                                   "--obj_dir", str(self.root / "obj"), "--log", str(self.root / "log.txt")])
        return done.value.code


@pytest.fixture
def flow(tmp_path, monkeypatch) -> Flow:
    return Flow(tmp_path, monkeypatch)


@pytest.fixture
def writes_databases(monkeypatch) -> None:
    def do_between_steps(self, prev, next) -> bool:
        (Path(self.run_dir) / f"pre_{next.name}").write_text(prev.name)
        return True

    for tool in (MockSynth, MockPlaceAndRoute):
        monkeypatch.setattr(tool, "do_between_steps", do_between_steps, raising=False)


@pytest.mark.parametrize("flags, steps", [
    (("--from_step", "step3"), ["step3", "step4"]),
    (("--start_before_step", "step3"), ["step3", "step4"]),
    (("--only_step", "step3"), ["step3"]),
])
class TestSyn:
    @pytest.mark.parametrize("build_system", ["make", "none", "airflow"])
    def test_a_tool_that_writes_no_databases_starts_at_any_step(self, flow, flags, steps, build_system) -> None:
        assert flow.run("syn", build_system=build_system) == 0
        assert flow.run("syn", *flags, build_system=build_system) == 0
        assert flow.ran == steps

    def test_a_tool_that_writes_databases_starts_where_it_has_one(self, flow, writes_databases, flags, steps) -> None:
        assert flow.run("syn") == 0
        assert flow.run("syn", *flags) == 0
        assert flow.ran == steps

    def test_a_missing_database_is_named_with_the_steps_that_have_one(self, flow, writes_databases, capsys, flags,
                                                                     steps) -> None:
        assert flow.run("syn") == 0
        rundir = flow.root / "obj" / "syn-rundir"
        (rundir / "pre_step3").write_text("")
        (rundir / "pre_eco").mkdir()
        (rundir / "pre_step4.cpustamp").write_text("12.5")
        capsys.readouterr()
        assert flow.run("syn", *flags) == 1
        assert flow.ran == []
        assert (f"Cannot start synthesis from step 'step3': there is no database pre_step3 in {rundir}. Type one of "
                "these steps instead: step2, step4. Or leave the step option out to run the whole stage."
                ) in capsys.readouterr().out


def test_par_starts_at_any_step_of_a_tool_that_writes_no_databases(flow) -> None:
    assert flow.run("par") == 0
    assert flow.run("par", "--from_step", "get_ilms") == 0
    assert flow.ran == ["get_ilms"]


def test_par_names_the_missing_database_in_a_new_run_folder(flow, writes_databases, capsys) -> None:
    assert flow.run("par", "--from_step", "get_ilms") == 1
    assert flow.ran == []
    assert ("Cannot start par from step 'get_ilms': there is no database pre_get_ilms in "
            f"{flow.root / 'obj' / 'par-rundir'}. Leave the step option out to run the whole stage."
            ) in capsys.readouterr().out


def _ask(rundir: Path, tool=None, step: str = "clock_tree"):
    return substep_resume.ensure_step_checkpoint(SimpleNamespace(log=None, par_tool=tool), "par", str(rundir), step,
                                                 "innovus.log")


class TestCacheDatabase:
    @pytest.fixture(autouse=True)
    def _stage_key(self, monkeypatch) -> None:
        monkeypatch.setattr(substep_resume, "_stage_key", lambda driver, tag: team.KEY)

    @pytest.mark.parametrize("name, value", [("HAMMER_PG_HOST", "db.example"), ("HAMMER_PG_PORT", "five")])
    def test_a_cache_database_that_cannot_be_used_is_named(self, tmp_path, monkeypatch, name, value) -> None:
        def refused(*args, **kwargs):
            raise OSError("connection to db.example failed: Connection refused\n\tIs the server running there?\n")

        monkeypatch.setenv(name, value)
        assert "cache database cannot be used: psycopg2 is not installed;" in _ask(tmp_path)[1]
        monkeypatch.setattr(pd_store, "fetch_checkpoint", refused)
        assert _ask(tmp_path) == (False, f"there is no database pre_clock_tree in {tmp_path}, and the cache database "
                                         "cannot be used: connection to db.example failed: Connection refused. Leave "
                                         "the step option out to run the whole stage.")

    def test_a_cache_database_that_holds_no_checkpoints_by_choice_is_not_asked(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setenv("HAMMER_PG_HOST", "db.example")
        monkeypatch.setenv("HAMMER_DB_CHECKPOINTS", "0")
        assert _ask(tmp_path) == (False, f"there is no database pre_clock_tree in {tmp_path}. Leave the step option "
                                         "out to run the whole stage.")

    def test_steps_in_the_cache_database_are_named_too(self, tmp_path, monkeypatch) -> None:
        db = team.resume_env(monkeypatch)
        team.push(monkeypatch, db, "s1", team.clone(tmp_path / "s1"), team.library(tmp_path))
        db.rows[("other inputs", "clock_tree")] = dict(*db.rows.values(), stage_key="other inputs", step="clock_tree")
        mine = team.clone(tmp_path / "s2")
        (mine / "pre_floorplan_design").write_text("db")
        assert _ask(mine) == (False, f"there is no database pre_clock_tree in {mine} or in the cache database. Type "
                                     "one of these steps instead: floorplan_design, place_opt_design. Or leave the "
                                     "step option out to run the whole stage.")
        assert _ask(mine, step="place_opt_design") == (True, "database")


@pytest.mark.parametrize("plugin, writes", [
    ("synthesis.genus", True), ("par.innovus", True), ("par.openroad", True), ("synthesis.yosys", False),
    ("synthesis.innovus_plus", False), ("synthesis.nop", False), ("par.nop", False),
])
def test_which_plugins_need_a_database(tmp_path, plugin, writes) -> None:
    tool = importlib.import_module(f"hammer.{plugin}").tool
    assert _ask(tmp_path, tool.__new__(tool))[0] is not writes


class OwnNames(Innovus):
    def do_between_steps(self, prev, next) -> bool:
        self.verbose_append(f"write_db {prev.name}.enc")
        return True


class OneMoreCommand(Innovus):
    def do_between_steps(self, prev, next) -> bool:
        self.verbose_append("report_timing")
        return super().do_between_steps(prev, next)


@pytest.mark.parametrize("tool, writes", [(OwnNames, False), (OneMoreCommand, True)])
def test_which_plugins_on_top_of_innovus_need_a_database(tmp_path, tool, writes) -> None:
    assert _ask(tmp_path, tool.__new__(tool))[0] is not writes
