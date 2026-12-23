"""Font behavior through the actual authenticated application routes."""

from types import SimpleNamespace

import pytest
from ab_monitor.api import ui_fonts
from ab_monitor.main import create_app
from fastapi.testclient import TestClient
from runtime_test_support import graph_for
from test_modern_architecture import config_for

STATIC = "/static/fonts/ui/"
API = "/api/v1/ui/fonts"
SAMPLE = b"\x00\x01\x00\x00" + b"\x00\x01" + bytes(48)
UPLOAD = SAMPLE + b"updated"


@pytest.fixture
def site(tmp_path, monkeypatch):
    builtins = tmp_path / "immutable"
    builtins.mkdir()
    (builtins / "Book.ttf").write_bytes(SAMPLE)
    monkeypatch.setattr(ui_fonts, "BUNDLED", builtins)
    with TestClient(create_app(config_for(tmp_path))) as client:
        root = graph_for(client.app.state.runtime).settings.static_dir / "fonts"
        name = STATIC + "Book.ttf"
        assert client.get(name).status_code == 401
        assert client.head(name).status_code == 401
        assert client.get(API).status_code == 401
        assert client.post("/api/auth/setup", headers={"Origin": "http://testserver"},
                           json={"username": "owner", "password": "correct-password"}).status_code == 200
        yield SimpleNamespace(client=client, builtins=builtins, fonts=root, uploads=root / "ui", url=name)


def test_bundled_font_override_revalidation_delete_and_fallback(site):
    client = site.client
    assert client.get(API).json() == {"ok": True, "fonts": []}
    assert not site.uploads.exists()
    base = client.get(site.url)
    assert base.status_code == 200 and base.content == SAMPLE
    assert base.headers["cache-control"] == "private, no-cache"
    old = base.headers["etag"]
    assert client.head(site.url).headers["content-length"] == str(len(SAMPLE))
    assert client.get(site.url, headers={"If-None-Match": f'"ignored", W/{old}'}).status_code == 304
    partial = client.get(site.url, headers={"Range": "bytes=0-3"})
    assert partial.status_code == 206 and partial.content == SAMPLE[:4]
    assert client.delete(API + "/Book").status_code == 404
    response = client.post(API, params={"filename": "Book.TTF"}, content=UPLOAD)
    assert response.status_code == 200
    assert response.json()["fonts"] == [{
        "id": "Book", "name": "Book", "family": "UIFont-Book", "format": "ttf",
        "url": site.url, "size": len(UPLOAD),
    }]
    override = client.get(site.url, headers={"If-None-Match": old})
    assert override.content == UPLOAD and override.headers["etag"] != old
    assert sorted(p.name for p in site.uploads.iterdir()) == ["Book.ttf"]
    assert client.delete(API + "/Book").json() == {"ok": True, "fonts": []}
    assert client.get(site.url, headers={"If-None-Match": override.headers["etag"]}).content == SAMPLE
    assert (site.builtins / "Book.ttf").read_bytes() == SAMPLE


def test_uploads_do_not_extend_the_static_namespace_or_modify_preview_or_subtitle_fonts(site):
    client = site.client
    previews = site.uploads / "previews"
    previews.mkdir(parents=True)
    (previews / "subset.woff2").write_bytes(b"web")
    (site.fonts / "Subtitle.ttf").write_bytes(SAMPLE)
    assert client.get("/static/fonts/Subtitle.ttf").content == SAMPLE
    assert client.get(STATIC + "previews/subset.woff2").content == b"web"
    for name in ("../Book.ttf", "other/Book.ttf", "bad\\Book.ttf", "blank.ttf.tmp", "X" * 49 + ".ttf", "file.txt"):
        assert client.post(API, params={"filename": name}, content=SAMPLE).status_code == 422
    for name in (".hidden.ttf", "previews/%2e%2e%2fBook.ttf", "Book.ttc", "Book.ttf.tmp", "sub/Book.ttf"):
        assert client.get(STATIC + name).status_code == 404
    for suffix, header in (("otf", b"OTTO"), ("ttc", b"ttcf"), ("woff", b"wOFF"), ("woff2", b"wOF2")):
        name = f"sample{suffix}.{suffix}"
        assert client.post(API, params={"filename": name}, content=b"wrong-format").status_code == 422
        payload = header + bytes(64)
        assert client.post(API, params={"filename": name}, content=payload).status_code == 200
        assert client.get(STATIC + name).content == payload
    assert len(client.get(API).json()["fonts"]) == 4
    assert client.delete(API + "/Subtitle").status_code == 404
    assert (site.fonts / "Subtitle.ttf").read_bytes() == SAMPLE


@pytest.mark.parametrize("where", ["ui", "fonts", "leaf", "inside"])
def test_linked_paths_are_neither_exposed_nor_written_or_deleted(site, tmp_path, where):
    client = site.client
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    target = outside / "Book.ttf"
    target.write_bytes(SAMPLE)
    if where in ("ui", "fonts"):
        directory = site.uploads if where == "ui" else site.fonts
        directory.parent.mkdir(parents=True, exist_ok=True)
        directory.symlink_to(outside, target_is_directory=True)
    else:
        site.uploads.mkdir(parents=True, exist_ok=True)
        if where == "inside":
            target = site.uploads / "Other.ttf"
            target.write_bytes(SAMPLE)
        (site.uploads / "Book.ttf").symlink_to(target)
    assert client.get(site.url).status_code == 404
    assert all(row["id"] != "Book" for row in client.get(API).json()["fonts"])
    assert client.post(API, params={"filename": "Book.ttf"}, content=UPLOAD).status_code == 422
    assert client.delete(API + "/Book").status_code == 404
    assert target.read_bytes() == SAMPLE


def test_invalid_lengths_are_bounded_before_publication(site, monkeypatch):
    client = site.client
    monkeypatch.setattr(ui_fonts, "_MAX_BYTES", len(UPLOAD))
    for length, status in (("bad", 400), ("1", 400), ("0", 413), (str(len(SAMPLE)+1), 400),
                           (str(len(UPLOAD)+1), 413)):
        result = client.post(API, params={"filename": "Book.ttf"},
                             headers={"Content-Length": length}, content=SAMPLE)
        assert result.status_code == status
    assert client.get(API).json()["fonts"] == []
    assert client.get(site.url).content == SAMPLE


def test_viewer_can_render_but_cannot_manage_fonts(site):
    client = site.client
    login = {"username": "observer", "password": "observer-pass-123"}
    assert client.post("/api/users", json={**login, "permissions": ["monitor.view"]}).status_code == 200
    client.cookies.clear()
    assert client.post("/api/auth/login", headers={"Origin": "http://testserver"}, json=login).status_code == 200
    assert client.get(API).status_code == 200 and client.get(site.url).content == SAMPLE
    assert client.post(API, params={"filename": "Book.ttf"}, content=UPLOAD).status_code == 403
    assert client.delete(API + "/Book").status_code == 403
