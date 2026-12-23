"""Real runtime wiring must authorize the same library video for all resources."""
from __future__ import annotations

import asyncio
import json
import subprocess
from dataclasses import replace
from types import SimpleNamespace

import httpx
import pytest
from ab_monitor.integrations.dandanplay import DandanplayConfig
from ab_monitor.integrations.legacy import build_runtime
from ab_monitor.services.danmaku import DanmakuService
from runtime_test_support import graph_for, publish_catalog_snapshot
from test_media_library import root_values
from test_metadata_callers import config_for


@pytest.fixture
def library(tmp_path):
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    graph = graph_for(runtime)
    primary, secondary = tmp_path / "downloads", tmp_path / "library"
    primary.mkdir()
    secondary.mkdir()
    graph.settings.downloads_host = primary
    root = runtime.media_library.repository.create_root(root_values(secondary, name="Library"))
    video = secondary / "Anime E01.mkv"
    video.write_bytes(b"controlled-local-media")
    subtitle = secondary / "Anime E01.srt"
    subtitle.write_text("1\n00:00:01,000 --> 00:00:03,000\nLocal subtitle\n")
    publish_catalog_snapshot(runtime, {"items": [{
        "id": 7, "title": "Anime", "local": {"paths": [str(secondary)], "files": [
            {"kind": "video", "completed": True, "episode": 1, "relative": video.name}
        ]}
    }]})
    runtime.embedded_media.probe = SimpleNamespace(run_probe=lambda command, path, **kw:
        subprocess.CompletedProcess(command, 0, json.dumps({"streams": [{
            "index": 2, "codec_type": "subtitle", "codec_name": "subrip"
        }]}).encode(), b""))
    try:
        yield runtime, root, video, subtitle
    finally:
        runtime.close()


def test_subtitle_catalog_and_vtt_use_enabled_library_root(library):
    runtime, _, video, subtitle = library
    assert runtime.web_playback.video(7, 1, 0)["file"]["path"] == video
    catalog = runtime.subtitles.subtitle_payload(7, 1, 0)["subtitles"]
    assert {row["source"] for row in catalog} == {"embedded", "local"}
    local = next(row for row in catalog if row["source"] == "local")
    assert "Local subtitle" in runtime.subtitles.subtitle_vtt_payload(7, 1, 0, local["id"])
    assert subtitle.exists() and video.read_bytes() == b"controlled-local-media"


def test_danmaku_match_comments_use_real_runtime_library_guard(library):
    runtime, _, video, _ = library
    calls = []

    def handle(request):
        calls.append(request.url.path)
        if request.url.path == "/api/v2/match":
            return httpx.Response(200, json={"success": True, "isMatched": True, "matches": [{
                "episodeId": 1234, "animeTitle": "Anime", "episodeTitle": "1", "shift": 0
            }]})
        if request.url.path == "/api/v2/comment/1234":
            return httpx.Response(200, json={"comments": [{"cid": 1, "p": "1,1,16777215,u", "m": "Local comment"}]})
        raise AssertionError(request.url.path)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            service = DanmakuService(runtime.repository, runtime.danmaku, client)
            service.config = lambda: DandanplayConfig(True, "local", ("local-secret",), "", "1.0")
            try:
                return await service.get("local-user", 7, 1, 0)
            finally:
                await service.close()

    payload = asyncio.run(run())
    assert payload["state"] == "ready" and payload["comments"][0]["text"] == "Local comment"
    assert calls == ["/api/v2/match", "/api/v2/comment/1234"]
    assert video.read_bytes() == b"controlled-local-media"


@pytest.mark.parametrize("resource", ["subtitle", "danmaku"])
@pytest.mark.parametrize("revoke", ["disable", "symlink"])
def test_library_resource_guards_reject_revocation_and_escape(library, resource, revoke):
    runtime, root, video, _ = library
    if revoke == "disable":
        runtime.media_library.repository.patch_root(root["id"], {"enabled": False})
    else:
        outside = video.parent.parent / "private.mkv"
        outside.write_bytes(b"private")
        video.unlink()
        video.symlink_to(outside)
    # Keep the caller identity fixed, so the resource's own guard must reject it.
    if resource == "subtitle":
        with pytest.raises(ValueError):
            runtime.embedded_media.embedded_subtitle_assets(video)
    else:
        async def run():
            async with httpx.AsyncClient() as client:
                service = DanmakuService(runtime.repository, runtime.danmaku, client)
                service.capabilities = replace(runtime.danmaku,
                    video=lambda *args: {"file": {"path": video, "name": video.name}})
                with pytest.raises(ValueError):
                    await service._video(7, 1, 0)
        asyncio.run(run())


@pytest.mark.parametrize(("path_key", "exact_name"), [
    ("path_relative", "Anime E01.mkv "),
    ("relative", " Anime E01.mkv"),
])
def test_playback_selection_does_not_open_the_trimmed_sibling(library, path_key, exact_name):
    runtime, _, sibling, _ = library
    exact = sibling.with_name(exact_name)
    exact.write_bytes(b"the actual source")
    runtime.catalog_snapshot.latest_status["items"][0]["local"]["files"] = [
        {"kind": "video", "completed": True, "episode": 1, path_key: exact.name, "name": exact.name}
    ]

    selected = runtime.web_playback.video(7, 1, 0)["file"]
    assert selected["path"] == exact
    assert selected["path"].read_bytes() == b"the actual source"
    assert sibling.read_bytes() == b"controlled-local-media"
