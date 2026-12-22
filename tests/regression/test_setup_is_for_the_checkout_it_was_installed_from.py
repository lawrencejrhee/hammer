import sys

import pytest

from hammer.shell import sledgehammer_cli
from tests.utils import fake_postgres


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX executables and execv")
class TestTwoCheckouts:
    real_hand_off = True

    @pytest.fixture
    def typed(self, tmp_path, monkeypatch, capsys):
        """What `sledgehammer <args>` does as the copy of `new`, which is beside `hammer`, a checkout that is set up."""
        for checkout in ("hammer", "new"):
            for name in ("airflow-standalone-ldap.py", "uv_setup.sh"):
                fake_postgres.executable(tmp_path / checkout / "scripts" / name, "")
        for name in ("sledgehammer", "airflow"):
            fake_postgres.executable(tmp_path / "hammer" / ".venv" / "bin" / name, "#!/bin/sh\n")
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("HOME", str(tmp_path.parent))
        monkeypatch.setenv("SLEDGE_DRYRUN", "1")
        monkeypatch.setattr(sledgehammer_cli, "REPO", str(tmp_path / "new"))
        monkeypatch.setattr(sledgehammer_cli, "_setup_python", lambda: "python", raising=False)
        monkeypatch.setenv(sledgehammer_cli.DELEGATED_ENV, "")
        monkeypatch.delenv(sledgehammer_cli.DELEGATED_ENV)

        def execv(path, argv):
            sys.exit(f"handed to {path}")

        def run(*args):
            monkeypatch.setattr(sledgehammer_cli.sys, "argv", ["sledgehammer", *args])
            try:
                sledgehammer_cli.main()
            except SystemExit as e:
                print(e.code)
            return capsys.readouterr().out.replace(f"{tmp_path}/", "").strip()
        monkeypatch.setattr(sledgehammer_cli.os, "execv", execv)
        return run

    def test_setup_does_not_go_to_the_checkout_that_is_already_set_up(self, typed) -> None:
        assert typed("setup") == "[dryrun] setup  SLEDGE_SETUP_PYTHON=python  ->  bash new/scripts/uv_setup.sh"

    def test_setup_does_not_run_from_the_venv_that_it_may_have_to_repair(self, typed, tmp_path, monkeypatch) -> None:
        monkeypatch.setattr(sledgehammer_cli, "REPO", str(tmp_path / "hammer"))
        assert typed("setup") == "[dryrun] setup  SLEDGE_SETUP_PYTHON=python  ->  bash hammer/scripts/uv_setup.sh"

    def test_other_commands_still_go_to_the_checkout_of_this_folder(self, typed) -> None:
        assert typed("syn") == "handed to hammer/.venv/bin/sledgehammer"

    def test_setup_typed_in_another_clone_says_how_to_set_that_one_up(self, typed, tmp_path, monkeypatch) -> None:
        monkeypatch.chdir(tmp_path / "hammer" / "scripts")
        said = typed("setup")
        assert "belongs to" in said and "not to the clone you are in" in said
        assert "run: pip install -e hammer && sledgehammer setup" in said
