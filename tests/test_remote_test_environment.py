"""The desktop must fail before uploading a suite to a missing interpreter."""
import subprocess
from types import SimpleNamespace

import pytest

from tools import run_remote_backend_tests as runner


@pytest.fixture
def project(tmp_path, monkeypatch):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    monkeypatch.setattr(runner, "ROOT", tmp_path)
    for key in ("SSH_PASSWORD", "SSH_HOST", "ANIPLAYER_SERVER", "SSH_USER", "ANIPLAYER_REMOTE_TEST_PYTHON"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("SSH_HOST", "host.test")
    monkeypatch.setenv("SSH_USER", "worker")
    monkeypatch.setenv("SSH_PASSWORD", "local-fixture-no-secret")
    return tmp_path


def parse(*args):
    return runner.parser().parse_args(args)


def test_checked_selection_scoped_to_repository_host_and_account(project, monkeypatch):
    seen = []
    client = SimpleNamespace(close=lambda: seen.append("closed"))
    monkeypatch.setattr(runner, "connect", lambda _: client)
    monkeypatch.setattr(runner, "read_command", lambda _, cmd: (0, "3.12.16\n"))
    interpreter = "/test space/venv/bin/python"
    checked = parse("--remote-python", interpreter, "check", "--remember")
    assert checked.handler(checked) == 0
    assert seen == ["closed"]
    assert runner.selected_python(parse("submit")) == interpreter
    for opt in (("--user", "another"), ("--host", "another.test")):
        assert runner.selected_python(parse(*opt, "submit")) != interpreter
    monkeypatch.setenv("ANIPLAYER_REMOTE_TEST_PYTHON", "/env/python")
    assert runner.selected_python(parse("submit")) == "/env/python"
    assert runner.selected_python(parse("--remote-python", "/cli/python", "submit")) == "/cli/python"
    assert "local-fixture-no-secret" not in (project / ".git/config").read_text()


@pytest.mark.parametrize("operation", ["submit", "check"])
@pytest.mark.parametrize("failure", [(127, "private host message"), (0, "not a version"), (0, "3.10.14")])
def test_unready_target_never_packs_uploads_or_remembers(project, monkeypatch, operation, failure, capsys):
    seen = []
    monkeypatch.setattr(runner, "connect", lambda _: SimpleNamespace(close=lambda: seen.append("closed")))
    monkeypatch.setattr(runner, "read_command", lambda *_: failure)
    monkeypatch.setattr(runner, "build_archive", lambda *_: pytest.fail("archive started before validation"))
    args = parse("--remote-python", "/bad/python", operation, *(["--remember"] if operation == "check" else []))
    with pytest.raises(SystemExit, match="ANIPLAYER_REMOTE_TEST_PYTHON") as exc:
        args.handler(args)
    assert "private host message" not in str(exc.value) + capsys.readouterr().out
    assert seen == ["closed"]
    assert "/bad/python" not in (project / ".git/config").read_text()


def test_status_never_requires_the_interpreter_after_job_exit(project, monkeypatch):
    monkeypatch.setenv("ANIPLAYER_REMOTE_TEST_PYTHON", "/no-longer-here")
    monkeypatch.setattr(runner, "connect", lambda _: SimpleNamespace(close=lambda: None))
    calls = []

    def run(_, command):
        calls.append(command)
        return 0, "STATE=complete\n0\nLOG\n"

    monkeypatch.setattr(runner, "read_command", run)
    args = parse("status", "a" * 32)
    assert args.handler(args) == 0
    assert len(calls) == 1 and "/no-longer-here" not in calls[0]


@pytest.mark.parametrize("key", ["SSH_HOST", "SSH_USER"])
def test_session_cannot_send_credentials_to_an_implicit_default(project, monkeypatch, key):
    monkeypatch.delenv(key)
    with pytest.raises(SystemExit, match=key):
        runner.connect(parse("submit"))


def test_real_probe_is_isolated_and_keeps_the_path_one_argument(project, monkeypatch):
    import shlex
    import sys

    link = project / "python with spaces"
    link.symlink_to(sys.executable)
    observed = []

    def local_probe(_, command):
        parts = shlex.split(command)
        observed.append(parts)
        result = subprocess.run(parts, capture_output=True, text=True, check=False)
        return result.returncode, result.stdout

    monkeypatch.setattr(runner, "read_command", local_probe)
    runner.check_python(object(), str(link), legacy_only=True)
    assert observed[0][0] == str(link) and "-I" in observed[0]


@pytest.mark.parametrize("path", [None, "python", "relative/path"])
def test_remember_requires_an_explicit_absolute_path_before_connecting(project, monkeypatch, path):
    monkeypatch.setattr(runner, "connect", lambda *_: pytest.fail("connection attempted"))
    args = parse(*(["--remote-python", path] if path else []), "check", "--remember")
    with pytest.raises(SystemExit, match="absolute"):
        args.handler(args)


def test_probe_does_not_import_pytest_for_legacy_only(project, monkeypatch):
    commands = []

    def capture(_, command):
        commands.append(command)
        return 0, "3.12.0"

    monkeypatch.setattr(runner, "read_command", capture)
    runner.check_python(object(), "/remote/python")
    runner.check_python(object(), "/remote/python", legacy_only=True)
    assert "import pytest" in commands[0]
    assert "import pytest" not in commands[1]
