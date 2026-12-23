"""Setup must wait for its specific scan, not an empty active-job list."""
from unittest.mock import patch

import pytest

from tools.weaknet_local_env import wait_for_scan


def test_setup_waits_through_missing_and_running_job() -> None:
    responses = [
        (200, {"jobs": []}),
        (200, {"jobs": [{"id": "scan", "status": "running"}]}),
        (200, {"jobs": [{"id": "scan", "status": "succeeded"}]}),
    ]
    with patch("tools.weaknet_local_env.http", side_effect=responses) as request, patch("tools.weaknet_local_env.time.sleep") as sleep:
        wait_for_scan("fixture-cookie", "scan")
    assert request.call_count == 3
    assert sleep.call_count == 2


def test_setup_does_not_accept_a_failed_scan() -> None:
    with patch("tools.weaknet_local_env.http", return_value=(200, {"jobs": [{"id": "scan", "status": "failed"}]})), pytest.raises(RuntimeError, match="scan failed"):
        wait_for_scan("fixture-cookie", "scan")


def test_setup_missing_scan_eventually_times_out() -> None:
    with patch("tools.weaknet_local_env.http", return_value=(200, {"jobs": []})), patch("tools.weaknet_local_env.time.monotonic", side_effect=[0, 1, 91]), patch("tools.weaknet_local_env.time.sleep"), pytest.raises(RuntimeError, match="did not succeed"):
        wait_for_scan("fixture-cookie", "scan")


def test_distinct_guest_session_uses_the_password_it_was_created_with(monkeypatch):
    from tools import weaknet_local_env as setup

    monkeypatch.delenv("ANIPLAYER_WEAKNET_GUEST_PASSWORD", raising=False)
    responses = [
        (200, {"ok": True, "set_cookie": "ab_monitor_session=first; Path=/"}),
        (200, {"ok": True}), (200, {"ok": True, "set_cookie": "ab_monitor_session=second; HttpOnly"}),
    ]
    with patch.object(setup, "http", side_effect=responses) as request:
        assert setup.bootstrap_accounts() == ("first", "second")
        creation, login = request.call_args_list[1:]
        assert creation.args[2]["username"] == login.args[2]["username"]
        assert creation.args[2]["password"] == login.args[2]["password"]


@pytest.mark.parametrize("response", [
    (403, {"set_cookie": "ab_monitor_session=denied"}),
    (200, {"set_cookie": "other=value"}), (200, {"set_cookie": "ab_monitor_session=first"}),
])
def test_missing_or_reused_guest_session_blocks_acceptance(response):
    from tools import weaknet_local_env as setup

    with patch.object(setup, "http", side_effect=[
        (200, {"set_cookie": "ab_monitor_session=first"}), (200, {"ok": True}), response,
    ]), pytest.raises(RuntimeError, match="separate session"):
        setup.bootstrap_accounts()


def test_setup_cannot_stop_an_existing_runtime_or_overwrite_a_session(tmp_path, monkeypatch):
    from tools import weaknet_local_env as setup

    monkeypatch.setattr(setup, "WORK", tmp_path)
    monkeypatch.setattr(setup, "PID_FILE", tmp_path / "server.pid")
    setup.PID_FILE.write_text("owned elsewhere")
    with patch.object(setup, "stop") as stop, pytest.raises(RuntimeError, match="owned process"):
        setup.setup()
    stop.assert_not_called()
    setup._write_session({"synthetic": True})
    session = tmp_path / "session.json"
    assert session.stat().st_mode & 0o077 == 0
    with pytest.raises(FileExistsError):
        setup._write_session({"replacement": True})
    assert "replacement" not in session.read_text()


def test_setup_checks_real_playable_episodes_after_successful_scan():
    from tools import weaknet_local_env as setup

    assert not setup.ENV["AB_MONITOR_QB_URL"]
    with patch.object(setup, "http", side_effect=[
        (200, {"items": []}), (200, {"items": [{"playable": False}]}),
        (200, {"items": [{"playable": False}, {"playable": True, "kind": "sp"}]}),
    ]):
        for _ in range(2):
            with pytest.raises(RuntimeError, match="no playable episode"):
                setup.verify_playable_catalog([{"id": 3}], "session")
        setup.verify_playable_catalog([{"id": 7}], "session")
