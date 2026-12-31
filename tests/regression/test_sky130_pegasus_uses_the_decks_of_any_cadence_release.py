import json
import sys
from pathlib import Path

import pytest

from hammer.vlsi import CLIDriver
from tests.utils import sky130_scl_project as scl

DRC, LVS = "Sky130_DRC/sky130_rev_0.0_2.12.drc.pvl", "Sky130_LVS/sky130.lvs.v0.0_1.1.pvl"


@pytest.fixture
def work(tmp_path, monkeypatch):
    """A design whose Pegasus notes its deck and its PEGASUS_DRC, started from a shell that exports PEGASUS_DRC."""
    work = scl.project(tmp_path)
    scl.isolate(monkeypatch, work)
    monkeypatch.setenv("PEGASUS_DRC", "/from/the/shell")
    pegasus = tmp_path / "bin" / "pegasus"
    stand_in = str(pegasus.rename(tmp_path / "bin" / "stand-in"))
    scl.write(pegasus, f"""#!{sys.executable}
import json, os, sys
with open({str(tmp_path / "calls")!r}, "a") as f:
    f.write(json.dumps([sys.argv[-1], os.environ.get("PEGASUS_DRC")]) + "\\n")
os.execv({stand_in!r}, [{stand_in!r}] + sys.argv[1:])
""")
    pegasus.chmod(0o755)
    return work


def _run(work: Path, capsys, action: str, settings=None, args=()):
    """The exit code and the log of an action, and the deck and PEGASUS_DRC of each Pegasus it started."""
    config = {"drc.inputs.top_module": "chip_top", "drc.inputs.layout_file": str(work / "chip_top.gds")}
    config.update(settings or {})
    calls = scl.write(work.parent / "calls", "")
    args = list(args)
    for path in (work / "design.yml", work / "signoff.yml", scl.write(work / "own.json", json.dumps(config))):
        args += ["-p", str(path)]
    capsys.readouterr()
    with pytest.raises(SystemExit) as cm:
        CLIDriver().main(args=args + ["--obj_dir", str(work / "build"), "--log", str(work / "log.txt"), action])
    return cm.value.code, capsys.readouterr().out, [json.loads(line) for line in calls.read_text().splitlines()]


@pytest.mark.parametrize("action, configured, names, used", [
    ("drc", DRC, ["sky130_rev_0.0_1.0.drc.pvl"], "sky130_rev_0.0_1.0.drc.pvl"),
    ("drc", DRC, ["sky130_rev_0.0_2.8.drc.pvl", "sky130_data_integrity.v007.pvl", "sky130_9.drc.cfg"],
     "sky130_rev_0.0_2.8.drc.pvl"),
    ("drc", DRC, ["sky130_rev_0.0_2.3.drc.pvl", "sky130_rev_0.0_2.10.drc.pvl"], "sky130_rev_0.0_2.10.drc.pvl"),
    ("lvs", LVS, ["Sky130_rev_0.0_0.1.lvs.pvl"], "Sky130_rev_0.0_0.1.lvs.pvl"),
    ("lvs", LVS, ["sky130.lvs.pvl"], "sky130.lvs.pvl"),
    ("lvs", LVS, ["sky130.lvs.pvl", "gone -> sky130.lvs.v0.0_1.1.pvl"], "sky130.lvs.pvl"),
])
def test_the_newest_deck_of_the_folder_replaces_a_missing_one(tmp_path, work, capsys, action, configured, names, used):
    deck = tmp_path / "pdk" / "sky130_cds" / configured
    deck.unlink()
    for name in names:
        if name.startswith("gone -> "):
            deck.symlink_to("gone")
        else:
            scl.write(deck.with_name(name), "// deck\n")
    code, log, calls = _run(work, capsys, action)
    assert code == 0, log
    assert [call[0] for call in calls] == [str(deck.with_name(used))]
    assert log.count(f"There is no {deck}, using {deck.with_name(used)}") == 1
    code, log, calls = _run(work, capsys, action, args=["--force", "--from_step", f"generate_{action}_ctl_file"])
    assert code == 0, log
    assert [call[0] for call in calls] == [str(deck.with_name(used))]


@pytest.mark.parametrize("action, configured, name", [("drc", DRC, "sky130_rev_0.0_2.8.drc.pvl"),
                                                      ("lvs", LVS, "sky130.lvs.pvl")])
def test_a_change_of_the_deck_that_replaces_a_missing_one_reruns_the_stage(tmp_path, work, capsys, action, configured,
                                                                           name):
    deck = tmp_path / "pdk" / "sky130_cds" / configured
    found = deck.rename(deck.with_name(name))
    for text, count in ((None, 1), (None, 0), ("// changed\n", 1), (None, 0)):
        if text is not None:
            scl.write(found, text)
        code, log, calls = _run(work, capsys, action)
        assert code == 0 and len(calls) == count, log


@pytest.mark.parametrize("action, key, settings", [
    ("drc", "drc_deck", {}),
    ("drc", "drc_deck", {"technology.sky130.sky130_nda": ""}),
    ("drc", "drc_deck_sources", {}),
    ("drc", "drc_deck_sources", {"technology.sky130.sky130_cds": "not/installed"}),
    ("lvs", "lvs_deck", {}),
])
def test_a_deck_that_the_project_names_is_used(tmp_path, work, capsys, action, key, settings):
    kit = tmp_path / "pdk" / "sky130_cds" / (DRC if action == "drc" else LVS)
    kit.rename(kit.with_name(f"older.{action}.pvl"))
    own = scl.write(tmp_path / "own" / f"mine.{action}.pvl", "// deck\n")
    scl.write(own.with_name(f"mine_9.{action}.pvl"), "// deck\n")
    value = [str(own)] if key.endswith("_sources") else str(own)
    code, log, calls = _run(work, capsys, action, {f"technology.sky130.{key}": value, **settings})
    assert code == 0, log
    assert [call[0] for call in calls] == [str(own)] and "There is no" not in log


@pytest.mark.parametrize("action, configured", [("drc", DRC), ("lvs", LVS)])
def test_without_a_deck_only_its_stage_stops_and_names_the_folder_and_the_setting(tmp_path, work, capsys, action,
                                                                                  configured):
    deck = tmp_path / "pdk" / "sky130_cds" / configured
    deck.rename(deck.with_name("sky130_data_integrity.v007.pvl"))
    code, log, _ = _run(work, capsys, "syn")
    assert code == 0, log
    for _ in range(2):
        code, log, calls = _run(work, capsys, action)
        assert code != 0 and calls == []
        assert log.count(f"There is no Pegasus {action.upper()} deck in {deck.parent}: "
                         f"set technology.sky130.{action}_deck") == 1
    scl.write(deck, "// deck\n")
    code, log, calls = _run(work, capsys, action)
    assert code == 0 and len(calls) == 1, log


@pytest.mark.parametrize("settings, rules_dir", [
    ({}, "TMP/pdk/sky130_cds/Sky130_DRC"),
    ({"technology.sky130.drc_deck": "TMP/own/mine.drc.pvl"}, "TMP/own"),
    ({"technology.sky130.drc_deck_sources": ["TMP/own/mine.drc.pvl"]}, "TMP/own"),
    ({"technology.sky130.pegasus_drc_rules_dir": "TMP/own"}, "TMP/own"),
    ({"technology.sky130.pegasus_drc_rules_dir": "${technology.sky130.sky130_cds}/Sky130_LVS"},
     "TMP/pdk/sky130_cds/Sky130_LVS"),
    ({"technology.sky130.pegasus_drc_rules_dir": "TMP/gone"}, "/from/the/shell"),
    ({"cadence.extra_env_vars": [{"PEGASUS_DRC": "TMP/own"}]}, "TMP/own"),
])
def test_pegasus_drc_names_the_folder_of_the_deck_in_use(tmp_path, work, capsys, settings, rules_dir):
    scl.write(tmp_path / "own" / "mine.drc.pvl", "// deck\n")
    code, log, calls = _run(work, capsys, "drc", json.loads(json.dumps(settings).replace("TMP", str(tmp_path))))
    assert code == 0, log
    assert [call[1] for call in calls] == [rules_dir.replace("TMP", str(tmp_path))]
