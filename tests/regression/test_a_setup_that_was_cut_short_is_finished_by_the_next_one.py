import shutil
import sys

import pytest

from tests.utils import fake_postgres, pip_setup

pytestmark = pytest.mark.skipif(sys.platform == "win32" or shutil.which("bash") is None,
                                reason="uv_setup.sh needs bash")


@pytest.fixture(scope="module")
def tools(tmp_path_factory):
    return fake_postgres.system_tools(tmp_path_factory.mktemp("tools"))


def test_one_stopped_while_it_makes_the_venv_leaves_no_python_behind(tmp_path, tools) -> None:
    box = pip_setup.Box(tmp_path, tools, "stopped-in-venv")
    assert box.run("setup").returncode != 0
    assert list(box.venv.iterdir()) == []
    (box.flags / "stopped-in-venv").unlink()
    res = box.run("setup")
    assert res.returncode == 0, res.stdout + res.stderr


def test_one_stopped_while_it_empties_a_dead_venv_leaves_no_half_of_it(tmp_path, tools) -> None:
    box = pip_setup.Box(tmp_path, tools, "stopped-while-emptying")
    (box.venv / "lib").mkdir(parents=True)
    for name in ("pyvenv.cfg", "lib/half_a_package.py"):
        (box.venv / name).touch()
    assert box.run("setup").returncode != 0
    assert list(box.venv.iterdir()) == []
    (box.flags / "stopped-while-emptying").unlink()
    res = box.run("setup")
    assert res.returncode == 0, res.stdout + res.stderr


@pytest.mark.parametrize("later", [False, True], ids=["first-setup", "later-setup"])
def test_ctrl_c_stops_setup_also_in_a_step_that_may_fail(tmp_path, tools, later) -> None:
    box = pip_setup.Box(tmp_path, tools)
    if later:
        assert box.run("setup").returncode == 0
        box.log.unlink()
    for flag in ("env-gdstk", "stopped-in-gdstk"):
        (box.flags / flag).touch()
    res = box.run("setup")
    assert res.returncode == 130 and "WARNING" not in res.stdout
    assert not any("apache-airflow==" in c for c in box.calls("venv"))


def test_an_airflow_that_has_no_command_yet_is_installed_again(tmp_path, tools) -> None:
    box = pip_setup.Box(tmp_path, tools, "no-airflow-command")
    res = box.run("setup")
    assert res.returncode == 0, res.stdout + res.stderr
    assert "venv -m pip --disable-pip-version-check install --force-reinstall --no-deps apache-airflow-core==3.1.8" \
        in box.calls("venv")
