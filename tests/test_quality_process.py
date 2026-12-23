"""Actual process groups, bounded logs and cooperative analysis cancellation."""

import os
import sys
import threading
import time

import pytest
from ab_monitor.capabilities.external import ContextExternalExecution
from ab_monitor.playback.quality_process import QualityAnalysisBusy, QualityProcessRunner
from process_test_support import process_stopped


def wait_for(path):
    deadline = time.monotonic() + 3
    while not path.is_file() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert path.is_file(), "Owned child did not reach its controlled ready point"
    return int(path.read_text())


class Cancelable:
    def __init__(self):
        self.cancel = threading.Event()

    def checkpoint(self):
        if self.cancel.is_set():
            raise InterruptedError("lease lost")

    def wait(self, seconds):
        self.cancel.wait(seconds)
        self.checkpoint()

    def commit(self, callback):
        self.checkpoint()
        callback()


def launch(runner, command, cwd, execution):
    results, errors = [], []

    def run():
        try:
            results.append(runner.run(command, cwd=cwd, execution=execution, timeout=10))
        except BaseException as error:
            errors.append(error)

    thread = threading.Thread(target=run)
    thread.start()
    return thread, results, errors


def waiting_command(path, *, descendant=False):
    child = (
        (
            "p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(30)']);"
            "pathlib.Path('child.pid').write_text(str(p.pid));"
        )
        if descendant
        else ""
    )
    code = (
        "import os,pathlib,subprocess,sys,time;"
        + child
        + f"pathlib.Path({str(path)!r}).write_text(str(os.getpid()));time.sleep(30)"
    )
    return [sys.executable, "-c", code]


def test_real_output_and_nonzero_stderr_are_retained_without_success_fabrication(tmp_path):
    runner = QualityProcessRunner()
    value = runner.run(
        [sys.executable, "-c", "import sys;print('measured');print('diagnostic',file=sys.stderr);sys.exit(7)"],
        cwd=tmp_path,
        execution=ContextExternalExecution(),
        timeout=2,
    )
    assert value.returncode == 7 and value.stdout == b"measured\n" and value.stderr == b"diagnostic\n"
    assert runner.close(time.monotonic() + 1)


def test_actual_lease_loss_terminates_owned_parent_and_descendant(tmp_path):
    runner, execution = QualityProcessRunner(), Cancelable()
    thread, results, errors = launch(
        runner, waiting_command(tmp_path / "parent.pid", descendant=True), tmp_path, execution
    )
    parent, child = wait_for(tmp_path / "parent.pid"), wait_for(tmp_path / "child.pid")
    execution.cancel.set()
    thread.join(3)
    assert not thread.is_alive() and not results and isinstance(errors[0], InterruptedError)
    assert "lease lost" in str(errors[0])
    assert process_stopped(parent) and process_stopped(child)


def test_process_timeout_reaps_ownership_then_later_measurement_can_run(tmp_path):
    runner = QualityProcessRunner()
    with pytest.raises(TimeoutError):
        runner.run(
            waiting_command(tmp_path / "parent.pid"), cwd=tmp_path, execution=ContextExternalExecution(), timeout=0.2
        )
    assert process_stopped(wait_for(tmp_path / "parent.pid"))
    value = runner.run(
        [sys.executable, "-c", "print('next')"], cwd=tmp_path, execution=ContextExternalExecution(), timeout=2
    )
    assert value.returncode == 0 and value.stdout == b"next\n"


def test_shutdown_stops_real_child_and_fences_new_admission(tmp_path):
    runner, execution = QualityProcessRunner(), Cancelable()
    thread, results, errors = launch(runner, waiting_command(tmp_path / "parent.pid"), tmp_path, execution)
    parent = wait_for(tmp_path / "parent.pid")
    assert runner.close(time.monotonic() + 2)
    thread.join(2)
    assert not thread.is_alive() and not results and isinstance(errors[0], InterruptedError)
    assert process_stopped(parent)
    with pytest.raises(InterruptedError):
        runner.run([sys.executable, "-c", "pass"], cwd=tmp_path, execution=execution, timeout=2)


def test_single_admission_does_not_start_duplicate_measurements(tmp_path):
    runner, execution = QualityProcessRunner(), Cancelable()
    thread, _, errors = launch(runner, waiting_command(tmp_path / "parent.pid"), tmp_path, execution)
    wait_for(tmp_path / "parent.pid")
    try:
        with pytest.raises(QualityAnalysisBusy):
            runner.run(
                [sys.executable, "-c", "from pathlib import Path;Path('duplicate').touch()"],
                cwd=tmp_path,
                execution=execution,
                timeout=2,
            )
        assert not (tmp_path / "duplicate").exists()
    finally:
        execution.cancel.set()
        thread.join(3)
    assert not thread.is_alive() and isinstance(errors[0], InterruptedError)


@pytest.mark.parametrize("stream", ["stdout", "stderr"])
def test_excess_output_is_bounded_and_not_treated_as_valid_score(tmp_path, stream):
    runner = QualityProcessRunner(output_limit=4096)
    with pytest.raises(ValueError, match="output"):
        runner.run(
            [sys.executable, "-c", f"import sys;sys.{stream}.write('x'*200000)"],
            cwd=tmp_path,
            execution=ContextExternalExecution(),
            timeout=2,
        )
    assert runner.close(time.monotonic() + 1)


def test_parent_exit_cannot_leave_descendant_holding_output_pipes(tmp_path):
    runner = QualityProcessRunner()
    code = (
        "import pathlib,subprocess,sys;p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(30)']);"
        "pathlib.Path('child.pid').write_text(str(p.pid));print('done',flush=True)"
    )
    value = runner.run([sys.executable, "-c", code], cwd=tmp_path, execution=ContextExternalExecution(), timeout=2)
    assert value.returncode == 0 and value.stdout == b"done\n"
    assert process_stopped(wait_for(tmp_path / "child.pid"))


def test_canceled_before_admission_never_spawns_or_creates_output(tmp_path):
    runner, execution = QualityProcessRunner(), Cancelable()
    execution.cancel.set()
    with pytest.raises(InterruptedError):
        runner.run(
            [sys.executable, "-c", "from pathlib import Path;Path('late').touch()"],
            cwd=tmp_path,
            execution=execution,
            timeout=2,
        )
    assert not (tmp_path / "late").exists()
    assert runner.close(time.monotonic() + 1)


def test_failed_signal_keeps_admission_until_actual_native_exit(tmp_path, monkeypatch):
    runner, execution = QualityProcessRunner(), Cancelable()
    denied = threading.Event()

    def cannot_signal(*args):
        denied.set()
        raise PermissionError("controlled native signal refusal")

    monkeypatch.setattr(QualityProcessRunner, "_signal", staticmethod(cannot_signal))
    command = waiting_command(tmp_path / "parent.pid")
    command[-1] = command[-1].replace("time.sleep(30)", "time.sleep(0.5)")
    thread, _, errors = launch(runner, command, tmp_path, execution)
    parent = wait_for(tmp_path / "parent.pid")
    execution.cancel.set()
    assert denied.wait(1)
    try:
        assert not process_stopped(parent)
        with pytest.raises(QualityAnalysisBusy):
            runner.run([sys.executable, "-c", "pass"], cwd=tmp_path, execution=ContextExternalExecution(), timeout=2)
        assert not runner.close(time.monotonic() + 0.02)
    finally:
        thread.join(2)
        if not process_stopped(parent):
            os.kill(parent, 9)
            thread.join(2)
    assert not thread.is_alive() and isinstance(errors[0], InterruptedError)
    assert runner.close(time.monotonic() + 1)


def test_group_signals_never_use_a_reaped_leader_identity(tmp_path, monkeypatch):
    runner = QualityProcessRunner()
    original = QualityProcessRunner._signal
    states = []
    def observe(process, kind):
        states.append(process.returncode)
        original(process, kind)
    monkeypatch.setattr(QualityProcessRunner, '_signal', staticmethod(observe))
    result = runner.run([sys.executable, '-c', "print('actual exit')"], cwd=tmp_path,
                        execution=ContextExternalExecution(), timeout=2)
    assert result.returncode == 0
    assert states and all(code is None for code in states), 'group leader was reaped before signals finished'
