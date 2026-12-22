import os
import sys

import pytest

from hammer.shell import pd_store_cli, sledgehammer_cli
from hammer.vlsi import pd_store
from tests.utils import fake_postgres


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX executables and execv")
class TestStudio:
    real_hand_off = True

    @pytest.fixture
    def typed(self, tmp_path, monkeypatch, capsys):
        """What typing `studio list -n 3` runs, given this Python's Postgres driver and its environment."""
        checkout = tmp_path / "hammer"
        fake_postgres.executable(checkout / ".venv" / "bin" / "studio", "#!/bin/sh\n")
        (tmp_path / "work").mkdir()

        def execv(path, argv):
            sys.exit(f"{path} {argv[1:]} {os.environ[sledgehammer_cli.DELEGATED_ENV]}")

        def run(driver, prefix):
            monkeypatch.chdir(tmp_path / "work")
            monkeypatch.setattr(sledgehammer_cli, "REPO", str(checkout))
            monkeypatch.setattr(sledgehammer_cli.os, "execv", execv)
            monkeypatch.setenv(sledgehammer_cli.DELEGATED_ENV, "")
            monkeypatch.delenv(sledgehammer_cli.DELEGATED_ENV)
            monkeypatch.setattr(pd_store, "psycopg2", driver)
            monkeypatch.setattr(pd_store_cli, "_cmd_list", lambda args: 7, raising=True)
            monkeypatch.setattr(sys, "prefix", str(prefix))
            monkeypatch.setattr(sys, "argv", ["studio", "list", "-n", "3"])
            try:
                return pd_store_cli.main()
            except SystemExit as e:
                return e.code
        return run

    def test_a_python_without_the_driver_hands_over(self, typed, tmp_path) -> None:
        studio = tmp_path / "hammer" / ".venv" / "bin" / "studio"
        assert typed(None, tmp_path / "env") == f"{studio} ['list', '-n', '3'] 1"

    def test_a_python_with_the_driver_runs_it_itself(self, typed, tmp_path) -> None:
        assert typed(type("psycopg2", (), {"OperationalError": OSError}), tmp_path / "env") == 7

    def test_the_checkouts_own_copy_does_not_start_itself_again(self, typed, tmp_path) -> None:
        assert typed(None, tmp_path / "hammer" / ".venv") == 7
