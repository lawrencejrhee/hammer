"""The step options of a node mean the same as the flags of hammer-vlsi with their names."""
import json

import pytest

from hammer.flowgraph import Graph, Node, Status


@pytest.mark.parametrize("option, ran", [
    ("start_before_step", ["step2", "step3", "step4"]),
    ("start_after_step", ["step3", "step4"]),
    ("stop_before_step", ["step1"]),
    ("stop_after_step", ["step1", "step2"]),
    ("only_step", ["step2"]),
])
def test_a_node_runs_the_steps_that_its_option_names(tmp_path, option, ran) -> None:
    (tmp_path / "in").mkdir()
    (tmp_path / "in" / "syn-in.json").write_text(json.dumps({
        "vlsi.core.synthesis_tool": "hammer.synthesis.mocksynth",
        "vlsi.core.technology": "hammer.technology.nop",
        "synthesis.inputs.top_module": "top",
        "synthesis.inputs.input_files": ["/dev/null"],
        "synthesis.mocksynth.temp_folder": str(tmp_path / "out"),
    }))
    node = Node("syn", "mocksynth", str(tmp_path / "in"), str(tmp_path / "out"), ["syn-in.json"], ["syn-out.json"])
    node.step_controls[option] = "step2"
    Graph({node: []}).run(node)
    assert sorted(file.stem for file in (tmp_path / "out").glob("step*.txt")) == ran
