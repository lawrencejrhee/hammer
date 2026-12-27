import json
import re
import subprocess
from pathlib import Path

import pytest

from hammer.vlsi import CLIDriver

BLOCKS = {"vlsi.inputs.hierarchical": {
    "mode": "hierarchical", "top_module": "top", "config_source": "manual", "manual_modules": [{"top": ["leaf"]}],
    "manual_placement_constraints": [], "constraints": []}}


@pytest.fixture
def hammer_d(tmp_path):
    def build(settings) -> Path:
        config = tmp_path / "config.json"
        config.write_text(json.dumps({"vlsi.core.technology": "hammer.technology.nop", "vlsi.core.build_system": "make",
                                      "synthesis.inputs.top_module": "top", **settings}))
        with pytest.raises(SystemExit) as end:
            CLIDriver().main(args=["build", "-p", str(config), "-o", str(tmp_path / "out.json"),
                                   "--obj_dir", str(tmp_path / "obj"), "--log", str(tmp_path / "log.txt")])
        assert end.value.code == 0
        return tmp_path / "obj" / "hammer.d"
    return build


@pytest.mark.parametrize("settings", [{}, BLOCKS], ids=["flat", "hierarchical"])
def test_a_stage_depends_on_every_built_file_that_it_reads(hammer_d, settings):
    makefile = hammer_d(settings)
    folder = re.escape(str(makefile.parent))
    rules = re.findall(rf"^({folder}/\S+):(.*)\n\t(.*)$", makefile.read_text(), re.MULTILINE)
    assert len(rules) > 20
    for target, needs, command in rules:
        assert [name for name in re.findall(rf"-p ({folder}/\S+)", command) if name not in needs] == [], target


@pytest.mark.parametrize("check", ["timing", "formal"])
def test_a_check_after_par_begins_with_the_layout(hammer_d, check):
    makefile = hammer_d({})
    plan = subprocess.run(["make", "-n", "-f", str(makefile), f"{check}-par"], cwd=makefile.parent,
                          stdout=subprocess.PIPE, universal_newlines=True, check=True).stdout
    actions = [line.split()[-1] for line in plan.splitlines() if "--obj_dir" in line]
    assert actions == ["syn", "syn-to-par", "par", f"par-to-{check}", check]
