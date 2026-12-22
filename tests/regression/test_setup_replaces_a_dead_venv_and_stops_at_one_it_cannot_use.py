import shutil
import sys

import pytest

from tests.utils import fake_postgres, pip_setup

pytestmark = pytest.mark.skipif(sys.platform == "win32" or shutil.which("bash") is None,
                                reason="uv_setup.sh needs bash")


@pytest.fixture(scope="module")
def tools(tmp_path_factory):
    return fake_postgres.system_tools(tmp_path_factory.mktemp("tools"))


def test_a_venv_whose_python_was_removed_is_made_again(tmp_path, tools) -> None:
    box = pip_setup.Box(tmp_path, tools)
    (box.venv / "bin").mkdir(parents=True)
    for name in ("python", "python3"):
        (box.venv / "bin" / name).symlink_to(tmp_path / "removed" / "bin" / "python3.11")
    (box.venv / "pyvenv.cfg").write_text("")
    res = box.run("setup")
    assert res.returncode == 0, res.stdout + res.stderr
    assert any("apache-airflow==3.1.8" in c for c in box.calls("venv"))


def test_a_venv_on_a_python_airflow_does_not_support_is_named_and_kept(tmp_path, tools) -> None:
    box = pip_setup.Box(tmp_path, tools)
    box.made_venv()
    (box.flags / "venv-python-3.9").touch()
    res = box.run("setup")
    assert res.returncode != 0
    assert f"{box.venv} has Python 3.9.25, which Airflow 3.1.8 does not run on" in res.stderr
    assert not any(" install " in c or " venv " in c for c in box.calls())


def test_a_venv_from_before_the_checkout_was_moved_is_named_and_kept(tmp_path, tools) -> None:
    box = pip_setup.Box(tmp_path, tools)
    box.made_venv()
    activate = box.venv / "bin" / "activate"
    activate.write_text(activate.read_text().replace(str(box.venv), str(tmp_path / "old" / ".venv")))
    res = box.run("setup")
    assert res.returncode != 0 and f"{box.venv} was made for another folder" in res.stderr
    assert not any(" install " in c or " venv " in c for c in box.calls())
