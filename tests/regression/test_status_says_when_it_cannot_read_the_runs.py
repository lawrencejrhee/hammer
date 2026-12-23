import pytest

from hammer.shell import sledgehammer_cli

DOWN = ("Traceback (most recent call last):\n  File \"/x/psycopg2/__init__.py\", line 122, in connect\n"
        "sqlalchemy.exc.OperationalError: (psycopg2.OperationalError) connection to server at \"localhost\" "
        "(127.0.0.1), port 5544 failed: Connection refused\n\tIs the server running on that host?\n")


@pytest.mark.parametrize("list_only", [False, True], ids=["status", "runs"])
@pytest.mark.parametrize("fails", ["list", "list-runs"])
def test_a_database_that_is_down_is_an_error_not_an_empty_list(monkeypatch, capsys, list_only, fails) -> None:
    monkeypatch.setattr("getpass.getuser", lambda: "u")
    monkeypatch.setattr(sledgehammer_cli, "_airflow", lambda *a, capture=True:
                        (1, "", DOWN) if a[1] == fails else (0, "dag_id\nsledgehammer_Top_u\n", ""))
    with pytest.raises(SystemExit) as e:
        sledgehammer_cli._cmd_status([], list_only=list_only)
    assert "could not read the runs" in str(e.value) and "Connection refused" in str(e.value)
    assert "sledgehammer postgres show" in str(e.value) and capsys.readouterr().out == ""


@pytest.mark.parametrize("error, says", [
    ("DAG: sledgehammer_Top_u does not exist in 'dag' table\n", "Airflow knows no sledgehammer_Top_u."),
    ("ERROR: You need to initialize the database. Please run `airflow db migrate`.\n", "Start one with:  sledgehammer"),
], ids=["unknown design", "new database"])
def test_a_database_that_answers_is_not_called_unreadable(monkeypatch, error, says) -> None:
    monkeypatch.setattr("getpass.getuser", lambda: "u")
    monkeypatch.setattr(sledgehammer_cli, "_airflow", lambda *a, capture=True: (1, "", error))
    with pytest.raises(SystemExit) as e:
        sledgehammer_cli._cmd_status(["--design", "Top"])
    assert says in str(e.value) and "could not read" not in str(e.value) and "airflow db" not in str(e.value)


def test_no_runs_yet_and_a_warning_are_no_error(monkeypatch, capsys) -> None:
    monkeypatch.setattr("getpass.getuser", lambda: "u")
    monkeypatch.setattr(sledgehammer_cli, "_airflow", lambda *a, capture=True: (0, "", "UserWarning: no graphviz\n"))
    assert sledgehammer_cli._cmd_status([]) == 0 and capsys.readouterr().out == ""
