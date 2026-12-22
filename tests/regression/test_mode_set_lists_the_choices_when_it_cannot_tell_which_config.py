import json
import os

import pytest

from hammer.shell import sledgehammer_cli
from tests.utils.mode_project import made_build, type_line


@pytest.fixture
def here(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AIRFLOW_HOME", str(tmp_path / "airflow"))
    monkeypatch.setenv("PATH", os.defpath)
    monkeypatch.delenv("OBJ_DIR", raising=False)
    return tmp_path


def _config(path, mode):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"vlsi.core.build_system: {mode}\n")
    return path


def _mode(path) -> str:
    return path.read_text().split()[-1]


def test_builds_with_different_configs_are_listed_and_none_is_changed(here, monkeypatch) -> None:
    a, b = _config(here / "a.yml", "make"), _config(here / "b.yml", "sledgehammer")
    made_build(here / "build" / "a", a)
    made_build(here / "build" / "b", b)
    with pytest.raises(SystemExit) as e:
        type_line(monkeypatch, "mode set hammer")
    assert "build/a is in make mode, set in a.yml" in str(e.value)
    assert "build/b is in sledgehammer mode, set in b.yml" in str(e.value)
    assert "mode set hammer build/a" in str(e.value)
    assert (_mode(a), _mode(b)) == ("make", "sledgehammer")


def test_a_build_folder_after_the_mode_picks_that_build(here, monkeypatch) -> None:
    a, b = _config(here / "a.yml", "make"), _config(here / "b.yml", "sledgehammer")
    made_build(here / "build" / "a", a)
    made_build(here / "build" / "b", b)
    assert type_line(monkeypatch, "mode set hammer build/a") == 0
    assert (_mode(a), _mode(b)) == ("hammer", "sledgehammer")


def test_builds_that_share_the_config_change_together(here, monkeypatch, capsys) -> None:
    a = _config(here / "a.yml", "make")
    for name in ("one", "two"):
        made_build(here / "build" / name, a)
    assert type_line(monkeypatch, "mode set hammer") == 0
    assert _mode(a) == "hammer"
    assert "every build" not in capsys.readouterr().out


def test_before_the_first_build_the_configs_that_set_it_are_listed(here, monkeypatch) -> None:
    a, b = _config(here / "a.yml", "make"), _config(here / "tools" / "b.yml", "sledgehammer")
    for elsewhere in ("hammer-x-plugin/c.yml", ".hidden/c.yml", "syn-rundir/c.yml", "hammer/c.yml", "defaults.yml",
                      "config/defaults_types.yml"):
        _config(here / elsewhere, "none")
    (here / "hammer" / "hammer" / "vlsi").mkdir(parents=True)
    (here / "hammer" / "hammer" / "vlsi" / "__init__.py").touch()
    (here / "broken.yml").write_text("build_system: [\n")
    (here / "about.yml").write_text("# build_system is set in a.yml\nx.y: 1\n")
    with pytest.raises(SystemExit) as e:
        type_line(monkeypatch, "mode set hammer")
    listed = [line for line in str(e.value).splitlines() if ".yml  " in line]
    assert listed == ["  a.yml  make", "  tools/b.yml  sledgehammer"]
    assert "Run buildfile first" in str(e.value)
    assert (_mode(a), _mode(b)) == ("make", "sledgehammer")
    made_build(here / "build" / "top", b)
    assert type_line(monkeypatch, "mode set hammer") == 0
    assert (_mode(a), _mode(b)) == ("make", "hammer")


def test_mode_alone_says_which_one_each_build_is_in_and_changes_nothing(here, monkeypatch, capsys) -> None:
    a, b = _config(here / "a.yml", "hammer"), _config(here / "b.yml", "sledgehammer")
    made_build(here / "build" / "a", a)
    made_build(here / "build" / "b", b)
    assert type_line(monkeypatch, "mode") == 0
    out = capsys.readouterr().out
    assert "build/a is in hammer mode, set in a.yml" in out and "build/b is in sledgehammer mode, set in b.yml" in out
    assert out.rstrip().endswith("mode set hammer, or sledgehammer mode set sledgehammer")
    assert (_mode(a), _mode(b)) == ("hammer", "sledgehammer")


@pytest.mark.parametrize("now, other", [("hammer", "sledgehammer"), ("sledgehammer", "hammer"),
                                        ("airflow", "hammer")])
def test_mode_alone_names_the_other_mode_to_change_to(here, monkeypatch, capsys, now, other) -> None:
    made_build(here / "build" / "a", _config(here / "a.yml", now))
    assert type_line(monkeypatch, "mode") == 0
    assert capsys.readouterr().out.rstrip().endswith(f"change it with: sledgehammer mode set {other}")


def test_mode_alone_before_the_first_build_shows_the_config(here, monkeypatch, capsys) -> None:
    _config(here / "a.yml", "none")
    assert type_line(monkeypatch, "mode") == 0
    assert "a.yml says none; no build here reads it yet" in capsys.readouterr().out


def test_where_no_config_sets_it_mode_says_so(here, monkeypatch) -> None:
    (here / "a.yml").write_text("vlsi.core.max_threads: 2\n")
    for line in ("mode", "mode set hammer"):
        with pytest.raises(SystemExit, match="no config here sets vlsi.core.build_system"):
            type_line(monkeypatch, line)
    (here / "empty").mkdir()
    with pytest.raises(SystemExit, match="no build in empty has a config that sets"):
        type_line(monkeypatch, "mode set hammer empty")
    assert (here / "a.yml").read_text() == "vlsi.core.max_threads: 2\n"


def test_the_only_build_reads_a_config_that_is_not_yaml(here, monkeypatch) -> None:
    (here / "a.yml").write_text("vlsi.core.build_system: [\n")
    made_build(here / "build" / "top", here / "a.yml")
    with pytest.raises(SystemExit, match="cannot read a.yml"):
        type_line(monkeypatch, "mode set hammer")


def _locked(here):
    a = _config(here / "a.yml", "sledgehammer")
    obj = made_build(here / "build" / "a", a)
    (obj / ".sledgehammer-run.lock").write_text(json.dumps({"run_id": "manual__1", "dag_id": "sledgehammer_a_me"}))
    return a, obj


@pytest.mark.parametrize("kind, changes", [("live", False), ("busy", False), ("unknown", True), ("stale", True),
                                           ("finished", True)])
def test_nothing_changes_while_an_airflow_run_works_in_the_build(here, monkeypatch, capsys, kind, changes) -> None:
    a, obj = _locked(here)
    asked = []
    monkeypatch.setattr(sledgehammer_cli, "_load_secrets", lambda: asked.append("secrets"))
    monkeypatch.setattr(sledgehammer_cli, "_run_lock", lambda path: asked.append(path) or (kind, "a run\nmore"))
    if changes:
        assert type_line(monkeypatch, "mode set hammer") == 0
        said = "[sledgehammer] a run\n[sledgehammer] the mode is now" in capsys.readouterr().out
        assert said == (kind == "unknown")
    else:
        with pytest.raises(SystemExit, match="a run\nmore\n  The mode is not changed."):
            type_line(monkeypatch, "mode set hammer")
    assert asked == ["secrets", str(obj)]
    assert _mode(a) == ("hammer" if changes else "sledgehammer")


def test_a_run_that_cannot_be_checked_is_named_and_the_mode_changes(here, monkeypatch, capsys) -> None:
    a, obj = _locked(here)
    monkeypatch.setattr(sledgehammer_cli, "_load_secrets", lambda: None)
    monkeypatch.setenv("AIRFLOW__DATABASE__SQL_ALCHEMY_CONN", "postgresql://nobody:x@127.0.0.1:1/none")
    assert type_line(monkeypatch, "mode set hammer") == 0
    assert str(obj) in capsys.readouterr().out
    assert _mode(a) == "hammer"


def test_without_a_run_no_passphrase_is_asked_for(here, monkeypatch) -> None:
    made_build(here / "build" / "a", _config(here / "a.yml", "sledgehammer"))
    monkeypatch.setattr(sledgehammer_cli, "_load_secrets", lambda: pytest.fail("asked for the secrets"))
    assert type_line(monkeypatch, "mode set hammer") == 0
