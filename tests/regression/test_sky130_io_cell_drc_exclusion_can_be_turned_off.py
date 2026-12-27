import hammer.config as hammer_config
import hammer.technology.sky130 as sky130
from hammer.drc.pegasus import PegasusDRC
from hammer.logging import HammerVLSILogging

IO_EXCLUSION = "exclude_cell sky130_ef_io__*"


class _DRC(PegasusDRC):
    def __init__(self, database, ctl):
        self._database = database
        self._ctl = ctl
        self.logger = HammerVLSILogging.context("drc")

    @property
    def drc_ctl_file(self):
        return self._ctl


def _database(project):
    db = hammer_config.HammerDatabase()
    configs, types = hammer_config.load_config_from_defaults("hammer.technology.sky130", types=True)
    db.update_technology(configs, types)
    db.update_project([project])
    return db


def _control_file(tmp_path, project):
    db = _database(project)
    tech = sky130.SKY130Tech()
    tech.set_database(db)
    hooks = [hook for hook in tech.get_tech_drc_hooks("pegasus") if hook.step.name != "pegasus_check_deck"]
    ctl = tmp_path / "pegasusdrcctl"
    ctl.write_text("// control file\n")
    tool = _DRC(db, str(ctl))
    for hook in hooks:
        assert hook.step.func(tool)
    return [hook.step.name for hook in hooks], ctl.read_text().splitlines()


def test_pegasus_drc_leaves_the_io_cells_out_when_the_exclusion_is_on(tmp_path):
    assert _database({}).get_setting("drc.pegasus.exclude_io_cells") is False
    steps, lines = _control_file(tmp_path, {"drc.pegasus.exclude_io_cells": True})
    assert "pegasus_drc_blackbox_io_cells" in steps
    assert lines.count(IO_EXCLUSION) == 1


def test_pegasus_drc_checks_the_io_cells_when_the_exclusion_is_off(tmp_path):
    steps, lines = _control_file(tmp_path, {"drc.pegasus.exclude_io_cells": False})
    assert "pegasus_drc_blackbox_io_cells" in steps
    assert not [line for line in lines if "sky130_ef_io" in line]
    assert "#UNDEFINE FALSEOFF" in lines


def test_the_sram_exclusion_stays_when_the_io_cell_exclusion_is_off(tmp_path):
    steps, lines = _control_file(tmp_path, {"drc.pegasus.exclude_io_cells": False,
                                            "technology.sky130.drc_blackbox_srams": True})
    names = sky130.SKY130Tech.sky130_sram_names()
    assert names and all(f"exclude_cell {name}" in lines for name in names)
    assert not [line for line in lines if "sky130_ef_io" in line]
