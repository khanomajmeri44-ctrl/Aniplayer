import json
import subprocess
from types import SimpleNamespace

import pytest
from ab_monitor.agents import builtin_tools, release_evidence
from ab_monitor.agents.download_target import DownloadTarget
from ab_monitor.agents.import_report import ground_answer, indexed_tracks
from ab_monitor.aisubs.asr import provider_error
from ab_monitor.catalog.scan_delta import import_dirs, import_scope
from ab_monitor.playback.probe import MediaProbeService
from ab_monitor.rules.video_extras import video_extra
from test_agent_download_target import rig as rig
from test_media_scan_execution import fixture


def test_import_then_reconcile(tmp_path, monkeypatch):
    library, jobs, initial, rid = fixture(tmp_path)
    repo = library.repository
    base = library.capabilities.roots.host_path()
    library.run_scan_job(initial)
    prior = repo.get_root(rid)
    old = next(base.rglob("EP01.mp4"))
    old.unlink()
    directory = base / "New Show"
    directory.mkdir()
    video = directory / "EP03.mkv"
    video.write_bytes(b"fixture")
    scope = import_scope([prior], {"result": {"output_dirs": [str(directory)]}})
    assert scope == {str(rid): ["New Show"]}

    def enqueue(**options):
        return library.enqueue_scan([rid], owner=None, full=False, system_task=True, **options)["id"]

    job = enqueue(work_dirs=scope)
    assert job == enqueue(work_dirs=scope)
    entire = enqueue()
    assert entire != job
    calls = []
    library.capabilities.video_metadata = lambda path: calls.append(path) or {"subtitle_languages": ["chi", "eng"]}
    library.run_scan_job(job)
    row = jobs.get(job)["result"]["roots"][0]
    assert row["targeted"] and row["added"] == row["files"] == 1
    assert calls == [video]
    assert not any(r["missing_scans"] for r in repo.scan_index(rid, []).values())
    for field in ("next_scan_at", "last_scan_at"):
        assert repo.get_root(rid)[field] == prior[field]
    stats = indexed_tracks(library, {"files": [str(video), str(old), str(directory / "NCED02.mp4")]})
    assert stats == dict(main=2, indexed=1, checked=1, embedded=1, zh=1)
    monkeypatch.setattr(repo, "upsert_file", lambda *a: pytest.fail("unchanged file written"))
    library.run_scan_job(entire)
    assert jobs.get(entire)["result"]["roots"][0]["reused"] == 2
    assert calls == [video]
    assert sum(r["missing_scans"] for r in repo.scan_index(rid, []).values()) == 1


def test_negative_probe_receipt_is_bound_to_version(tmp_path):
    library, _jobs, initial, rid = fixture(tmp_path)
    calls = []
    library.capabilities.video_metadata = lambda p: calls.append(p) or {}
    library.run_scan_job(initial)
    row = library.scan_root(rid)
    assert row["reused"] == row["probe_pending"] == 2 and len(calls) == 2
    calls[0].write_bytes(b"replaced")
    assert library.scan_root(rid)["modified"] == 1 and len(calls) == 3
    library.scan_root(rid, full=True)
    assert len(calls) == 5


def test_scope_fallback(tmp_path):
    (tmp_path / "one").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "one")
    for name in ("..", "link", "missing", "one/../one", "."):
        assert not import_dirs(tmp_path, [name], "library", 5, [])
    assert not import_dirs(tmp_path, ["one"], "single", 5, [])


@pytest.mark.parametrize("name", ["[Voice Sample 01]", "Menu 2", "[In-story Anime PV]", "[NCOP01]", "映像特典"])
def test_extras(name):
    assert video_extra(f"Example {name}.mkv")
    assert not video_extra("Example SP03.mkv")
    assert not video_extra("Example - 01.mkv")


def test_prior_turn_private_expiring_provenance(rig, monkeypatch):
    ledger = release_evidence.SourceLedger
    saved = ledger(rig.repo, None, "user", "t")
    url = "https://example.org/remote.torrent"
    saved.add(url)
    saved.subjects.add(123)
    saved.save(rig.repo, "r")
    previous = dict(id="r", status="completed", owner_id="user", thread_id="t")
    for owner, thread, allowed in [("user", "t", True), ("other", "t", False), ("user", "x", False)]:
        context = SimpleNamespace(seen_urls=ledger(rig.repo, previous, owner, thread))
        assert not context.seen_urls
        assert release_evidence.witnessed(context, url) == allowed
        assert release_evidence.previously_seen(context, 123) == allowed
        assert not release_evidence.witnessed(context, url + "?changed")
    monkeypatch.setattr(release_evidence, "time", SimpleNamespace(time=lambda: float("inf")))
    assert not ledger(rig.repo, previous, "user", "t").old


@pytest.mark.parametrize(
    "files,ok", [(["01", "02", "PV"], True), (["02"], False), (["01", "03"], False), (["01", "S02E02"], False)]
)
def test_alias_manifest_before_trial(rig, monkeypatch, files, ok):
    title = "星际列车"
    alias = "Star Train"
    rig.monitor.bgm.subject = lambda *a, **kw: dict(id=123, name_cn=title, name=alias, eps=2)
    url = "https://example.org/download/12.torrent"
    source = dict(kind="torrent", label=alias + " (BD 1080p)", url=url)
    searches = []
    monkeypatch.setattr(
        rig.service, "web_resource_search", lambda q: searches.append(q) or ([source] if q == alias else [])
    )

    def encode(name):
        return str(len(name)).encode() + b":" + name.encode()

    entries = b"".join(b"d6:lengthi99e4:pathl" + encode(n + ".mkv") + b"ee" for n in files)
    torrent = b"d4:infod5:filesl" + entries + b"e4:name" + encode(alias) + b"ee"
    monkeypatch.setattr(builtin_tools, "fetch_public_bytes", lambda *a, **kw: (url, "", torrent))
    submitted = []

    def trial(*a, **kw):
        submitted.append(a[2])
        return builtin_tools.TrialResult("ok", winner={"state": "downloading"})

    monkeypatch.setattr(builtin_tools, "run_download_trial", trial)
    result = rig.download("下载星际列车全集", query=title, subject_id=123, candidate_url=url)
    assert searches == [title, alias]
    assert result["ok"] == ok and bool(submitted) == ok, result
    assert not release_evidence.eligible(DownloadTarget(title, 1, None, True, 2, (alias,)), dict(source, kind="magnet"))


def test_track_report_and_legacy_probe(tmp_path):
    path = tmp_path / "file.mkv"
    path.write_bytes(b"movie")
    data = json.dumps(
        {"streams": [{"codec_type": "video", "height": 720}, {"codec_type": "subtitle", "tags": {"language": "JPN"}}]}
    ).encode()
    service = MediaProbeService(
        configuration=lambda: SimpleNamespace(ffprobe_path="fake"),
        cache=None,
        probe=SimpleNamespace(run_probe=lambda *a, **kw: subprocess.CompletedProcess([], 0, data, b"")),
    )
    assert service.scan_metadata(path)["subtitle_languages"] == ["jpn"]
    assert "subtitle_languages" not in service.video_metadata(path)
    result = {"answer": "内封简中，全部可播"}
    ground_answer(result, {"files_downloaded": 1, "track_report": dict(main=1, indexed=1, checked=1, embedded=1, zh=0)})
    assert "0 个带中文" in result["answer"] and "全部可播" not in result["answer"]


@pytest.mark.parametrize("code,kind", [("invalid_api_key", "auth"), ("quota_exceeded", "quota"), ("arbitrary", "auth")])
def test_asr_401(code, kind):
    err = provider_error(401, json.dumps(dict(detail=dict(status=code, message="private"))).encode())
    assert err.kind == kind and "private" not in str(err)


def test_watcher_suppresses_only_exactly_indexed_change(tmp_path):
    from ab_monitor.services.media_watch import MediaChangeWatcher

    library, _jobs, initial, rid = fixture(tmp_path)
    library.run_scan_job(initial)
    repo = library.repository
    queued = []
    watcher = MediaChangeWatcher(
        lambda: repo.list_roots(include_scan_baseline=True),
        lambda ids, observation: queued.extend(ids),
        indexed=repo.matches_inventory,
        clock=lambda: 10000,
    )
    watcher.poll_once()
    directory = library.capabilities.roots.host_path() / "Added"
    directory.mkdir()
    path = directory / "EP09.mkv"
    path.write_bytes(b"new")
    assert library.scan_root(rid, work_dirs=[directory.name])["targeted"]
    watcher.poll_once()
    watcher.poll_once()
    assert not queued
    path.write_bytes(b"changed")
    watcher.poll_once()
    watcher.poll_once()
    assert queued == [rid]


def test_qb_completed_content_path_scopes_root_save_location():
    from ab_monitor.services.qb_scan_bridge import CompletionScanTracker

    tasks, calls = [], []
    tracker = CompletionScanTracker(
        lambda: tasks,
        lambda: [dict(id=2, downloader_path="/media", enabled=True)],
        lambda ids: calls.append((ids, None)),
        enqueue_scoped=lambda ids, scopes: calls.append((ids, scopes)),
        min_interval_seconds=0,
    )
    tracker.run_once()
    tasks.append(dict(state="uploading", hash="b" * 40, save_path="/media", content_path="/media/Title"))
    tracker.run_once()
    assert calls == [([2], {"2": ["Title"]})]


def test_two_turn_subject_reuse_and_alias_duplicate_guard(rig, monkeypatch):
    from test_agent_download_target import release

    rig.monitor.bgm.subject = lambda *a, **kw: dict(
        id=123, name_cn="星河旅行 第二季", name="Star Travel Season 2", eps=12
    )
    first = rig.run("查一下星河旅行第二季", [("search_bangumi", {"query": "星河旅行"})])
    enqueue = rig.service.enqueue
    monkeypatch.setattr(rig.service, "enqueue", lambda *a, **kw: enqueue(*a, thread_id=first["thread_id"], **kw))
    rig.sources.append(release("Star Travel Season 2 [01-12 合集]", "a"))
    rig.run(
        "下载星河旅行第二季全集",
        [
            ("load_skill", {"name": "anime_download_and_trial"}),
            ("download_best_release", {"query": "星河旅行 第二季", "subject_id": 123}),
        ],
    )
    assert len(rig.calls) == 1
    rig.rows[0]["name"] = "Star Travel Season 2 [01-12 合集]"
    result = rig.download("下载星河旅行第二季全集", query="星河旅行 第二季", subject_id=123)
    assert result["duplicate"] and len(rig.calls) == 1


@pytest.mark.parametrize("language", ["chi", None])
def test_real_import_subtitle_stream(tmp_path, language):
    import shutil

    from test_playback_probe_file_snapshot import _owners

    ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        pytest.skip("requires FFmpeg and FFprobe")
    metadata, _ = _owners(tmp_path, ffmpeg, ffprobe)
    video = tmp_path / "episode.mkv"
    cmd = [ffmpeg, "-v", "error", "-f", "lavfi", "-i", "color=s=160x90:r=1:d=2"]
    if language:
        track = tmp_path / "track.srt"
        track.write_text("1\n00:00:00,000 --> 00:00:01,000\n测试\n")
        cmd += [
            "-i",
            str(track),
            "-map",
            "0:v",
            "-map",
            "1:s",
            "-c:s",
            "srt",
            "-metadata:s:s:0",
            f"language={language}",
        ]
    subprocess.run([*cmd, "-c:v", "mpeg4", str(video)], check=True, capture_output=True, timeout=12)
    assert metadata.scan_metadata(video)["subtitle_languages"] == ([language] if language else [])
