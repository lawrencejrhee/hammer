import re
import shutil
import sys

import pytest

from hammer.vlsi import CLIDriver
from tests.utils import fake_postgres
from tests.utils.mode_project import DRIVER, Project, settle

pytestmark = pytest.mark.skipif(sys.platform == "win32" or shutil.which("make") is None, reason="needs make")

STAGES = ("syn", "par", "drc", "lvs")
TOOLS = ("run_synthesis", "run_par", "run_drc", "run_lvs")
SYN = "-p tools.yml -p design.yml --obj_dir build/top syn"


def _finished(tmp_path, goals: str) -> Project:
    """A design after make for these goals, with old times, and with no tool run noted yet."""
    p = Project(tmp_path / "vlsi", "make")
    fake_postgres.executable(p.root / "driver", DRIVER.replace('"run_par")', '"run_par", "run_drc", "run_lvs")'))
    with p.tools.open("a") as f:
        f.write("vlsi.core.drc_tool: hammer.drc.nop\nvlsi.core.lvs_tool: hammer.lvs.nop\n")
    p.type("make buildfile")
    settle(p.root)
    p.type(f"make {goals}")
    settle(p.root)
    p.log.write_text("")
    return p


def test_every_make_redo_starts_the_tool(tmp_path) -> None:
    p = _finished(tmp_path, "drc lvs")
    p.type("make syn par drc lvs")
    assert p.runs() == []
    p.type("make redo-syn redo-par redo-drc redo-lvs")
    assert p.runs() == [f"{tool} sledge" for tool in TOOLS]


def test_extra_arguments_go_on_working_with_make_redo(tmp_path) -> None:
    p = _finished(tmp_path, "syn")
    (p.root / "mine.yml").write_text("synthesis.mocksynth.step1: mine\n")
    p.type("make redo-syn HAMMER_EXTRA_ARGS='-p mine.yml --to_step step2'")
    assert p.runs() == ["run_synthesis sledge"]
    assert (tmp_path / "mock" / "step1.txt").read_text() == "mine"


def test_make_B_starts_the_tool(tmp_path) -> None:
    p = _finished(tmp_path, "syn")
    p.type("make -B syn")
    assert p.runs() == ["run_synthesis sledge"]


def test_only_the_option_B_of_make_starts_an_unchanged_stage(tmp_path, monkeypatch, capsys) -> None:
    p = Project(tmp_path / "vlsi", "make")
    monkeypatch.chdir(p.root)
    monkeypatch.setenv("HAMMER_DB_CHECKPOINTS", "0")
    for name in ("MAKEFLAGS", "HAMMER_PD_CACHE", "HAMMER_AIRFLOW_RUN_ID", "AIRFLOW_CTX_DAG_RUN_ID"):
        monkeypatch.delenv(name, raising=False)

    def skipped(**env: str) -> bool:
        with monkeypatch.context() as m:
            for name, value in env.items():
                m.setenv(name, value)
            with pytest.raises(SystemExit) as end:
                CLIDriver().main(args=SYN.split() + ["-o", str(tmp_path / "out.json"), "--log",
                                                     str(tmp_path / "log.txt")])
        assert end.value.code == 0
        return "can skip syn" in capsys.readouterr().out
    assert not skipped()
    for flags in ("B", "Bks -j4 --jobserver-auth=3,4", "B -- X=1"):
        assert not skipped(MAKEFLAGS=flags), flags
    for flags in ("", "ks", " -- X=B", "X=B", " --no-print-directory", "-j8"):
        assert skipped(MAKEFLAGS=flags), flags
    assert skipped(MAKEFLAGS="B", HAMMER_AIRFLOW_RUN_ID="manual__1")


@pytest.mark.parametrize("blocks", [[""], ["-suba", "-subb", "-top"]], ids=["flat", "blocks"])
def test_only_six_redo_recipes_force_and_the_mode_command_still_reads_them(tmp_path, blocks) -> None:
    from hammer.shell import project_mode
    p = Project(tmp_path / "vlsi", "make", blocks=len(blocks) > 1)
    p.type("make buildfile")
    text = (p.obj / "hammer.d").read_text()
    forced = re.findall(r"^redo-(.+):\n\t.* \$\(HAMMER_EXTRA_ARGS\) --force(?: --power_rundir \S+)? --obj_dir "
                        r"\S+ (.+)$", text, re.M)
    actions = {**{stage: stage for stage in STAGES}, "power-rtl": "power", "power-syn": "power"}
    assert sorted(forced) == sorted((stage + block, actions[stage] + block) for stage in actions for block in blocks)
    assert text.count("--force") == len(forced)
    assert project_mode.moved_from(str(p.obj)) == ""
    assert project_mode.config_lists(str(p.obj)) == [[str(p.tools), str(p.root / "design.yml")]]


def test_force_changes_nothing_in_hammer_mode(tmp_path) -> None:
    p = Project(tmp_path / "vlsi", "hammer")

    def written(*flags: str) -> dict:
        shutil.rmtree(p.obj, ignore_errors=True)
        p.type(" ".join(["./driver", *flags, SYN]))
        return {str(f.relative_to(p.obj)): f.read_text() for f in p.obj.rglob("*.json")}
    plain = written()
    assert plain and "master_database.json" not in plain and written("--force") == plain
    assert p.runs() == ["run_synthesis plain"] * 2
