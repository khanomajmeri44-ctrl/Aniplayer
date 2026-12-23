"""Smoke the local Android acceptance harness without starting services or using media."""
import json

import pytest

from tools import android_player_e2e_env as env


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    for field in ("OWNER", "ROOT", "PID_FILE", "CRED_FILE", "WORK"):
        monkeypatch.setattr(env, field, tmp_path / getattr(env, field).relative_to(env.WORK))
    monkeypatch.setattr(env, "ensure_media", lambda: [tmp_path / "sample.mkv"])
    return tmp_path


def test_new_environment_writes_owner_and_settings_before_boot(sandbox, monkeypatch):
    def boot():
        assert json.loads(env.OWNER.read_text())["root"] == str(sandbox)
        assert json.loads((env.ROOT / "app-settings.json").read_text())["danmaku"]
        raise RuntimeError("boot reached")

    monkeypatch.setattr(env, "boot", boot)
    with pytest.raises(RuntimeError, match="boot reached"):
        env.setup()
    owner = env.OWNER.read_bytes()
    with pytest.raises(RuntimeError, match="already contains state"):
        env.setup()
    assert env.OWNER.read_bytes() == owner


@pytest.mark.parametrize(("code", "expected"), [(200, 0), (401, 1), (503, 1)])
def test_healthy_process_does_not_mask_catalog_failure(sandbox, monkeypatch, code, expected):
    env.PID_FILE.touch()
    env.CRED_FILE.write_text(json.dumps({"cookie": "fixture"}))
    monkeypatch.setattr(env, "wait_health", lambda _: True)
    monkeypatch.setattr(env, "http", lambda *args: (code, {"items": []}))
    assert env.status() == expected
