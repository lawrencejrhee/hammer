import json
import time
from types import SimpleNamespace

import pytest

from hammer.drc.pegasus import PegasusDRC
from hammer.logging.test import HammerLoggingCaptureContext
from hammer.lvs.pegasus import PegasusLVS
from hammer.vlsi import CLIDriver, submit_command


@pytest.fixture(autouse=True)
def _one_rule_deck(tmp_path, monkeypatch):
    deck = tmp_path / "rules.pvl"
    deck.write_text("")
    monkeypatch.setattr(PegasusDRC, "get_drc_decks", lambda self: [SimpleNamespace(path=str(deck))])
    monkeypatch.setattr(PegasusLVS, "get_lvs_decks", lambda self: [SimpleNamespace(path=str(deck))])
    monkeypatch.delenv("HAMMER_PD_CACHE", raising=False)
    monkeypatch.setenv("HAMMER_DB_CHECKPOINTS", "0")


def _run(tmp_path, kind: str) -> object:
    pegasus = tmp_path / "pegasus"
    pegasus.write_text("#!/bin/sh\necho 'Execution aborted.  Exiting with status 1.'\nexit 1\n")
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
def test_a_failed_pegasus_exit_status_fails_without_waiting_for_results(tmp_path, kind, monkeypatch) -> None:
    monkeypatch.setattr(submit_command, "OUTPUT_WAIT_SECONDS", 120.0)
    start = time.monotonic()
    with HammerLoggingCaptureContext() as c:
        assert _run(tmp_path, kind) != 0
    assert time.monotonic() - start < 60
    assert c.log_contains(f"Pegasus {kind.upper()} did not complete (exit status 1, results file missing)")
    assert not c.log_contains("was not visible when the tool exited")
