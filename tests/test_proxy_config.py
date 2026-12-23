from types import SimpleNamespace

import pytest
from ab_monitor import outbound_proxy as outbound


def config():
    return {"enabled": True, "protocol": "socks5", "host": "proxy.example", "port": 1080,
            "username": "a@b", "password": "p:/", "ai_domains": {"model.example": True}}


def test_function_route_is_not_hostname_based():
    assert hasattr(outbound, "proxy_for"), "function-purpose routing is missing"
    settings = SimpleNamespace(proxy_config=config())
    for purpose in ("bangumi", "mikan", "metadata", "subtitles", "tmdb", "opensubtitles", "agent_web"):
        assert outbound.proxy_for(settings, purpose, "https://unrelated-mirror.example/a")
    assert outbound.proxy_for(settings, "general", "https://mikanani.me/a") is None
    assert outbound.proxy_for(settings, "ai_model", "https://model.example/v1")
    assert outbound.proxy_for(settings, "ai_model", "https://other.example/v1") is None


def test_environment_does_not_configure_routes(monkeypatch):
    assert hasattr(outbound, "proxy_for"), "function-purpose routing is missing"
    monkeypatch.setenv("AB_MONITOR_PROXY", "http://secret@127.0.0.1:9999")
    assert outbound.proxy_for(SimpleNamespace(), "mikan", "https://mirror.example") is None


def test_asr_transcribe_defaults_to_proxy():
    settings = SimpleNamespace(proxy_config=config())
    assert outbound.proxy_for(settings, "asr_transcribe", "https://openrouter.ai/api/v1/audio/transcriptions")


def test_asr_direct_bypasses_proxy_for_asr_only():
    cfg = {**config(), "asr_direct": True}
    settings = SimpleNamespace(proxy_config=cfg)
    assert outbound.proxy_for(settings, "asr_transcribe", "https://openrouter.ai/api/v1/audio/transcriptions") is None
    # 其余 purpose 不受 asr_direct 影响, 语义保持
    assert outbound.proxy_for(settings, "mikan", "https://mikanani.me/a")
    assert outbound.proxy_for(settings, "bangumi", "https://bgm.tv/a")


def test_asr_direct_config_validation():
    assert outbound.validate_config({"asr_direct": True})["asr_direct"] is True
    assert outbound.validate_config({})["asr_direct"] is False
    with pytest.raises(ValueError):
        outbound.validate_config({"asr_direct": "yes"})


def test_config_validation_and_password_preservation():
    assert hasattr(outbound, "validate_config"), "proxy config validation is missing"
    old = outbound.validate_config(config())
    new = outbound.validate_config({"password": "", "port": 9999}, old)
    assert new["password"] == old["password"]
    assert outbound.validate_config({"clear_password": True}, old)["password"] == ""
    for bad in ({"port": True}, {"port": 0}, {"host": "https://a/path"}, {"enabled": "false"}, {"protocol": "file"}):
        with pytest.raises(ValueError):
            outbound.validate_config(bad, old)


def test_ai_domains_are_exact_normalized_hosts():
    assert hasattr(outbound, "validate_config"), "proxy config validation is missing"
    normalized = outbound.validate_config({**config(), "ai_domains": {"Model.Example.": True}})
    assert normalized["ai_domains"] == {"model.example": True}
    with pytest.raises(ValueError):
        outbound.validate_config({**config(), "ai_domains": {"https://model.example/a": True}})


def test_config_provider_result_is_cached_with_short_ttl():
    # 生产实测: proxy_for 处于图片本地化等高频路径, provider 每次全量重读
    # SQLite 会拖垮 worker 主循环与 web 连接池; provider 结果必须有秒级 TTL。
    calls = {"n": 0}

    def provider():
        calls["n"] += 1
        return {"enabled": False}

    settings = SimpleNamespace(proxy_config_provider=provider)
    assert outbound.config_for(settings) == {"enabled": False}
    for _ in range(50):
        assert outbound.config_for(settings) == {"enabled": False}
    assert calls["n"] == 1

    outbound.invalidate_proxy_config_cache(settings)
    assert outbound.config_for(settings) == {"enabled": False}
    assert calls["n"] == 2


def test_config_cache_never_touches_static_proxy_config():
    settings = SimpleNamespace(proxy_config={"enabled": False})
    outbound.invalidate_proxy_config_cache(settings)
    assert outbound.config_for(settings) == {"enabled": False}
    assert getattr(settings, outbound._PROXY_CONFIG_CACHE_ATTR, None) is None


def test_config_provider_failure_is_never_masked_by_cache():
    def provider():
        raise RuntimeError("db unavailable")

    settings = SimpleNamespace(proxy_config_provider=provider)
    with pytest.raises(RuntimeError):
        outbound.config_for(settings)


def test_shared_rss_keeps_explicit_purpose_and_download_provenance(tmp_path, monkeypatch):
    import io

    from ab_monitor.outbound_proxy import PurposeOpener

    import ab_bangumi_monitor as core
    settings = core.Settings.from_env()
    cache = core.JsonCache(tmp_path / 'cache.json')
    rss = core.RssClient(settings, cache)
    seen = []
    def open_request(self, *args, **kwargs):
        seen.append(self.purpose)
        return io.BytesIO(b'<rss><channel><item><title>Episode 01</title><enclosure url="https://files.example/a.torrent" /></item></channel></rss>')
    monkeypatch.setattr(PurposeOpener, 'open', open_request)
    # 本测试锁定 purpose 路由与出处标记; open_public 桩不做公网校验
    # (真实钉扎语义由 test_rss_pinned_transport 独立回归)。
    monkeypatch.setattr(PurposeOpener, 'open_public',
                        lambda self, request, *args, pin_target=None, **kwargs: open_request(self, request, **kwargs))
    rss.feed_items('https://mirror.example/feed', True, purpose='mikan')
    rss.feed_items('https://mirror.example/ordinary', True)
    assert seen == ['mikan', 'general']
    assert rss.registered_purpose('https://files.example/a.torrent') == 'mikan'


def test_uncached_image_has_local_proxy_url_when_enabled(tmp_path):
    import ab_bangumi_monitor as core
    settings = core.Settings.from_env()
    settings.proxy_config = config()
    mikan = core.MikanClient(settings, core.JsonCache(tmp_path / 'cache.json'), None)
    result = mikan.cached_cover_url('https://unrelated-mirror.example/image.jpg')
    assert result.startswith('/api/v1/media/image?')
    assert 'purpose=mikan' in result


def test_ai_primary_and_fallback_choose_their_own_domain():
    import ab_bangumi_monitor as core
    cfg = config()
    settings = SimpleNamespace(proxy_config=cfg)
    client = core.OpenAICompatClient({'ai': {'enabled': True, 'providers': [
        {'id': 'a', 'base_url': 'https://model.example/v1', 'model': 'a', 'api_key': 'synthetic'},
        {'id': 'b', 'base_url': 'https://other.example/v1', 'model': 'b', 'api_key': 'synthetic'},
    ]}}, route_settings=settings)
    assert client.proxy
    assert client.fallback.proxy is None
    cfg['ai_domains']['other.example'] = True
    assert outbound.proxy_for(client.fallback.opener.settings, 'ai_model', client.fallback.base_url)


def test_generic_ab_feed_does_not_inherit_mikan_route(tmp_path):
    import ab_bangumi_monitor as core
    rss = core.RssClient(core.Settings.from_env(), core.JsonCache(tmp_path / 'cache.json'))
    assert rss.source_purpose({'rss_link': 'https://mirror.example/ordinary.xml'}) == 'general'
    assert rss.source_purpose({'rss_link': 'https://unrelated.example/RSS/Bangumi?bangumiId=123&subgroupid=4'}) == 'mikan'


def test_localized_image_urls_are_idempotent(tmp_path):
    import ab_bangumi_monitor as core
    settings = core.Settings.from_env()
    settings.proxy_config = config()
    mikan = core.MikanClient(settings, core.JsonCache(tmp_path / 'cache.json'), None)
    for url in ('/static/mikan-cover/a.jpg', '/api/v1/media/image?purpose=mikan&url=https%3A%2F%2Fa.example%2Fa.jpg'):
        assert mikan.cached_cover_url(url) == url


def test_stale_mikan_feed_preserves_torrent_route(tmp_path, monkeypatch):
    import urllib.error

    import ab_bangumi_monitor as core
    settings = core.Settings.from_env()
    settings.bgm_retries = 1
    cache = core.JsonCache(tmp_path / 'cache.json')
    url = 'https://mirror.example/rss'
    cache.set('rss', url, [{'url': 'https://files.example/stale.torrent', 'name': 'Show 01'}])
    rss = core.RssClient(settings, cache)
    def fail(*args, **kwargs):
        raise urllib.error.URLError('unavailable')
    monkeypatch.setattr(outbound.PurposeOpener, 'open', fail)
    assert rss.feed_items(url, force_refresh=True, purpose='mikan')
    assert rss.registered_purpose('https://files.example/stale.torrent') == 'mikan'


def test_ai_cards_choose_routes_independently_even_on_same_domain():
    import ab_bangumi_monitor as core
    settings = SimpleNamespace(proxy_config=config())
    client = core.OpenAICompatClient({'ai': {'enabled': True, 'providers': [
        {'id': 'a', 'base_url': 'https://model.example/v1', 'model': 'a', 'api_key': 'synthetic', 'use_proxy': False},
        {'id': 'b', 'base_url': 'https://model.example/v1', 'model': 'b', 'api_key': 'synthetic', 'use_proxy': True},
    ]}}, route_settings=settings)
    assert client.proxy is None
    assert client.fallback.proxy


def test_ai_draft_test_preserves_card_proxy_selection_and_keys():
    import ab_bangumi_monitor as core
    current = core.AppSettingsStore.default_data(None)
    current['services'][outbound.CONFIG_KEY] = outbound.validate_config(config())
    current['ai']['providers'] = [{'id': 'one', 'base_url': 'https://model.example/v1', 'model': 'old', 'api_key': 'synthetic', 'use_proxy': False}]
    drafted = core.build_test_ai_settings(current, {'ai': {'providers': [{'id': 'one', 'base_url': 'https://model.example/v1', 'model': 'new', 'use_proxy': True}]}})
    assert drafted['ai']['providers'][0]['use_proxy'] is True
    assert drafted['ai']['providers'][0]['api_key'] == 'synthetic'
    assert current['ai']['providers'][0]['use_proxy'] is False
