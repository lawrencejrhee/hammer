import pytest

from tests.utils.step_databases import SynFlow, full


@pytest.fixture
def flow(tmp_path, monkeypatch) -> SynFlow:
    """A finished syn with a database that a person saved and a post_ link, as Innovus makes them, in its run folder."""
    flow = SynFlow(tmp_path, monkeypatch)
    assert flow.syn() == 0
    (flow.rundir / "pre_eco").mkdir()
    (flow.rundir / "pre_eco" / "db").write_text("saved by hand")
    (flow.rundir / "post_step3").symlink_to(flow.rundir / "pre_step4")
    return flow


def _databases(flow) -> dict:
    """What each database holds, and None for a link that points nowhere."""
    return {path.name: (path / "db" if path.is_dir() else path).read_text() if path.exists() else None
            for path in flow.rundir.glob("p*_*") if path.name.startswith(("pre_", "post_"))}


@pytest.mark.parametrize("dies_in, knob, flags", [
    ("step1", 2, []),
    ("step1", 1, ["--force"]),
    ("step3", 2, ["--from_step", "step3"]),
], ids=["changed inputs", "force", "changed inputs and a start step"])
def test_every_database_stays(flow, dies_in, knob, flags) -> None:
    before = _databases(flow)
    assert sorted(before) == ["post_step3", "pre_eco", "pre_step2", "pre_step3", "pre_step4"]
    flow.dies_in = dies_in
    assert flow.syn(*flags, knob=knob) == 1
    assert _databases(flow) == before


def test_a_database_of_an_earlier_run_starts_a_run_after_a_failed_try(flow) -> None:
    flow.dies_in = "step1"
    assert flow.syn(knob=2) == 1
    flow.dies_in = ""
    assert flow.syn("--from_step", "step4") == 0
    assert flow.runs[-1] == ["step4"]
    assert flow.result() == full()
