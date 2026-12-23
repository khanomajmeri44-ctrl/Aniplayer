from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest
from ab_monitor.api.bonus import build_bonus_router
from ab_monitor.api.guest_policy import guest_request_allowed
from ab_monitor.capabilities.web import BonusAccess
from ab_monitor.catalog.root_scan import scan_file_fingerprint
from ab_monitor.playback.bonus import category
from ab_monitor.playback.sources import PlaybackSourcesService
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from test_guest_access import _client


@pytest.mark.parametrize(
    "name,group",
    [
        ("Sample - 01.mkv", ""),
        ("Series S02E03 Ending.mp4", ""),
        ("Show - 05 - Opening.mkv", ""),
        ("Show SP02.mkv", ""),
        ("Show OVA 2.mp4", ""),
        ("Show [NCOP3].mkv", "OP / ED"),
        ("Ending 02.mp4", "OP / ED"),
        ("Show [In-story Anime PV].mkv", "PV / CM"),
        ("CM/01.mp4", "PV / CM"),
        ("Show [Voice Sample 02].mp4", "声音特典"),
        ("Menu 02.mkv", "菜单"),
        ("Drama CD/01.flac", "CD"),
        ("Specials/Bonus.mkv", "其他特典"),
    ],
)
def test_category(name, group):
    assert category(Path(name), {"episode": None if "Specials" in name else 2}) == group


def test_extra_routes_and_local_files(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    show = root / "Anime"
    album = show / "CD" / "Disc 1"
    album.mkdir(parents=True)
    track = album / "song.flac"
    track.write_bytes(b"123456")
    (album / "cover.jpg").write_bytes(b"not media")
    other = root / "different.mp3"
    other.write_bytes(b"hidden")
    (album / "link.mp3").symlink_to(other)
    (show / "CD2").symlink_to(root)
    rows = []
    for name in ["01.mp4", "SP01.mp4", "Trailer.webm", "OAD.mp4", "PV2.mp4", "[NCED].mkv", "[NCOP].mkv"]:
        p = show / name
        p.write_bytes(b"abcdef")
        rows.append(
            dict(
                kind="video",
                name=name,
                path_relative=name,
                completed=name != "PV2.mp4",
                episode=1 if name in ("01.mp4", "SP01.mp4") else None,
                _scanned_fingerprint=scan_file_fingerprint(name, p.stat()),
            )
        )
    rows[-1]["truncated"] = True
    rows[-2]["_scanned_fingerprint"] = "old"
    (album / "partial.mp3").write_bytes(b"incomplete")
    rows.append(dict(kind="audio", path_relative="CD/Disc 1/partial.mp3", completed=False))
    with (album / "sparse.flac").open("wb") as stream:
        stream.truncate(1024 * 1024)
    item = {"local": dict(paths=[str(show)], files=rows)}
    service = PlaybackSourcesService(
        configuration=lambda: SimpleNamespace(downloads_host=root),
        status=lambda i: item if i == 1 else None,
        refresh=lambda: None,
        validator=lambda _: False,
    )
    traffic = []
    user = {"allowed": True, "remaining": None}
    access = BonusAccess(service.bonus_material, lambda u: u["remaining"], lambda _, n: traffic.append(n), nullcontext)

    def watch():
        if not user["allowed"]:
            raise HTTPException(403)
        return user

    app = FastAPI()
    app.include_router(build_bonus_router(lambda: SimpleNamespace(web_playback=SimpleNamespace(bonus=access)), watch))
    prefix = "/api/v1/library/1/extras"
    with TestClient(app) as client:
        res = client.get(prefix)
        assert res.status_code == 200 and str(root) not in res.text
        by_name = {row["name"]: row for row in res.json()["items"]}
        assert set(by_name) == {"Trailer.webm", "OAD.mp4", "song.flac"}
        assert by_name["OAD.mp4"]["group"] == "OAD"
        url = prefix + "/" + by_name["song.flac"]["id"]
        assert guest_request_allowed("GET", url) and not guest_request_allowed("POST", url)
        with monkeypatch.context() as patch:
            patch.setattr("ab_monitor.playback.bonus._tracks", lambda _: pytest.fail("repeated album walk"))
            assert client.get(url, headers={"Range": "bytes=0-0"}).content == b"1"
            traffic.clear()
            rows.append(dict(kind="audio", path_relative="CD/Disc 1/song.flac", completed=False))
            assert client.get(url).status_code == 404
            rows.pop()
        assert client.head(url).headers["content-length"] == "6"
        assert client.get(url, headers={"Range": "bytes=99-"}).status_code == 416
        result = client.get(url, headers={"Range": "bytes=1-3"})
        assert result.status_code == 206 and result.content == b"234"
        assert result.headers["content-range"] == "bytes 1-3/6"
        assert traffic == [3]
        assert client.get(url.replace("/1/", "/2/")).status_code == 404
        user.update(remaining=2)
        assert client.get(url).status_code == 429
        assert client.get(url, headers={"Range": "bytes=0-"}).content == b"12"
        user.update(allowed=False)
        assert client.get(prefix).status_code == client.get(url).status_code == 403
        user.update(allowed=True, remaining=None)
        track.write_bytes(b"replaced")
        assert client.get(url).status_code == 404
        item["local"]["_smb_root_id"] = 5
        assert client.get(prefix).json()["items"] == []


def test_real_app_requires_login(tmp_path):
    with _client(tmp_path) as client:
        path = "/api/v1/library/99/extras"
        assert client.get(path).status_code == 404
        assert client.post("/api/auth/logout", json={}).status_code == 200
        assert client.get(path).status_code == 401


def test_unassigned_live_recordings_have_access_without_episode_numbers():
    assert category(Path("Band (Concert.2024-04-02).mkv"), {"episode": None}) == "Live"
    assert category(Path("Band (Concert.2024-04-02) [2].mkv"), {"episode": 2}) == ""
    assert category(Path("Band (Concert.2024-04-02) [PV].mkv"), {"episode": None}) == "PV / CM"
    assert category(Path("Live and Learn.mkv"), {"episode": None}) == ""


@pytest.mark.parametrize(("name", "group"), [
    ("[Team][Voyage][Movie][WEBRip].mp4", "Movie"),
    ("北岸 [劇場版] [1080p].mkv", "Movie"),
    ("Star Train [Voice Comic v3].mkv", "声音特典"),
    ("Star Train [Voice Drama].mkv", "声音特典"),
    ("Moviegoers S01.mkv", ""),
])
def test_named_companions_remain_separate_from_assigned_episodes(name, group):
    assert category(Path(name), {"episode": None}) == group
    assert category(Path(name), {"episode": 1}) == ""
