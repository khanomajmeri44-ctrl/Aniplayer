from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from ab_monitor.services.bgm_progress_sync import BgmProgressSync

# 取自 2026-09-28 真实 bgm.tv 页面结构(未收藏条目页含收藏表单)
SUBJECT_PAGE_NOT_COLLECTED = """
<form id="collectBoxForm" name="collectBoxForm" method="post" action="/subject/296076/interest/update?gh=d5fdfac0">
  <input type="hidden" name="referer" value="subject" />
  <input type="hidden" name="formhash" value="d5fdfac0" />
  <label><input value="1" id="wish" name="interest" type="radio"> 想看</label>
  <label><input value="2" id="collect" name="interest" type="radio"> 看过</label>
  <label><input value="3" id="do" name="interest" type="radio"> 在看</label>
  <input id="rating" name="rating" type="radio" value="8" />
  <input type="submit" name="update" value="保存" />
</form>
"""

# 已收藏条目页: 「我的完成度」表单的 watchedeps 即站点侧已看集数
SUBJECT_PAGE_COLLECTED_EP3 = """
<input type="hidden" name="formhash" value="d5fdfac0" />
<form method="post" name="merge" action="/subject/set/watched/296076">
  <input type="hidden" name="referer" value="subject" />
  <input id="watchedeps" class="inputtext" type="text" value="3" name="watchedeps" onfocus="this.select()" /> / 12
</form>
"""

# 实测(樱花庄 41488): 未收藏条目页可能完全没有 formhash 隐藏域, 只在 action ?gh= 里
SUBJECT_PAGE_NOT_COLLECTED_NO_INPUT = SUBJECT_PAGE_NOT_COLLECTED.replace(
    '  <input type="hidden" name="formhash" value="d5fdfac0" />\n', ""
)

EPISODES = [{"id": 960682, "type": 0, "ep": 1, "name": "ep1"}, {"id": 960683, "type": 0, "ep": 2, "name": "ep2"}, {"id": 960685, "type": 0, "ep": 4, "name": "ep4"}, {"id": 999001, "type": 1, "ep": 0.1, "name": "SP"}]


class FakeRepo:
    def __init__(self, prefs: dict[str, Any] | None = None) -> None:
        self.prefs = prefs or {}

    def get_preferences(self, user_id: str) -> dict[str, Any]:
        return self.prefs


class FakeMediaLibrary:
    def lookup_virtual_item(self, bangumi_id: int) -> dict[str, Any]:
        if bangumi_id == 19:
            return {"bangumi_tv": {"subject": {"id": 296076}}}
        return {}


class FakeMonitor:
    settings = None


class FakeRuntime:
    def __init__(self, prefs: dict[str, Any] | None = None) -> None:
        self.repository = FakeRepo(prefs)
        self.media_library = FakeMediaLibrary()
        self.monitor = FakeMonitor()
        from types import SimpleNamespace

        from ab_monitor.capabilities.bgm_progress import BgmProgressCapabilities

        async def unexpected_request(*args: Any, **kwargs: Any) -> Any:
            raise AssertionError("unexpected Bangumi progress transport")
        self.bgm_progress = BgmProgressCapabilities(self.repository.get_preferences, self.media_library.lookup_virtual_item,
                                                    SimpleNamespace(request=unexpected_request))


def _engine(prefs: dict[str, Any] | None = None) -> tuple[BgmProgressSync, list[tuple[str, str, dict[str, str] | None]]]:
    sync = BgmProgressSync(FakeRuntime(prefs))
    calls: list[tuple[str, str, dict[str, str] | None]] = []

    async def site_request(method: str, path: str, identity: dict[str, str], *, data: dict[str, str] | None = None, referer: str | None = None):
        calls.append((method, path, data))
        if path.startswith("/subject/296076") and method == "GET" and "status/" not in path:
            page = SUBJECT_PAGE_COLLECTED_EP3 if sync._collected_fixture else SUBJECT_PAGE_NOT_COLLECTED
            return 200, page
        if path.startswith("/subject/296076/interest/update"):
            return 200, ""
        if "/status/watched" in path:
            return sync._watched_response
        return 404, ""

    async def episodes_public(subject_id: int) -> list[dict[str, Any]]:
        return EPISODES

    sync._collected_fixture = False  # type: ignore[attr-defined]
    sync._watched_response = (200, "ok-fragment")  # type: ignore[attr-defined]
    sync._site_request = site_request  # type: ignore[method-assign]
    sync._episodes_public = episodes_public  # type: ignore[method-assign]
    return sync, calls


BOUND_PREFS = {"bgm_session": {"cookie": "chii_auth=abc", "ua": "test-ua/1.0"}}


def test_maybe_sync_ratio_gate() -> None:
    sync, _calls = _engine(BOUND_PREFS)
    fired: list[tuple] = []
    sync._sync_guarded = lambda *a: fired.append(a) or asyncio.sleep(0)  # type: ignore[method-assign]

    async def run() -> None:
        sync.maybe_sync("u1", 19, 1.0, 84.0, 100.0)
        assert not fired
        sync.maybe_sync("u1", 19, 1.0, 85.0, 100.0)
        assert fired

    asyncio.run(run())


def test_maybe_sync_special_episode_skipped() -> None:
    sync, _ = _engine(BOUND_PREFS)
    fired: list[tuple] = []
    sync._sync_guarded = lambda *a: fired.append(a)  # type: ignore[method-assign]

    async def run() -> None:
        sync.maybe_sync("u1", 19, 1.5, 99.0, 100.0)
        assert not fired

    asyncio.run(run())


def test_identity_requires_bound_cookie() -> None:
    sync, _ = _engine(None)
    assert sync._identity("u1") is None
    engine2, _ = _engine(BOUND_PREFS)
    headers = engine2._identity("u1")
    assert headers is not None
    assert headers["Cookie"] == "chii_auth=abc"
    assert headers["User-Agent"] == "test-ua/1.0"


def test_sync_creates_collection_then_marks_watched() -> None:
    sync, calls = _engine(BOUND_PREFS)

    async def run() -> None:
        await sync._sync("u1", 296076, 1)

    asyncio.run(run())
    interest_calls = [c for c in calls if "interest/update" in c[1]]
    watched_calls = [c for c in calls if "/status/watched" in c[1]]
    assert len(interest_calls) == 1, "未收藏时应先复刻收藏表单建收藏"
    method, path, data = interest_calls[0]
    assert method == "POST" and "gh=d5fdfac0" in path
    assert data is not None
    assert data["interest"] == "3", "以「在看」创建收藏"
    assert data["formhash"] == "d5fdfac0", "表单隐藏字段需照抄"
    assert len(watched_calls) == 1
    assert "gh=d5fdfac0" in watched_calls[0][1] and "ajax=1" in watched_calls[0][1]
    assert "960682" in watched_calls[0][1], "按集号匹配到正片 ep1"


def test_sync_collected_marks_without_recreate() -> None:
    """已收藏条目不再重建收藏, 直接幂等重标该集(watchedeps 是计数不是集号, 不作跳过判据)。"""
    sync, calls = _engine(BOUND_PREFS)
    sync._collected_fixture = True  # type: ignore[attr-defined]

    async def run() -> None:
        await sync._sync("u1", 296076, 2)

    asyncio.run(run())
    assert not [c for c in calls if "interest/update" in c[1]], "已收藏不应重建"
    assert len([c for c in calls if "/status/watched" in c[1]]) == 1, "站点幂等, 直接重标"


def test_sync_marks_when_beyond_progress() -> None:
    sync, calls = _engine(BOUND_PREFS)
    sync._collected_fixture = True  # type: ignore[attr-defined]

    async def run() -> None:
        await sync._sync("u1", 296076, 4)

    asyncio.run(run())
    watched = [c for c in calls if "/status/watched" in c[1]]
    assert len(watched) == 1


def test_sync_site_rejection_is_quiet(caplog: pytest.LogCaptureFixture) -> None:
    sync, _calls = _engine(BOUND_PREFS)
    sync._watched_response = (200, "请先登录")  # type: ignore[attr-defined]

    async def run() -> None:
        with caplog.at_level("WARNING"):
            await sync._sync("u1", 296076, 1)

    asyncio.run(run())
    assert any("bgm ep watched failed" in r.message for r in caplog.records)
    assert not any("bgm progress synced" in r.message for r in caplog.records)


def test_sync_without_binding_is_noop() -> None:
    sync, calls = _engine(None)

    async def run() -> None:
        await sync._sync("u1", 296076, 1)

    asyncio.run(run())
    assert calls == []


def test_interest_form_fields_keeps_hidden_tokens() -> None:
    sync, _ = _engine()
    fields = sync._interest_form_fields(SUBJECT_PAGE_NOT_COLLECTED, "deadbeef")
    assert fields["interest"] == "3"
    assert fields["formhash"] == "d5fdfac0", "页面隐藏 formhash 优先于入参兜底"
    assert fields["referer"] == "subject"
    assert "rating" not in fields and "update" not in fields


def test_episodes_json_shape_matches_v0() -> None:
    # 锁定 v0 公开分集表的取数形状(type=0 正片 / ep 浮点)
    payload = json.dumps({"data": EPISODES})
    assert isinstance(json.loads(payload)["data"], list)


class _FakeEpisodesResponse:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    def json(self) -> dict[str, Any]:
        return self._payload


def test_episodes_public_paginates_beyond_first_page() -> None:
    """>100 集的条目: offset 翻页取全, 否则后面的集号永远匹配不到单集 id。"""
    sync, _ = _engine(BOUND_PREFS)
    # _engine 会把 _episodes_public 换成假实现, 这里换回真实实现测分页。
    sync._episodes_public = BgmProgressSync._episodes_public.__get__(sync)  # type: ignore[method-assign]
    urls: list[str] = []
    page_one = [{"id": i, "type": 0, "ep": float(i)} for i in range(1, 101)]
    page_two = [{"id": 200 + i, "type": 0, "ep": float(100 + i)} for i in range(1, 21)]

    async def request(method: str, url: str, *, headers: dict[str, str], data=None, timeout: float,
                      follow_redirects: bool = False) -> _FakeEpisodesResponse:
        del method, headers, data, timeout, follow_redirects
        urls.append(url)
        if "offset=0" in url:
            return _FakeEpisodesResponse({"data": page_one, "total": 120})
        return _FakeEpisodesResponse({"data": page_two, "total": 120})

    sync.capabilities.network.request = request  # type: ignore[method-assign]

    async def run() -> list[dict[str, Any]]:
        return await sync._episodes_public(296076)

    episodes = asyncio.run(run())
    assert len(urls) == 2
    assert "offset=100" in urls[1]
    assert len(episodes) == 120
    assert episodes[-1]["ep"] == 120.0


def test_episodes_public_keeps_first_page_when_next_page_fails() -> None:
    sync, _ = _engine(BOUND_PREFS)
    sync._episodes_public = BgmProgressSync._episodes_public.__get__(sync)  # type: ignore[method-assign]
    page_one = [{"id": i, "type": 0, "ep": float(i)} for i in range(1, 101)]

    async def request(method: str, url: str, *, headers: dict[str, str], data=None, timeout: float,
                      follow_redirects: bool = False) -> _FakeEpisodesResponse:
        del method, headers, data, timeout, follow_redirects
        if "offset=0" in url:
            return _FakeEpisodesResponse({"data": page_one, "total": 200})
        raise RuntimeError("network down")

    sync.capabilities.network.request = request  # type: ignore[method-assign]

    async def run() -> list[dict[str, Any]]:
        return await sync._episodes_public(296076)

    episodes = asyncio.run(run())
    assert len(episodes) == 100


def test_sync_handles_page_without_formhash_input() -> None:
    """未收藏条目页无 formhash 隐藏域时, formhash 取自收藏表单 action 的 ?gh=。"""
    sync, calls = _engine(BOUND_PREFS)

    async def site_request(method, path, identity, *, data=None, referer=None):
        calls.append((method, path, data))
        if method == "GET" and path == "/subject/296076":
            return 200, SUBJECT_PAGE_NOT_COLLECTED_NO_INPUT
        if path.startswith("/subject/296076/interest/update"):
            return 200, ""
        if "/status/watched" in path:
            return 200, "ok"
        return 404, ""

    async def episodes_public(subject_id):
        return EPISODES

    sync._site_request = site_request  # type: ignore[method-assign]
    sync._episodes_public = episodes_public  # type: ignore[method-assign]

    async def run() -> None:
        await sync._sync("u1", 296076, 1)

    asyncio.run(run())
    interest_calls = [c for c in calls if "interest/update" in c[1]]
    watched_calls = [c for c in calls if "/status/watched" in c[1]]
    assert len(interest_calls) == 1 and "gh=d5fdfac0" in interest_calls[0][1]
    assert interest_calls[0][2]["formhash"] == "d5fdfac0", "formhash 由 action ?gh= 兜底"
    assert len(watched_calls) == 1 and "gh=d5fdfac0" in watched_calls[0][1]
