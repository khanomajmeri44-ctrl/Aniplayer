"""Proxy-core installer: verified GitHub download, digest gate, manual record."""
from __future__ import annotations

import gzip
import hashlib
import json
import stat
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from ab_monitor.proxy_core.installer import (
    DEFAULT_CORE_VERSION,
    ProxyCoreInstallError,
    _platform_asset,
    binary_path,
    install_core,
    probe_version,
    record_manual_binary,
    verify_binary,
)


class FakeResponse:
    def __init__(self, payload: bytes) -> None:
        self.payload = payload

    def read(self, amount: int | None = None) -> bytes:
        if amount is None:
            amount = len(self.payload)
        chunk, self.payload = self.payload[:amount], self.payload[amount:]
        return chunk

    def close(self) -> None:
        return None


class FakeOpener:
    def __init__(self, mapping: dict[str, bytes]) -> None:
        self.mapping = mapping
        self.calls: list[str] = []

    def open(self, request: object, data: bytes | None = None, timeout: float = 60) -> FakeResponse:

        url = str(getattr(request, "full_url", request))
        self.calls.append(url)
        key = url.split("?")[0]
        if key not in self.mapping:
            raise OSError("no route")
        return FakeResponse(self.mapping[key])


def _stub_payload() -> bytes:
    script = f"#!{sys.executable}\nprint('Mihomo Meta {DEFAULT_CORE_VERSION} linux amd64')\n"
    return script.encode()


def _metadata(blob: bytes, *, digest: str | None = None, name: str | None = None) -> bytes:
    resolved = f"sha256:{hashlib.sha256(blob).hexdigest()}" if digest is None else digest
    asset = {
        "name": name or _platform_asset(DEFAULT_CORE_VERSION),
        "digest": resolved,
        "size": len(blob),
        "browser_download_url": "https://github.com/MetaCubeX/mihomo/releases/download/x/blob.gz",
    }
    return json.dumps({"assets": [asset]}).encode()


def _store() -> SimpleNamespace:
    holder = SimpleNamespace(services={})
    holder.private_payload = lambda: {"services": dict(holder.services)}
    holder.patch_services = lambda values: setattr(holder, "services", {**holder.services, **values})
    return holder


def _gz(payload: bytes) -> bytes:
    return gzip.compress(payload)


def test_install_verifies_digest_and_records(tmp_path: Path) -> None:
    payload = _stub_payload()
    blob = _gz(payload)
    opener = FakeOpener({
        "https://api.github.com/repos/MetaCubeX/mihomo/releases/tags/" + DEFAULT_CORE_VERSION: _metadata(blob),
        "https://github.com/MetaCubeX/mihomo/releases/download/x/blob.gz": blob,
    })
    store = _store()
    result = install_core(store, None, target_dir=tmp_path, version=DEFAULT_CORE_VERSION, opener=opener)
    assert result["version"] == DEFAULT_CORE_VERSION
    binary = binary_path(tmp_path)
    assert binary.exists()
    assert stat.S_IMODE(binary.stat().st_mode) & 0o700 == 0o700
    assert store.services["proxy_core_binary_sha256"] == hashlib.sha256(payload).hexdigest()
    assert store.services["proxy_core_binary_version"] == DEFAULT_CORE_VERSION
    assert result["sha256"] == hashlib.sha256(payload).hexdigest()
    assert verify_binary(binary, store.services["proxy_core_binary_sha256"])[0] is True


def test_install_rejects_digest_mismatch(tmp_path: Path) -> None:
    blob = _gz(_stub_payload())
    wrong = "sha256:" + "0" * 64
    opener = FakeOpener({
        "https://api.github.com/repos/MetaCubeX/mihomo/releases/tags/" + DEFAULT_CORE_VERSION: _metadata(blob, digest=wrong),
        "https://github.com/MetaCubeX/mihomo/releases/download/x/blob.gz": blob,
    })
    with pytest.raises(ProxyCoreInstallError, match="校验值不一致"):
        install_core(_store(), None, target_dir=tmp_path, version=DEFAULT_CORE_VERSION, opener=opener)
    assert not binary_path(tmp_path).exists()


def test_install_rejects_missing_digest_and_bad_version(tmp_path: Path) -> None:
    blob = _gz(_stub_payload())
    opener = FakeOpener({
        "https://api.github.com/repos/MetaCubeX/mihomo/releases/tags/" + DEFAULT_CORE_VERSION: _metadata(blob, digest=""),
    })
    with pytest.raises(ProxyCoreInstallError, match="校验值"):
        install_core(_store(), None, target_dir=tmp_path, version=DEFAULT_CORE_VERSION, opener=opener)
    offline = FakeOpener({})
    with pytest.raises(ProxyCoreInstallError, match="版本号"):
        install_core(_store(), None, target_dir=tmp_path, version="latest", opener=offline)
    assert offline.calls == []


def test_non_github_download_rejected_before_transfer(tmp_path: Path) -> None:
    payload = _stub_payload()
    blob = _gz(payload)
    metadata = json.dumps({"assets": [{
        "name": _platform_asset(DEFAULT_CORE_VERSION),
        "digest": f"sha256:{hashlib.sha256(blob).hexdigest()}",
        "size": len(blob),
        "browser_download_url": "http://evil.example/blob.gz",
    }]}).encode()
    opener = FakeOpener({
        "https://api.github.com/repos/MetaCubeX/mihomo/releases/tags/" + DEFAULT_CORE_VERSION: metadata,
    })
    with pytest.raises(ProxyCoreInstallError, match="官方"):
        install_core(_store(), None, target_dir=tmp_path, version=DEFAULT_CORE_VERSION, opener=opener)


def test_probe_environment_excludes_application_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    class Finished:
        stdout = f"Mihomo Meta {DEFAULT_CORE_VERSION} linux amd64"
        stderr = ""

    def fake_run(*args: object, **kwargs: object) -> Finished:
        captured.update(kwargs)
        return Finished()

    monkeypatch.setenv("ANIPLAYER_SECRET", "synthetic-secret")
    monkeypatch.setattr("ab_monitor.proxy_core.installer.subprocess.run", fake_run)
    assert probe_version(Path("mihomo")) == DEFAULT_CORE_VERSION
    env = captured["env"]
    assert isinstance(env, dict)
    assert "ANIPLAYER_SECRET" not in env


def test_record_manual_binary_pins_fingerprint(tmp_path: Path) -> None:
    binary = binary_path(tmp_path)
    binary.write_text(_stub_payload().decode(), encoding="utf-8")
    binary.chmod(0o700)
    store = _store()
    result = record_manual_binary(store, None, tmp_path)
    assert result["version"] == DEFAULT_CORE_VERSION
    matches, actual = verify_binary(binary, store.services["proxy_core_binary_sha256"])
    assert matches and actual == result["sha256"]
    binary.write_text(_stub_payload().decode() + "# tampered\n", encoding="utf-8")
    assert verify_binary(binary, store.services["proxy_core_binary_sha256"])[0] is False
