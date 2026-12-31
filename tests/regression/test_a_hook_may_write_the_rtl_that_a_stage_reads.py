import json
import os
import sys
from pathlib import Path
from typing import List, Tuple

import pytest

from hammer.vlsi import CLIDriver, HammerTool, pd_cache, pd_store, rtl_check

RTL = "module dummy(input a, output b); assign b = a; endmodule\n"
ANYWAY = "Running this stage anyway, without skipping it or caching its result."


@pytest.fixture(autouse=True)
def stored(monkeypatch) -> List[str]:
    """The stages that were stored in a PD cache that is on and never has a copy."""
    for name in ("HAMMER_AIRFLOW_DESIGN", "HAMMER_AIRFLOW_RUN_ID", "AIRFLOW_CTX_DAG_RUN_ID", "HAMMER_SUBSTEP_RESUME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HAMMER_DB_CHECKPOINTS", "0")
    monkeypatch.setenv("HAMMER_PD_CACHE", "1")
    monkeypatch.setenv("HAMMER_PD_CACHE_LEDGER", "0")
    stages: List[str] = []
    monkeypatch.setattr(pd_store, "load_stage_blob", lambda key: None)
    monkeypatch.setattr(pd_store, "store_stage_blob", lambda stage, *args, **kwargs: stages.append(stage))
    return stages


class Flow:
    """syn, par and sim with the mock tools; hooks of syn and sim write the listed gen/top.v while writes is True."""

    def __init__(self, tmp_path: Path, monkeypatch, capsys, *inputs: str) -> None:
        self.tmp, self.obj, self.capsys = tmp_path, tmp_path / "obj", capsys
        self.rtl = tmp_path / "gen" / "top.v"
        self.starts: List[str] = []
        self.writes = True
        monkeypatch.chdir(tmp_path)
        flow = self

        def write_rtl(tool: HammerTool) -> bool:
            flow.starts.append(tool.name)
            if flow.writes:
                flow.rtl.parent.mkdir(exist_ok=True)
                flow.rtl.write_text(RTL)
            return True

        class Driver(CLIDriver):
            def get_extra_synthesis_hooks(self):
                return [HammerTool.make_pre_insertion_hook("step1", write_rtl)]

            def get_extra_sim_hooks(self):
                return [HammerTool.make_pre_insertion_hook("step1", write_rtl)]
        self.driver = Driver
        (tmp_path / "mock").mkdir()
        files = list(inputs) or ["gen/top.v"]
        (tmp_path / "config.json").write_text(json.dumps({
            "vlsi.core.technology": "hammer.technology.nop",
            "vlsi.core.synthesis_tool": "hammer.synthesis.mocksynth",
            "vlsi.core.par_tool": "hammer.par.nop",
            "vlsi.core.sim_tool": "hammer.sim.mocksim",
            "vlsi.inputs.hierarchical.config_source": "none",
            "synthesis.inputs.top_module": "dummy",
            "synthesis.inputs.input_files": files,
            "synthesis.mocksynth.temp_folder": str(tmp_path / "mock"),
            "sim.inputs.top_module": "dummy",
            "sim.inputs.level": "rtl",
            "sim.inputs.input_files": files,
            "sim.inputs.options": [],
        }))

    def run(self, action: str, config: str = "config.json", out: str = "out.json") -> Tuple[int, str]:
        self.capsys.readouterr()
        with pytest.raises(SystemExit) as end:
            self.driver().main(args=[action, "-p", config, "-o", out, "--obj_dir", str(self.obj), "--log", "log.txt"])
        return end.value.code, self.capsys.readouterr().out

    def par(self) -> str:
        assert self.run("syn-to-par", str(self.obj / "syn-rundir" / "syn-output-full.json"), "par-input.json")[0] == 0
        code, out = self.run("par", "par-input.json")
        assert code == 0, out
        return out


def test_syn_runs_the_hook_that_writes_its_rtl(tmp_path, monkeypatch, capsys, stored) -> None:
    f = Flow(tmp_path, monkeypatch, capsys)
    code, out = f.run("syn")
    assert code == 0, out
    assert f"RTL file not found: gen/top.v. {ANYWAY}" in out
    assert json.loads((f.obj / "syn-rundir" / "syn-output.json").read_text())["synthesis.outputs.output_files"]
    assert len(f.starts) == 1 and stored == []
    code, out = f.run("syn")
    assert code == 0 and "RTL file" not in out
    assert len(f.starts) == 2 and stored == ["synthesis"]
    assert "can skip syn" in f.run("syn")[1]
    assert len(f.starts) == 2


def test_syn_runs_every_time_while_its_rtl_is_missing(tmp_path, monkeypatch, capsys, stored) -> None:
    f = Flow(tmp_path, monkeypatch, capsys)
    f.writes = False
    for times in (1, 2):
        assert f.run("syn")[0] == 0
        assert len(f.starts) == times
    assert stored == []


def test_the_stages_after_syn_settle_once_the_rtl_is_there(tmp_path, monkeypatch, capsys) -> None:
    f = Flow(tmp_path, monkeypatch, capsys)
    assert f.run("syn")[0] == 0
    assert "can skip par" not in f.par()
    assert f.run("syn")[0] == 0
    assert "can skip par" not in f.par()
    assert "can skip syn" in f.run("syn")[1]
    assert "can skip par" in f.par()
    assert len(f.starts) == 2


@pytest.mark.skipif(sys.platform == "win32", reason="needs named pipes")
@pytest.mark.parametrize("name", ["/dev/null", "pipe.v"])
@pytest.mark.parametrize("action", ["syn", "sim"])
def test_a_listed_file_that_is_no_regular_file_is_never_read(tmp_path, monkeypatch, capsys, stored, name,
                                                             action) -> None:
    os.mkfifo(tmp_path / "pipe.v")
    f = Flow(tmp_path, monkeypatch, capsys, name)
    config = json.loads((tmp_path / "config.json").read_text())
    config["sim.tests.suites"] = [{"name": "smoke", "pass_regex": "ok"}]
    config["sim.inputs.execute_sim"] = False
    (tmp_path / "config.json").write_text(json.dumps(config))
    opened: List[str] = []

    def reads(*args, **kwargs):
        opened.append(name)
        raise OSError("a pipe may never end")
    monkeypatch.setattr(rtl_check, "digest_or_bytes", reads)
    monkeypatch.setattr(pd_cache, "_sim_sources_fingerprint", reads)
    for times in (1, 2):
        code, out = f.run(action)
        assert code == 0, out
        assert f"RTL file is not a regular file: {name}. {ANYWAY}" in out
        assert len(f.starts) == times
    assert opened == stored == []


def test_an_rtl_sim_runs_its_hook_that_writes_the_rtl(tmp_path, monkeypatch, capsys) -> None:
    f = Flow(tmp_path, monkeypatch, capsys)
    code, out = f.run("sim")
    assert code == 0, out
    assert f"RTL file not found: gen/top.v. {ANYWAY}" in out
    assert f.starts and f.rtl.is_file()
