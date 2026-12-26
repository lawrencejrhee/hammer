import os
import shutil
import sys

import pytest

from hammer.shell import sledgehammer_cli
from tests.utils.mode_project import Project, files_in, settle

pytestmark = pytest.mark.skipif(sys.platform == "win32" or shutil.which("make") is None, reason="needs make")
HAMMER, SLEDGEHAMMER = "Hammer mode set\n", "Sledgehammer mode set\n"


@pytest.fixture
def built(tmp_path):
    p = Project(tmp_path / "vlsi", "sledgehammer")
    p.type("make buildfile")
    p.type("make par")
    settle(p.obj)
    return p


def test_only_the_config_changes_and_every_file_keeps_its_time(built) -> None:
    files = files_in(built.root)
    assert built.type("mode set hammer") == HAMMER
    after = {f: (f.stat().st_mtime_ns, f.read_bytes()) for f in files}
    assert [f.name for f in files if after[f] != files[f]] == ["tools.yml"]
    assert after[built.tools][0] == files[built.tools][0]
    assert built.type("mode set sledgehammer") == SLEDGEHAMMER
    assert files_in(built.root) == files


def test_make_still_sees_that_a_source_changed(built) -> None:
    os.utime(built.root / "top.v")
    assert built.type("mode set hammer") == HAMMER
    built.type("make par")
    assert built.runs()[2:] == ["run_synthesis plain", "run_par plain"]


def test_a_design_of_blocks_keeps_its_stages_and_runs_the_next_one_in_the_new_mode(tmp_path) -> None:
    p = Project(tmp_path / "vlsi", "sledgehammer", blocks=True)
    p.type("make buildfile")
    p.type("make par-top")
    settle(p.obj)
    assert p.type("mode set hammer") == HAMMER
    p.type("make par-top")
    assert len(p.runs()) == 6
    p.type("make redo-par-subb")
    assert p.runs()[6:] == ["run_par plain"]


def test_it_says_the_same_in_a_copy_and_with_a_stack_env_file(tmp_path) -> None:
    p = Project(tmp_path / "vlsi", "sledgehammer")
    p.type("make buildfile")
    p.type("cp -a vlsi vlsi2", cwd=tmp_path)
    stack = tmp_path / "env.sh"
    stack.write_text("export HAMMER_PG_HOST=db.example.edu\n")
    env = {"SLEDGE_ENV_FILE": str(stack), "HAMMER_PG_HOST": ""}
    for line in ("mode", "SLEDGE_DRYRUN=1 mode set hammer"):
        assert f"stack env from {stack}" in p.type(line, **env)
    for folder in (p.root, tmp_path / "vlsi2"):
        assert p.type("mode set hammer", cwd=folder, **env) == HAMMER
        assert p.type("sledgehammer mode set sledgehammer", cwd=folder, **env) == SLEDGEHAMMER


def test_a_stack_env_file_of_another_database_is_left_out_without_a_word(tmp_path) -> None:
    p = Project(tmp_path / "vlsi", "sledgehammer")
    p.type("make buildfile")
    stack, conn = tmp_path / "env.sh", "AIRFLOW__DATABASE__SQL_ALCHEMY_CONN"
    stack.write_text(f"export {conn}=postgresql://me@db.example.edu:5433/airflow\n")
    mine = "postgresql://me@localhost:5433/airflow"
    seen = sledgehammer_cli._cksum(f"{mine}\n".encode())
    env = {"SLEDGE_ENV_FILE": str(stack), "HAMMER_PG_HOST": "", conn: mine, "SLEDGE_SECRETS_LOADED": f"{conn}={seen}"}
    assert f"left out {stack}" in p.type("mode", **env)
    assert p.type("mode set hammer", **env) == HAMMER
