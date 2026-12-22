import os
import sys

import pytest

from hammer.vlsi import legacy_hammer
from tests.utils.mode_project import type_line


@pytest.fixture
def here(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AIRFLOW_HOME", str(tmp_path / "airflow"))
    monkeypatch.delenv("OBJ_DIR", raising=False)
    monkeypatch.delenv("ONLY_IN_THE_MAKEFILE", raising=False)
    return tmp_path


@pytest.mark.parametrize("name, text", [
    ("a.yml", "# top\nvlsi.core.build_system: @  # a note\nx.y: sledgehammer\n"),
    ("a.yml", 'vlsi.core.build_system: "@"\n'),
    ("a.yml", "vlsi.core.build_system:    '@'"),
    ("a.yml", "vlsi:\n  core:\n    technology: t\n    build_system: @\n  inputs: {}\n"),
    ("a.yml", "vlsi.core:\r\n  build_system: @\r\n  max_threads: 2\r\n"),
    ("a.yml", "vlsi: {core.build_system: @, core.node: 16}\n"),
    ("a.yml", "vlsi.core.build_system: &unused @\nx.y: 1\n"),
    ("a.yml", "x: {name: ${ONLY_IN_THE_MAKEFILE}, n: 2}\nvlsi.core.build_system: @\n"),
    ("a.json", '{\n    "vlsi.core.build_system": "@",\n    "a": [1, 2]\n}\n'),
    ("a.json", '{\n\t"vlsi.core": {\n\t\t"build_system": "@"\n\t}\n}\n'),
], ids=["dotted", "double-quoted", "single-quoted", "nested", "crlf", "inline", "anchor", "makefile-variable", "json",
        "json-tabs"])
def test_only_the_value_changes_and_the_file_keeps_its_time(here, monkeypatch, name, text) -> None:
    config = here / name
    config.write_bytes(text.replace("@", "sledgehammer", 1).encode())
    os.utime(config, (1_700_000_000, 1_700_000_000))
    before = config.stat()
    assert type_line(monkeypatch, "mode set hammer") == 0
    assert config.read_bytes() == text.replace("@", "hammer", 1).encode()
    after = config.stat()
    assert (after.st_mtime_ns, after.st_ino, after.st_gid) == (before.st_mtime_ns, before.st_ino, before.st_gid)


@pytest.mark.parametrize("name, text, expected", [
    ("a.yml", "vlsi.core.build_system:  # hammer or sledgehammer\nx.y: 1\n",
     "vlsi.core.build_system: hammer  # hammer or sledgehammer\nx.y: 1\n"),
    ("a.yml", "x.y: 1\nvlsi.core.build_system:", "x.y: 1\nvlsi.core.build_system: hammer"),
    ("a.json", '{"vlsi.core.build_system": null}', '{"vlsi.core.build_system": "hammer"}'),
    ("a.yml", "mine: &m sledgehammer\nvlsi.core.build_system: *m\n",
     "mine: &m sledgehammer\nvlsi.core.build_system: hammer\n"),
    ("a.yml", "vlsi.core.build_system: >-\n  sledgehammer\nx.y: 1\n", "vlsi.core.build_system: hammer\nx.y: 1\n"),
    ("a.yml", "vlsi.core.build_system: make\nx.y: 1\nvlsi.core.build_system: sledgehammer\n",
     "vlsi.core.build_system: hammer\nx.y: 1\nvlsi.core.build_system: hammer\n"),
], ids=["empty", "empty-at-the-end", "json-null", "alias", "block", "twice"])
def test_hammer_reads_the_new_mode_from_an_unusual_config(here, monkeypatch, name, text, expected) -> None:
    (here / name).write_text(text)
    assert type_line(monkeypatch, "mode set hammer") == 0
    assert (here / name).read_text() == expected
    assert legacy_hammer.is_legacy_hammer_project([str(here / name)])


@pytest.mark.parametrize("text", [
    "x: &flow {build_system: sledgehammer}\nvlsi.core: {<<: *flow}\n",
    "vlsi.core.build_system: &flow sledgehammer\nx.y: *flow\n",
    "x.flow: sledgehammer\nvlsi.core.build_system: x.flow\nvlsi.core.build_system_meta: lazycrossref\n",
], ids=["merge-key", "anchor-in-use", "reference"])
def test_a_config_it_cannot_change_safely_is_left_for_you(here, monkeypatch, text) -> None:
    (here / "a.yml").write_text(text)
    with pytest.raises(SystemExit, match="a.yml sets vlsi.core.build_system in a way that this command cannot change"):
        type_line(monkeypatch, "mode set hammer")
    assert (here / "a.yml").read_text() == text


@pytest.mark.skipif(sys.platform == "win32" or not hasattr(os, "geteuid") or os.geteuid() == 0,
                    reason="needs a file that this user cannot write")
def test_a_config_you_may_not_write_is_named_and_kept(here, monkeypatch) -> None:
    (here / "a.yml").write_text("vlsi.core.build_system: sledgehammer\n")
    (here / "a.yml").chmod(0o444)
    with pytest.raises(SystemExit, match="cannot change a.yml: Permission denied"):
        type_line(monkeypatch, "mode set hammer")
    assert (here / "a.yml").read_text() == "vlsi.core.build_system: sledgehammer\n"


def test_a_dry_run_shows_the_change_and_makes_none(here, monkeypatch, capsys) -> None:
    (here / "a.yml").write_text("vlsi.core.build_system: sledgehammer\n")
    monkeypatch.setenv("SLEDGE_DRYRUN", "1")
    assert type_line(monkeypatch, "mode set hammer") == 0
    assert "a.yml: sledgehammer -> hammer" in capsys.readouterr().out
    assert (here / "a.yml").read_text() == "vlsi.core.build_system: sledgehammer\n"
