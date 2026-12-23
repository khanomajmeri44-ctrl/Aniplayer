"""本地换源分片直传链回归测试 (2026-11-03)。

覆盖: 跨会话断点续传匹配 / 5 小时不完整文件缓存窗口 / .part 丢失防护 /
chunk index 契约 (移动端) / staged 终结编排 (direct+hash 模式、错集放宽、
意图白名单、409 尺寸确认保留会话) / episode 模式预检。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from ab_monitor.repositories.state import ResumableUpload, StateRepository
from ab_monitor.services.uploads import RESUME_WINDOW_SECONDS, ResumableUploadService
from upload_execution_parity_scenarios import HASH, SOURCE_HASH, expected_task_receipt, make

OWNER = "user-1"
RESUME_KEY = "v1-0000000000000001"


def _service(tmp_path: Path) -> tuple[ResumableUploadService, StateRepository]:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    return ResumableUploadService(repository, tmp_path / "uploads"), repository


# ---- 跨会话断点续传匹配 -------------------------------------------------------


def test_create_resumes_same_file_within_window(tmp_path: Path) -> None:
    service, repository = _service(tmp_path)
    first = service.create(OWNER, "Show - 01.mkv", 1000, {"resume_key": RESUME_KEY})
    assert first.get("resumed") is None and first["received_size"] == 0
    Path(first["temp_path"]).write_bytes(b"a" * 400)
    repository.update_upload_progress(str(first["id"]), OWNER, 400)
    second = service.create(OWNER, "Show - 01.mkv", 1000, {"resume_key": RESUME_KEY})
    assert second["resumed"] is True
    assert second["id"] == first["id"]
    assert second["received_size"] == 400


def test_create_does_not_resume_different_size_owner_or_name(tmp_path: Path) -> None:
    service, repository = _service(tmp_path)
    first = service.create(OWNER, "a.mkv", 1000, {"resume_key": RESUME_KEY})
    Path(first["temp_path"]).write_bytes(b"a" * 100)
    repository.update_upload_progress(str(first["id"]), OWNER, 100)
    other_size = service.create(OWNER, "a.mkv", 2000, {"resume_key": RESUME_KEY})
    other_owner = service.create("user-2", "a.mkv", 1000, {"resume_key": RESUME_KEY})
    other_name = service.create(OWNER, "b.mkv", 1000, {"resume_key": RESUME_KEY})
    for row in (other_size, other_owner, other_name):
        assert row.get("resumed") is None and row["id"] != first["id"]


def test_resume_window_expires_incomplete_cache(tmp_path: Path) -> None:
    service, repository = _service(tmp_path)
    first = service.create(OWNER, "a.mkv", 1000, {"resume_key": RESUME_KEY})
    Path(first["temp_path"]).write_bytes(b"a" * 400)
    repository.update_upload_progress(str(first["id"]), OWNER, 400)
    # 回拨 updated_at 越过 5 小时窗口, 触发清理后不得再续传。
    with repository.session() as db, db.begin():
        row = db.get(ResumableUpload, str(first["id"]))
        assert row is not None
        row.updated_at -= RESUME_WINDOW_SECONDS + 10
    assert service.cleanup_stale_uploads() == 1
    assert not (tmp_path / "uploads" / f"{first['id']}.part").exists()
    fresh = service.create(OWNER, "a.mkv", 1000, {"resume_key": RESUME_KEY})
    assert fresh.get("resumed") is None and fresh["id"] != first["id"]


def test_resume_skipped_when_part_file_missing(tmp_path: Path) -> None:
    service, repository = _service(tmp_path)
    first = service.create(OWNER, "a.mkv", 1000, {"resume_key": RESUME_KEY})
    Path(first["temp_path"]).write_bytes(b"a" * 400)
    repository.update_upload_progress(str(first["id"]), OWNER, 400)
    (tmp_path / "uploads" / f"{first['id']}.part").unlink()
    fresh = service.create(OWNER, "a.mkv", 1000, {"resume_key": RESUME_KEY})
    assert fresh.get("resumed") is None and fresh["id"] != first["id"]
    assert repository.get_upload(str(first["id"]), OWNER)["state"] == "expired"


def test_mark_completed_removes_session_from_resume_pool(tmp_path: Path) -> None:
    service, repository = _service(tmp_path)
    row = service.create(OWNER, "a.mkv", 10, {})
    repository.update_upload_progress(str(row["id"]), OWNER, 10)
    service.mark_completed(OWNER, str(row["id"]))
    assert repository.get_upload(str(row["id"]), OWNER)["state"] == "completed"
    again = service.create(OWNER, "a.mkv", 10, {})
    assert again.get("resumed") is None


def test_same_name_and_size_do_not_resume_without_the_same_file_key(tmp_path: Path) -> None:
    service, _ = _service(tmp_path)
    first = service.create(OWNER, "same.mkv", 400, {"resume_key": RESUME_KEY})
    with Path(first["temp_path"]).open("wb") as handle:
        handle.write(b"a" * 100)
    service.repository.update_upload_progress(first["id"], OWNER, 100)
    plain = service.create(OWNER, "same.mkv", 400, {})
    different = service.create(OWNER, "same.mkv", 400, {"resume_key": "v1-deadbeefdeadbeef"})
    assert len({first["id"], plain["id"], different["id"]}) == 3


# ---- staged 终结编排 (execution 层) ------------------------------------------


def _staged(tmp_path: Path, content: bytes) -> Path:
    staged = tmp_path / f"staged-{len(content)}.part"
    staged.write_bytes(content)
    return staged


def test_episode_staged_installs_for_missing_episode(tmp_path: Path) -> None:
    """官方列表还没有的集 (未放送): 以用户上传为准, 直接落盘。"""
    root = tmp_path / "media"
    root.mkdir()
    owner, trace, _cache = make(root, {"save_path": str(root / "Show")})
    staged = _staged(tmp_path, b"0123456789")
    result = owner.upload_for_episode_file(
        7, 9, "09.mkv", 10, conflict_policy="replace", staged=staged
    )
    assert result["ok"] is True and result["episode"] == 9
    assert (root / "Show" / "09.mkv").read_bytes() == b"0123456789"
    assert not staged.exists()
    assert not any(row[0] == "pause" for row in trace)


def test_torrent_staged_installs_and_pauses_qb(tmp_path: Path) -> None:
    root = tmp_path / "media"
    root.mkdir()
    owner, trace, _cache = make(root, {"qb_state": "uploading"})
    staged = _staged(tmp_path, b"0123456789")
    result = owner.upload_for_torrent(
        HASH, "01.mkv", 10, overwrite=True, confirm_size_mismatch=True, staged=staged
    )
    assert result["ok"] is True
    assert (root / "Show" / "01.mkv").read_bytes() == b"0123456789"
    assert any(row[0] == "pause" for row in trace)
    assert not staged.exists()


def test_upload_staged_for_intent_dispatch_and_guards(tmp_path: Path) -> None:
    from ab_monitor.uploads.rules import UploadSizeMismatchError

    root = tmp_path / "media"
    root.mkdir()
    owner, _trace, _cache = make(root, {})
    # 放大 qB 期望尺寸以越过 8MiB 容差, 触发真实的 mismatch 判定。
    qb_rows = owner._qb().torrents
    def big_rows():
        return [dict(row, size=50 * 1024 * 1024) for row in qb_rows()]
    owner._qb().torrents = big_rows
    staged = _staged(tmp_path, b"0123456789")

    result = owner.upload_staged_for_intent(
        {"mode": "episode", "bangumi_id": 7, "episode": 9, "conflict_policy": "replace"},
        staged, "09.mkv", 10,
    )
    assert result["ok"] is True and result["episode"] == 9

    staged2 = _staged(tmp_path, b"0123456789ABC")
    with pytest.raises(UploadSizeMismatchError):
        owner.upload_staged_for_intent(
            {"mode": "hash", "hash": HASH}, staged2, "01.mkv", 13
        )
    # 409 路径保留会话语义: staged 文件仍在, 可带确认后重试。
    assert staged2.exists()
    result2 = owner.upload_staged_for_intent(
        {"mode": "hash", "hash": HASH, "confirm_size_mismatch": True}, staged2, "01.mkv", 13
    )
    assert result2["ok"] is True and not staged2.exists()

    with pytest.raises(ValueError, match="上传模式无效"):
        owner.upload_staged_for_intent({"mode": "teleport"}, _staged(tmp_path, b"x"), "x.mkv", 1)
    with pytest.raises(ValueError, match="未知字段"):
        owner.upload_staged_for_intent({"mode": "episode", "episode": 1, "evil": 1}, _staged(tmp_path, b"x"), "x.mkv", 1)
    with pytest.raises(ValueError, match="不一致"):
        owner.upload_staged_for_intent({"mode": "episode", "bangumi_id": 7, "episode": 1}, _staged(tmp_path, b"x"), "x.mkv", 99)
    missing = tmp_path / "gone.part"
    with pytest.raises(ValueError, match="不存在"):
        owner.upload_staged_for_intent({"mode": "episode", "bangumi_id": 7, "episode": 1}, missing, "x.mkv", 1)


# ---- episode 模式预检 ---------------------------------------------------------


def _planning(tmp_path: Path):
    from types import SimpleNamespace

    from ab_monitor.capabilities.external import ContextExternalExecution
    from ab_monitor.uploads.planning import UploadPlanningService

    item = {"id": 7, "title": "Show"}
    return UploadPlanningService(
        configuration=lambda: SimpleNamespace(upload_max_bytes=100000000),
        model=lambda: SimpleNamespace(available=False),
        qb=lambda: SimpleNamespace(torrents=lambda: []),
        rss=lambda: SimpleNamespace(),
        status=lambda identifier: item if identifier == 7 else None,
        torrent_context=lambda identifier: ({}, None),
        rss_context=lambda **kw: ({}, {}),
        ensure_targets=lambda hashes: None,
        execution=ContextExternalExecution(),
    )


def test_episode_mode_preflight_flags_mismatch_without_target(tmp_path: Path) -> None:
    planning = _planning(tmp_path)
    payload = planning.upload_preflight_payload(
        {"mode": "episode", "bangumi_id": 7, "episode": 12, "filename": "Show - 03 [1080p].mkv", "content_length": 40 * 1024 * 1024}
    )
    assert payload["mode"] == "episode" and payload["target"] == ""
    mismatch = [item for item in payload["warnings"] if item["type"] == "episode_mismatch"]
    assert mismatch and mismatch[0]["detected_episode"] == 3 and mismatch[0]["target_episode"] == 12
    with pytest.raises(ValueError, match="找不到该番剧"):
        planning.upload_preflight_payload(
            {"mode": "episode", "bangumi_id": 8, "episode": 1, "filename": "a.mkv", "content_length": 1}
        )


# ---- 路由层: index 契约 + complete 编排 --------------------------------------


def _app_config(root: Path):
    from test_metadata_callers import config_for

    return config_for(root)


def test_chunk_index_contract_and_intent_complete_flow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from ab_monitor.main import create_app
    from fastapi.testclient import TestClient

    app = create_app(_app_config(tmp_path))
    with TestClient(app, base_url="http://testserver") as client:
        _ = client.app.state.runtime
        setup = client.post("/api/auth/setup", headers={"Origin": "http://testserver"},
                            json={"username": "owner", "password": "correct-password-1"})
        assert setup.status_code == 200
        created = client.post("/api/v1/uploads", headers={"Origin": "http://testserver"},
                              json={"filename": "09.mkv", "total_size": 4, "metadata": {}})
        assert created.status_code == 200, created.text
        upload = created.json()["upload"]
        upload_id = upload["id"]
        assert upload["chunk_size"] == 8 * 1024 * 1024

        # index=0 无 Upload-Offset 头 → 偏移 0, 写入成功 (移动端契约)。
        ok = client.put(f"/api/v1/uploads/{upload_id}/chunks?index=0", content=b"ABCD",
                        headers={"Origin": "http://testserver"})
        assert ok.status_code == 200, ok.text
        assert ok.json()["upload"]["received_size"] == 4

        # index 越界 (应为 8MiB 偏移) → 409 offset mismatch 而不是静默错位。
        bad = client.put(f"/api/v1/uploads/{upload_id}/chunks?index=1", content=b"X",
                         headers={"Origin": "http://testserver"})
        assert bad.status_code == 409
        assert "offset mismatch" in bad.json()["detail"]

        # complete 无 intent: 旧语义保留。
        legacy = client.post(f"/api/v1/uploads/{upload_id}/complete", json={"metadata": {}})
        assert legacy.status_code == 200 and legacy.json()["upload"]["state"] == "uploaded"

        # intent complete: 编排成功 → 会话 completed + result 透传。
        fresh = client.post("/api/v1/uploads", headers={"Origin": "http://testserver"},
                            json={"filename": "done.mkv", "total_size": 4, "metadata": {}})
        assert fresh.status_code == 200
        fresh_id = fresh.json()["upload"]["id"]
        client.put(f"/api/v1/uploads/{fresh_id}/chunks", content=b"ABCD",
                   headers={"Upload-Offset": "0", "Origin": "http://testserver"})
        rt = client.app.state.runtime
        monkeypatch.setattr(
            rt.upload_execution,
            "upload_staged_for_intent",
            lambda intent, staged, filename, total, *, preserve_staged, prepare_publication: {
                "ok": True, "message": "本地文件已安全落盘。", "target": "/x/ok",
                "_qb_finalize": {"torrent_hashes": [], "save_path": "", "reannounce": False},
            },
        )
        done = client.post(f"/api/v1/uploads/{fresh_id}/complete",
                           json={"metadata": {"mode": "episode", "bangumi_id": 7, "episode": 9}})
        assert done.status_code == 200, done.text
        body = done.json()
        assert body["result"]["ok"] is True and body["upload"]["state"] == "completed"

        # intent complete 409: 会话保留 (可带确认重试), 行仍为 uploading。
        from ab_monitor.uploads.rules import UploadSizeMismatchError

        def mismatch(intent, staged, filename, total, *, preserve_staged, prepare_publication):
            raise UploadSizeMismatchError(100, 4, "01.mkv")

        retry = client.post("/api/v1/uploads", headers={"Origin": "http://testserver"},
                            json={"filename": "big.mkv", "total_size": 4, "metadata": {}})
        retry_id = retry.json()["upload"]["id"]
        client.put(f"/api/v1/uploads/{retry_id}/chunks", content=b"ABCD",
                   headers={"Upload-Offset": "0", "Origin": "http://testserver"})
        monkeypatch.setattr(rt.upload_execution, "upload_staged_for_intent", mismatch)
        conflict = client.post(f"/api/v1/uploads/{retry_id}/complete",
                               json={"metadata": {"mode": "hash", "hash": "a" * 40}})
        assert conflict.status_code == 409 and conflict.json()["size_mismatch"] is True
        owner_id = str(setup.json()["user"]["id"])
        pending = client.app.state.uploads.repository.get_upload(retry_id, owner_id)
        assert pending is not None and pending["state"] == "uploading"



def test_failed_install_keeps_complete_staged_bytes_for_retry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "media"
    root.mkdir()
    owner, _trace, _cache = make(root, {"save_path": str(root / "Show")})
    staged = _staged(tmp_path, b"retry-data")
    install = owner.installation.install_uploaded_media

    def fail(*args, **kwargs):
        raise OSError("fixture installation interrupted")

    monkeypatch.setattr(owner.installation, "install_uploaded_media", fail)
    with pytest.raises(OSError, match="fixture installation interrupted"):
        owner.upload_for_episode_file(7, 9, "09.mkv", 10, staged=staged)
    assert staged.read_bytes() == b"retry-data"
    assert list((root / "Show").glob("*.part")) == []

    monkeypatch.setattr(owner.installation, "install_uploaded_media", install)
    assert owner.upload_for_episode_file(7, 9, "09.mkv", 10, staged=staged)["ok"]
    assert not staged.exists()
    assert (root / "Show" / "09.mkv").read_bytes() == b"retry-data"


def test_upload_refuses_concurrent_destination_when_overwrite_disabled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import io

    root = tmp_path / "media"
    root.mkdir()
    owner, _trace, _cache = make(root, {})
    target = root / "Show" / "01.mkv"
    write = owner.write_uploaded_stream

    def concurrent_install(*args, **kwargs):
        written = write(*args, **kwargs)
        target.write_bytes(b"other upload")
        return written

    monkeypatch.setattr(owner, "write_uploaded_stream", concurrent_install)
    with pytest.raises(ValueError, match="目标文件已存在"):
        owner.upload_for_torrent(HASH, "01.mkv", 10, io.BytesIO(b"0123456789"), overwrite=False)
    assert target.read_bytes() == b"other upload"


def test_keep_both_refuses_a_destination_created_during_publication(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import io

    root = tmp_path / "media"
    root.mkdir()
    owner, _trace, _cache = make(root, {})
    destination = root / "Show" / "01.mkv"
    files = owner.installation.files
    publish = files.publish_exclusive

    def concurrent_install(temporary, target):
        assert target == destination
        target.write_bytes(b"other upload")
        publish(temporary, target)

    monkeypatch.setattr(files, "publish_exclusive", concurrent_install)
    with pytest.raises(ValueError, match="目标文件已存在"):
        owner.upload_for_torrent(HASH, "01.mkv", 10, io.BytesIO(b"0123456789"), conflict_policy="keep_both")
    assert destination.read_bytes() == b"other upload"
    assert not list(owner.installation.media_upload_journal_dir.glob("*.json"))


def test_upload_cleanup_preserves_a_session_refreshed_after_the_stale_query(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    service, repository = _service(tmp_path)
    row = service.create(OWNER, "resume.mkv", 20, {})
    identifier = str(row["id"])
    part = Path(row["temp_path"])
    with repository.session() as db, db.begin():
        stored = db.get(ResumableUpload, identifier)
        assert stored is not None
        stored.updated_at -= RESUME_WINDOW_SECONDS + 10
    stale_query = repository.stale_uploading_uploads

    def resuming(cutoff):
        stale_rows = stale_query(cutoff)
        part.write_bytes(b"actively writing")
        repository.update_upload_progress(identifier, OWNER, 16)
        return stale_rows

    monkeypatch.setattr(repository, "stale_uploading_uploads", resuming)
    assert service.cleanup_stale_uploads() == 0
    assert part.read_bytes() == b"actively writing"
    assert repository.get_upload(identifier, OWNER)["state"] == "uploading"


def test_concurrent_complete_cannot_install_the_same_session_twice(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from ab_monitor.main import create_app
    from fastapi.testclient import TestClient

    app = create_app(_app_config(tmp_path))
    entered, release = Event(), Event()
    calls = []

    def install(*args, **kwargs):
        assert kwargs["preserve_staged"] is True and callable(kwargs["prepare_publication"])
        calls.append(args)
        if len(calls) == 1:
            entered.set()
            assert release.wait(10)
        return {"ok": True, "target": "/fixture"}

    origin = {"Origin": "http://testserver"}
    with TestClient(app, base_url="http://testserver") as client, ThreadPoolExecutor(1) as pool:
        setup = client.post("/api/auth/setup", headers=origin, json={"username": "owner", "password": "verified-password-1"})
        assert setup.status_code == 200
        created = client.post("/api/v1/uploads", headers=origin, json={"filename": "episode.mkv", "total_size": 4})
        endpoint = f"/api/v1/uploads/{created.json()['upload']['id']}"
        assert client.put(f"{endpoint}/chunks?index=0", content=b"ABCD", headers=origin).status_code == 200
        monkeypatch.setattr(client.app.state.runtime.upload_execution, "upload_staged_for_intent", install)
        intent = {"metadata": {"mode": "episode", "bangumi_id": 7, "episode": 9}}
        first = pool.submit(client.post, f"{endpoint}/complete", json=intent, headers=origin)
        try:
            assert entered.wait(5)
            second = client.post(f"{endpoint}/complete", json=intent, headers=origin)
        finally:
            release.set()
        assert first.result(timeout=5).status_code == 200
        assert second.status_code == 409
        assert len(calls) == 1


def test_session_lock_fences_other_workers_and_stale_cleanup(tmp_path: Path) -> None:
    import asyncio
    service, repository = _service(tmp_path)
    other_worker = ResumableUploadService(repository, service.upload_dir)
    row = service.create(OWNER, "shared.mkv", 4, {})
    identifier = row["id"]

    async def chunks():
        yield b"AB"
        with pytest.raises(TimeoutError):
            await other_worker.append_stream(OWNER, identifier, 0, competing_chunks(), 4)
        assert other_worker.cleanup_stale_uploads(max_age_seconds=-10) == 0
        yield b"CD"

    async def competing_chunks():
        yield b"WXYZ"

    written = asyncio.run(service.append_stream(OWNER, identifier, 0, chunks(), 4))
    assert written["received_size"] == 4
    assert Path(row["temp_path"]).read_bytes() == b"ABCD"
    assert other_worker.cleanup_stale_uploads(max_age_seconds=-10) == 1
    assert not Path(row["temp_path"]).exists()


def test_native_request_shapes_finalize_the_selected_episode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from ab_monitor.main import create_app
    from fastapi.testclient import TestClient

    root = tmp_path / "native-media"
    root.mkdir()
    execution, _, _ = make(root, {"save_path": str(root / "Show")})
    app = create_app(_app_config(tmp_path))
    origin = {"Origin": "http://testserver"}
    with TestClient(app, base_url="http://testserver") as client:
        setup = client.post("/api/auth/setup", headers=origin, json={"username": "owner", "password": "correct-password-1"})
        assert setup.status_code == 200
        rt = client.app.state.runtime
        monkeypatch.setattr(rt.upload_execution, "upload_staged_for_intent", execution.upload_staged_for_intent)
        payload = {"filename": "09.mkv", "size": 4, "bangumi_id": 7, "episode": 9.0, "file": 0}
        profile = {"ok": True, "mode": "episode"}
        monkeypatch.setattr(rt.upload_execution.planning, "_episode_mode_preflight",
                            lambda _intent, name, size: {**profile, "filename": name, "upload_size": size})
        preflight = client.post("/api/upload-preflight", headers=origin, json=payload)
        assert preflight.status_code == 200, preflight.text
        assert preflight.json() == {**profile, "filename": "09.mkv", "upload_size": 4}
        created = client.post("/api/v1/uploads", headers=origin, json=payload)
        assert created.status_code == 200, created.text
        native = created.json()
        endpoint = f"/api/v1/uploads/{native['upload_id']}"
        assert native["chunk_size"] == 8 * 1024 * 1024
        assert client.put(f"{endpoint}/chunks?index=0", content=b"ABCD", headers=origin).status_code == 200
        browser = client.post("/api/v1/uploads", headers=origin, json={"filename": "09.mkv", "total_size": 4})
        assert browser.json()["upload"]["id"] != native["upload_id"]
        done = client.post(f"{endpoint}/complete", headers=origin, json={})
        assert done.status_code == 200, done.text
        assert done.json()["upload"]["state"] == "completed"
        assert (root / "Show" / "09.mkv").read_bytes() == b"ABCD"
        assert not (client.app.state.uploads.upload_dir / f"{native['upload_id']}.part").exists()


def test_fractional_special_upload_replaces_only_its_exact_file(tmp_path: Path) -> None:
    root = tmp_path / "media"
    show = root / "Show"
    show.mkdir(parents=True)
    regular = show / "01.mkv"
    special = show / "SP01.5.mkv"
    regular.write_bytes(b"regular")
    special.write_bytes(b"old special")
    owner, _trace, _ = make(root, {"save_path": str(show)})
    candidates = {(1, "tv"): regular, (1.5, "sp"): special}
    owner._candidates = lambda _item, episode, kind: (
        [{"path": candidates[(episode, kind)]}] if (episode, kind) in candidates else []
    )
    staged = _staged(tmp_path, b"new special")
    result = owner.upload_staged_for_intent(
        {"mode": "episode", "bangumi_id": 7, "episode": 1.5, "episode_kind": "sp"},
        staged, special.name, 11,
    )
    assert result["episode"] == 1.5
    assert regular.read_bytes() == b"regular"
    assert special.read_bytes() == b"new special"


def test_finalization_retry_uses_durable_install_receipt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from ab_monitor.api import resumable_uploads
    from ab_monitor.main import create_app
    from fastapi.testclient import TestClient

    root = tmp_path / "media"
    root.mkdir()
    execution, _, _ = make(root, {"save_path": str(root / "Show")})
    install_calls = []
    finalize_calls = []

    def install(*args, **kwargs):
        install_calls.append(args)
        return execution.upload_staged_for_intent(*args, **kwargs)

    def submit(*args, **kwargs):
        finalize_calls.append(args)
        if len(finalize_calls) == 1:
            raise OSError("temporarily unavailable")
        return {"ok": True, "background": False}

    app = create_app(_app_config(tmp_path))
    origin = {"Origin": "http://testserver"}
    with TestClient(app, base_url="http://testserver", raise_server_exceptions=False) as client:
        setup = client.post("/api/auth/setup", headers=origin, json={"username": "owner", "password": "correct-password-1"})
        assert setup.status_code == 200
        rt = client.app.state.runtime
        monkeypatch.setattr(rt.upload_execution, "upload_staged_for_intent", install)
        monkeypatch.setattr(resumable_uploads, "submit_upload_finalize_job", submit)
        request = {"filename": "09.mkv", "total_size": 4, "metadata": {"resume_key": RESUME_KEY}}
        created = client.post("/api/v1/uploads", headers=origin, json=request)
        endpoint = f"/api/v1/uploads/{created.json()['upload']['id']}"
        assert client.put(f"{endpoint}/chunks?index=0", content=b"ABCD", headers=origin).status_code == 200
        intent = {"metadata": {"mode": "episode", "bangumi_id": 7, "episode": 9, "conflict_policy": "keep_both"}}
        assert client.post(f"{endpoint}/complete", headers=origin, json=intent).status_code == 500
        resumed = client.post("/api/v1/uploads", headers=origin, json=request).json()["upload"]
        assert resumed["state"] == "installed" and resumed["id"] == created.json()["upload"]["id"]
        wrong = {"metadata": {**intent["metadata"], "episode": 8}}
        assert client.post(f"{endpoint}/complete", headers=origin, json=wrong).status_code == 409
        done = client.post(f"{endpoint}/complete", headers=origin, json=intent)
        assert done.status_code == 200, done.text
        assert client.post(f"{endpoint}/complete", headers=origin, json=intent).json() == done.json()
        assert len(install_calls) == 1 and len(finalize_calls) == 2
        files = list((root / "Show").glob("*.mkv"))
        assert len(files) == 1 and files[0].read_bytes() == b"ABCD"


@pytest.mark.parametrize("interruption", ["publish", "worker_recovery", "receipt", "process_exit"])
def test_upload_retry_after_publication_does_not_create_second_copy(tmp_path, monkeypatch, interruption):
    from ab_monitor.main import create_app
    from fastapi.testclient import TestClient

    root = tmp_path / "media"
    root.mkdir()
    execution, _, _ = make(root, {"save_path": str(root / "Show")})
    publish = execution.installation.files.publish_exclusive
    published = []

    def interrupt_after_publish(source, target):
        publish(source, target)
        published.append(target)
        if interruption != "receipt" and len(published) == 1:
            raise OSError("simulated process interruption after publication")

    monkeypatch.setattr(execution.installation.files, "publish_exclusive", interrupt_after_publish)
    app = create_app(_app_config(tmp_path))
    origin = {"Origin": "http://testserver"}
    with TestClient(app, base_url="http://testserver", raise_server_exceptions=False) as client:
        assert client.post("/api/auth/setup", headers=origin, json={
            "username": "owner", "password": "correct-password-1",
        }).status_code == 200
        rt = client.app.state.runtime
        monkeypatch.setattr(rt.upload_execution, "upload_staged_for_intent", execution.upload_staged_for_intent)
        monkeypatch.setattr(rt.upload_execution, "installation", execution.installation)
        repository = client.app.state.uploads.repository
        update = repository.update_upload_progress
        interrupted = False

        def interrupt_receipt(upload_id, owner_id, received_size, state="uploading", metadata=None):
            nonlocal interrupted
            if interruption == "receipt" and state == "installed" and not interrupted:
                interrupted = True
                raise OSError("simulated process interruption before installation receipt")
            return update(upload_id, owner_id, received_size, state, metadata)

        monkeypatch.setattr(repository, "update_upload_progress", interrupt_receipt)
        created = client.post("/api/v1/uploads", headers=origin, json={
            "filename": "09.mkv", "total_size": 4, "metadata": {"resume_key": RESUME_KEY},
        })
        endpoint = f"/api/v1/uploads/{created.json()['upload']['id']}"
        assert client.put(f"{endpoint}/chunks?index=0", content=b"ABCD", headers=origin).status_code == 200
        intent = {"metadata": {"mode": "episode", "bangumi_id": 7, "episode": 9, "conflict_policy": "keep_both"}}
        if interruption == "process_exit":
            import json
            import os
            import subprocess
            import sys

            project = Path(__file__).resolve().parents[1]
            child = subprocess.run(
                [sys.executable, "-c", """
import json
import os
import sys
from pathlib import Path
from ab_monitor.main import create_app
from fastapi.testclient import TestClient
from test_upload_resumable import _app_config
from upload_execution_parity_scenarios import make

cfg = json.load(sys.stdin)
root = Path(cfg["directory"])
execution, _, _ = make(root / "media", {"save_path": str(root / "media" / "Show")})
publish = execution.installation.files.publish_exclusive

def publish_then_exit(source, destination):
    publish(source, destination)
    os._exit(87)

execution.installation.files.publish_exclusive = publish_then_exit
with TestClient(create_app(_app_config(root)), base_url="http://testserver") as client:
    client.app.state.runtime.upload_execution.upload_staged_for_intent = execution.upload_staged_for_intent
    client.cookies.update(cfg["cookies"])
    client.post(cfg["endpoint"], headers={"Origin": "http://testserver"}, json=cfg["intent"])
"""],
                input=json.dumps({
                    "directory": str(tmp_path), "cookies": dict(client.cookies),
                    "endpoint": f"{endpoint}/complete", "intent": intent,
                }),
                capture_output=True, text=True, cwd=tmp_path, timeout=30,
                env={**os.environ, "PYTHONPATH": os.pathsep.join([str(project / "backend"), str(project / "tests")])},
            )
            assert child.returncode == 87, child.stderr
            published.extend((root / "Show").glob("*.mkv"))
        else:
            assert client.post(f"{endpoint}/complete", headers=origin, json=intent).status_code == 500
        if interruption == "worker_recovery":
            assert execution.installation.recover_interrupted_media_uploads() == 1
        fresh = client.post("/api/v1/uploads", headers=origin, json={
            "filename": "09.mkv", "total_size": 4, "metadata": {"resume_key": RESUME_KEY},
        }).json()["upload"]
        assert fresh["id"] == created.json()["upload"]["id"]
        assert fresh["metadata"] == {"resume_key": RESUME_KEY}
        wrong = {"metadata": {**intent["metadata"], "episode": 8}}
        assert client.post(f"{endpoint}/complete", headers=origin, json=wrong).status_code == 409
        done = client.post(f"{endpoint}/complete", headers=origin, json=intent)
        assert done.status_code == 200, done.text
        assert len(published) == 1
        assert list((root / "Show").glob("*.mkv")) == published
        assert published[0].read_bytes() == b"ABCD"


@pytest.mark.parametrize("failure", ["unattached", "attached", "file_changed"])
def test_source_registration_retry_preserves_published_inode(tmp_path, monkeypatch, failure):
    from ab_monitor.main import create_app
    from fastapi.testclient import TestClient

    root = tmp_path / "media"
    root.mkdir()
    show = root / "Show"
    execution, _, _ = make(root, {"save_path": str(show), "missing_qb": True})
    registrations = []
    torrent_rows = []

    def attach(*args, **kwargs):
        registrations.append(args)
        if failure == "attached" or len(registrations) > 1:
            torrent_rows.append({
                "hash": SOURCE_HASH, "save_path": str(show), "content_path": str(show / "01.mkv"),
                "state": "pausedUP", "added_on": 101, "tags": kwargs["tag"], "size": 10,
            })
        if len(registrations) == 1:
            raise OSError("qB temporarily unavailable")

    monkeypatch.setattr(execution._qb(), "add_torrent_bytes", attach)
    monkeypatch.setattr(execution._qb(), "torrents", lambda: torrent_rows)
    monkeypatch.setattr(execution._qb(), "delete_tag_definition", lambda tag: None, raising=False)
    app = create_app(_app_config(tmp_path))
    origin = {"Origin": "http://testserver"}
    with TestClient(app, base_url="http://testserver", raise_server_exceptions=False) as client:
        assert client.post("/api/auth/setup", headers=origin, json={
            "username": "owner", "password": "correct-password-1",
        }).status_code == 200
        rt = client.app.state.runtime
        monkeypatch.setattr(rt.upload_execution, "upload_staged_for_intent", execution.upload_staged_for_intent)
        monkeypatch.setattr(rt.upload_execution, "resume_prepared_upload", execution.resume_prepared_upload)
        monkeypatch.setattr(rt.upload_execution, "clear_source_tag", execution.clear_source_tag)
        monkeypatch.setattr(execution.installation, "_submit_finalization", rt.upload_installation._submit_finalization)
        monkeypatch.setattr(execution.installation, "_register_source", execution.register_publication_source)
        monkeypatch.setattr(execution.installation, "_finish_upload_session", rt.upload_installation._finish_upload_session)
        created = client.post("/api/v1/uploads", headers=origin, json={"filename": "01.mkv", "total_size": 10})
        endpoint = f"/api/v1/uploads/{created.json()['upload']['id']}"
        assert client.put(f"{endpoint}/chunks?index=0", content=b"0123456789", headers=origin).status_code == 200
        intent = {"metadata": {"mode": "source", "torrent_id": 7}}
        assert client.post(f"{endpoint}/complete", headers=origin, json=intent).status_code == 500
        target = show / "01.mkv"
        identity = execution.installation.media_file_identity(target)
        if failure == "file_changed":
            source_bytes = execution._source_bytes

            def replace_during_fetch(url):
                foreign = target.with_suffix(".external")
                foreign.write_bytes(b"external file")
                foreign.replace(target)
                return source_bytes(url)

            monkeypatch.setattr(execution, "_source_bytes", replace_during_fetch)
        retry = client.post(f"{endpoint}/complete", headers=origin, json=intent)
        if failure == "file_changed":
            assert retry.status_code == 400 and len(registrations) == 1
            assert target.read_bytes() == b"external file"
            return
        assert retry.status_code == 200, retry.text
        assert execution.installation.media_file_identity(target) == identity
        assert len(registrations) == (1 if failure == "attached" else 2)
        result = retry.json()["result"]
        assert "_source_registration" not in result
        from runtime_test_support import jobs_for

        job = jobs_for(rt).get(result["job"]["id"])
        assert job["payload"]["expected_tasks"] == {SOURCE_HASH: expected_task_receipt(target, str(show))}
        assert client.post(f"{endpoint}/complete", headers=origin, json=intent).json() == retry.json()


def test_replacement_keeps_original_backup_if_another_file_appears(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "media"
    show = root / "Show"
    show.mkdir(parents=True)
    target = show / "existing.mkv"
    target.write_bytes(b"original")
    owner, _, _ = make(root, {"save_path": str(show), "existing": True})
    staged = _staged(tmp_path, b"uploaded")
    files = owner.installation.files
    publish = files.publish_exclusive

    def occupy(source: Path, destination: Path) -> None:
        if destination == target:
            target.write_bytes(b"other")
        publish(source, destination)

    monkeypatch.setattr(files, "publish_exclusive", occupy)
    with pytest.raises(ValueError, match="其他操作占用"):
        owner.upload_for_episode_file(7, 1, "01.mkv", 8, staged=staged)
    assert target.read_bytes() == b"other"
    assert staged.read_bytes() == b"uploaded"
    assert next(show.glob(".existing.mkv.abupl-backup-*")).read_bytes() == b"original"
    assert next(show.glob("*.part")).read_bytes() == b"uploaded"
    assert len(list(owner.installation.media_upload_journal_dir.glob("*.json"))) == 1


def test_uninstalled_complete_uploads_still_count_towards_quota_and_expire(tmp_path, monkeypatch):
    from ab_monitor.services import uploads

    service, repository = _service(tmp_path)
    monkeypatch.setattr(uploads, "MAX_ACTIVE_UPLOADS_PER_USER", 1)
    row = service.create(OWNER, "uninstalled.mkv", 4, {})
    staged = Path(row["temp_path"])
    staged.write_bytes(b"ABCD")
    repository.update_upload_progress(row["id"], OWNER, 4)
    assert service.complete(OWNER, row["id"], {})["state"] == "uploaded"
    with pytest.raises(ValueError, match="上传任务过多"):
        service.create(OWNER, "other.mkv", 4, {})
    assert service.cleanup_stale_uploads(max_age_seconds=-10) == 1
    assert not staged.exists()
    assert repository.get_upload(row["id"], OWNER)["state"] == "expired"
    assert service.create(OWNER, "other.mkv", 4, {})["state"] == "uploading"


def test_keep_both_source_does_not_start_a_torrent_pointing_at_the_original(tmp_path: Path) -> None:
    root = tmp_path / "media"
    show = root / "Show"
    show.mkdir(parents=True)
    original = show / "01.mkv"
    original.write_bytes(b"old version")
    owner, trace, _ = make(root, {"save_path": str(show), "missing_qb": True})
    staged = _staged(tmp_path, b"new version")
    saved = owner.upload_for_source(
        {"torrent_id": 7}, original.name, 11, confirm_size_mismatch=True,
        conflict_policy="keep_both", staged=staged,
    )
    assert saved["kept_copy"]
    assert Path(saved["target"]).read_bytes() == b"new version"
    assert original.read_bytes() == b"old version"
    assert not any(row[0] in {"add_torrent", "pause"} for row in trace)
    assert saved["_qb_finalize"]["torrent_hashes"] == []


def test_failed_replacement_keeps_qb_paused_while_journal_can_publish(tmp_path, monkeypatch):
    root = tmp_path / "media"
    show = root / "Show"
    show.mkdir(parents=True)
    target = show / "01.mkv"
    target.write_bytes(b"original!")
    staged = _staged(tmp_path, b"0123456789")
    execution, trace, _ = make(root, {"save_path": str(show), "qb_state": "uploading"})
    files = execution.installation.files
    publish = files.publish_exclusive

    def fail_backup(source, destination):
        if source == target:
            raise OSError("backup temporarily unavailable")
        publish(source, destination)

    monkeypatch.setattr(files, "publish_exclusive", fail_backup)
    with pytest.raises(OSError, match="backup temporarily unavailable"):
        execution.upload_for_torrent("a" * 40, target.name, 10, staged=staged)
    assert target.read_bytes() == b"original!"
    assert "pause" in {row[0] for row in trace}
    assert "resume" not in {row[0] for row in trace}
    monkeypatch.setattr(files, "publish_exclusive", publish)
    assert execution.installation.recover_interrupted_media_uploads() == 1
    assert target.read_bytes() == b"0123456789"


@pytest.mark.parametrize("failure", ["before_backup", "after_backup"])
@pytest.mark.parametrize("trigger", ["worker", "resume", "another_install"])
@pytest.mark.parametrize("qb_change", ["active", "replaced"])
def test_interrupted_replacement_waits_for_original_qb_task_to_be_stopped(
    tmp_path, monkeypatch, failure, trigger, qb_change,
):
    root = tmp_path / "media"
    target = root / "Show" / "01.mkv"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"original!")
    staged = _staged(tmp_path, b"0123456789")
    owner, trace, _ = make(root, {"qb_state": "uploading"})
    installer = owner.installation
    captured = []
    publish = installer.files.publish_exclusive

    def fail_publication(source, destination):
        if (failure == "before_backup" and source == target) or (
            failure == "after_backup" and destination == target
        ):
            raise OSError("publication interrupted")
        publish(source, destination)

    monkeypatch.setattr(installer.files, "publish_exclusive", fail_publication)
    with pytest.raises(OSError, match="publication interrupted"):
        owner.upload_for_torrent(
            HASH, target.name, 10, staged=staged, consume_staged=False,
            prepare_publication=lambda result, plan: captured.append((result, plan)),
        )
    monkeypatch.setattr(installer.files, "publish_exclusive", publish)
    result, plan = captured[0]
    qb = owner._qb()
    qb.paused = qb_change == "replaced"
    torrents = qb.torrents

    def replaced():
        return [{**task, "added_on": 102} for task in torrents()]

    if qb_change == "replaced":
        monkeypatch.setattr(qb, "torrents", replaced)
    original = target if failure == "before_backup" else next(target.parent.glob("*.abupl-backup-*"))
    before = len(trace)

    if trigger == "worker":
        assert installer.recover_interrupted_media_uploads() == 0
    elif trigger == "resume":
        with pytest.raises(ValueError, match="qB"):
            owner.resume_prepared_upload(plan, result)
    else:
        another = target.with_name(".another-upload.part")
        another.write_bytes(b"other")
        with pytest.raises(ValueError, match="qB"):
            installer.install_uploaded_media(target, another, target.name)

    assert original.read_bytes() == b"original!"
    assert Path(plan["temporary"]).read_bytes() == b"0123456789"
    assert [effect[0] for effect in trace[before:]] == ["torrents"]

    monkeypatch.setattr(qb, "torrents", torrents)
    qb.paused = True
    assert installer.recover_interrupted_media_uploads() == 1
    assert target.read_bytes() == b"0123456789"
    assert not list(installer.media_upload_journal_dir.glob("*.json"))


def test_old_prepared_source_rejects_replaced_qb_task(tmp_path, monkeypatch):
    root = tmp_path / "media"
    root.mkdir()
    owner, trace, _ = make(root, {"missing_qb": True})
    staged = _staged(tmp_path, b"0123456789")
    plan_and_result = []

    def interrupted(*args, **kwargs):
        raise OSError("qB unavailable")

    qb = owner._qb()
    monkeypatch.setattr(qb, "add_torrent_bytes", interrupted)
    with pytest.raises(OSError, match="qB unavailable"):
        owner.upload_staged_for_intent(
            {"mode": "source", "torrent_id": 7}, staged, "01.mkv", 10, preserve_staged=True,
            prepare_publication=lambda result, plan: plan_and_result.append((plan, result)),
        )
    plan, result = plan_and_result[0]
    assert "_source_registration" in result
    target = Path(plan["target"])

    def inventory():
        return [{
            "hash": SOURCE_HASH, "save_path": "/downloads/Show", "content_path": str(target),
            "state": "pausedUP", "added_on": 404, "size": 10, "tags": "unrelated",
        }]

    monkeypatch.setattr(qb, "torrents", inventory)
    monkeypatch.setattr(qb, "add_torrent_bytes", lambda *a, **kw: pytest.fail("must not touch the unowned task"))
    with pytest.raises(ValueError, match="不属于本次来源上传"):
        owner.resume_prepared_upload(plan, result)
    assert target.read_bytes() == b"0123456789" and staged.exists()
    assert not any(row[0] in {"pause", "resume", "add_torrent"} for row in trace)


def test_recovered_publication_requires_the_sessions_original_target_identity(tmp_path):
    service, repository = _service(tmp_path)
    row = service.create(OWNER, "01.mkv", 10, {})
    upload = row["id"]
    target = tmp_path / "01.mkv"
    actual = (1, 20, 10, 30)
    repository.update_upload_progress(upload, OWNER, 10, metadata={
        "_prepared_publication": {
            "plan": {"target": str(target), "temporary_identity": list(actual)},
            "result": {"ok": True},
        },
    })
    part = Path(row["temp_path"])
    with pytest.raises(ValueError, match="身份不一致"):
        service.complete_recovered_publication(upload, OWNER, target, (1, 21, 10, 30), {"id": "job"})
    assert repository.get_upload(upload, OWNER)["state"] == "uploading"
    assert repository.active_upload_stats(OWNER) == (1, 10)
    assert part.exists()


@pytest.mark.parametrize("change", ["replacement", "symlink"])
def test_existing_upload_cannot_append_to_or_clean_up_an_unrelated_part(tmp_path, change):
    import io

    service, repository = _service(tmp_path)
    row = service.create(OWNER, "media.mkv", 10, {"resume_key": RESUME_KEY})
    part = Path(row["temp_path"])
    other = tmp_path / "independent.mkv"
    other.write_bytes(b"external")
    displaced = part.with_suffix(".kept")
    part.replace(displaced)
    if change == "symlink":
        part.symlink_to(other)
    else:
        part.write_bytes(b"external")
    with pytest.raises(ValueError, match="上传"):
        service.append(OWNER, row["id"], 0, io.BytesIO(b"altered"), 7)
    assert part.read_bytes() == b"external"
    assert repository.get_upload(row["id"], OWNER)["received_size"] == 0
    assert service.cleanup_stale_uploads(max_age_seconds=-1) == 1
    assert part.read_bytes() == b"external"
    assert other.read_bytes() == b"external"
    assert repository.get_upload(row["id"], OWNER)["state"] == "expired"


def test_async_chunk_rollback_uses_its_open_file_if_part_path_changes(tmp_path):
    import asyncio

    service, repository = _service(tmp_path)
    row = service.create(OWNER, "media.mkv", 10, {})
    part = Path(row["temp_path"])
    displaced = part.with_suffix(".kept")

    async def chunks():
        yield b"part"
        part.replace(displaced)
        part.write_bytes(b"external")
        raise OSError("request interrupted")

    with pytest.raises(OSError, match="request interrupted"):
        asyncio.run(service.append_stream(OWNER, row["id"], 0, chunks(), 10))
    assert part.read_bytes() == b"external"
    assert displaced.read_bytes() == b""
    assert repository.get_upload(row["id"], OWNER)["received_size"] == 0


@pytest.mark.parametrize("mode", [None, "episode"])
def test_completion_does_not_accept_an_unrelated_part_of_the_declared_size(tmp_path, mode):
    from ab_monitor.main import create_app
    from fastapi.testclient import TestClient

    origin = {"Origin": "http://testserver"}
    with TestClient(create_app(_app_config(tmp_path)), base_url="http://testserver") as client:
        assert client.post("/api/auth/setup", headers=origin, json={
            "username": "owner", "password": "correct-password-1",
        }).status_code == 200
        created = client.post("/api/v1/uploads", headers=origin, json={
            "filename": "01.mkv", "total_size": 10, "metadata": {"_part_identity": [0, 0]},
        }).json()["upload"]
        assert "_part_identity" not in created["metadata"]
        endpoint = f"/api/v1/uploads/{created['id']}"
        chunks = client.put(f"{endpoint}/chunks?index=0", headers=origin, content=b"0123456789")
        assert chunks.status_code == 200
        assert "_part_identity" not in chunks.json()["upload"]["metadata"]
        owner_id = client.get("/api/v1/auth/state").json()["user"]["id"]
        repository = client.app.state.runtime.repository
        row = repository.get_upload(created["id"], owner_id)
        part = Path(row["temp_path"])
        original = part.with_suffix(".original")
        part.replace(original)
        part.write_bytes(b"other-file")
        intent = {} if mode is None else {"mode": mode, "bangumi_id": 7, "episode": 1}
        response = client.post(f"{endpoint}/complete", headers=origin, json={"metadata": intent})
        assert response.status_code == 400
        assert part.read_bytes() == b"other-file" and original.read_bytes() == b"0123456789"
        assert repository.get_upload(created["id"], owner_id)["state"] == "uploading"


def test_legacy_session_without_part_identity_is_not_adopted_or_deleted(tmp_path):
    import json

    service, repository = _service(tmp_path)
    row = service.create(OWNER, "media.mkv", 10, {"resume_key": RESUME_KEY})
    old_part = Path(row["temp_path"])
    old_part.write_bytes(b"old contents")
    with repository.session() as db, db.begin():
        saved = db.get(ResumableUpload, row["id"])
        saved.metadata_json = json.dumps({"resume_key": RESUME_KEY})

    fresh = service.create(OWNER, "media.mkv", 10, {"resume_key": RESUME_KEY})
    assert fresh["id"] != row["id"]
    assert repository.get_upload(row["id"], OWNER)["state"] == "expired"
    assert old_part.read_bytes() == b"old contents"
