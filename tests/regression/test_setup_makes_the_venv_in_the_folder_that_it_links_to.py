import shutil
import sys

import pytest

from tests.utils import fake_postgres, pip_setup

pytestmark = pytest.mark.skipif(sys.platform == "win32" or shutil.which("bash") is None,
                                reason="uv_setup.sh needs bash")


@pytest.fixture(scope="module")
def tools(tmp_path_factory):
    return fake_postgres.system_tools(tmp_path_factory.mktemp("tools"))


@pytest.fixture
def linked(tmp_path, tools):
    """A checkout whose .venv is a link to a folder on another disk, and that folder, which is not there yet."""
    box = pip_setup.Box(tmp_path, tools)
    box.venv.symlink_to(tmp_path / "disk" / "venv")
    return box, tmp_path / "disk" / "venv"


def test_an_empty_folder_gets_the_venv(linked) -> None:
    box, folder = linked
    folder.mkdir(parents=True)
    res = box.run("setup")
    assert res.returncode == 0, res.stdout + res.stderr
    assert box.venv.is_symlink() and (folder / "bin" / "python").exists()
    assert any("apache-airflow==3.1.8" in c for c in box.calls("venv"))


def test_a_folder_with_other_files_is_named_and_kept(linked) -> None:
    box, folder = linked
    folder.mkdir(parents=True)
    (folder / "notes").write_text("mine")
    res = box.run("setup")
    assert res.returncode != 0 and f"{folder} has files in it but no Python environment" in res.stderr
    assert [f.name for f in folder.iterdir()] == ["notes"]


def test_a_folder_that_is_not_there_is_named(linked) -> None:
    box, folder = linked
    res = box.run("setup")
    assert res.returncode != 0 and f"{box.venv} is a link to {folder}, which is not a folder" in res.stderr
    assert not any(" install " in c or " venv " in c for c in box.calls())
