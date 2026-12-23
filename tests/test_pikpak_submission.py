"""A submit retry is an offload and needs a current, eligible qB row too."""
import json
from dataclasses import replace
from urllib.parse import parse_qs, urlsplit

import pytest
from ab_monitor.rules.sources import magnet_from_source
from ab_monitor.services.pikpak import FAILED_RETRY_SECONDS
from test_pikpak import HASH_A, HASH_B, NOW, http_error, refresh_response, service, torrent

ACTIVE = torrent(HASH_A, "stalledDL", last_activity=1)
CONFIG = {"pikpak_enabled": True, "pikpak_refresh_token": "R"}


def interrupted(*, rolling=True):
    app, qb, _, _, client = service(
        services={**CONFIG, "pikpak_rolling_enabled": rolling}, torrents=[ACTIVE],
        responses=[refresh_response(), http_error(507, {}), {"task": {"id": "new"}}],
    )
    first = app.run_offload_cycle()
    assert first["errors"] == 1 and first["submitted_now"] == 0
    row = app._load_state()["items"][HASH_A]
    assert row["phase"] == "error" and row["error_code"] == "storage_full"
    assert len(client.requests) == 2
    return app, qb, client


@pytest.mark.parametrize("rolling", [True, False])
@pytest.mark.parametrize("change", [
    None, {"state": "pausedDL"}, {"state": "stoppedDL"}, {"state": "uploading"},
    {"progress": 1.0}, {"dlspeed": 15000}, {"last_activity": NOW - 30},
])
def test_transient_retry_waits_for_a_still_stalled_download(change, rolling):
    app, qb, client = interrupted(rolling=rolling)
    qb.items = [] if change is None else [{**ACTIVE, **change}]
    assert app.run_offload_cycle()["submitted_now"] == 0
    assert len(client.requests) == 2
    report = app.rescue_tasks()
    assert not report["items"]
    fail = report["failures"][0]["failure"]
    assert fail["code"] == "storage_full" and fail["retry"] == "conditional"
    assert app._load_state()["items"][HASH_A]["attempts"] == 1
    qb.items = [ACTIVE]
    assert app.run_offload_cycle()["submitted_now"] == 0
    app.clock = lambda: NOW + FAILED_RETRY_SECONDS + 1
    client.responses.insert(0, refresh_response())  # prior one-hour token expired
    assert app.run_offload_cycle()["submitted_now"] == 1
    assert app._load_state()["items"][HASH_A]["attempts"] == 1


@pytest.mark.parametrize("invalid", [
    RuntimeError("offline"), [{"hash": ""}], [{"hash": "bad"}],
    [ACTIVE, {**ACTIVE, "hash": HASH_A.upper()}], [ACTIVE, {**ACTIVE, "state": "stoppedDL"}],
])
def test_invalid_or_unavailable_inventory_does_not_resubmit_or_spend_retry(invalid):
    app, qb, client = interrupted()
    qb.items = invalid
    result = app.run_offload_cycle()
    assert result["submitted_now"] == 0 and result["status"] == "qb_unavailable"
    assert len(client.requests) == 2
    row = app._load_state()["items"][HASH_A]
    assert row["attempts"] == 1 and row["phase"] == "error"
    qb.items = [{**ACTIVE, "name": "new name", "state": "metaDL"}]
    assert app.run_offload_cycle()["submitted_now"] == 1
    submitted = json.loads(client.requests[-1].data)
    assert submitted["name"] == "new name"
    assert parse_qs(urlsplit(submitted["url"]["url"]).query)["dn"] == ["new name"]
    assert app._load_state()["items"][HASH_A]["attempts"] == 2


@pytest.mark.parametrize("change", [
    {"progress": "NaN"}, {"progress": -0.2}, {"progress": False},
    {"dlspeed": None}, {"dlspeed": "unknown"}, {"dlspeed": -1}, {"dlspeed": float("nan")},
    {"last_activity": "invalid", "added_on": 1}, {"last_activity": float("nan"), "added_on": 1},
    {"last_activity": 0, "added_on": float("nan")},
])
def test_unknown_activity_is_not_evidence_of_stall(change):
    app, _, _, _, client = service(services=CONFIG, torrents=[{**ACTIVE, **change}],
                                  responses=[refresh_response(), {"task": {"id": "unexpected"}}])
    assert app.run_offload_cycle()["submitted_now"] == 0
    assert not client.requests


def test_missing_current_magnet_never_falls_back_to_previous_link():
    app, _, client = interrupted()
    original = app.capabilities
    for stale in (None, f"magnet:?xt=urn:btih:{HASH_B}"):
        app.capabilities = replace(original, magnet=lambda *_, link=stale: link)
        assert app.run_offload_cycle()["submitted_now"] == 0
    assert len(client.requests) == 2
    app.capabilities = original
    assert app.run_offload_cycle()["submitted_now"] == 1


def test_first_attempts_keep_priority_and_full_drive_stops_retry_for_the_cycle():
    app, qb, client = interrupted()
    qb.items = [ACTIVE, torrent(HASH_B, "metaDL", last_activity=2)]
    client.responses.insert(0, http_error(507, {}))
    assert app.run_offload_cycle()["submitted_now"] == 0
    assert len(client.requests) == 3
    rows = app._load_state()["items"]
    assert rows[HASH_A]["attempts"] == rows[HASH_B]["attempts"] == 1
    assert HASH_B in json.loads(client.requests[-1].data)["url"]["url"]


@pytest.mark.parametrize("key", [HASH_A, "d" * 64])
def test_current_inventory_uses_matching_topic_for_both_torrent_formats(key):
    app, _, _, _, client = service(
        services=CONFIG, torrents=[torrent(key.upper(), "metaDL", added_on=2)],
        responses=[refresh_response(), {"task": {"id": "ok"}}],
    )
    app.capabilities = replace(app.capabilities, magnet=magnet_from_source)
    assert app.run_offload_cycle()["submitted_now"] == 1
    magnet = json.loads(client.requests[-1].data)["url"]["url"]
    prefix = "urn:btih:" if len(key) == 40 else "urn:btmh:1220"
    assert parse_qs(urlsplit(magnet).query)["xt"] == [prefix + key]


def test_ambiguous_inventory_only_holds_disputed_hash_and_preserves_history():
    app, qb, client = interrupted()
    qb.items = [ACTIVE, {**ACTIVE, "state": "stoppedDL"}, torrent(HASH_B, "metaDL", last_activity=1)]
    result = app.run_offload_cycle()
    assert result["submitted_now"] == 1
    assert HASH_B in json.loads(client.requests[-1].data)["url"]["url"]
    row = app._load_state()["items"][HASH_A]
    assert row["phase"] == "error" and row["attempts"] == 1


@pytest.mark.parametrize("update", [
    {"pikpak_enabled": False},
    {"pikpak_rolling_enabled": False, "pikpak_rolling_epoch": "rotated"},
    {"pikpak_account_epoch": "new", "pikpak_refresh_token": "another"},
    {"pikpak_stalled_hours": 360},
])
@pytest.mark.parametrize("when", ["inventory", "token"])
def test_settings_changes_during_selection_or_authentication_defer_submission(update, when):
    app, qb, _, settings, client = service(
        services=CONFIG, torrents=[ACTIVE],
        responses=[refresh_response(), {"task": {"id": "unexpected"}}],
    )
    original = app.capabilities.open_response

    def read():
        if when == "inventory":
            settings.patch_services(update)
        return qb.torrents()

    def request(req, timeout):
        if when == "token":
            settings.patch_services(update)
        return original(req, timeout)

    app.capabilities = replace(app.capabilities, torrents=read, open_response=request)
    assert app.run_offload_cycle()["submitted_now"] == 0
    assert not any(req.full_url.endswith("/files") for req in client.requests)
    assert not app._load_state()["items"]
