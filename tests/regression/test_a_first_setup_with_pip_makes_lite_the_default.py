import shutil
import sys

import pytest

from tests.utils import fake_postgres, pip_setup

pytestmark = pytest.mark.skipif(sys.platform == "win32" or shutil.which("bash") is None,
                                reason="uv_setup.sh needs bash")


@pytest.fixture(scope="module")
def tools(tmp_path_factory):
    return fake_postgres.system_tools(tmp_path_factory.mktemp("tools"))


@pytest.mark.parametrize("from_its_own_venv", [False, True], ids=["from-another-environment", "from-its-own-venv"])
def test_the_first_setup_writes_the_lite_default(tmp_path, tools, from_its_own_venv) -> None:
    box = pip_setup.Box(tmp_path, tools)
    if from_its_own_venv:
        box.made_venv()
    res = box.run("setup")
    assert res.returncode == 0, res.stdout + res.stderr
    assert "SLEDGE_LITE=1" in (box.checkout / ".sledgehammer" / "launch.env").read_text().splitlines()


def test_a_checkout_that_already_has_airflow_keeps_its_default(tmp_path, tools) -> None:
    box = pip_setup.Box(tmp_path, tools)
    box.made_venv()
    fake_postgres.executable(box.venv / "bin" / "airflow", "#!/bin/sh\necho 3.1.8\n")
    assert box.run("setup").returncode == 0
    assert not (box.checkout / ".sledgehammer" / "launch.env").exists()
