import getpass

import pytest

from hammer.shell import sledgehammer_cli


class Airflow:
    """An Airflow that reads a new design's DAG, and so pauses it, only just before the trigger."""

    def __init__(self, unpause_works: bool = True) -> None:
        self.paused = None
        self.unpause_works = unpause_works

    def __call__(self, *args, capture=True):
        if args[:2] == ("dags", "trigger"):
            self.paused = True if self.paused is None else self.paused
        if args[:2] == ("dags", "unpause"):
            if not self.unpause_works:
                return 1, "", "sqlalchemy.exc.OperationalError: server closed the connection\n"
            self.paused = None if self.paused is None else False
        return 0, "", ""


@pytest.fixture
def syn(tmp_path, monkeypatch):
    dags, obj_dir = tmp_path / "dags", tmp_path / "build" / "top"
    dags.mkdir()
    obj_dir.mkdir(parents=True)
    (dags / f"sledgehammer_top_{getpass.getuser()}.py").write_text(f'OBJ_DIR = "{obj_dir}"\n')
    monkeypatch.setattr(sledgehammer_cli, "_dags_folder", lambda: (str(dags), "test"))

    def run(airflow):
        monkeypatch.setattr(sledgehammer_cli, "_airflow", airflow)
        return sledgehammer_cli._cmd_run(["syn", "-t", "top", "--no-wait"])
    return run


def test_a_dag_that_airflow_reads_just_before_the_trigger_is_unpaused(syn) -> None:
    airflow = Airflow()
    assert syn(airflow) == 0
    assert airflow.paused is False


def test_the_run_is_named_before_the_dag_is_unpaused(syn, capsys) -> None:
    class Stopped(Airflow):
        def __call__(self, *args, capture=True):
            if args[:2] == ("dags", "unpause"):
                raise KeyboardInterrupt
            return super().__call__(*args, capture=capture)
    with pytest.raises(KeyboardInterrupt):
        syn(Stopped())
    assert f"sledgehammer_top_{getpass.getuser()} run cli_" in capsys.readouterr().out


def test_a_dag_that_cannot_be_unpaused_is_named_with_the_command_to_type(syn, capsys) -> None:
    assert syn(Airflow(unpause_works=False)) == 0
    err = capsys.readouterr().err
    assert "server closed the connection" in err
    assert f"sledgehammer dags unpause sledgehammer_top_{getpass.getuser()}" in err
