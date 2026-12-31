import pytest

from hammer.config import HammerDatabase
from hammer.config.config_src import run_control_keys
from hammer.vlsi import pd_store

STAGES = (("syn", "synthesis"), ("par", "par"), ("drc", "drc"), ("lvs", "lvs"))
OWN_KEYS = ("power_grid.width", "parameters.x", "partition.y", "simple.w", "timing_margin", "drc_margin", "my.submit.w")
NAMESPACES = ("synthesis", "par", "drc", "lvs", "sim", "power", "formal", "timing", "pcb", "sram_generator", "vlsi")


def _runs(config: dict, stage: str, master: str) -> bool:
    db = HammerDatabase()
    db.update_project([config])
    changed = db.stage_change_check(stage, master)
    db.commit_master_database()
    return changed


@pytest.mark.parametrize("key", OWN_KEYS)
@pytest.mark.parametrize("stage,tag", STAGES)
def test_a_changed_or_removed_key_of_the_project_reruns_the_stage(tmp_path, stage, tag, key) -> None:
    master = str(tmp_path / "master_database.json")
    assert _runs({key: 4}, stage, master)
    assert not _runs({key: 4}, stage, master)
    assert _runs({key: 6}, stage, master)
    assert not _runs({key: 6}, stage, master)
    assert _runs({}, stage, master)
    keys = {pd_store.compute_stage_key(config, tag) for config in ({key: 4}, {key: 6}, {})}
    assert len(keys) == 3


@pytest.mark.parametrize("key", OWN_KEYS)
def test_the_key_marks_the_later_stages(tmp_path, key) -> None:
    master = str(tmp_path / "master_database.json")
    for stage, _ in STAGES:
        assert _runs({key: 4}, stage, master)
    assert _runs({key: 6}, "syn", master)
    assert all(_runs({key: 6}, stage, master) for stage in ("par", "drc", "lvs"))
    assert not any(_runs({key: 6}, stage, master) for stage, _ in STAGES)


def test_a_key_of_another_stage_leaves_the_stage_alone(tmp_path) -> None:
    master = str(tmp_path / "master_database.json")
    assert _runs({"my.w": 1, "power.w": 4}, "syn", master)
    assert not _runs({"my.w": 1, "power.w": 6}, "syn", master)
    assert pd_store.compute_stage_key({"power.w": 4}, "synthesis") == pd_store.compute_stage_key({}, "synthesis")


def test_only_the_submit_settings_of_tools_steer_a_run(tmp_path) -> None:
    submit = {f"{name}.submit.command": "slurm" for name in NAMESPACES}
    assert set(submit) <= run_control_keys(submit)
    assert not {"my.submit.w", "power_grid.submit.w"} & run_control_keys({"my.submit.w": 1, "power_grid.submit.w": 1})
    cluster = {"my.submit.cluster": [{"slurm": {"partition": "eda"}}]}
    named = dict(cluster, **{"par.submit.settings": cluster["my.submit.cluster"]})
    assert "my.submit.cluster" in run_control_keys(named)
