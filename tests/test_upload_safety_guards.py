"""Regression tests for upload safety guards (#02, #03, #04, #05).

Covers:
- #02: TV vs SP episode_kind propagation and legacy-client ambiguity rejection
- #03: Multi-episode combined video replacement protection
- #04: Episode preflight accuracy & overwrite=False / conflict_policy enforcement
- #05: Optimistic target-version CAS check across concurrent uploads
"""

from __future__ import annotations

import io
from pathlib import Path
from types import SimpleNamespace

import pytest
from ab_monitor.capabilities.external import ContextExternalExecution
from ab_monitor.uploads.planning import UploadPlanningService
from upload_execution_parity_scenarios import make


def _make_episode_env(tmp_path: Path, files: dict[str, bytes], *, episode_candidates: dict[tuple[float, str], list[Path]]):
    service = make(tmp_path, {})[0]
    save_dir = tmp_path / "Show"
    save_dir.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        (save_dir / name).write_bytes(content)

    item = {
        "bangumi_id": 7,
        "episode_statuses": [{"episode": 1, "episode_kind": "tv", "qb_tasks": []}],
        "special_episode_statuses": [{"episode": 1, "episode_kind": "sp", "qb_tasks": []}],
    }
    service._status = lambda bid: item if bid == 7 else None
    service._ab_row = lambda bid: {"id": 7, "save_path": "/downloads/Show"}
    service._candidates = lambda _item, ep, kind: [
        {"path": str(path), "size": path.stat().st_size if path.is_file() else 0}
        for path in episode_candidates.get((float(ep), str(kind)), [])
        if path.exists()
    ]
    return service, save_dir, item


# ---- #02: TV vs SP episode_kind protection -----------------------------------


def test_legacy_upload_without_episode_kind_rejects_tv_sp_ambiguity(tmp_path: Path) -> None:
    save_dir = tmp_path / "Show"
    tv_path = save_dir / "Show - 01.mkv"
    sp_path = save_dir / "Show SP01.mkv"
    service, _, _ = _make_episode_env(
        tmp_path,
        {"Show - 01.mkv": b"tv-original", "Show SP01.mkv": b"sp-original"},
        episode_candidates={(1.0, "tv"): [tv_path], (1.0, "sp"): [sp_path]},
    )
    staged = tmp_path / "staged-sp.mkv"
    staged.write_bytes(b"new-sp-payload")

    # Legacy client omits episode_kind -> must NOT overwrite TV episode
    with pytest.raises(ValueError, match="歧义"):
        service.upload_staged_for_intent(
            {"mode": "episode", "bangumi_id": 7, "episode": 1, "conflict_policy": "replace"},
            staged,
            "Show SP01.mkv",
            staged.stat().st_size,
            preserve_staged=True,
        )
    assert tv_path.read_bytes() == b"tv-original"
    assert sp_path.read_bytes() == b"sp-original"


def test_legacy_upload_with_sp_filename_rejects_implicit_tv_overwrite(tmp_path: Path) -> None:
    save_dir = tmp_path / "Show"
    tv_path = save_dir / "Show - 01.mkv"
    service, _, _ = _make_episode_env(
        tmp_path,
        {"Show - 01.mkv": b"tv-original"},
        episode_candidates={(1.0, "tv"): [tv_path], (1.0, "sp"): []},
    )
    staged = tmp_path / "staged-ova.mkv"
    staged.write_bytes(b"ova-payload")

    with pytest.raises(ValueError, match="歧义"):
        service.upload_staged_for_intent(
            {"mode": "episode", "bangumi_id": 7, "episode": 1, "conflict_policy": "replace"},
            staged,
            "Show OVA01.mkv",
            staged.stat().st_size,
            preserve_staged=True,
        )
    assert tv_path.read_bytes() == b"tv-original"


def test_explicit_sp_episode_kind_updates_only_sp(tmp_path: Path) -> None:
    save_dir = tmp_path / "Show"
    tv_path = save_dir / "Show - 01.mkv"
    sp_path = save_dir / "Show SP01.mkv"
    service, _, _ = _make_episode_env(
        tmp_path,
        {"Show - 01.mkv": b"tv-original", "Show SP01.mkv": b"sp-original"},
        episode_candidates={(1.0, "tv"): [tv_path], (1.0, "sp"): [sp_path]},
    )
    staged = tmp_path / "staged-sp.mkv"
    staged.write_bytes(b"new-sp-payload")

    result = service.upload_staged_for_intent(
        {"mode": "episode", "bangumi_id": 7, "episode": 1, "episode_kind": "sp", "conflict_policy": "replace"},
        staged,
        "Show SP01.mkv",
        staged.stat().st_size,
        preserve_staged=True,
    )
    assert result["ok"] is True
    assert tv_path.read_bytes() == b"tv-original"
    assert sp_path.read_bytes() == b"new-sp-payload"


# ---- #03: Combined multi-episode video protection ----------------------------


def test_single_episode_cannot_overwrite_combined_video_without_confirmation(tmp_path: Path) -> None:
    save_dir = tmp_path / "Show"
    combined_path = save_dir / "Show [01-03].mkv"
    service, _, _ = _make_episode_env(
        tmp_path,
        {"Show [01-03].mkv": b"combined-ep1-3"},
        episode_candidates={(1.0, "tv"): [combined_path]},
    )
    staged = tmp_path / "ep01.mkv"
    staged.write_bytes(b"single-ep1")

    with pytest.raises(ValueError, match="合并视频"):
        service.upload_staged_for_intent(
            {"mode": "episode", "bangumi_id": 7, "episode": 1, "episode_kind": "tv", "conflict_policy": "replace"},
            staged,
            "Show - 01.mkv",
            staged.stat().st_size,
            preserve_staged=True,
        )
    assert combined_path.read_bytes() == b"combined-ep1-3"

    # keep_both succeeds and preserves the combined file
    kept = service.upload_staged_for_intent(
        {"mode": "episode", "bangumi_id": 7, "episode": 1, "episode_kind": "tv", "conflict_policy": "keep_both"},
        staged,
        "Show - 01.mkv",
        staged.stat().st_size,
        preserve_staged=True,
    )
    assert kept["ok"] is True
    assert combined_path.read_bytes() == b"combined-ep1-3"
    assert Path(kept["target"]).read_bytes() == b"single-ep1"

    for extra in ({}, {"confirm_combined_span": [1, 3]}):
        with pytest.raises(ValueError):
            service.upload_staged_for_intent(
                {"mode": "episode", "bangumi_id": 7, "episode": 1, "confirm_combined_replace": True, **extra},
                staged, "Show - 01.mkv", staged.stat().st_size, preserve_staged=True,
            )
        assert combined_path.read_bytes() == b"combined-ep1-3"

    # Explicit confirmation allows replacing the combined range
    confirmed = service.upload_staged_for_intent(
        {
            "mode": "episode",
            "bangumi_id": 7,
            "episode": 1,
            "episode_kind": "tv",
            "conflict_policy": "replace",
            "confirm_combined_replace": True,
            "confirm_combined_span": [1, 3],
            "expected_target_identity": list(service.media_file_identity(combined_path)),
        },
        staged,
        "Show - 01.mkv",
        staged.stat().st_size,
        preserve_staged=True,
    )
    assert confirmed["ok"] is True
    assert combined_path.read_bytes() == b"single-ep1"


# ---- #04: Preflight accuracy & overwrite=False enforcement -------------------


def test_episode_preflight_reports_real_target_size_and_combined_warning(tmp_path: Path) -> None:
    target = tmp_path / "Show [01-03].mkv"
    with target.open("wb") as handle:
        handle.truncate(50 * 1024 * 1024)
    item = {"bangumi_id": 7}
    planning = UploadPlanningService(
        configuration=lambda: SimpleNamespace(upload_max_bytes=100_000_000),
        model=lambda: SimpleNamespace(available=False),
        qb=lambda: SimpleNamespace(torrents=lambda: []),
        rss=lambda: SimpleNamespace(),
        status=lambda identifier: item if identifier == 7 else None,
        torrent_context=lambda identifier: ({}, None),
        rss_context=lambda **kw: ({}, {}),
        ensure_targets=lambda hashes: None,
        candidates=lambda _item, ep, kind: [{"path": str(target), "size": target.stat().st_size}] if kind == "tv" and ep == 1 else [],
        execution=ContextExternalExecution(),
    )

    payload = planning.upload_preflight_payload(
        {
            "mode": "episode",
            "bangumi_id": 7,
            "episode": 1,
            "episode_kind": "tv",
            "filename": "Show - 01.mkv",
            "content_length": 1024,
        }
    )
    assert payload["target_exists"] is True
    assert payload["expected_size"] == 50 * 1024 * 1024
    assert payload["size_mismatch"] is True
    assert payload["target_episode_span"] == [1, 3]
    assert isinstance(payload["target_identity"], list) and len(payload["target_identity"]) == 4
    assert any(w["type"] == "combined_video" for w in payload["warnings"])


def test_overwrite_false_and_invalid_conflict_policy_never_overwrite(tmp_path: Path) -> None:
    save_dir = tmp_path / "Show"
    tv_path = save_dir / "Show - 01.mkv"
    service, _, _ = _make_episode_env(
        tmp_path,
        {"Show - 01.mkv": b"original-ep1"},
        episode_candidates={(1.0, "tv"): [tv_path]},
    )
    staged = tmp_path / "new.mkv"
    staged.write_bytes(b"replacement-ep1")

    with pytest.raises(ValueError, match="禁止覆盖"):
        service.upload_staged_for_intent(
            {"mode": "episode", "bangumi_id": 7, "episode": 1, "episode_kind": "tv", "overwrite": False},
            staged,
            "Show - 01.mkv",
            staged.stat().st_size,
            preserve_staged=True,
        )
    assert tv_path.read_bytes() == b"original-ep1"

    with pytest.raises(ValueError, match="冲突"):
        service.upload_staged_for_intent(
            {
                "mode": "episode",
                "bangumi_id": 7,
                "episode": 1,
                "episode_kind": "tv",
                "overwrite": False,
                "conflict_policy": "replace",
            },
            staged,
            "Show - 01.mkv",
            staged.stat().st_size,
            preserve_staged=True,
        )
    assert tv_path.read_bytes() == b"original-ep1"

    with pytest.raises(ValueError, match="冲突策略无效"):
        service.upload_staged_for_intent(
            {
                "mode": "episode",
                "bangumi_id": 7,
                "episode": 1,
                "episode_kind": "tv",
                "conflict_policy": "bogus",
            },
            staged,
            "Show - 01.mkv",
            staged.stat().st_size,
            preserve_staged=True,
        )
    assert tv_path.read_bytes() == b"original-ep1"

    kept = service.upload_staged_for_intent(
        {
            "mode": "episode",
            "bangumi_id": 7,
            "episode": 1,
            "episode_kind": "tv",
            "overwrite": False,
            "conflict_policy": "keep_both",
        },
        staged,
        "Show - 01.mkv",
        staged.stat().st_size,
        preserve_staged=True,
    )
    assert kept["ok"] is True
    assert tv_path.read_bytes() == b"original-ep1"


# ---- #05: Concurrent upload target version CAS check -------------------------


def test_concurrent_modification_during_resumable_upload_aborts_stale_replace(tmp_path: Path) -> None:
    save_dir = tmp_path / "Show"
    tv_path = save_dir / "Show - 01.mkv"
    service, _, _ = _make_episode_env(
        tmp_path,
        {"Show - 01.mkv": b"version-A"},
        episode_candidates={(1.0, "tv"): [tv_path]},
    )

    # User A snapshots target identity at upload creation time (sees version-A)
    snap_a_info = service.snapshot_target_identity(
        {"mode": "episode", "bangumi_id": 7, "episode": 1, "episode_kind": "tv"},
        "Show - 01.mkv",
    )
    assert isinstance(snap_a_info, dict) and snap_a_info["present"] is True and snap_a_info["identity"] is not None
    snap_a = snap_a_info["identity"]

    # User B completes upload first -> target becomes version-B
    staged_b = tmp_path / "upload-b.mkv"
    staged_b.write_bytes(b"version-B-longer")
    res_b = service.upload_staged_for_intent(
        {
            "mode": "episode",
            "bangumi_id": 7,
            "episode": 1,
            "episode_kind": "tv",
            "conflict_policy": "replace",
            "expected_target_identity": snap_a,
        },
        staged_b,
        "Show - 01.mkv",
        staged_b.stat().st_size,
        preserve_staged=True,
    )
    assert res_b["ok"] is True
    assert tv_path.read_bytes() == b"version-B-longer"

    # User A now tries to complete with stale snap_a -> must be rejected, preserving B!
    staged_a = tmp_path / "upload-a.mkv"
    staged_a.write_bytes(b"version-C")
    with pytest.raises(ValueError, match="发生变化"):
        service.upload_staged_for_intent(
            {
                "mode": "episode",
                "bangumi_id": 7,
                "episode": 1,
                "episode_kind": "tv",
                "conflict_policy": "replace",
                "expected_target_identity": snap_a,
            },
            staged_a,
            "Show - 01.mkv",
            staged_a.stat().st_size,
            preserve_staged=True,
        )
    assert tv_path.read_bytes() == b"version-B-longer"


def test_concurrent_modification_during_streaming_upload_aborts(tmp_path: Path) -> None:
    save_dir = tmp_path / "Show"
    tv_path = save_dir / "Show - 01.mkv"
    service, _, _ = _make_episode_env(
        tmp_path,
        {"Show - 01.mkv": b"version-A"},
        episode_candidates={(1.0, "tv"): [tv_path]},
    )

    class MutatingStream:
        def __init__(self, data: bytes) -> None:
            self._buf = io.BytesIO(data)
            self._mutated = False

        def read(self, n: int = -1) -> bytes:
            if not self._mutated:
                self._mutated = True
                # Another writer replaces the target while User A is streaming
                replacement = save_dir / "concurrent-b.tmp"
                replacement.write_bytes(b"version-B-concurrent")
                replacement.replace(tv_path)
            return self._buf.read(n)

    payload = b"version-C-stream"
    with pytest.raises(ValueError, match="发生变化"):
        service.upload_for_episode_file(
            bangumi_id=7,
            episode=1,
            episode_kind="tv",
            filename="Show - 01.mkv",
            content_length=len(payload),
            stream=MutatingStream(payload),
            conflict_policy="replace",
        )
    assert tv_path.read_bytes() == b"version-B-concurrent"


def test_combined_video_guard_covers_hash_source_and_strict_bool(tmp_path: Path) -> None:
    from upload_execution_parity_scenarios import HASH
    from upload_execution_parity_scenarios import make as make_exec

    # hash mode targeting a combined video with equal-size single-episode upload
    root_h = tmp_path / "hash_case"
    root_h.mkdir()
    combined_h = root_h / "Show [01-03].mkv"
    combined_h.write_bytes(b"combined-1")
    svc_h, _, _ = make_exec(root_h, {"save_path": str(root_h), "content_path": str(combined_h), "size": 10})
    staged_h = tmp_path / "ep01_h.mkv"
    staged_h.write_bytes(b"single-ep1")

    with pytest.raises(ValueError, match="合并视频"):
        svc_h.upload_staged_for_intent(
            {"mode": "hash", "hash": HASH, "conflict_policy": "replace"},
            staged_h,
            "Show - 01.mkv",
            10,
            preserve_staged=True,
        )
    assert combined_h.read_bytes() == b"combined-1"

    # String "false" must NEVER be treated as bool True
    with pytest.raises(ValueError, match="布尔值"):
        svc_h.upload_staged_for_intent(
            {"mode": "hash", "hash": HASH, "conflict_policy": "replace", "confirm_combined_replace": "false"},
            staged_h,
            "Show - 01.mkv",
            10,
            preserve_staged=True,
        )
    assert combined_h.read_bytes() == b"combined-1"

    # Mismatched confirm_combined_span rejected
    with pytest.raises(ValueError, match="范围"):
        svc_h.upload_staged_for_intent(
            {
                "mode": "hash",
                "hash": HASH,
                "conflict_policy": "replace",
                "confirm_combined_replace": True,
                "confirm_combined_span": [1, 2],
            },
            staged_h,
            "Show - 01.mkv",
            10,
            preserve_staged=True,
        )
    assert combined_h.read_bytes() == b"combined-1"

    # Same-span upload succeeds
    same_span = svc_h.upload_staged_for_intent(
        {"mode": "hash", "hash": HASH, "conflict_policy": "replace"},
        staged_h,
        "Show [01-03] v2.mkv",
        10,
        preserve_staged=True,
    )
    assert same_span["ok"] is True

    # source mode targeting a combined video with equal-size single-episode upload
    import hashlib

    from upload_planning_parity_scenarios import encode

    combined_info = {b"name": b"Show [01-03].mkv", b"length": 10}
    combined_hash = hashlib.sha1(encode(combined_info), usedforsecurity=False).hexdigest()
    combined_torrent = encode({b"info": combined_info})
    root_s = tmp_path / "source_case"
    root_s.mkdir()
    show_s = root_s / "Show"
    show_s.mkdir()
    combined_s = show_s / "Show [01-03].mkv"
    combined_s.write_bytes(b"combined-1")
    svc_s, _, _ = make_exec(
        root_s,
        {"save_path": str(show_s), "source_hash": combined_hash, "torrent_bytes": combined_torrent, "size": 10},
    )
    staged_s = tmp_path / "ep01_s.mkv"
    staged_s.write_bytes(b"single-ep1")
    with pytest.raises(ValueError, match="合并视频"):
        svc_s.upload_staged_for_intent(
            {"mode": "source", "source_url": f"https://fixture.invalid/{combined_hash}.torrent", "source_hash": combined_hash, "torrent_id": 23},
            staged_s,
            "Show - 01.mkv",
            10,
            preserve_staged=True,
        )
    assert combined_s.read_bytes() == b"combined-1"


def test_compat_upload_params_strict_validation() -> None:
    from ab_monitor.api.upload_compat_params import parse_compat_upload_params

    with pytest.raises(ValueError, match="invalid conflict_policy"):
        parse_compat_upload_params({"conflict_policy": ["bogus"]})
    with pytest.raises(ValueError, match="conflicts"):
        parse_compat_upload_params({"overwrite": ["false"], "conflict_policy": ["replace"]})
    with pytest.raises(ValueError, match="invalid boolean"):
        parse_compat_upload_params({"confirm_combined_replace": ["maybe"]})
    ok = parse_compat_upload_params({"overwrite": ["0"], "conflict_policy": ["keep_both"], "episode_kind": ["sp"]})
    assert ok.overwrite is False and ok.conflict_policy == "keep_both" and ok.episode_kind == "sp" and ok.episode_kind_explicit is True


def test_web_resumable_http_cas_covers_episode_hash_resume_and_unpinned(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from ab_monitor.main import create_app
    from fastapi.testclient import TestClient
    from test_metadata_callers import config_for

    with TestClient(create_app(config_for(tmp_path)), base_url="http://testserver") as client:
        origin = {"Origin": "http://testserver"}
        assert client.post("/api/auth/setup", headers=origin, json={
            "username": "owner", "password": "verified-password-1",
        }).status_code == 200
        rt = client.app.state.runtime
        downloads_root = (tmp_path / "downloads").resolve()
        downloads_root.mkdir(parents=True, exist_ok=True)
        rt.upload_execution.settings.downloads_host = downloads_root
        monkeypatch.setattr(rt.upload_installation, "_root", lambda: downloads_root)
        show_dir = downloads_root / "Show"
        show_dir.mkdir(parents=True, exist_ok=True)
        tv_file = show_dir / "Show - 01.mkv"
        tv_file.write_bytes(b"version-AA")

        item = {
            "bangumi_id": 7,
            "episode_statuses": [{"episode": 1, "episode_kind": "tv", "qb_tasks": []}],
            "special_episode_statuses": [],
        }
        monkeypatch.setattr(rt.upload_execution, "_status", lambda bid: item if bid == 7 else None)
        monkeypatch.setattr(rt.upload_execution, "_ab_row", lambda bid: {"id": 7, "save_path": "/downloads/Show"})
        monkeypatch.setattr(
            rt.upload_execution,
            "_candidates",
            lambda _item, ep, kind: [{"path": str(tv_file), "size": tv_file.stat().st_size}] if tv_file.exists() and kind == "tv" and ep == 1 else [],
        )

        # 1. Web create with episode intent + resume_key snapshots version-AA
        web_intent = {"mode": "episode", "bangumi_id": 7, "episode": 1, "episode_kind": "tv", "conflict_policy": "replace"}
        monkeypatch.setattr(rt.upload_execution.planning, "_status", rt.upload_execution._status)
        monkeypatch.setattr(rt.upload_execution.planning, "_candidates", rt.upload_execution._candidates)

        def preflight():
            response = client.post("/api/upload-preflight", headers=origin, json={
                **web_intent, "filename": tv_file.name, "content_length": 10,
            })
            assert response.status_code == 200, response.text
            return response.json()["target_version"]

        web_intent["target_version"] = preflight()
        resume_key = "v1-0123456789abcdef"
        created = client.post(
            "/api/v1/uploads",
            headers=origin,
            json={"filename": "Show - 01.mkv", "total_size": 10, "metadata": {**web_intent, "resume_key": resume_key}},
        )
        assert created.status_code == 200
        upload_id = created.json()["upload"]["id"]

        # Concurrent writer replaces target with version-BB before chunks finish
        tmp_b = show_dir / "b.tmp"
        tmp_b.write_bytes(b"version-BB-longer")
        tmp_b.replace(tv_file)

        # A stale preflight cannot create or refresh a session.
        resumed = client.post(
            "/api/v1/uploads",
            headers=origin,
            json={"filename": "Show - 01.mkv", "total_size": 10, "metadata": {**web_intent, "resume_key": resume_key}},
        )
        assert resumed.status_code == 409
        assert client.put(
            f"/api/v1/uploads/{upload_id}/chunks",
            headers={**origin, "Upload-Offset": "0"},
            content=b"version-CC",
        ).status_code == 200
        completed = client.post(
            f"/api/v1/uploads/{upload_id}/complete",
            headers=origin,
            json={"metadata": web_intent},
        )
        assert completed.status_code == 409, completed.text
        assert tv_file.read_bytes() == b"version-BB-longer"

        # 2. Unpinned legacy session (no target intent at create) attempting replace over existing file -> 409
        unpinned = client.post(
            "/api/v1/uploads",
            headers=origin,
            json={"filename": "Show - 01.mkv", "total_size": 10, "metadata": {}},
        )
        unpinned_id = unpinned.json()["upload"]["id"]
        assert client.put(
            f"/api/v1/uploads/{unpinned_id}/chunks",
            headers={**origin, "Upload-Offset": "0"},
            content=b"version-DD",
        ).status_code == 200
        unpinned_complete = client.post(
            f"/api/v1/uploads/{unpinned_id}/complete",
            headers=origin,
            json={"metadata": web_intent},
        )
        assert unpinned_complete.status_code == 409
        assert tv_file.read_bytes() == b"version-BB-longer"

        web_intent["target_version"] = preflight()
        retry = client.post("/api/v1/uploads", headers=origin, json={
            "filename": tv_file.name, "total_size": 10, "metadata": {**web_intent, "resume_key": resume_key},
        })
        assert retry.status_code == 200 and retry.json()["upload"]["id"] != upload_id

        retry_url = "/api/v1/uploads/" + retry.json()["upload"]["id"]
        assert client.put(retry_url + "/chunks?index=0", headers=origin, content=b"version-CC").is_success
        retried = client.post(retry_url + "/complete", headers=origin, json={"metadata": web_intent})
        assert retried.is_success, retried.text
        assert tv_file.read_bytes() == b"version-CC"
        web_intent["target_version"] = preflight()

        # 3. Target deleted mid-upload -> 409
        created_del = client.post(
            "/api/v1/uploads",
            headers=origin,
            json={"filename": "Show - 01.mkv", "total_size": 10, "metadata": web_intent},
        )
        del_id = created_del.json()["upload"]["id"]
        tv_file.unlink()
        assert client.put(
            f"/api/v1/uploads/{del_id}/chunks",
            headers={**origin, "Upload-Offset": "0"},
            content=b"version-EE",
        ).status_code == 200
        del_complete = client.post(
            f"/api/v1/uploads/{del_id}/complete",
            headers=origin,
            json={"metadata": web_intent},
        )
        assert del_complete.status_code == 409
        assert not tv_file.exists()

        # 4. Target absent at create, appears mid-upload -> 409
        web_intent["target_version"] = preflight()
        created_new = client.post(
            "/api/v1/uploads",
            headers=origin,
            json={"filename": "Show - 01.mkv", "total_size": 10, "metadata": web_intent},
        )
        new_id = created_new.json()["upload"]["id"]
        tv_file.write_bytes(b"arrived-mid-upload")
        assert client.put(
            f"/api/v1/uploads/{new_id}/chunks",
            headers={**origin, "Upload-Offset": "0"},
            content=b"version-FF",
        ).status_code == 200
        new_complete = client.post(
            f"/api/v1/uploads/{new_id}/complete",
            headers=origin,
            json={"metadata": web_intent},
        )
        assert new_complete.status_code == 409
        assert tv_file.read_bytes() == b"arrived-mid-upload"


@pytest.mark.parametrize("mode", ["episode", "hash", "source"])
def test_http_session_authority(tmp_path, monkeypatch, mode):
    from ab_monitor.main import create_app
    from fastapi.testclient import TestClient
    from test_metadata_callers import config_for
    from test_upload_execution_domain import prepare_runtime_media

    with TestClient(create_app(config_for(tmp_path)), base_url="http://testserver",
                    headers={"Origin": "http://testserver"}) as client:
        assert client.post("/api/auth/setup", json={"username": "owner", "password": "verified-password-1"}).is_success
        rt, _, target, _ = prepare_runtime_media(tmp_path, client.app.state.runtime, source=True)
        owner = rt.upload_execution
        for obj in (owner, owner.planning):
            monkeypatch.setattr(obj, "_status", lambda _: {"bangumi_id": 7})
            monkeypatch.setattr(obj, "_candidates", lambda *_: [{"path": str(target)}])
        from upload_execution_parity_scenarios import SOURCE_HASH

        selectors = {"episode": {"bangumi_id": 7, "episode": 1}, "hash": {"hash": SOURCE_HASH}, "source": {"torrent_id": 23}}
        intent = {"mode": mode, **selectors[mode]}

        def check():
            response = client.post("/api/upload-preflight", json={**intent, "filename": target.name, "content_length": 10})
            assert response.is_success, response.text
            return response.json()["target_version"]

        def create(**options):
            return client.post("/api/v1/uploads", json={
                "filename": target.name, "total_size": 10, "metadata": {**intent, **options},
            })

        original = check()
        target.write_bytes(b"new-target")
        assert create(target_version=original).status_code == 409
        assert create().status_code == 409
        for options in ({"overwrite": False, "conflict_policy": "keep_both"}, {"target_version": check()}):
            response = create(**options)
            assert response.is_success, response.text
            url = "/api/v1/uploads/" + response.json()["upload"]["id"]
            assert client.put(url + "/chunks?index=0", content=b"0123456789").is_success
            attempted = dict(intent, overwrite=True, conflict_policy="replace")
            if "target_version" in options:
                target.write_bytes(b"newer-file")
                attempted["expected_target_identity"] = list(owner.media_file_identity(target))
            assert client.post(url + "/complete", json={"metadata": attempted}).status_code == 409
            assert target.read_bytes() == (b"newer-file" if "target_version" in options else b"new-target")
