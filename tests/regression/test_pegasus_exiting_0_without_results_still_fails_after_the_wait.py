import json
import os
import time
from types import SimpleNamespace

import pytest

from hammer.drc.pegasus import PegasusDRC
from hammer.logging.test import HammerLoggingCaptureContext
from hammer.lvs.pegasus import PegasusLVS
from hammer.vlsi import CLIDriver, submit_command

WAIT = 2.0


@pytest.fixture(autouse=True)
def _one_rule_deck(tmp_path, monkeypatch):
    deck = tmp_path / "rules.pvl"
    deck.write_text("")
    monkeypatch.setattr(PegasusDRC, "get_drc_decks", lambda self: [SimpleNamespace(path=str(deck))])
    monkeypatch.setattr(PegasusLVS, "get_lvs_decks", lambda self: [SimpleNamespace(path=str(deck))])
    monkeypatch.delenv("HAMMER_PD_CACHE", raising=False)
    monkeypatch.setenv("HAMMER_DB_CHECKPOINTS", "0")


def _rereads(monkeypatch, rundir: str) -> list:
    real_listdir = os.listdir
    listed = []

    def listdir(path="."):
        if isinstance(path, (str, os.PathLike)) and os.path.realpath(os.fspath(path)) == os.path.realpath(rundir):
            listed.append(time.monotonic())
        return real_listdir(path)

    monkeypatch.setattr(os, "listdir", listdir)
    return listed


def _run(tmp_path, kind: str) -> object:
    pegasus = tmp_path / "pegasus"
    pegasus.write_text("#!/bin/sh\necho 'Pegasus finished normally.'\nexit 0\n")
    pegasus.chmod(0o755)
    for name in ("top.gds", "top.v"):
        (tmp_path / name).write_text("")
    cfg = tmp_path / "cfg.json"
    cfg.write_text(json.dumps({
        "vlsi.core.technology": "hammer.technology.nop",
        f"vlsi.core.{kind}_tool": f"hammer.{kind}.pegasus",
        f"{kind}.pegasus.pegasus_bin": str(pegasus),
        f"{kind}.inputs.top_module": "top",
        f"{kind}.inputs.layout_file": str(tmp_path / "top.gds"),
        "lvs.inputs.schematic_files": [str(tmp_path / "top.v")],
    }))
    with pytest.raises(SystemExit) as cm:
        CLIDriver().main(args=[kind, "-p", str(cfg), "-o", str(tmp_path / "output.json"),
                               "--obj_dir", str(tmp_path / "obj"), "--log", str(tmp_path / "log.txt")])
    return cm.value.code


@pytest.mark.parametrize("kind", ["drc", "lvs"])
def test_pegasus_exiting_0_without_results_still_fails_after_the_wait(tmp_path, kind, monkeypatch) -> None:
    monkeypatch.setattr(submit_command, "OUTPUT_WAIT_SECONDS", WAIT, raising=False)
    monkeypatch.setattr(submit_command, "OUTPUT_POLL_SECONDS", 0.25, raising=False)
    listed = _rereads(monkeypatch, str(tmp_path / "obj" / f"{kind}-rundir"))
    with HammerLoggingCaptureContext() as c:
        assert _run(tmp_path, kind) != 0
    assert c.log_contains(f"Pegasus {kind.upper()} did not complete (exit status 0, results file missing)")
    assert not c.log_contains("was not visible when the tool exited")
    assert len(listed) >= 2 and listed[-1] - listed[0] >= WAIT - 0.5
    master = json.loads((tmp_path / "obj" / "master_database.json").read_text())
    assert master.get(f"{kind}.needsToRerun") is True
