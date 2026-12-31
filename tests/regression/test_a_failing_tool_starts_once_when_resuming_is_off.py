import json

import pytest

from hammer.synthesis.mocksynth import MockSynth
from hammer.vlsi import CLIDriver, pd_cache, rtl_check, substep_resume


def _fixed_digest(paths, include_dirs=(), defines=(), top_module=None):
    return "0" * 64, []


@pytest.fixture
def starts(monkeypatch):
    """Each start of a synthesis tool that dies in its third step."""
    for name in ("HAMMER_PD_CACHE", "HAMMER_AIRFLOW_DESIGN", "HAMMER_SUBSTEP_RESUME", "HAMMER_DB_CHECKPOINTS",
                 "HAMMER_CHECKPOINT_STREAM"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(rtl_check, "digest_units", _fixed_digest)
    monkeypatch.setattr(rtl_check, "digest_files", _fixed_digest)
    found = []

    def step1(self) -> bool:
        found.append("start")
        return True

    def step3(self) -> bool:
        raise RuntimeError("the tool died")

    monkeypatch.setattr(MockSynth, "step1", step1)
    monkeypatch.setattr(MockSynth, "step3", step3)
    return found


def _syn(tmp_path, **settings) -> None:
    rtl = tmp_path / "top.v"
    rtl.write_text("module dummy(input a, output b); assign b = a; endmodule\n")
    (tmp_path / "config.json").write_text(json.dumps(dict({
        "vlsi.core.technology": "hammer.technology.nop",
        "vlsi.core.synthesis_tool": "hammer.synthesis.mocksynth",
        "vlsi.inputs.hierarchical.config_source": "none",
        "synthesis.inputs.top_module": "dummy",
        "synthesis.inputs.input_files": [str(rtl)],
    }, **settings)))
    CLIDriver().main(args=["syn", "-p", str(tmp_path / "config.json"), "-o", str(tmp_path / "out.json"),
                           "--obj_dir", str(tmp_path / "obj"), "--log", str(tmp_path / "log.txt")])


@pytest.mark.parametrize("settings, env", [
    ({"vlsi.substep_resume.enabled": False}, {}),
    ({"vlsi.substep_resume.db_checkpoints": False}, {}),
    ({}, {"HAMMER_SUBSTEP_RESUME": "0"}),
    ({}, {"HAMMER_DB_CHECKPOINTS": "0"}),
])
def test_one_start_with_resuming_off(tmp_path, monkeypatch, starts, settings, env) -> None:
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(RuntimeError, match="the tool died"):
        _syn(tmp_path, **settings)
    assert starts == ["start"]


def test_one_start_when_the_switches_cannot_be_read(tmp_path, monkeypatch) -> None:
    def unreadable(driver):
        raise ValueError("no such setting")

    monkeypatch.setattr(substep_resume, "is_enabled", unreadable)
    monkeypatch.delenv("HAMMER_CHECKPOINT_STREAM", raising=False)
    found = []

    def run():
        found.append("start")
        raise RuntimeError("the tool died")

    with pytest.raises(RuntimeError, match="the tool died"):
        pd_cache._run_with_checkpoint_stream(None, "synthesis", str(tmp_path), run)
    assert found == ["start"]
