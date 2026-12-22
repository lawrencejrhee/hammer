import getpass

import pytest

from hammer.shell import sledgehammer_cli
from tests.utils.mode_project import made_build


@pytest.fixture
def run(tmp_path, monkeypatch):
    """Runs `sledgehammer syn` on a registered build; returns the Airflow commands it gave and what it said."""
    given = []

    def airflow(*args, capture=True):
        given.append(args)
        return 1, "", "stop here"

    def go(text, *args, stage=None, other=None, cwd=None):
        obj, dags = made_build(tmp_path / "vlsi" / "build" / "top"), tmp_path / "dags"
        dags.mkdir()
        tools = tmp_path / "vlsi" / "tools.yml"
        tools.write_text(text)
        project, by_tools, by_stage = [str(tools)], {"cadence": [str(tools)]}, {}
        for name, contents in (("lvs_only.yml", stage), ("synopsys.yml", other)):
            path = tmp_path / "vlsi" / name
            path.write_text(contents or "")
            if contents and contents is stage:
                project.append(str(path))
                by_tools["cadence"].append(str(path))
                by_stage = {"lvs": [str(path)]}
            elif contents:
                by_tools["synopsys"] = [str(path)]
        (dags / f"sledgehammer_top_{getpass.getuser()}.py").write_text(
            f'WORK_DIR = "{tmp_path}/vlsi"\nOBJ_DIR = "{obj}"\nENV_CONFIGS = []\nPROJ_CONFIGS = {project}\n'
            f'PROJ_CONFS_BY_TOOLS = {by_tools}\nDEFAULT_TOOLS = "cadence"\nSTAGE_CONFIGS = {by_stage}\n')
        monkeypatch.chdir(cwd or tmp_path / "vlsi")
        monkeypatch.delenv("OBJ_DIR", raising=False)
        monkeypatch.setattr(sledgehammer_cli, "_dags_folder", lambda: (str(dags), "test"))
        monkeypatch.setattr(sledgehammer_cli, "_airflow", airflow)
        with pytest.raises(SystemExit) as e:
            raise SystemExit(sledgehammer_cli._cmd_run(["syn", *args]))
        return any(a[:2] == ("dags", "trigger") for a in given), str(e.value)
    return go


HAMMER, SLEDGEHAMMER = "vlsi.core.build_system: hammer\n", "vlsi.core.build_system: sledgehammer\n"


def test_hammer_mode_starts_no_run_and_names_the_command(run) -> None:
    started, said = run(HAMMER)
    assert not started
    assert "top is in hammer mode, set in tools.yml" in said and said.endswith("mode set sledgehammer")


def test_from_another_directory_the_command_names_the_build(run, tmp_path) -> None:
    (tmp_path / "elsewhere").mkdir()
    started, said = run(HAMMER, "-t", "top", cwd=tmp_path / "elsewhere")
    assert not started and said.endswith(f"mode set sledgehammer {tmp_path}/vlsi/build/top")


@pytest.mark.parametrize("text", [SLEDGEHAMMER, SLEDGEHAMMER.replace("sledgehammer", "make"),
                                  "flow: &f sledgehammer\nvlsi.core.build_system: *f\n", "vlsi.core.build_system: [\n",
                                  "x.y: 1\n"], ids=["sledgehammer", "make", "alias", "unreadable", "not-set"])
def test_the_run_starts_in_every_other_case(run, text) -> None:
    started, said = run(text)
    assert started and "hammer mode" not in said


def test_the_configs_of_the_tools_you_ask_for_count(run) -> None:
    started, said = run(SLEDGEHAMMER, "--tools", "synopsys", other=HAMMER)
    assert not started and "set in synopsys.yml" in said


def test_the_configs_of_the_other_tools_do_not_count(run) -> None:
    assert run(SLEDGEHAMMER, other=HAMMER)[0]


def test_a_config_that_only_one_stage_reads_does_not_count(run) -> None:
    assert run(SLEDGEHAMMER, stage=HAMMER)[0]
