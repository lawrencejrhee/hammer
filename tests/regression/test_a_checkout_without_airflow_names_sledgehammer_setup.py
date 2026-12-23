import shutil
import sys

import pytest

from hammer.vlsi import rtl_check
from tests.utils import fake_postgres, pip_setup

pytestmark = pytest.mark.skipif(sys.platform == "win32" or shutil.which("bash") is None,
                                reason="uv_setup.sh needs bash")


@pytest.fixture(scope="module")
def tools(tmp_path_factory):
    return fake_postgres.system_tools(tmp_path_factory.mktemp("tools"))


def _launch(tmp_path, tools, *args, box=None):
    box = box or pip_setup.Box(tmp_path, tools)
    text = (fake_postgres.REPO / "venv.sh").read_text().replace("\r\n", "\n")
    (box.checkout / "venv.sh").write_text(text)
    res = box.run(*args)
    assert res.returncode != 0
    return res.stderr


def test_launching_before_setup_names_the_command_that_sets_up(tmp_path, tools) -> None:
    said = _launch(tmp_path, tools, "lite")
    assert "no venv at" in said and f"cd {tmp_path}/vlsi/checkout && sledgehammer setup\n" in said


@pytest.mark.parametrize("python_is_gone", [False, True], ids=["setup-stopped-early", "its-python-is-gone"])
def test_launching_with_a_venv_that_is_not_complete_names_it_too(tmp_path, tools, python_is_gone) -> None:
    box = pip_setup.Box(tmp_path, tools)
    box.made_venv()
    if python_is_gone:
        (box.venv / "bin" / "python").unlink()
        (box.venv / "bin" / "python").symlink_to(tmp_path / "gone")
    said = _launch(tmp_path, tools, "lite", box=box)
    assert f"{box.venv} is not complete" in said
    assert f"Run this again: cd {box.checkout} && sledgehammer setup\n" in said


def test_an_airflow_command_before_setup_names_the_command_that_sets_up(tmp_path, tools) -> None:
    assert "sledgehammer setup" in _launch(tmp_path, tools, "dags", "list")


@pytest.mark.parametrize("args", [["syn", "-t", "Top"], ["syn"]], ids=["no-dag", "no-build"])
def test_a_run_before_setup_names_setup_after_buildfile(tmp_path, tools, args) -> None:
    said = _launch(tmp_path, tools, *args)
    assert said.index("sledgehammer buildfile") < said.index(f"Before that, run: cd {tmp_path}/vlsi/checkout && ")


def test_a_missing_slang_names_the_command_that_fetches_it() -> None:
    assert "sledgehammer setup" in rtl_check._INSTALL_HINT
