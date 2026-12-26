import sys

import pytest

from hammer.shell import sledgehammer_cli
from tests.utils import fake_postgres
from tests.utils.mode_project import type_line

USAGE = "usage: mode set <sledgehammer/hammer>\n"


@pytest.fixture
def config(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AIRFLOW_HOME", str(tmp_path / "airflow"))
    monkeypatch.delenv("OBJ_DIR", raising=False)
    path = tmp_path / "tools.yml"
    path.write_text("vlsi.core.build_system: make\n")
    return path


@pytest.mark.parametrize("mode, said", [("hammer", "Hammer mode set\n"), ("sledgehammer", "Sledgehammer mode set\n")])
def test_mode_set_changes_the_config_and_says_only_which_mode_is_set(config, monkeypatch, capsys, mode, said) -> None:
    for _ in range(2):
        assert type_line(monkeypatch, f"mode set {mode}") == 0
        assert config.read_text() == f"vlsi.core.build_system: {mode}\n"
        assert capsys.readouterr() == (said, "")


@pytest.mark.parametrize("line", ["sledgehammer mode set hammer", "mode set Hammer"])
def test_sledgehammer_in_front_or_a_capital_letter_does_the_same(config, monkeypatch, capsys, line) -> None:
    assert type_line(monkeypatch, line) == 0
    assert config.read_text() == "vlsi.core.build_system: hammer\n"
    assert capsys.readouterr() == ("Hammer mode set\n", "")


@pytest.mark.parametrize("line, said", [
    ("mode set", "type mode set hammer, or mode set sledgehammer"),
    ("mode hammer", "type mode set hammer, or mode set sledgehammer"),
    ("mode set make", "the mode is hammer or sledgehammer, not make"),
    ("mode set hammer missing", "missing is not a folder here"),
    ("mode set hammer tools.yml", "tools.yml is not a folder here"),
])
def test_a_line_it_does_not_know_shows_the_usage_and_changes_nothing(config, monkeypatch, capsys, line, said) -> None:
    with pytest.raises(SystemExit) as e:
        type_line(monkeypatch, line)
    assert e.value.code == 2
    err = capsys.readouterr().err
    assert err.startswith(USAGE) and said in err
    assert config.read_text() == "vlsi.core.build_system: make\n"


@pytest.mark.parametrize("line", ["mode --help", "mode help", "mode set -h"])
def test_help_shows_both_lines_and_changes_nothing(config, monkeypatch, capsys, line) -> None:
    assert type_line(monkeypatch, line) == 0
    out = capsys.readouterr().out
    assert out.startswith(USAGE) and "  mode set hammer  " in out and "  mode set sledgehammer  " in out
    assert config.read_text() == "vlsi.core.build_system: make\n"


def test_messages_put_sledgehammer_in_front_only_while_mode_is_not_installed(tmp_path, monkeypatch) -> None:
    from hammer.shell import sledgehammer_mode
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    assert sledgehammer_mode.typed("hammer") == "sledgehammer mode set hammer"
    fake_postgres.executable(tmp_path / "bin" / "mode", "#!/bin/sh\n")
    assert sledgehammer_mode.typed("hammer") == "sledgehammer mode set hammer"
    (tmp_path / "bin" / "mode").unlink()
    for name in ("mode", "sledgehammer"):
        fake_postgres.executable(tmp_path / "venv" / name, "#!/bin/sh\n")
    (tmp_path / "bin" / "mode").symlink_to(tmp_path / "venv" / "mode")
    assert sledgehammer_mode.typed("hammer") == "mode set hammer"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX executables and execv")
class TestHandOff:
    real_hand_off = True

    def test_from_another_python_it_runs_in_the_checkouts_venv(self, tmp_path, monkeypatch) -> None:
        exe = str(fake_postgres.executable(tmp_path / ".venv" / "bin" / "sledgehammer", "#!/bin/sh\n"))
        monkeypatch.setattr(sledgehammer_cli, "REPO", str(tmp_path))
        monkeypatch.setenv(sledgehammer_cli.DELEGATED_ENV, "")
        monkeypatch.delenv(sledgehammer_cli.DELEGATED_ENV)
        given = []

        def execv(path, argv):
            given.append((path, argv))
            raise SystemExit(0)
        monkeypatch.setattr(sledgehammer_cli.os, "execv", execv)
        with pytest.raises(SystemExit):
            type_line(monkeypatch, "mode set hammer")
        assert given == [(exe, [exe, "mode", "set", "hammer"])]
