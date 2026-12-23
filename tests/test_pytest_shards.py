"""Shard evidence needs a complete report and a clean process exit."""
import pytest

from tools import run_pytest_shards as runner


@pytest.mark.parametrize(("summary", "success"), [
    ("9 passed in 0.31s", True),
    ("32 passed, 1 skipped, 2 xfailed, 1 warning in 1.00s", True),
    ("2 passed, 1 deselected in 131.41s (0:02:11)", True),
    ("2 skipped in 1.00s", True),
    ("1 skipped, 2 xfailed, 1 xpassed in 0.07s", True),
    ("1 warning in 0.05s", False),
    ("3 deselected in 0.06s", False),
    ("0 passed in 0.05s", False),
    ("2 passed, 3 passed in 0.1s", False),
    ("1 skipped, 1 error in 0.1s", False),
    ("2 failed, 1 passed in 12.33s", False),
    ("3 passed, 1 error in 0.95s", False),
    ("1 passed in 0.2s\nUnhandled exception in worker thread", False),
    ("assert '3 passed in 0.10s' in report", False),
    ("[captured] 1 passed, 1 skipped", False),
    ("3 passed in ", False),
    ("1 passed in 0.07s\n. [ 80%]", False),
])
def test_only_terminal_clean_report_counts(tmp_path, summary, success):
    log = tmp_path / "pytest.log"
    log.write_text("..F  [100%]\n" + summary + "\n", encoding="utf-8")
    assert runner._log_completed_successfully(log) is success


def test_no_clean_report_from_missing_or_incomplete_log(tmp_path):
    log = tmp_path / "missing.log"
    assert not runner._log_completed_successfully(log)
    log.write_text(". [100%]\n", encoding="utf-8")
    assert not runner._log_completed_successfully(log)


@pytest.fixture
def isolated_shard(tmp_path, monkeypatch):
    """Run a single, disposable module with the real pytest process."""
    monkeypatch.setattr(runner, "ROOT", tmp_path)
    monkeypatch.setattr(runner, "RESULTS", tmp_path / "results")
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    source = tmp_path / "tests" / "test_example.py"
    source.parent.mkdir()
    return source


@pytest.mark.parametrize(("program", "expected"), [
    ("import atexit, time\ndef test_ok():\n    atexit.register(time.sleep, 30)", "1 passed"),
    ("import os\ndef test_early_exit():\n    os._exit(0)", "report"),
    ("import atexit, os\ndef test_late_failure():\n    atexit.register(os._exit, 7)", "1 passed"),
    ("def test_failed():\n    assert False", "failed"),
])
def test_process_and_report_must_both_succeed(isolated_shard, capsys, program, expected):
    isolated_shard.write_text(program + "\n", encoding="utf-8")
    assert not runner.run_module(isolated_shard, timeout=12, completion_grace=1)
    output = capsys.readouterr().out
    assert "[FAIL]" in output and "[PASS]" not in output
    assert expected in (runner.RESULTS / "test_example.log").read_text(encoding="utf-8")


@pytest.mark.parametrize(("program", "label", "counts"), [
    ("def test_ok(): pass", "PASS", "1 passed, 0 skipped"),
    ("import pytest\ndef test_xfail(): pytest.xfail()", "XFAIL", "1 xfailed, 0 xpassed"),
    ("import pytest\n@pytest.mark.xfail\ndef test_xpass(): pass", "XPASS", "0 xfailed, 1 xpassed"),
    ("import pytest\ndef test_hw(): pytest.skip('device')", "SKIP", "0 passed, 1 skipped"),
    ("import pytest\ndef test_ok(): pass\ndef test_hw(): pytest.skip('device')", "PASS", "1 passed, 1 skipped"),
])
def test_shard_totals_keep_optional_hardware_visible(isolated_shard, monkeypatch, capsys, program, label, counts):
    isolated_shard.write_text(program + "\n", encoding="utf-8")
    monkeypatch.setattr(runner.sys, "argv", ["runner", "--pattern", isolated_shard.name])
    assert runner.main() == 0
    output = capsys.readouterr().out
    assert f"[{label}] {isolated_shard.name}" in output
    assert counts in output and "1 module(s)" in output
    if label != "PASS":
        assert "[PASS]" not in output


def test_report_must_fit_wholly_in_tail(tmp_path):
    log = tmp_path / "pytest.log"
    summary = "2 passed in 0.10s"
    log.write_text("not a report" + summary.ljust(8192), encoding="utf-8")
    assert not runner._log_completed_successfully(log)
    log.write_text("noisy-output" * 4096 + "\n" + summary, encoding="utf-8")
    assert runner._terminal_counts(log) == {"passed": 2}
