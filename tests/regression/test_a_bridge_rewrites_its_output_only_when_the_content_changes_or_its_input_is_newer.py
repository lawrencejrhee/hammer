import json
import os
from pathlib import Path

import pytest

from hammer.config import HammerJSONEncoder
from hammer.vlsi import CLIDriver, rtl_check

OLD = 1_000_000_000


def _fixed_digest(paths, include_dirs=(), defines=(), top_module=None):
    return "0" * 64, []


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(rtl_check, "digest_units", _fixed_digest)
    monkeypatch.setattr(rtl_check, "digest_files", _fixed_digest)
    for name in ("HAMMER_PD_CACHE", "HAMMER_AIRFLOW_DESIGN", "HAMMER_AIRFLOW_RUN_ID", "AIRFLOW_CTX_DAG_RUN_ID",
                 "HAMMER_SUBSTEP_RESUME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HAMMER_DB_CHECKPOINTS", "0")
    monkeypatch.chdir(tmp_path)


class Flow:
    """syn and par with the mock tools, then the bridges the generated DAG runs after them."""

    def __init__(self, tmp_path: Path, capsys) -> None:
        self.obj = tmp_path / "build"
        self.capsys = capsys
        (tmp_path / "mock").mkdir()
        (tmp_path / "top.v").write_text("module dummy(input a, output b); assign b = a; endmodule\n")
        (tmp_path / "config.json").write_text(json.dumps({
            "vlsi.core.technology": "hammer.technology.nop",
            "vlsi.core.synthesis_tool": "hammer.synthesis.mocksynth",
            "vlsi.core.par_tool": "hammer.par.nop",
            "vlsi.inputs.hierarchical.config_source": "none",
            "synthesis.inputs.top_module": "dummy",
            "synthesis.inputs.input_files": [str(tmp_path / "top.v")],
            "synthesis.mocksynth.temp_folder": str(tmp_path / "mock"),
        }, cls=HammerJSONEncoder, indent=4))
        self.run("syn", str(tmp_path / "config.json"))
        self.run("syn-to-par", str(self.full("syn")), output=str(self.obj / "par-input.json"))
        self.run("par", str(self.obj / "par-input.json"))
        for stage, prefix in (("syn", "synthesis"), ("par", "par")):
            full = json.loads(self.full(stage).read_text())
            full.update({f"{prefix}.outputs.{key}": "" for key in ("all_regs", "seq_cells", "sdf_file")})
            self.full(stage).write_text(json.dumps(full, indent=4))

    def full(self, stage: str) -> Path:
        return self.obj / f"{stage}-rundir" / f"{stage}-output-full.json"

    def run(self, action: str, config: str, output: str = "output.json") -> None:
        self.capsys.readouterr()
        with pytest.raises(SystemExit) as cm:
            CLIDriver().main(args=[action, "-p", config, "-o", output, "--obj_dir", str(self.obj), "--log", "log.txt"])
        out = self.capsys.readouterr().out
        assert cm.value.code == 0, out


@pytest.mark.parametrize("bridge, stage, name", [
    ("syn-to-par", "syn", "par-input.json"),
    ("syn-to-sim", "syn", "syn-to-sim_input.json"),
    ("par-to-drc", "par", "drc-input.json"),
    ("par-to-lvs", "par", "lvs-input.json"),
    ("par-to-sim", "par", "par-to-sim_input.json"),
])
def test_a_bridge_rewrites_its_output_only_when_the_content_changes_or_its_input_is_newer(tmp_path, capsys, bridge,
                                                                                         stage, name) -> None:
    f = Flow(tmp_path, capsys)
    out = f.obj / name
    f.run(bridge, str(f.full(stage)), output=str(out))
    os.utime(f.full(stage), (OLD - 10, OLD - 10))
    os.utime(out, (OLD, OLD))
    first = out.read_text()

    f.run(bridge, str(f.full(stage)), output=str(out))
    assert out.stat().st_mtime == OLD
    assert out.read_text() == first

    os.utime(f.full(stage), (OLD + 10, OLD + 10))
    f.run(bridge, str(f.full(stage)), output=str(out))
    assert out.read_text() == first
    assert out.stat().st_mtime_ns > f.full(stage).stat().st_mtime_ns

    changed = json.loads(f.full(stage).read_text())
    changed["vlsi.inputs.clocks"] = [{"name": "clock", "period": "5ns"}]
    f.full(stage).write_text(json.dumps(changed, indent=4))
    os.utime(f.full(stage), (OLD - 10, OLD - 10))
    os.utime(out, (OLD, OLD))
    f.run(bridge, str(f.full(stage)), output=str(out))
    assert out.stat().st_mtime > OLD
    assert json.loads(out.read_text())["vlsi.inputs.clocks"] == [{"name": "clock", "period": "5ns"}]
