from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any

from ab_monitor.config import AppConfig
from ab_monitor.main import create_app
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]


def config_for(root: Path, dist: Path) -> AppConfig:
    return AppConfig(
        app_releases_dir=root / "app-releases",
        root_dir=root,
        legacy_module=ROOT / "ab_bangumi_monitor.py",
        state_db=root / "state.db",
        frontend_dist=dist,
        upload_dir=root / "uploads",
        host="127.0.0.1",
        port=0,
        worker_poll_seconds=0.25,
        worker_concurrency=2,
        public_https=False,
    )


def build_dist(tmp_path: Path) -> Path:
    dist = tmp_path / "frontend-dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "assets" / "index-AbCdEf12.js").write_text("export const bundle = 'original';", encoding="utf-8")
    (dist / "assets" / "index-AbCdEf12.js.br").write_bytes(b"fake-brotli-bytes")
    (dist / "assets" / "index-AbCdEf12.js.gz").write_bytes(b"fake-gzip-bytes")
    return dist


def fetch_raw(client: TestClient, path: str, accept_encoding: str) -> tuple[int, dict[str, str], bytes]:
    # httpx transparently decodes gzip/br bodies; iter_raw returns the bytes the
    # server actually sent so the assertions stay independent of local codecs.
    headers: dict[str, Any] = {}
    body = b""
    status = 0
    with client.stream("GET", path, headers={"Accept-Encoding": accept_encoding}) as response:
        status = response.status_code
        headers = {key.lower(): value for key, value in response.headers.items()}
        body = b"".join(response.iter_raw())
    return status, headers, body


def client_for(tmp_path: Path, dist: Path) -> TestClient:
    config = dataclasses.replace(config_for(tmp_path, dist), frontend_dist=dist)
    return TestClient(create_app(config), base_url="http://testserver")


def test_precompressed_brotli_preferred_for_hashed_assets(tmp_path: Path) -> None:
    dist = build_dist(tmp_path)
    with client_for(tmp_path, dist) as client:
        status, headers, body = fetch_raw(client, "/assets/index-AbCdEf12.js", "gzip, deflate, br")
    assert status == 200
    assert body == b"fake-brotli-bytes"
    assert headers["content-encoding"] == "br"
    assert headers["cache-control"] == "public, max-age=31536000, immutable"
    assert "accept-encoding" in headers.get("vary", "").lower()


def test_precompressed_codec_retains_webassembly_content_type(tmp_path: Path) -> None:
    dist = build_dist(tmp_path)
    (dist / "assets" / "codec-AppHash12.wasm").write_bytes(b"wasm")
    (dist / "assets" / "codec-AppHash12.wasm.br").write_bytes(b"compressed")
    with client_for(tmp_path, dist) as client:
        status, headers, body = fetch_raw(client, "/assets/codec-AppHash12.wasm", "br")
    assert status == 200
    assert body == b"compressed"
    assert headers["content-type"] == "application/wasm"
    assert headers["content-encoding"] == "br"
    assert headers["cache-control"] == "public, max-age=31536000, immutable"


def test_gzip_variant_served_when_brotli_not_accepted(tmp_path: Path) -> None:
    dist = build_dist(tmp_path)
    with client_for(tmp_path, dist) as client:
        status, headers, body = fetch_raw(client, "/assets/index-AbCdEf12.js", "gzip")
    assert status == 200
    assert body == b"fake-gzip-bytes"
    assert headers["content-encoding"] == "gzip"
    assert headers["cache-control"] == "public, max-age=31536000, immutable"


def test_identity_body_when_client_accepts_no_compression(tmp_path: Path) -> None:
    dist = build_dist(tmp_path)
    with client_for(tmp_path, dist) as client:
        status, headers, body = fetch_raw(client, "/assets/index-AbCdEf12.js", "identity")
    assert status == 200
    assert body == b"export const bundle = 'original';"
    assert "content-encoding" not in headers
    assert headers["cache-control"] == "public, max-age=31536000, immutable"


def test_identity_body_when_variants_missing(tmp_path: Path) -> None:
    dist = build_dist(tmp_path)
    (dist / "assets" / "style-Main99.css").write_text("body{}", encoding="utf-8")
    with client_for(tmp_path, dist) as client:
        status, headers, body = fetch_raw(client, "/assets/style-Main99.css", "gzip, br")
    assert status == 200
    assert body == b"body{}"
    assert "content-encoding" not in headers


def test_derived_files_outside_assets_never_precompressed(tmp_path: Path) -> None:
    dist = build_dist(tmp_path)
    (dist / "service-worker.js").write_text("self {}", encoding="utf-8")
    (dist / "service-worker.js.br").write_bytes(b"fake-brotli-bytes")
    with client_for(tmp_path, dist) as client:
        status, headers, body = fetch_raw(client, "/service-worker.js", "gzip, br")
    assert status == 200
    assert body == b"self {}"
    assert "content-encoding" not in headers
    assert "cache-control" not in headers


def test_q_zero_disables_accepted_encoding(tmp_path: Path) -> None:
    dist = build_dist(tmp_path)
    with client_for(tmp_path, dist) as client:
        status, headers, body = fetch_raw(client, "/assets/index-AbCdEf12.js", "br;q=0, gzip")
    assert status == 200
    assert body == b"fake-gzip-bytes"
    assert headers["content-encoding"] == "gzip"


def test_spa_allows_local_codec_workers_without_javascript_eval(tmp_path: Path) -> None:
    dist = build_dist(tmp_path)
    (dist / "index.html").write_text("<html><body>app</body></html>", encoding="utf-8")
    with client_for(tmp_path, dist) as client:
        for path in ("/library", "/watch"):
            response = client.get(path)
            assert response.status_code == 200
            directives = {item.strip().split()[0]: item.strip().split()[1:]
                          for item in response.headers["Content-Security-Policy"].split(";")}
            assert directives["script-src"] == ["'self'", "'wasm-unsafe-eval'"]
            assert directives["worker-src"] == ["'self'", "blob:"]
            assert directives["connect-src"] == ["'self'"]


def test_watch_html_preloads_only_existing_critical_chunks(tmp_path: Path) -> None:
    dist = build_dist(tmp_path)
    (dist / "index.html").write_text("<html><head></head><body>app</body></html>", encoding="utf-8")
    (dist / ".vite").mkdir()
    chunks = ["WatchPage-abc123.js", "player-lite-def456.js", "player-full789.js", "AgentPage-ijk123.js"]
    for chunk in chunks:
        (dist / "assets" / chunk).write_text("export {};", encoding="utf-8")
    manifest = {chunk: {"file": f"assets/{chunk}"} for chunk in chunks}
    manifest["missing"] = {"file": "assets/WatchPage-missing.js"}
    manifest["escape"] = {"file": "../private.js"}
    manifest["external"] = {"file": "https://invalid.example/player-lite.js"}
    manifest["invalid"] = None
    (dist / ".vite" / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    with client_for(tmp_path, dist) as client:
        response = client.get("/watch?bangumi_id=1&episode=4")
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-cache"
        assert response.text.count('rel="modulepreload"') == 2
        for chunk in chunks[:2]:
            assert f'href="/assets/{chunk}"' in response.text
            assert client.get(f"/assets/{chunk}").status_code == 200
        assert "missing" not in response.text
        assert "player-full" not in response.text
        assert "AgentPage" not in response.text
        assert "modulepreload" not in client.get("/library").text
        assert "modulepreload" not in client.get("/").text
        assert client.get("/agent").status_code == 200
        # Replacing/removing a build must never keep old preloads alive.
        (dist / "assets" / chunks[0]).unlink()
        assert client.get("/watch").text.count('rel="modulepreload"') == 1
        (dist / ".vite" / "manifest.json").write_text("broken", encoding="utf-8")
        fallback = client.get("/watch")
        assert fallback.status_code == 200 and "modulepreload" not in fallback.text


def test_static_encoding_preferences_vary_across_clients(tmp_path: Path) -> None:
    dist = build_dist(tmp_path)
    path = "/assets/index-AbCdEf12.js"
    cases = [
        ("br;q=0.000, gzip", "gzip"),
        ("br; q=0.2, gzip; q=0.8", "gzip"),
        ("GZIP;q=0.5, BR;q=0.5", "br"),
        ("notgzip, br;q=0.00", None),
        ("br;q=1.1, gzip;q=invalid", None),
        ("br;q=0, *;q=0.8", "gzip"),
        ("br;q=0.2, gzip;q=0.3, identity;q=1", None),
        ("*;q=0, identity", None),
        ("gzip;q=0, *", "br"),
        ("", None),
    ]
    with client_for(tmp_path, dist) as client:
        for accept, expected in cases:
            status, headers, body = fetch_raw(client, path, accept)
            assert status == 200
            assert headers.get("content-encoding") == expected, accept
            assert "accept-encoding" in headers.get("vary", "").lower()
            suffix = {"br": ".br", "gzip": ".gz", None: ""}[expected]
            assert body == (dist / (path.lstrip("/") + suffix)).read_bytes()
        status, headers, _ = fetch_raw(client, path, "*;q=0")
        assert status == 406
        assert "accept-encoding" in headers.get("vary", "").lower()


def test_large_raw_responses_respect_gzip_refusal(tmp_path: Path) -> None:
    dist = build_dist(tmp_path)
    text = "a" * 8192
    (dist / "index.html").write_text(text)
    with client_for(tmp_path, dist) as client:
        for header in ("gzip;q=0", "gzip;q=0.000", "notgzip", "gzip;q=0.5, identity;q=0.6"):
            status, headers, body = fetch_raw(client, "/library", header)
            assert status == 200
            assert "content-encoding" not in headers, header
            assert body == text.encode()
        assert fetch_raw(client, "/library", "GZIP")[1]["content-encoding"] == "gzip"


def test_catalog_skips_precompressed_cache_when_gzip_is_declined(tmp_path: Path, monkeypatch) -> None:
    import time

    from ab_monitor import main
    from runtime_test_support import graph_for

    dist = build_dist(tmp_path)
    monkeypatch.setattr(main, "_catalog_response_cache", {})
    with client_for(tmp_path, dist) as client:
        assert client.post("/api/auth/setup", json={"username": "owner", "password": "fixture-only"}).status_code == 200
        monitor = graph_for(client.app.state.runtime)
        monitor.catalog_snapshot.status_snapshot = lambda **kw: {"items": [{"id": 1, "title": "fixture" * 500}]}
        monitor.catalog_snapshot.latest_status_ts = time.time()
        initial = client.get("/api/v1/catalog", headers={"Accept-Encoding": "gzip"})
        assert initial.headers["content-encoding"] == "gzip"
        assert main._catalog_response_cache
        for header in ("gzip;q=0.00, br", "gzip;q=0.1, identity;q=0.8", "notgzip"):
            status, headers, body = fetch_raw(client, "/api/v1/catalog", header)
            assert status == 200
            assert "content-encoding" not in headers, header
            assert json.loads(body) == initial.json()
        assert client.get("/api/v1/catalog", headers={"Accept-Encoding": "gzip"}).json() == initial.json()


def test_split_header_fields_and_repeated_refusals_preserve_the_request(tmp_path: Path) -> None:
    dist = build_dist(tmp_path)
    with client_for(tmp_path, dist) as client:
        headers = [("Accept-Encoding", "gzip"), ("Accept-Encoding", "gzip;q=0, BR")]
        with client.stream("GET", "/assets/index-AbCdEf12.js", headers=headers) as response:
            assert response.headers["content-encoding"] == "br"
            assert b"".join(response.iter_raw()) == b"fake-brotli-bytes"
        headers = [("Accept-Encoding", "identity;q=0.8"), ("Accept-Encoding", "gzip;q=0.6")]
        with client.stream("GET", "/assets/index-AbCdEf12.js", headers=headers) as response:
            assert "content-encoding" not in response.headers
            assert b"".join(response.iter_raw()) == (dist / "assets/index-AbCdEf12.js").read_bytes()


def test_prebuilt_responses_do_not_follow_a_linked_sidecar(tmp_path: Path) -> None:
    dist = build_dist(tmp_path)
    original = dist / "assets" / "app-XyZ1234.js"
    original.write_bytes(b"raw")
    unrelated = tmp_path / "other"
    unrelated.write_bytes(b"unrelated")
    original.with_suffix(".js.br").symlink_to(unrelated)
    original.with_suffix(".js.gz").write_bytes(b"compressed")
    with client_for(tmp_path, dist) as client:
        status, headers, body = fetch_raw(client, "/assets/" + original.name, "br, gzip")
        assert (status, headers.get("content-encoding"), body) == (200, "gzip", b"compressed")
        status, headers, body = fetch_raw(client, "/assets/" + original.name, "br")
        assert (status, headers.get("content-encoding"), body) == (200, None, b"raw")
