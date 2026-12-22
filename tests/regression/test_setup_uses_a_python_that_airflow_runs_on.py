import os
import sys

import pytest

from hammer.shell import sledgehammer_cli
from tests.utils import fake_postgres


@pytest.fixture
def on(tmp_path, monkeypatch):
    def pick(version, *others):
        for name in others:
            fake_postgres.executable(tmp_path / "bin" / name, "#!/bin/sh\n")
        monkeypatch.setenv("PATH", str(tmp_path / "bin"))
        monkeypatch.setattr(sledgehammer_cli.sys, "version_info", version)
        return sledgehammer_cli._setup_python()
    return pick


@pytest.mark.parametrize("version", [(3, 10, 0), (3, 11, 9), (3, 12, 3), (3, 13, 1)])
def test_a_python_airflow_supports_is_used_as_it_is(on, version) -> None:
    assert on(version, "python3.11", "python3.12") == os.path.abspath(sys.executable)


@pytest.mark.parametrize("version", [(3, 9, 25), (3, 14, 0)])
@pytest.mark.parametrize("others, used", [
    (("python3.9", "python3.10", "python3.11", "python3.12", "python3.13"), "python3.11"),
    (("python3.13", "python3.12", "python3.10"), "python3.12"),
    (("python3.13", "python3.10"), "python3.10"),
    (("python3.13", "python3.14"), "python3.13"),
])
def test_otherwise_one_on_path_that_needs_no_compiler_comes_first(on, tmp_path, version, others, used) -> None:
    assert on(version, *others) == str(tmp_path / "bin" / used)


def test_the_python_that_the_venv_was_made_from_will_do_when_path_has_none(on, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(sledgehammer_cli, "REPO", str(tmp_path))
    fake_postgres.executable(tmp_path / ".venv" / "bin" / "python3.12", "#!/bin/sh\n")
    assert on((3, 14, 0), "python3.9") == str(tmp_path / ".venv" / "bin" / "python3.12")


def test_with_no_supported_python_it_says_which_ones_are(on) -> None:
    with pytest.raises(SystemExit, match=r"Airflow needs Python 3\.10 to 3\.13\. This is Python 3\.9"):
        on((3, 9, 25), "python3.9")
