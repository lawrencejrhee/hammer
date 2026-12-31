import ast
import json
import re
from pathlib import Path

import pytest

import hammer.par.innovus
from hammer.par.innovus import Innovus
from hammer.vlsi import HammerDriver, HammerDriverOptions
from tests.utils import sky130_scl_project as scl


def _commands(tmp_path, assignments, use_python=False, **settings):
    """The commands of the pin step, those that Python hands to Tcl as Tcl commands."""
    work = scl.project(tmp_path)
    scl.write(work / "par.json", json.dumps({
        "vlsi.core.par_tool": "hammer.par.innovus",
        "par.innovus.version": "251",
        "par.innovus.use_python": use_python,
        "par.inputs": {"input_files": ["chip_top.mapped.v"], "top_module": "chip_top"},
        "vlsi.inputs.pin_mode": "generated",
        "vlsi.inputs.pin.generate_mode": "semi_auto",
        "vlsi.inputs.pin.assignments": assignments,
        "vlsi.inputs.placement_constraints": [{
            "path": "chip_top", "type": "toplevel", "x": 0, "y": 0, "width": 100, "height": 100,
            "margins": {"left": 0, "right": 0, "top": 0, "bottom": 0}}],
        **settings,
    }))
    driver = HammerDriver(HammerDriverOptions(
        environment_configs=[], project_configs=[str(work / "design.yml"), str(work / "par.json")],
        log_file=str(work / "log.txt"), obj_dir=str(work / "build")))
    assert driver.load_par_tool()
    tool = driver.par_tool
    assert isinstance(tool, Innovus)
    assert tool.place_pins()
    lines = "\n".join(tool.output).splitlines()
    evals = [ast.literal_eval(line[len("tcl.eval("):-1]) if line.startswith("tcl.eval(") else line for line in lines]
    return "\n".join(evals).splitlines()


KEEPOUT = """foreach strap [get_db [get_db nets -if {.is_power || .is_ground}] .special_wires \
-if {.layer.name == LAYER}] {
    lassign [lindex [get_db $strap .rect] 0] x0 y0 x1 y1
    set box [list [expr {$x0 - SPACE}] [expr {$y0 - SPACE}] [expr {$x1 + SPACE}] [expr {$y1 + SPACE}]]
    create_route_blockage -name hammer_pin_keepout -layers LAYER -spacing 0 -rects $box
}"""


def _keepouts(lines):
    """The layers that get blockages, each with the space around a strap."""
    text, spaces = "\n".join(lines), {}
    for layer, space in re.findall(r"\.layer\.name == (\w+)\}.*\n.*\n.*\$x0 - ([\d.]+)\}", text):
        assert text.count(KEEPOUT.replace("LAYER", layer).replace("SPACE", space)) == 1
        spaces[layer] = float(space)
    assert text.count("create_route_blockage") == len(spaces)
    return spaces


ORDER = [(r"assign_pins_edit_in_batch(?: = | )[Tt]rue$", "batch"),
         (r"assign_pins_edit_in_batch(?: = | )[Ff]alse$", "end of batch"),
         (r"create_route_blockage -name hammer_pin_keepout ", "keepout"),
         (r"^delete_route_blockages -name hammer_pin_keepout$", "no keepouts"),
         (r"^edit_pin(?: .*-pin |\(.*\bpin=')([\w*]+)", None),
         (r"foreach name \[get_db \[get_db ports (.*?)\] \.base_name\] \{", None)]


def _order(lines):
    """What the pin step does, one word for each command; the name of the pin for a command that places one."""
    matches = [(re.search(pattern, line), word) for line in lines if not line.startswith("puts ")
               for pattern, word in ORDER]
    return [word or match.group(1) for match, word in matches if match]


@pytest.mark.parametrize("use_python", [False, True])
def test_pins_on_skywater_keep_the_track_beside_a_strap_free(tmp_path, use_python) -> None:
    lines = _commands(tmp_path, [{"pins": "a", "layers": ["met4", "met2"], "side": "bottom"},
                                 {"pins": "b", "layers": ["met3", "met5"], "side": "left"}], use_python)
    assert _keepouts(lines) == {"met2": 0.35, "met3": 0.44, "met4": 0.44}
    assert _order(lines) == ["batch", "keepout", "keepout", "keepout", "a", "b", "end of batch", "no keepouts"]


@pytest.mark.parametrize("use_python", [False, True])
def test_pins_with_an_exact_place_come_in_a_batch_of_their_own_before_the_keepouts(tmp_path, use_python) -> None:
    lines = _commands(tmp_path, [
        {"pins": "a", "layers": ["met2"], "side": "bottom"},
        {"pins": "clk", "layers": ["met4"], "side": "top", "location": [3.0, 100.0]},
        {"pins": "b", "layers": ["met2"], "side": "top"},
        {"pins": "en", "layers": ["met2"], "side": "top", "location": [7.0, 100.0]}], use_python)
    assert _order(lines) == ["batch", "clk", "en", "end of batch",
                             "batch", "keepout", "a", "b", "end of batch", "no keepouts"]
    assert list(_keepouts(lines)) == ["met2"]


@pytest.mark.parametrize("use_python", [False, True])
def test_a_general_entry_leaves_the_pins_with_an_exact_place_out(tmp_path, use_python) -> None:
    lines = _commands(tmp_path, [
        {"pins": "*", "layers": ["met4"], "side": "bottom"},
        {"pins": "{d[0] en}", "layers": ["met4"], "side": "top", "location": [3.0, 100.0]},
        {"pins": "d[*]" if use_python else "{d[*]}", "layers": ["met2"], "side": "bottom"},
        {"pins": "io", "preplaced": True},
        {"pins": "clk", "layers": ["met2"], "side": "bottom", "location": [7.0, 0.0]}], use_python)
    text = re.sub(r" +", " ", "\n".join(lines))
    for names, layer in ("*", "met4"), ("{d[*]}", "met2"):
        commands = f"""set hammer_placed [concat [get_db [get_db ports {{d[0] en}}] .base_name] \
[get_db [get_db ports clk] .base_name]]
set hammer_pins {{}}
foreach name [get_db [get_db ports {names}] .base_name] {{
 if {{$name ni $hammer_placed}} {{lappend hammer_pins $name}}
}}
"""
        if use_python:
            script = (commands + "join $hammer_pins").replace("\n if", "\n    if")
            place = f"edit_pin(fixed_pin=True, pin=_pins, hinst='chip_top', side='bottom', layer='{layer}'"
            assert text.count(f"\nif _pins: {place}") == 1
            assert "\n".join(lines).count(f"_pins = tcl.eval({script!r}).split()\nif _pins: {place}") == 1
        else:
            place = f"edit_pin -fixed_pin -pin $hammer_pins -hinst chip_top -spread_type range -layer {{ {layer} }}"
            assert text.count(f"{commands}if {{[llength $hammer_pins] > 0}} {{{place} -side bottom ") == 1
    assert not re.search(r"-pin (\*|\{d\[\*)|pin='(\*|\{?d\[\*)", text)


def test_a_plugin_with_its_own_defaults_needs_no_such_setting(tmp_path, monkeypatch) -> None:
    plugin = tmp_path / "plugins" / "own_innovus"
    plugin.mkdir(parents=True)
    (plugin / "__init__.py").write_text("from hammer.par.innovus import Innovus\n\n\n"
                                        "class OwnInnovus(Innovus):\n    pass\n\n\ntool = OwnInnovus\n")
    defaults = Path(hammer.par.innovus.__file__).with_name("defaults.yml").read_text()
    (plugin / "defaults.yml").write_text(re.sub(r"(?m)^  pin_strap_space: .*\n", "", defaults))
    monkeypatch.syspath_prepend(str(plugin.parent))
    lines = _commands(tmp_path, [{"pins": "a", "layers": ["met4", "met5"], "side": "bottom"}],
                      **{"vlsi.core.par_tool": "own_innovus"})
    assert list(_keepouts(lines)) == ["met4"]


@pytest.mark.parametrize("assignment", [
    {"pins": "a", "preplaced": True}, {"pins": "a", "layers": ["met5"], "side": "left"},
    {"pins": "a", "layers": ["met2"], "side": "bottom", "location": [5.0, 0.0]}])
def test_nothing_is_blocked_for_pins_that_need_no_room(tmp_path, assignment) -> None:
    lines = _commands(tmp_path, [{"pins": "b", "layers": ["met5"], "side": "right"}, assignment])
    assert not [line for line in lines if "route_blockage" in line]
    assert _order(lines) == ["batch", "b", *["a"][:not assignment.get("preplaced")], "end of batch"]


def test_a_project_sets_the_space_for_all_layers_or_for_one(tmp_path) -> None:
    lines = _commands(tmp_path, [{"pins": "a", "layers": ["met4", "met5"], "side": "bottom"}], **{
        "par.innovus.pin_strap_space": 0.1, "par.innovus.pin_strap_space_met4": 0})
    assert _keepouts(lines) == {"met5": 0.1}
