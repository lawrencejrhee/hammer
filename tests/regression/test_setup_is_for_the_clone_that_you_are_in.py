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
                fake_postgres.executable(tmp_path / checkout / "scripts" / name, "# SLEDGE_SETUP_PYTHON\n")
        for name in ("sledgehammer", "airflow"):
            fake_postgres.executable(tmp_path / "hammer" / ".venv" / "bin" / name, "#!/bin/sh\n")
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("HOME", str(tmp_path.parent))
        monkeypatch.setenv("SLEDGE_DRYRUN", "1")
        monkeypatch.setenv("AIRFLOW_HOME", str(tmp_path / "airflow"))
        monkeypatch.setattr(sledgehammer_cli, "REPO", str(tmp_path / "new"))
        monkeypatch.setattr(sledgehammer_cli, "_setup_python", lambda: "python", raising=False)
        monkeypatch.setattr(sledgehammer_cli.sys, "executable", str(tmp_path / "env" / "bin" / "python"))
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

    def test_other_commands_name_the_checkout_of_this_folder_and_do_not_go_to_it(self, typed, tmp_path,
                                                                                 monkeypatch) -> None:
        monkeypatch.chdir(tmp_path / "hammer" / "scripts")
        said = typed("syn")
        assert "handed to" not in said and "start with: cd hammer && source ./venv.sh\n" in said

    def test_typed_in_another_clone_it_sets_that_one_up(self, typed, tmp_path, monkeypatch) -> None:
        monkeypatch.chdir(tmp_path / "hammer" / "scripts")
        assert typed("setup") == "[dryrun] setup  SLEDGE_SETUP_PYTHON=python  ->  bash hammer/scripts/uv_setup.sh"

    def test_when_pip_put_this_one_into_the_venv_that_is_sourced_it_is_set_up_all_the_same(self, typed, tmp_path,
                                                                                           monkeypatch) -> None:
        monkeypatch.setattr(sledgehammer_cli.sys, "executable", str(tmp_path / "hammer" / ".venv" / "bin" / "python"))
        assert typed("setup") == "[dryrun] setup  SLEDGE_SETUP_PYTHON=python  ->  bash new/scripts/uv_setup.sh"

    @pytest.mark.parametrize("script", ["one that knows only uv", None])
    def test_an_older_clone_is_not_set_up_with_uv_behind_your_back(self, typed, tmp_path, monkeypatch, script) -> None:
        (tmp_path / "hammer" / "scripts" / "uv_setup.sh").unlink()
        if script:
            (tmp_path / "hammer" / "scripts" / "uv_setup.sh").write_text("uv sync\n")
        monkeypatch.chdir(tmp_path / "hammer" / "scripts")
        said = typed("setup")
        assert "dryrun" not in said and "hammer has an older SledgeHammer" in said and "Update that clone" in said

    def test_a_copy_that_is_no_clone_says_to_clone_the_repository(self, typed, tmp_path) -> None:
        (tmp_path / "new" / "scripts" / "uv_setup.sh").unlink()
        assert "Clone it, then run sledgehammer setup in the clone." in typed("setup")

    @pytest.mark.parametrize("message", [sledgehammer_cli._before_setup, sledgehammer_cli._no_airflow_exit])
    def test_a_message_that_names_setup_means_this_copys_checkout_wherever_you_are(self, typed, tmp_path, monkeypatch,
                                                                                    message) -> None:
        monkeypatch.setattr(sledgehammer_cli, "REPO", str(tmp_path / "my new one"))
        monkeypatch.chdir(tmp_path / "hammer" / "scripts")
        try:
            said = message()
        except SystemExit as e:
            said = str(e.code)
        assert f"cd '{tmp_path}/my new one' && sledgehammer setup" in said
