import getpass
import os
import sys

import pytest

from hammer.shell import sledgehammer_cancel, sledgehammer_cli


def _fake_venv(bindir, airflow=True):
    bindir.mkdir(parents=True)
    bindir.chmod(0o755)
    for name in ("sledgehammer", "airflow") if airflow else ("sledgehammer",):
        (bindir / name).write_text("#!/bin/sh\n")
        (bindir / name).chmod(0o755)


def _fake_checkout(root, venv=True, launcher=True, airflow=True):
    root.mkdir(parents=True, exist_ok=True)
    root.chmod(0o755)
    if launcher:
        (root / "scripts").mkdir()
        (root / "scripts" / "airflow-standalone-ldap.py").write_text("")
    if venv:
        _fake_venv(root / ".venv" / "bin", airflow)
    return root


def _confine_lookup(tmp_path, monkeypatch):
    """Keep the checkout lookup blind to real directories above tmp_path."""
    real = sledgehammer_cli._is_checkout
    root = os.path.realpath(tmp_path) + os.sep
    monkeypatch.setattr(sledgehammer_cli, "_is_checkout", lambda p: p.startswith(root) and real(p))


class _Execd(Exception):
    pass


@pytest.fixture
def hand_off(tmp_path, monkeypatch):
    """A cwd outside any checkout, HOME in tmp_path, the lookup confined to tmp_path, os.execv captured instead of run."""
    monkeypatch.setenv(sledgehammer_cli.DELEGATED_ENV, "")
    monkeypatch.delenv(sledgehammer_cli.DELEGATED_ENV)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    _confine_lookup(tmp_path, monkeypatch)
    (tmp_path / "outside").mkdir()
    monkeypatch.chdir(tmp_path / "outside")
    monkeypatch.setattr(sledgehammer_cli.sys, "argv", ["sledgehammer", "syn", "-t", "Top"])
    calls = []

    def fake_execv(path, argv):
        calls.append((path, argv, os.environ.get(sledgehammer_cli.DELEGATED_ENV)))
        raise _Execd()

    monkeypatch.setattr(sledgehammer_cli.os, "execv", fake_execv)
    return calls


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX executables and execv")
class TestDelegation:
    real_hand_off = True

    def test_reexecs_into_checkout_venv_from_another_python(self, tmp_path, monkeypatch, hand_off) -> None:
        repo = _fake_checkout(tmp_path / "repo")
        monkeypatch.setattr(sledgehammer_cli, "REPO", str(repo))
        monkeypatch.setattr(sledgehammer_cli.sys, "prefix", str(tmp_path / "conda"))
        with pytest.raises(_Execd):
            sledgehammer_cli._delegate_to_checkout_venv()
        exe = os.path.join(str(repo), ".venv", "bin", "sledgehammer")
        assert hand_off == [(exe, [exe, "syn", "-t", "Top"], "1")]

    def test_no_reexec_when_already_on_checkout_venv(self, tmp_path, monkeypatch, hand_off) -> None:
        repo = _fake_checkout(tmp_path / "repo")
        monkeypatch.setattr(sledgehammer_cli, "REPO", str(repo))
        monkeypatch.setattr(sledgehammer_cli.sys, "prefix", str(repo / ".venv"))
        sledgehammer_cli._delegate_to_checkout_venv()
        assert hand_off == []

    def test_no_reexec_when_the_venv_is_a_symlink_to_sys_prefix(self, tmp_path, monkeypatch, hand_off) -> None:
        repo = _fake_checkout(tmp_path / "repo", venv=False)
        _fake_venv(tmp_path / "venvs" / "repo" / "bin")
        (repo / ".venv").symlink_to(tmp_path / "venvs" / "repo")
        monkeypatch.setattr(sledgehammer_cli, "REPO", str(repo))
        monkeypatch.setattr(sledgehammer_cli.sys, "prefix", str(tmp_path / "venvs" / "repo"))
        sledgehammer_cli._delegate_to_checkout_venv()
        assert hand_off == []

    def test_marker_prevents_a_second_reexec_and_is_cleared(self, tmp_path, monkeypatch, hand_off) -> None:
        monkeypatch.setattr(sledgehammer_cli, "REPO", str(_fake_checkout(tmp_path / "repo")))
        monkeypatch.setattr(sledgehammer_cli.sys, "prefix", str(tmp_path / "conda"))
        monkeypatch.setenv(sledgehammer_cli.DELEGATED_ENV, "1")
        sledgehammer_cli._delegate_to_checkout_venv()
        assert hand_off == []
        assert sledgehammer_cli.DELEGATED_ENV not in os.environ

    def test_no_reexec_when_checkout_has_no_venv(self, tmp_path, monkeypatch, hand_off) -> None:
        monkeypatch.setattr(sledgehammer_cli, "REPO", str(_fake_checkout(tmp_path / "repo", venv=False)))
        monkeypatch.setattr(sledgehammer_cli.sys, "prefix", str(tmp_path / "conda"))
        sledgehammer_cli._delegate_to_checkout_venv()
        assert hand_off == []

    def test_execv_failure_falls_back_in_process(self, tmp_path, monkeypatch, hand_off, capsys) -> None:
        monkeypatch.setattr(sledgehammer_cli, "REPO", str(_fake_checkout(tmp_path / "repo")))
        monkeypatch.setattr(sledgehammer_cli.sys, "prefix", str(tmp_path / "conda"))

        def broken_execv(path, argv):
            raise PermissionError(13, "Permission denied")

        monkeypatch.setattr(sledgehammer_cli.os, "execv", broken_execv)
        sledgehammer_cli._delegate_to_checkout_venv()
        assert sledgehammer_cli.DELEGATED_ENV not in os.environ
        assert "could not hand off" in capsys.readouterr().err

    @pytest.mark.parametrize("python", ["its own venv", "the environment that pip installed it in"])
    def test_a_checkout_around_the_cwd_never_takes_over(self, tmp_path, monkeypatch, hand_off, python) -> None:
        sourced = _fake_checkout(tmp_path / "sourced")
        _fake_checkout(tmp_path / "cy" / "vlsi" / "hammer")
        monkeypatch.chdir(tmp_path / "cy" / "vlsi")
        monkeypatch.setattr(sledgehammer_cli, "REPO", str(sourced))
        monkeypatch.setattr(sledgehammer_cli.sys, "prefix",
                            str(sourced / ".venv" if python == "its own venv" else tmp_path / "conda"))
        try:
            sledgehammer_cli._delegate_to_checkout_venv()
        except _Execd:
            pass
        assert [path for path, _, _ in hand_off] == \
            ([] if python == "its own venv" else [str(sourced / ".venv" / "bin" / "sledgehammer")])

    def test_main_hands_off_first(self, tmp_path, monkeypatch, hand_off) -> None:
        monkeypatch.setattr(sledgehammer_cli, "REPO", str(_fake_checkout(tmp_path / "repo")))
        monkeypatch.setattr(sledgehammer_cli.sys, "prefix", str(tmp_path / "conda"))
        monkeypatch.setattr(sledgehammer_cli.sys, "argv", ["sledgehammer", "--help"])
        with pytest.raises(_Execd):
            sledgehammer_cli.main()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX ownership, permissions and $HOME")
class TestCheckoutForCwd:
    @pytest.fixture(autouse=True)
    def _layout(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HOME", str(tmp_path / "home"))
        (tmp_path / "home").mkdir()
        _confine_lookup(tmp_path, monkeypatch)
        self.repo = _fake_checkout(tmp_path / "repo")
        monkeypatch.setattr(sledgehammer_cli, "REPO", str(self.repo))
        self.chdir = lambda p: (p.mkdir(parents=True, exist_ok=True), monkeypatch.chdir(p))

    def _picked(self):
        return os.path.realpath(sledgehammer_cli._checkout_for_cwd())

    def test_chipyard_tree_picks_vlsi_hammer(self, tmp_path) -> None:
        cy = _fake_checkout(tmp_path / "cy" / "vlsi" / "hammer")
        self.chdir(tmp_path / "cy" / "vlsi" / "build" / "x")
        assert self._picked() == os.path.realpath(cy)

    def test_chipyard_tree_under_home_picks_vlsi_hammer(self, tmp_path) -> None:
        cy = _fake_checkout(tmp_path / "home" / "cy" / "vlsi" / "hammer")
        self.chdir(tmp_path / "home" / "cy" / "vlsi" / "build" / "x")
        assert self._picked() == os.path.realpath(cy)

    def test_chipyard_root_picks_vlsi_hammer(self, tmp_path) -> None:
        cy = _fake_checkout(tmp_path / "cy" / "vlsi" / "hammer")
        self.chdir(tmp_path / "cy")
        assert self._picked() == os.path.realpath(cy)

    def test_inside_checkout_picks_it(self, tmp_path) -> None:
        other = _fake_checkout(tmp_path / "other")
        self.chdir(other / "e2e")
        assert self._picked() == os.path.realpath(other)

    def test_workspace_root_picks_hammer_child(self, tmp_path) -> None:
        ws = _fake_checkout(tmp_path / "ws" / "hammer")
        self.chdir(tmp_path / "ws" / "designs")
        assert self._picked() == os.path.realpath(ws)

    def test_outside_any_checkout_uses_repo(self, tmp_path) -> None:
        self.chdir(tmp_path / "elsewhere")
        assert self._picked() == os.path.realpath(self.repo)

    @pytest.mark.parametrize("kind", ["no venv", "no airflow (lab profile)", "upstream hammer"])
    def test_incomplete_or_foreign_checkout_is_skipped(self, tmp_path, kind) -> None:
        _fake_checkout(tmp_path / "cy" / "vlsi" / "hammer", venv=kind != "no venv",
                       airflow=kind != "no airflow (lab profile)", launcher=kind != "upstream hammer")
        self.chdir(tmp_path / "cy" / "vlsi")
        assert self._picked() == os.path.realpath(self.repo)

    def test_someone_elses_checkout_is_skipped(self, tmp_path, monkeypatch) -> None:
        _fake_checkout(tmp_path / "shared" / "hammer")
        self.chdir(tmp_path / "shared" / "x")
        uid = os.getuid()
        monkeypatch.setattr(os, "getuid", lambda: uid + 1)
        assert self._picked() == os.path.realpath(self.repo)

    def test_world_writable_checkout_is_skipped(self, tmp_path) -> None:
        planted = _fake_checkout(tmp_path / "shared" / "hammer")
        (planted / ".venv" / "bin").chmod(0o777)
        self.chdir(tmp_path / "shared" / "x")
        assert self._picked() == os.path.realpath(self.repo)

    def test_hammer_child_of_home_is_not_used(self, tmp_path) -> None:
        _fake_checkout(tmp_path / "home" / "hammer")
        self.chdir(tmp_path / "home" / "projects" / "x")
        assert self._picked() == os.path.realpath(self.repo)

    def test_checkout_directly_in_home_still_counts_from_inside(self, tmp_path) -> None:
        mine = _fake_checkout(tmp_path / "home" / "hammer")
        self.chdir(mine / "e2e")
        assert self._picked() == os.path.realpath(mine)

    def test_deleted_cwd_falls_back_to_repo(self, tmp_path) -> None:
        gone = tmp_path / "gone"
        self.chdir(gone)
        gone.rmdir()
        assert self._picked() == os.path.realpath(self.repo)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX ownership, permissions and make")
class TestProjectWithItsOwnHammer:
    @pytest.fixture(params=["its own", "none", "the one that runs"])
    def vlsi(self, request, tmp_path, monkeypatch):
        """The vlsi folder of a project with a checkout of its own, with none, or with the very one that runs."""
        _confine_lookup(tmp_path, monkeypatch)
        monkeypatch.setenv("HOME", str(tmp_path / "home"))
        monkeypatch.setenv("AIRFLOW_HOME", str(tmp_path / "airflow"))
        vlsi = tmp_path / "my chip" / "vlsi"
        vlsi.mkdir(parents=True)
        repo = _fake_checkout(tmp_path / "sourced" if request.param != "the one that runs" else vlsi / "hammer")
        if request.param == "its own":
            _fake_checkout(vlsi / "hammer")
        monkeypatch.setattr(sledgehammer_cli, "REPO", str(repo))
        monkeypatch.chdir(vlsi)
        return request.param

    @staticmethod
    def _named(tmp_path, text) -> bool:
        return f"start with: cd '{os.path.realpath(tmp_path)}/my chip/vlsi/hammer' && source ./venv.sh" in "".join(text)

    @pytest.mark.parametrize("flags", [[], ["-t", "Top"]])
    def test_a_design_that_is_not_registered_names_what_to_source(self, vlsi, tmp_path, flags) -> None:
        with pytest.raises(SystemExit) as e:
            sledgehammer_cli._cmd_run(["syn", *flags])
        assert "sledgehammer buildfile" in str(e.value)
        assert self._named(tmp_path, str(e.value)) == (vlsi == "its own")

    @pytest.mark.parametrize("make_fails", [False, True])
    def test_buildfile_ends_with_it(self, vlsi, tmp_path, monkeypatch, capfd, make_fails) -> None:
        with open("Makefile", "w") as f:
            f.write(f"buildfile:\n\t@{'false' if make_fails else 'true'}\n")
        monkeypatch.setattr(sledgehammer_cli, "_load_stack_env", lambda quiet: None)
        monkeypatch.setattr(sledgehammer_cli.sys, "argv", ["sledgehammer", "buildfile"])
        assert (sledgehammer_cli.main() != 0) == make_fails
        assert self._named(tmp_path, capfd.readouterr().out.splitlines()[-2:]) == (vlsi == "its own")

    @pytest.mark.parametrize("args", [["status"], ["runs"], ["status", "--design", "Top"], ["cancel", "cli_1"], []])
    def test_so_does_what_shows_no_run_or_starts_the_server(self, vlsi, tmp_path, monkeypatch, capsys, args) -> None:
        def airflow(*args, capture=True):
            return (0, "dag_id\n", "") if args[1] == "list" else (1, "", "'x' does not exist in 'dag' table")

        monkeypatch.setattr(sledgehammer_cli, "_airflow", airflow)
        monkeypatch.setattr(sledgehammer_cancel, "_db", lambda *args: {"runs": []})
        monkeypatch.setattr(sledgehammer_cli, "_load_stack_env", lambda: None)
        monkeypatch.setattr(sledgehammer_cli, "_load_secrets", lambda: None)
        monkeypatch.setenv("SLEDGE_DRYRUN", "1")
        monkeypatch.setattr(sledgehammer_cli.sys, "argv", ["sledgehammer", *args])
        try:
            sledgehammer_cli.main()
        except SystemExit as e:
            print(e.code)
        assert self._named(tmp_path, capsys.readouterr().out) == (vlsi == "its own")

    def test_runs_that_are_listed_come_without_it(self, vlsi, tmp_path, monkeypatch, capsys) -> None:
        dag = f"sledgehammer_Top_{getpass.getuser()}"
        monkeypatch.setattr(sledgehammer_cli, "_airflow", lambda *args, capture=True: (
            0, f"dag_id\n{dag}\n" if args[1] == "list" else f"dag_id run_id state\n{dag} cli_1 success\n", ""))
        assert sledgehammer_cli._cmd_status([], list_only=True) == 0
        out = capsys.readouterr().out
        assert "cli_1" in out and not self._named(tmp_path, out)

    def test_a_copy_without_airflow_names_it(self, vlsi, tmp_path) -> None:
        with pytest.raises(SystemExit) as e:
            sledgehammer_cli._no_airflow_exit()
        assert self._named(tmp_path, str(e.value)) == (vlsi == "its own")

    @pytest.mark.parametrize("folder, named", [("chips/adder", False), ("hammer/e2e", True)])
    def test_of_two_checkouts_side_by_side_only_the_one_you_are_in_counts(self, tmp_path, monkeypatch, folder,
                                                                          named) -> None:
        _confine_lookup(tmp_path, monkeypatch)
        monkeypatch.setenv("HOME", str(tmp_path / "home"))
        _fake_checkout(tmp_path / "me" / "hammer")
        monkeypatch.setattr(sledgehammer_cli, "REPO", str(_fake_checkout(tmp_path / "me" / "sourced")))
        (tmp_path / "me" / folder).mkdir(parents=True)
        monkeypatch.chdir(tmp_path / "me" / folder)
        assert ("me/hammer && source ./venv.sh" in sledgehammer_cli._own_hammer_hint()) == named

    def test_a_link_to_the_one_that_runs_is_that_one(self, tmp_path, monkeypatch) -> None:
        _confine_lookup(tmp_path, monkeypatch)
        monkeypatch.setenv("HOME", str(tmp_path / "home"))
        repo = _fake_checkout(tmp_path / "sourced")
        monkeypatch.setattr(sledgehammer_cli, "REPO", str(repo))
        (tmp_path / "chip" / "vlsi").mkdir(parents=True)
        (tmp_path / "chip" / "vlsi" / "hammer").symlink_to(repo)
        monkeypatch.chdir(tmp_path / "chip" / "vlsi")
        assert sledgehammer_cli._own_hammer_hint() == ""


class TestCopyInfo:
    def test_help_names_the_copy(self, tmp_path, monkeypatch, capsys) -> None:
        monkeypatch.setenv("AIRFLOW_HOME", str(tmp_path))
        monkeypatch.setattr(sledgehammer_cli.sys, "argv", ["sledgehammer", "--help"])
        assert sledgehammer_cli.main() == 0
        out = capsys.readouterr().out.rstrip()
        assert out.endswith(f"this copy: {sledgehammer_cli.REPO} (python {sys.executable})")

    def test_missing_airflow_exits_with_a_hint(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setattr(sledgehammer_cli, "_venv_bin", lambda name: str(tmp_path / "bin" / name))
        with pytest.raises(SystemExit, match="source its venv.sh first") as e:
            sledgehammer_cli._airflow("version")
        assert sys.executable in str(e.value)

    def test_passthrough_without_airflow_exits_with_a_hint(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setattr(sledgehammer_cli, "_venv_bin", lambda name: str(tmp_path / "bin" / name))
        monkeypatch.setattr(sledgehammer_cli, "_load_stack_env", lambda: None)
        monkeypatch.setattr(sledgehammer_cli, "_load_secrets", lambda: None)
        monkeypatch.delenv("SLEDGE_DRYRUN", raising=False)
        monkeypatch.setenv("AIRFLOW_HOME", str(tmp_path))
        monkeypatch.setattr(sledgehammer_cli.sys, "argv", ["sledgehammer", "dags", "list"])
        with pytest.raises(SystemExit, match="source its venv.sh first"):
            sledgehammer_cli.main()

    @pytest.mark.parametrize("argv", [["status"], ["par-Foo"]])
    @pytest.mark.parametrize("which,noted", [("other", True), ("repo", False), ("plain", False)])
    def test_foreign_airflow_home_is_reported(self, tmp_path, monkeypatch, capsys, argv, which, noted) -> None:
        repo = _fake_checkout(tmp_path / "repo")
        homes = {"other": _fake_checkout(tmp_path / "other"), "repo": repo, "plain": tmp_path / "plain"}
        monkeypatch.setattr(sledgehammer_cli, "REPO", str(repo))
        monkeypatch.setenv("AIRFLOW_HOME", str(homes[which]))
        monkeypatch.setattr(sledgehammer_cli, "_load_stack_env", lambda: None)
        monkeypatch.setattr(sledgehammer_cli, "_load_secrets", lambda: None)
        monkeypatch.setattr(sledgehammer_cli, "_cmd_status", lambda args, list_only=False: 0)
        monkeypatch.setattr(sledgehammer_cli, "_cmd_run", lambda args: 0)
        monkeypatch.setattr(sledgehammer_cli.sys, "argv", ["sledgehammer", *argv])
        assert sledgehammer_cli.main() == 0
        assert ("a different checkout" in capsys.readouterr().err) == noted
