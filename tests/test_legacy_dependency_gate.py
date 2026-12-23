"""Reverse fixtures for the whole legacy boundary, separate from task G1."""

from __future__ import annotations

import runpy
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "source",
    [
        "runtime.job_execution.jobs.recover_after_restart(requeue=True)",
        "x = runtime.job_execution\nx.jobs.claim(1)",
        "x = runtime.job_execution\ngetattr(x, 'jobs')",
        "runtime.job_execution._engine",
        "runtime.monitor.status_snapshot()",
        "rt._monitor.status_snapshot()",
        "x = runtime.auth\nx.list_users()",
        "x = runtime.settings\nprint(x)",
        "name = '_monitor'\ngetattr(runtime, name)",
        "name = 'mon' + 'itor'\ngetattr(runtime, name)",
        "name = 'monitor'\nread = getattr\nread(runtime, name)",
        "from builtins import getattr as read\nread(rt, '_legacy')",
        "import builtins as b\nb.getattr(rt, 'auth')",
        "getattr(runtime, request.field)",
        "runtime.cache._read('background_jobs', 'items', 60)",
        "runtime.research.model()._json([])",
        "runtime.downloads.retry.__self__",
        "runtime.jobs.agent.execution._service",
        "vars(runtime)",
        "object.__getattribute__(runtime, 'monitor')",
        "runtime.repository.get_cache_entry(namespace='background_jobs', key='items')",
        "import sys\nsys.modules['ab_monitor_legacy_core']",
        "import sys\nsys.modules.get('ab_monitor_legacy_core')",
        "import sys as registry\nregistry.modules.get('ab_bangumi_monitor')",
        "import sys\nlookup = sys.modules.get\nlookup('ab_monitor_legacy_core')",
        "from sys import modules as registry\nregistry.get('ab_monitor_legacy_core')",
        "import sys\nregistry = sys.modules\nregistry.get('ab_monitor_legacy_core')",
        "import sys\nregistry = sys.modules\nregistry['ab_monitor_legacy_core']",
        "import ab_monitor.jobs.store as raw\nraw.SqliteJobStore",
        "from ab_monitor.jobs.store import LifetimeJobStore",
        "import ab_monitor.jobs.store as raw\ngetattr(raw, 'LifetimeJobStore')",
        "runtime.__dict__['_monitor']",
        "import ab_bangumi_monitor as core",
        "from ab_monitor.integrations.legacy import load_legacy_module",
        "from ab_monitor.jobs import SqliteJobStore",
        "runtime.repository.get_cache_entry('background_jobs', 'items')",
        "ns = 'background_' + 'jobs'\nruntime.repository.set_cache(ns, 'items', {})",
        "import importlib\nimportlib.import_module('ab_monitor_legacy_core')",
        "from ab_monitor.repositories.models import CacheEntry\nprint(CacheEntry)",
        "subject = monitor.bgm.subject(19)",
        "wrapper = monitor.bgm\nwrapper.subject(19)",
        "getattr(monitor, 'bgm').subject(19)",
        "adapter = LegacyMediaMetadataAdapter(monitor.bgm.search_subject, monitor.bgm.subject, monitor.bgm.episodes)",
        "import ab_bangumi_monitor as legacy_core\nclient = legacy_core.BangumiClient(None, None)",
        "cover = monitor.mikan.cached_cover_url('https://mikanani.me/a.webp')",
        "fetched = monitor.mikan.prefetch_cover('https://mikanani.me/a.webp')",
        "path = monitor.mikan.image_cache_path('https://mikanani.me/a.webp')",
        "facade = monitor.mikan\nfacade.prefetch_cover('https://mikanani.me/a.webp')",
        "name = 'mikan'\ngetattr(monitor, name).prefetch_cover('https://mikanani.me/a.webp')",
    ],
)
def test_gate_rejects_wide_objects_reflection_import_and_storage(tmp_path: Path, source: str) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    target = tmp_path / "backend/ab_monitor/services/new.py"
    target.parent.mkdir(parents=True)
    target.write_text(source)
    assert checker["main"](["--root", str(tmp_path)]) == 1


def test_gate_does_not_exempt_entire_composition_file(tmp_path: Path) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    target = tmp_path / "backend/ab_monitor/integrations/legacy.py"
    target.parent.mkdir(parents=True)
    target.write_text("def accidental(runtime):\n    return runtime.monitor\n")
    assert checker["main"](["--root", str(tmp_path)]) == 1


def test_gate_rejects_bangumi_facade_even_in_composition(tmp_path: Path) -> None:
    """回退包装负例: 组装文件自己也不许绕过新服务调用旧门面。"""
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    target = tmp_path / "backend/ab_monitor/integrations/legacy.py"
    target.parent.mkdir(parents=True)
    target.write_text("def build_runtime(config):\n    return monitor.bgm.subject(1)\n")
    assert checker["main"](["--root", str(tmp_path)]) == 1


def test_gate_allows_bangumi_service_composition(tmp_path: Path) -> None:
    """正例: 新组装直接持有独立元数据服务, 不再经过旧门面。"""
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    target = tmp_path / "backend/ab_monitor/runtime/factory.py"
    target.parent.mkdir(parents=True)
    target.write_text("def build_runtime(config):\n    return graph.clients.metadata.subject(19)\n")
    assert checker["main"](["--root", str(tmp_path)]) == 0


@pytest.mark.parametrize(
    "path,source",
    [
        (
            "backend/ab_monitor/services/new.py",
            "from operator import attrgetter as read\nread('mikan')(monitor).prefetch_cover('https://mikanani.me/a.webp')\n",
        ),
        (
            "backend/ab_monitor/services/new.py",
            "from operator import attrgetter\nattrgetter('mikan.images')(monitor).prefetch_cover('https://mikanani.me/a.webp')\n",
        ),
        (
            "backend/ab_monitor/services/new.py",
            "cover = monitor.mikan.images.cached_cover_url('https://mikanani.me/a.webp')\n",
        ),
        ("tools/diagnose.py", "monitor.mikan.images.prefetch_cover('https://mikanani.me/a.webp')"),
    ],
)
def test_gate_rejects_mikan_facade_escape_everywhere(tmp_path: Path, path: str, source: str) -> None:
    """图片门面逃逸: .mikan.images 只在组装文件放行, 其余位置一律拒绝。"""
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    (tmp_path / "backend/ab_monitor").mkdir(parents=True)
    target = tmp_path / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(source)
    assert checker["main"](["--root", str(tmp_path)]) == 1


def test_gate_allows_mikan_images_and_catalog_service_in_composition(tmp_path: Path) -> None:
    """Only the new domain services can supply image and HTML rules."""
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    target = tmp_path / "backend/ab_monitor/runtime/factory.py"
    target.parent.mkdir(parents=True)
    target.write_text(
        "def build_runtime(config):\n"
        "    service = graph.clients.covers\n"
        "    url = service.cached_cover_url('https://mikanani.me/a.webp')\n"
        "    html = graph.clients.catalog.search('title')\n"
        "    return url, html\n"
    )
    assert checker["main"](["--root", str(tmp_path)]) == 0


@pytest.mark.parametrize(
    "body",
    [
        "return monitor.mikan.search('title')",
        "return monitor.mikan.prefetch_calendar_assets()",
        "client = monitor.mikan\n    return client.detail(123)",
        "return getattr(monitor.mikan, 'search')('title')",
    ],
)
def test_gate_rejects_legacy_catalog_rules_in_composition(tmp_path: Path, body: str) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    target = tmp_path / "backend/ab_monitor/integrations/legacy.py"
    target.parent.mkdir(parents=True)
    target.write_text("def build_runtime(config):\n    " + body + "\n")
    assert checker["main"](["--root", str(tmp_path)]) == 1


def test_gate_rejects_duplicate_mikan_rule_in_old_core(tmp_path: Path) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    (tmp_path / "backend/ab_monitor").mkdir(parents=True)
    (tmp_path / "ab_bangumi_monitor.py").write_text("def validate_mikan_id(value):\n    return int(value)\n")
    assert checker["main"](["--root", str(tmp_path)]) == 1


def test_gate_allows_fixed_compatibility_export_for_mikan_rule(tmp_path: Path) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    (tmp_path / "backend/ab_monitor").mkdir(parents=True)
    (tmp_path / "ab_bangumi_monitor.py").write_text(
        "def validate_mikan_id(value):\n    return _mikan_parsing.validate_mikan_id(value)\n"
    )
    assert checker["main"](["--root", str(tmp_path)]) == 0


def test_gate_rejects_old_image_method_names_in_composition(tmp_path: Path) -> None:
    """组装文件自己也不许绕过新服务调用门面旧图片方法。"""
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    target = tmp_path / "backend/ab_monitor/integrations/legacy.py"
    target.parent.mkdir(parents=True)
    target.write_text(
        "def build_runtime(config):\n    return monitor.mikan.prefetch_cover('https://mikanani.me/a.webp')\n"
    )
    assert checker["main"](["--root", str(tmp_path)]) == 1


@pytest.mark.parametrize(
    "path,source",
    [
        ("backend/ab_monitor/services/new.py", "def direct(monitor):\n    return monitor.bgm.service.subject(19)\n"),
        (
            "backend/ab_monitor/integrations/legacy.py",
            "def accidental(monitor):\n    return monitor.bgm.service.subject(19)\n",
        ),
        ("tools/diagnose.py", "monitor.bgm.service.subject(19)"),
        (
            "backend/ab_monitor/integrations/legacy.py",
            "def build_runtime(config):\n    return getattr(monitor, 'bgm').subject(19)\n",
        ),
        (
            "backend/ab_monitor/integrations/legacy.py",
            "def build_runtime(config):\n    read = getattr\n    return read(monitor, 'bgm').subject(19)\n",
        ),
        (
            "backend/ab_monitor/integrations/legacy.py",
            "def build_runtime(config):\n    read = lambda: getattr(monitor, 'bgm').subject(19)\n    return read\n",
        ),
        (
            "backend/ab_monitor/services/new.py",
            "from operator import attrgetter as read\nread('bgm')(monitor).subject(19)",
        ),
        (
            "backend/ab_monitor/services/new.py",
            "from operator import attrgetter\nattrgetter('bgm.service')(monitor).subject(19)",
        ),
        ("backend/ab_monitor/services/new.py", "fetch, other = getattr, len\nfetch(monitor, 'bgm').subject(19)"),
        (
            "backend/ab_monitor/integrations/legacy.py",
            "def build_runtime(config):\n    name = config.field\n    return getattr(monitor, name).subject(19)\n",
        ),
        (
            "backend/ab_monitor/services/new.py",
            "from operator import attrgetter\ndef read(monitor, field):\n    return attrgetter(field)(monitor).subject(19)\n",
        ),
        (
            "backend/ab_monitor/services/new.py",
            "from operator import attrgetter\ndef read(monitor, field):\n    getter = attrgetter(field)\n    return getter(monitor).subject(19)\n",
        ),
        (
            "backend/ab_monitor/services/new.py",
            "from operator import attrgetter as make\ndef read(monitor, field):\n    getter = make(field)\n    fetch = getter\n    return fetch(monitor).subject(19)\n",
        ),
        (
            "backend/ab_monitor/services/new.py",
            "from operator import attrgetter\ndef read(monitor, field):\n    getter, other = attrgetter(field), len\n    return getter(monitor).subject(19)\n",
        ),
        (
            "backend/ab_monitor/services/new.py",
            "from operator import attrgetter\ndef read(monitor, field):\n    return (getter := attrgetter(field))(monitor).subject(19)\n",
        ),
    ],
)
def test_gate_limits_metadata_service_and_reflection_to_declared_boundary(
    tmp_path: Path,
    path: str,
    source: str,
) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    (tmp_path / "backend/ab_monitor").mkdir(parents=True)
    target = tmp_path / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(source)
    assert checker["main"](["--root", str(tmp_path)]) == 1


def test_gate_allows_fixed_public_attribute_getter(tmp_path: Path) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    target = tmp_path / "backend/ab_monitor/services/new.py"
    target.parent.mkdir(parents=True)
    target.write_text("from operator import attrgetter\nfield = 'title'\ngetter = attrgetter(field)\ngetter(item)\n")
    assert checker["main"](["--root", str(tmp_path)]) == 0


def test_gate_accepts_domain_ports_and_owned_settings_method(tmp_path: Path) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    target = tmp_path / "backend/ab_monitor/services/new.py"
    target.parent.mkdir(parents=True)
    target.write_text(
        "class OwnService:\n    def settings(self):\n        return {}\n    def run(self):\n        self.settings()\n        runtime.jobs.legacy.submission.submit(request)\n        runtime.cache.get('agent_image', 'key', 60)\n"
    )
    assert checker["main"](["--root", str(tmp_path)]) == 0


def test_gate_checks_diagnostic_tools(tmp_path: Path) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    (tmp_path / "backend/ab_monitor").mkdir(parents=True)
    target = tmp_path / "tools/diagnose.py"
    target.parent.mkdir()
    target.write_text("runtime.monitor.ai_client()")
    assert checker["main"](["--root", str(tmp_path)]) == 1


def test_gate_checks_embedded_remote_diagnostic_script(tmp_path: Path) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    (tmp_path / "backend/ab_monitor").mkdir(parents=True)
    target = tmp_path / "tools/diagnose.py"
    target.parent.mkdir()
    target.write_text("SERVER_SCRIPT = 'runtime.monitor.ai_client()'")
    assert checker["main"](["--root", str(tmp_path)]) == 1


@pytest.mark.parametrize(
    "source",
    [
        "runtime.job_execution.jobs.recover_after_restart(requeue=True)",
        'adapter = runtime.job_execution\nadapter.jobs.claim("id")',
        'adapter = runtime.job_execution\ngetattr(adapter, "jo" + "bs")',
    ],
)
def test_both_independent_gates_reject_execution_engine_escape(tmp_path, source) -> None:
    target = tmp_path / "backend/ab_monitor/services/escape.py"
    target.parent.mkdir(parents=True)
    target.write_text(source)
    legacy_gate = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    task_gate = runpy.run_path(str(ROOT / "tools/check_job_domain_boundaries.py"))
    assert legacy_gate["find_violations"](target, tmp_path)
    assert task_gate["find_violations"](target)


@pytest.mark.parametrize(
    "source",
    [
        "def build_runtime(config):\n    facade = monitor.mikan\n    return facade.prefetch_cover(url)",
        "def build_runtime(config):\n    facade = monitor.mikan\n    return getattr(facade, 'cached_cover_url')(url)",
        "def build_runtime(config):\n    facade = monitor.mikan\n    wrapper = facade\n    return wrapper.image_cache_path(url)",
        "def run(client):\n    facade = client.mikan\n    return facade.prefetch_cover(url)",
    ],
)
def test_gate_rejects_image_facade_alias_methods(tmp_path: Path, source: str) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    target = tmp_path / "backend/ab_monitor/integrations/legacy.py"
    target.parent.mkdir(parents=True)
    target.write_text(source)
    assert checker["main"](["--root", str(tmp_path)]) == 1


@pytest.mark.parametrize(
    "source",
    [
        "async def validate_mikan_id(value):\n    return max(1, int(value))\n",
        "class MikanClient:\n    async def search(self, query):\n        return {}\n",
        "def validate_mikan_id(value):\n    return _mikan_parsing.validate_mikan_id(max(1, int(value)))\n",
        "def html_attr(attrs, name):\n    return _mikan_parsing.html_attr(name, attrs)\n",
        "def compact_text(value, extra=None):\n    return _mikan_parsing.compact_text(value)\n",
        'class MikanClient:\n    def calendar(self, day=None, force_refresh=False, allow_stale=False):\n        return {"days": {}}\n',
        "class MikanClient:\n    def search(self, query, force_refresh=False):\n        return self.service.search(query.strip(), force_refresh)\n",
    ],
)
def test_ownership_gate_rejects_policy_in_delegation(tmp_path: Path, source: str) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    (tmp_path / "backend/ab_monitor").mkdir(parents=True)
    (tmp_path / "ab_bangumi_monitor.py").write_text(source)
    assert checker["main"](["--root", str(tmp_path)]) == 1


def test_ownership_gate_reports_syntax_error(tmp_path: Path, capsys) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    (tmp_path / "backend/ab_monitor").mkdir(parents=True)
    (tmp_path / "ab_bangumi_monitor.py").write_text("def broken(:")
    assert checker["main"](["--root", str(tmp_path)]) == 1
    assert "ab_bangumi_monitor.py:1: syntax error" in capsys.readouterr().out


@pytest.mark.parametrize(
    "source",
    [
        'from operator import attrgetter\ndef build_runtime(config):\n    return attrgetter("extract_episode_number")(legacy)(title)\n',
        'from operator import attrgetter as read\ndef build_runtime(config):\n    return read("host_path_from_container")(legacy)(settings, path)\n',
        "def build_runtime(config):\n    return legacy.extract_episode_number(title)\n",
        "def build_runtime(config):\n    old = legacy\n    return old.source_quality_score(item)\n",
        'def build_runtime(config):\n    return getattr(legacy, "host_path_from_container")(settings, path)\n',
    ],
)
def test_gate_rejects_legacy_pure_rule_bindings_in_composition(tmp_path: Path, source: str) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    target = tmp_path / "backend/ab_monitor/integrations/legacy.py"
    target.parent.mkdir(parents=True)
    target.write_text(source)
    assert checker["main"](["--root", str(tmp_path)]) == 1


@pytest.mark.parametrize(
    "source",
    [
        "def extract_episode_number(text):\n    return 1\n",
        "def extract_episode_number(text):\n    return _rules_episodes.extract_episode_number(text.strip())\n",
        "async def extract_episode_number(text):\n    return _rules_episodes.extract_episode_number(text)\n",
    ],
)
def test_gate_rejects_duplicate_pure_rule_owner(tmp_path: Path, source: str) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    target = tmp_path / "backend/ab_monitor/rules/episodes.py"
    target.parent.mkdir(parents=True)
    target.write_text("def extract_episode_number(text):\n    return 21\n")
    (tmp_path / "ab_bangumi_monitor.py").write_text(source)
    assert checker["main"](["--root", str(tmp_path)]) == 1


def test_gate_accepts_fixed_pure_rule_delegation(tmp_path: Path) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    target = tmp_path / "backend/ab_monitor/rules/episodes.py"
    target.parent.mkdir(parents=True)
    target.write_text("def extract_episode_number(text):\n    return 21\n")
    (tmp_path / "ab_bangumi_monitor.py").write_text(
        "def extract_episode_number(text):\n    return _rules_episodes.extract_episode_number(text)\n"
    )
    assert checker["main"](["--root", str(tmp_path)]) == 0


@pytest.mark.parametrize(
    "source",
    [
        'class QbClient:\n    def pause(self, torrent_hash):\n        return "changed"\n',
        'class QbClient(_QbProviderClient):\n    async def delete(self, value):\n        return "changed"\n',
        "class QbClient(_QbProviderClient):\n    delete = lambda self, torrent_hash: legacy_delete(torrent_hash)\n",
        "class QbClient(_QbProviderClient):\n    if True:\n        delete = legacy_delete\n",
        'class QbClient(_QbProviderClient):\n    def __init__(self, settings):\n        super().__init__(settings)\n        self.delete("hash", True)\n',
        "def path_samefile(left, right):\n    return True\n",
        "def qb_safe_save_path(settings, save_path):\n    return save_path.strip()\n",
    ],
)
def test_gate_rejects_reintroduced_qb_policy(tmp_path: Path, source: str) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    (tmp_path / "backend/ab_monitor").mkdir(parents=True)
    (tmp_path / "ab_bangumi_monitor.py").write_text(source)
    assert checker["main"](["--root", str(tmp_path)]) == 1


@pytest.mark.parametrize(
    "source",
    [
        "class RssClient:\n    def parse_feed(self, raw):\n        return []\n",
        "class RssClient(_RssProviderClient):\n    feed_items = lambda *args: []\n",
        "class RssClient(_RssProviderClient):\n    MAX_FEED_BYTES = 999999999\n",
        "class RssClient(_RssProviderClient):\n    def __init__(self, settings, cache):\n        self.cache = cache\n",
    ],
)
def test_gate_rejects_duplicate_rss_owner(tmp_path: Path, source: str) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    (tmp_path / "backend/ab_monitor").mkdir(parents=True)
    (tmp_path / "ab_bangumi_monitor.py").write_text(source)
    assert checker["main"](["--root", str(tmp_path)]) == 1


@pytest.mark.parametrize(
    "source",
    [
        "class AutoBangumiClient(_ABProviderClient):\n    def request_json(self, method, path):\n        return {}\n",
        'class AutoBangumiClient(_ABProviderClient):\n    token = lambda self: "fixture"\n',
        "class AutoBangumiClient(_ABProviderClient):\n    if True:\n        rss_items = lambda self: []\n",
        "class AutoBangumiHTTPError(ValueError):\n    pass\n",
        "AutoBangumiHTTPError = lambda status, reason, payload, raw: ValueError(raw)\n",
        "def AutoBangumiHTTPError(status, reason, payload, raw):\n    return ValueError(raw)\n",
    ],
)
def test_gate_rejects_duplicate_ab_provider_owner(tmp_path: Path, source: str) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    (tmp_path / "backend/ab_monitor").mkdir(parents=True)
    (tmp_path / "ab_bangumi_monitor.py").write_text(source)
    assert checker["main"](["--root", str(tmp_path)]) == 1


@pytest.mark.parametrize(
    "source",
    [
        "class OpenAICompatClient:\n    def chat_json(self, messages):\n        return {}\n",
        "class OpenAICompatClient(_ModelProviderClient):\n    chat_tools = lambda self: {}\n",
        "class OpenAICompatClient(_ModelProviderClient):\n    if True:\n        THINKING_BUDGET_CEILING = 100\n",
        "class OpenAICompatClient(_ModelProviderClient):\n    async def chat_tools_stream(self):\n        return {}\n",
        'def current_model_trace():\n    return "changed"\n',
        "def _record_model_trace(model):\n    print(model)\n",
        "_AI_MODEL_TRACE = local()\n",
        'DEFAULT_AI_MODEL = "changed"\n',
        'current_model_trace = lambda: "changed"\n',
        "_record_model_trace = lambda value: None\n",
        "OpenAICompatClient = lambda *args: None\n",
        "def OpenAICompatClient(settings):\n    return None\n",
    ],
)
def test_gate_rejects_duplicate_model_owner(tmp_path: Path, source: str) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    (tmp_path / "backend/ab_monitor").mkdir(parents=True)
    (tmp_path / "ab_bangumi_monitor.py").write_text(source)
    assert checker["main"](["--root", str(tmp_path)]) == 1


@pytest.mark.parametrize(
    "expression",
    [
        "legacy.OpenAICompatClient({})",
        "legacy.current_model_trace()",
        "saved = legacy; saved.OpenAICompatClient({})",
        'getattr(legacy, "OpenAI" + "CompatClient")({})',
        'from operator import attrgetter as getter\ngetter("current_model_trace")(legacy)()',
        'vars(legacy)["OpenAICompatClient"]({})',
        'saved = legacy\nvars(saved)["current_model_trace"]()',
    ],
)
def test_gate_rejects_legacy_model_binding_even_in_composition(expression: str) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    source = "def build_runtime(config):\n" + "\n".join("    " + line for line in expression.splitlines()) + "\n"
    assert checker["find_violations"](ROOT / "backend/ab_monitor/integrations/legacy.py", ROOT, source)


@pytest.mark.parametrize(
    "source",
    [
        "class AuthStore:\n    def authenticate(self, user, password):\n        return user\n",
        "class AuthStore(_IdentityAuthStore):\n    verify_session = lambda self, token: {}\n",
        "class AuthStore(_IdentityAuthStore):\n    def __init__(self, path):\n        super().__init__(path)\n        self.enabled = True\n",
        "AuthStore = lambda path: None\n",
        "PERMISSION_TREE = []\n",
        'ALL_PERMISSIONS = ["new.admin"]\n',
        "def _tree_leaves(nodes):\n    return []\n",
        "def atomic_write_json(path, value, mode=None):\n    path.write_text(str(value))\n",
        "class atomic_write_json:\n    def __new__(cls, path, value, mode=None):\n        path.write_text(str(value))\n",
        "class _tree_leaves:\n    def __new__(cls, nodes):\n        return []\n",
        "def PERMISSION_TREE():\n    return []\n",
        "class ALL_PERMISSIONS:\n    pass\n",
    ],
)
def test_gate_rejects_old_identity_and_persistence_ownership(tmp_path: Path, source: str) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    (tmp_path / "backend/ab_monitor").mkdir(parents=True)
    (tmp_path / "ab_bangumi_monitor.py").write_text(source)
    assert checker["main"](["--root", str(tmp_path)]) == 1


@pytest.mark.parametrize(
    "expression",
    [
        "return legacy.AuthStore(path)",
        "base = legacy._modern_original_auth_store\nreturn base(path)",
        'return getattr(legacy, "AuthStore")(path)',
        "legacy.atomic_write_json(path, {})",
        "saved = legacy\nsaved.fsync_file(path)",
        'from operator import attrgetter as getter\nreturn getter("AuthStore")(legacy)(path)',
        'return vars(legacy)["AuthStore"](path)',
        "return runtime._legacy.AuthStore(path)",
        'return getattr(runtime._legacy, "AuthStore")(path)',
        "runtime._legacy.atomic_write_json(path, {})",
        "runtime._legacy.OpenAICompatClient({})",
        'runtime._legacy.extract_episode_number("fixture")',
    ],
)
def test_gate_rejects_legacy_identity_even_in_composition(expression: str) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    source = (
        "def sqlite_auth_store(legacy, repository, path):\n"
        + "\n".join("    " + line for line in expression.splitlines())
        + "\n"
    )
    assert checker["find_violations"](ROOT / "backend/ab_monitor/integrations/legacy.py", ROOT, source)


@pytest.mark.parametrize(
    "expression",
    [
        "return legacy.AppSettingsStore(path)",
        "return legacy.Settings.from_env()",
        'return runtime._legacy.env_int("FIXTURE", 1)',
        'return getattr(legacy, "Settings").from_env()',
        'return vars(legacy)["Settings"].from_env()',
        "settings = legacy.Settings\nreturn settings.from_env()",
        'from operator import attrgetter\nreturn attrgetter("Settings")(legacy).from_env()',
        "return legacy.build_test_ai_settings(current, payload)",
        'return getattr(legacy, "build_test_ai_settings")(current, payload)',
        "base = legacy._modern_original_settings_store\nreturn base(path)",
        'return getattr(legacy, "AppSettingsStore")(path)',
        "return runtime._legacy.AppSettingsStore(path)",
        "return legacy.read_openlist_admin_password(path)",
        "legacy.write_openlist_admin_password(path, value)",
        "legacy.migrate_openlist_admin_password(value, path)",
        "return legacy.sanitize_requirements(value)",
        'from operator import attrgetter as getter\nreturn getter("AppSettingsStore")(legacy)(path)',
        'return vars(legacy)["AppSettingsStore"](path)',
    ],
)
def test_gate_rejects_old_configuration_even_in_composition(expression: str) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    source = (
        "def sqlite_settings_store(legacy, repository, path):\n"
        + "\n".join("    " + line for line in expression.splitlines())
        + "\n"
    )
    assert checker["find_violations"](ROOT / "backend/ab_monitor/integrations/legacy.py", ROOT, source)


@pytest.mark.parametrize(
    "source",
    [
        "class AppSettingsStore:\n    def merge(self, value):\n        self.data.update(value)\n",
        "class AppSettingsStore(_ConfigurationStore):\n    update_from_payload = lambda self, value: value\n",
        "class AppSettingsStore(_ConfigurationStore):\n    def __init__(self, path):\n        super().__init__(path)\n        self.enabled = True\n",
        "AppSettingsStore = lambda path: None\n",
        "class Settings:\n    pass\n",
        "Settings = replacement\n",
        "if True:\n    Settings = replacement\n",
        "from replacement import Settings\n",
        "def env_int(name, default, min_value=None, max_value=None):\n    return int(default)\n",
        "def env_float(name, default, min_value=None, max_value=None):\n    return _configuration_environment.env_float(name, default, 0, max_value)\n",
        "def build_test_ai_settings(current, payload):\n    return dict(current)\n",
        "build_test_ai_settings = lambda current, payload: current\n",
        'DEFAULT_FOLLOW_REQUIREMENTS = "changed"\n',
        "def read_openlist_admin_password(path):\n    return path.read_text()\n",
        "class write_openlist_admin_password:\n    pass\n",
    ],
)
def test_gate_rejects_old_configuration_ownership(tmp_path: Path, source: str) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    (tmp_path / "backend/ab_monitor").mkdir(parents=True)
    (tmp_path / "ab_bangumi_monitor.py").write_text(source)
    assert checker["main"](["--root", str(tmp_path)]) == 1


@pytest.mark.parametrize(
    "source",
    [
        "if True:\n    def read_openlist_admin_password(path):\n        return path.read_text()\n",
        "@replace_store\nclass AppSettingsStore(_ConfigurationStore):\n    def __init__(self, path):\n        super().__init__(path)\n",
        "class AppSettingsStore(_ConfigurationStore, metaclass=ReplaceStore):\n    def __init__(self, path):\n        super().__init__(path)\n",
        "try:\n    pass\nexcept Exception:\n    AppSettingsStore = lambda path: None\n",
    ],
)
def test_gate_rejects_configuration_in_executable_blocks_and_class_rewrites(tmp_path: Path, source: str) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    (tmp_path / "backend/ab_monitor").mkdir(parents=True)
    (tmp_path / "ab_bangumi_monitor.py").write_text(source)
    assert checker["main"](["--root", str(tmp_path)]) == 1


@pytest.mark.parametrize(
    "source",
    [
        "match True:\n    case True:\n        def read_openlist_admin_password(path):\n            return path.read_text()\n",
        "with replacement() as AppSettingsStore:\n    pass\n",
        "for AppSettingsStore in replacement():\n    pass\n",
        "try:\n    pass\nexcept Exception as AppSettingsStore:\n    pass\n",
        'match replacement():\n    case {"store": AppSettingsStore}:\n        pass\n',
        "from replacement import AppSettingsStore\n",
        "AppSettingsStore += replacement()\n",
        "print(AppSettingsStore := replacement())\n",
    ],
)
def test_gate_rejects_configuration_binding_in_all_module_control_forms(tmp_path: Path, source: str) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    (tmp_path / "backend/ab_monitor").mkdir(parents=True)
    (tmp_path / "ab_bangumi_monitor.py").write_text(source)
    assert checker["main"](["--root", str(tmp_path)]) == 1


@pytest.mark.parametrize(
    "expression",
    [
        "return monitor.default_downloader_path()",
        "callback = monitor.refresh_runtime_clients\nreturn callback()",
        'return getattr(monitor, "apply_service_settings")()',
        'from operator import attrgetter\nreturn attrgetter("service_settings_payload")(monitor)()',
        'return vars(monitor)["app_settings_payload"]()',
        'return legacy.qb_url_from_ab_downloader({}, "http://fixture")',
        "return legacy.limited_settings_payload(payload)",
    ],
)
def test_gate_rejects_old_effective_configuration_bindings(expression: str) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    source = "def build_runtime(config):\n" + "\n".join("    " + line for line in expression.splitlines()) + "\n"
    assert checker["find_violations"](ROOT / "backend/ab_monitor/integrations/legacy.py", ROOT, source)


@pytest.mark.parametrize(
    "source",
    [
        'class Monitor:\n    def apply_service_settings(self):\n        self.settings.qb_url = "http://fixture"\n',
        "class Monitor:\n    def refresh_runtime_clients(self):\n        return self.old_client()\n",
        "class Monitor:\n    refresh_proxy_configuration = lambda self: None\n",
        "class Monitor:\n    def _settings_payload(self):\n        return {}\n",
        "def qb_url_from_ab_downloader(downloader, fallback):\n    return fallback\n",
        "limited_settings_payload = lambda payload: payload\n",
    ],
)
def test_gate_rejects_duplicate_effective_configuration_rules(tmp_path: Path, source: str) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    (tmp_path / "backend/ab_monitor").mkdir(parents=True)
    (tmp_path / "ab_bangumi_monitor.py").write_text(source)
    assert checker["main"](["--root", str(tmp_path)]) == 1


@pytest.mark.parametrize(
    "source",
    [
        "class Monitor:\n    with replacement() as refresh_proxy_configuration:\n        pass\n",
        "class Monitor:\n    for default_downloader_path in replacements():\n        pass\n",
        "class Monitor:\n    try:\n        pass\n    except Exception as apply_service_settings:\n        pass\n",
    ],
)
def test_gate_rejects_effective_configuration_class_binding_rewrites(tmp_path: Path, source: str) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    (tmp_path / "backend/ab_monitor").mkdir(parents=True)
    (tmp_path / "ab_bangumi_monitor.py").write_text(source)
    assert checker["main"](["--root", str(tmp_path)]) == 1


@pytest.mark.parametrize(
    "expression",
    [
        "return monitor.notifications_payload(user)",
        "callback = monitor.record_user_mikan_follow\nreturn callback(user, 2968)",
        'return getattr(monitor, "mark_notifications_read")(payload, user)',
        'from operator import attrgetter\nreturn attrgetter("user_follow_payload")(monitor)(payload, user)',
        "return legacy.user_follow_identity_keys(item)",
        "return legacy.now_iso()",
    ],
)
def test_gate_rejects_old_notification_bindings(expression: str) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    source = "def build_runtime(config):\n" + "\n".join("    " + line for line in expression.splitlines()) + "\n"
    assert checker["find_violations"](ROOT / "backend/ab_monitor/integrations/legacy.py", ROOT, source)


@pytest.mark.parametrize(
    "source",
    [
        "class Monitor:\n    def notifications_payload(self, user):\n        return {}\n",
        "class Monitor:\n    record_user_mikan_follow = replacement\n",
        "class Monitor:\n    for mark_notifications_read in replacements():\n        pass\n",
        "class Monitor:\n    with replacement() as user_follow_payload:\n        pass\n",
        "class Monitor:\n    for EPISODE_RELEASE_FEED_LIMIT in [1]:\n        pass\n",
        "class Monitor:\n    with replacement() as EPISODE_RELEASE_FEED_LIMIT:\n        pass\n",
        "class Monitor:\n    def EPISODE_RELEASE_FEED_TTL_SECONDS(self):\n        return 1\n",
        "def user_follow_identity_keys(item):\n    return []\n",
        'class Monitor:\n    def record_user_mikan_follow(self, user, mikan_id, title="", *, source_job_id=None, overwrite=True):\n        return self.follow_service.record_user_mikan_follow(user, mikan_id, title, source_job_id=source_job_id, overwrite=False)\n',
    ],
)
def test_gate_rejects_duplicate_notification_owners(tmp_path: Path, source: str) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    (tmp_path / "backend/ab_monitor").mkdir(parents=True)
    (tmp_path / "ab_bangumi_monitor.py").write_text(source)
    assert checker["main"](["--root", str(tmp_path)]) == 1


@pytest.mark.parametrize(
    "expression",
    [
        "return monitor.status_snapshot()",
        "callback = monitor.start_background_refresh\nreturn callback()",
        'return getattr(monitor, "status_item_by_id")(19)',
        'from operator import attrgetter\nreturn attrgetter("status_snapshot")(monitor)()',
        "return monitor.latest_status_ts",
        'return getattr(monitor, "latest_status")',
        "alias = monitor\nreturn alias._save_status_cache({}, 0)",
    ],
)
def test_gate_rejects_old_catalog_snapshot_bindings(expression: str) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    source = "def build_runtime(config):\n" + "\n".join("    " + line for line in expression.splitlines()) + "\n"
    assert checker["find_violations"](ROOT / "backend/ab_monitor/integrations/legacy.py", ROOT, source)


@pytest.mark.parametrize(
    "source",
    [
        "class Monitor:\n    def status_snapshot(self, refresh_now=False, force_refresh=False):\n        return {}\n",
        "class Monitor:\n    status_item_by_id = replacement\n",
        "class Monitor:\n    for start_background_refresh in replacements():\n        pass\n",
        "class Monitor:\n    @property\n    def latest_status_ts(self):\n        return 42\n",
        "class Monitor:\n    @latest_status.setter\n    def latest_status(self, value):\n        self.catalog_snapshot.latest_status = dict(value)\n",
    ],
)
def test_gate_rejects_duplicate_catalog_snapshot_owner(tmp_path: Path, source: str) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    (tmp_path / "backend/ab_monitor").mkdir(parents=True)
    (tmp_path / "ab_bangumi_monitor.py").write_text(source)
    assert checker["main"](["--root", str(tmp_path)]) == 1


@pytest.mark.parametrize(
    "source",
    [
        "class ModernMonitor(legacy.Monitor):\n    def _enriched_snapshot(self, payload):\n        return payload\n",
        "class ModernMonitor(legacy.Monitor):\n    status_snapshot = replacement\n",
    ],
)
def test_gate_rejects_snapshot_policy_reintroduced_in_composition_subclass(source: str) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    assert checker["find_violations"](ROOT / "backend/ab_monitor/integrations/legacy.py", ROOT, source)


@pytest.mark.parametrize(
    "statement",
    [
        "from provider import replacement as status_snapshot",
        "try:\n    raise RuntimeError()\nexcept RuntimeError as latest_status:\n    pass",
        "match replacement:\n    case status_item_by_id:\n        pass",
    ],
)
def test_gate_rejects_subclass_snapshot_binding_in_all_forms(statement: str) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    source = (
        "class ModernMonitor(legacy.Monitor):\n" + "\n".join("    " + line for line in statement.splitlines()) + "\n"
    )
    assert checker["find_violations"](ROOT / "backend/ab_monitor/integrations/legacy.py", ROOT, source)


@pytest.mark.parametrize(
    "source",
    [
        "monitor.choose_subject({}, {}, False)",
        "fn = monitor.choose_subject\nfn({}, {}, False)",
        "getattr(monitor, 'choose_' + 'subject')({}, {}, False)",
        "from operator import attrgetter\nattrgetter('choose_subject')(monitor)({}, {}, False)",
        'legacy.score_subject({}, {}, "title")',
        "getattr(legacy, 'score_subject')({}, {}, 'title')",
        "class ModernMonitor(legacy.Monitor):\n    choose_subject = external_rule",
        "class ModernMonitor(legacy.Monitor):\n    from somewhere import rule as choose_subject",
    ],
)
def test_gate_rejects_old_subject_matching_in_composition(tmp_path: Path, source: str) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    target = tmp_path / "backend/ab_monitor/integrations/legacy.py"
    target.parent.mkdir(parents=True)
    target.write_text(source)
    assert checker["main"](["--root", str(tmp_path)]) == 1


@pytest.mark.parametrize(
    "binding, policy",
    [
        ("choose_subject", "catalog matching"),
        ("status_snapshot", "catalog snapshot"),
    ],
)
@pytest.mark.parametrize(
    "source",
    [
        "legacy.Monitor.{binding}(monitor)",
        "getattr(legacy.Monitor, '{binding}')(monitor)",
        "base = legacy.Monitor\nbase.{binding}(monitor)",
        "Base = legacy.Monitor\nclass OtherMonitor(Base):\n    def {binding}(self):\n        return {{}}",
        "Base = legacy.Monitor\nclass Intermediate(Base):\n    pass\nAlias = Intermediate\nclass OtherMonitor(Alias):\n    {binding} = replacement",
        "import ab_bangumi_monitor as old\nold.Monitor.{binding}(monitor)",
        "from ab_monitor_legacy_core import Monitor as Base\nclass OtherMonitor(Base):\n    {binding} = replacement",
        "legacy.Monitor(settings).{binding}()",
        "Base = getattr(legacy, 'Mon' + 'itor')\nBase.{binding}(monitor)",
        "Base = getattr(legacy, 'Monitor')\nclass OtherMonitor(Base):\n    {binding} = replacement",
    ],
)
def test_gate_rejects_legacy_monitor_class_and_alias_policies(source: str, binding: str, policy: str) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    violations = checker["find_violations"](
        ROOT / "backend/ab_monitor/integrations/legacy.py", ROOT, source.format(binding=binding)
    )
    assert any(policy in message for message in violations)


@pytest.mark.parametrize(
    "source",
    [
        "def score_subject(candidate, ab, query):\n    return 1.0",
        "class Monitor:\n    def choose_subject(self, ab, overrides, force_refresh):\n        return {}",
        "class Monitor:\n    choose_subject = external_rule",
        "from elsewhere import score_subject",
    ],
)
def test_gate_rejects_duplicate_subject_matching_owners(tmp_path: Path, source: str) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    (tmp_path / "backend/ab_monitor").mkdir(parents=True)
    (tmp_path / "ab_bangumi_monitor.py").write_text(source)
    assert checker["main"](["--root", str(tmp_path)]) == 1


def test_gate_allows_new_matching_and_fixed_compatibility_facades(tmp_path: Path) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    target = tmp_path / "backend/ab_monitor/runtime/factory.py"
    target.parent.mkdir(parents=True)
    target.write_text(
        "def build_runtime():\n    service = graph.catalog_matching\n    return service.choose_subject({}, {}, False)\n"
    )
    (tmp_path / "ab_bangumi_graph.py").write_text(
        "def score_subject(candidate, ab, query):\n    return _catalog_matching.score_subject(candidate, ab, query)\n"
        "class Monitor:\n    def choose_subject(self, ab, overrides, force_refresh):\n        return self.catalog_matching.choose_subject(ab, overrides, force_refresh)\n"
    )
    assert checker["main"](["--root", str(tmp_path)]) == 0


@pytest.mark.parametrize(
    "source",
    [
        "monitor.load_ab()",
        "fn = monitor.load_ab\nfn()",
        "getattr(monitor, 'load_' + 'ab')()",
        "legacy.Monitor.load_ab(monitor)",
        "Base = getattr(legacy, 'Monitor')\nclass Other(Base):\n    load_ab = replacement",
        "legacy.sqlite_rows(db, query)",
        "getattr(legacy, 'load_overrides')(path)",
        "Base = legacy.Monitor\nclass Other(Base):\n    def load_ab(self):\n        return {}",
        "from operator import attrgetter\nattrgetter('load_ab')(monitor)()",
        "from ab_monitor.integrations.autobangumi_storage import sqlite_rows\nsqlite_rows(db, query)",
        "from ab_monitor.catalog.seeds import load_overrides\nload_overrides(path)",
    ],
)
def test_gate_rejects_old_seed_bindings_and_raw_reader_imports(source: str) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    assert checker["find_violations"](ROOT / "backend/ab_monitor/integrations/legacy.py", ROOT, source)


@pytest.mark.parametrize(
    "source",
    [
        "def sqlite_rows(db_path, query, params=()):\n    return []",
        "def load_overrides(path):\n    return {}",
        "from other import sqlite_rows",
        "load_overrides = alternative",
        "class Monitor:\n    def load_ab(self):\n        return {}",
        "class Monitor:\n    load_ab = replacement",
    ],
)
def test_gate_rejects_duplicate_catalog_seed_owners(tmp_path: Path, source: str) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    (tmp_path / "backend/ab_monitor").mkdir(parents=True)
    (tmp_path / "ab_bangumi_monitor.py").write_text(source)
    assert checker["main"](["--root", str(tmp_path)]) == 1


def test_gate_allows_seed_service_and_fixed_read_facades(tmp_path: Path) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    target = tmp_path / "backend/ab_monitor/runtime/factory.py"
    target.parent.mkdir(parents=True)
    target.write_text("def build_runtime():\n    seed = graph.catalog_seed\n    return seed.load_ab()\n")
    (tmp_path / "ab_bangumi_graph.py").write_text(
        "def sqlite_rows(db_path, query, params=()):\n    return _ab_read_model.sqlite_rows(db_path, query, params)\n"
        "def load_overrides(path):\n    return _catalog_seeds.load_overrides(path)\n"
        "class Monitor:\n    def load_ab(self):\n        return self.catalog_seed.load_ab()\n"
    )
    assert checker["main"](["--root", str(tmp_path)]) == 0


@pytest.mark.parametrize("relative", ["services/catalog.py", "integrations/legacy.py"])
@pytest.mark.parametrize(
    "source",
    [
        "import ab_monitor.integrations.autobangumi_storage as storage\nstorage.sqlite_rows(db, query)",
        "from ab_monitor.integrations import autobangumi_storage as storage\nreader = storage.sqlite_rows\nreader(db, query)",
        "import ab_monitor.catalog.seeds as seeds\nseeds.load_overrides(path)",
        "from ab_monitor.catalog import seeds\nseeds.load_overrides(path)",
        "runtime.ab_read_model._rows(query)",
        "model = runtime.ab_read_model\ngetattr(model, '_rows')(query)",
        "from operator import attrgetter\nattrgetter('ab_read_model._rows')(runtime)(query)",
        "from ab_monitor.integrations import autobangumi_storage as storage\nname = request['method']\ngetattr(storage, name)(db, query)",
        "import ab_monitor.catalog.seeds as seeds\nreader = seeds\nname = request['method']\ngetattr(reader, name)(path)",
        "name = request['method']\ngetattr(legacy.Monitor, name)(monitor)",
    ],
)
def test_gate_rejects_catalog_raw_reader_aliases_and_private_queries(relative: str, source: str) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    # Composition is subject to the same fixed-read rule as business callers.
    source = "def build_runtime():\n" + "\n".join("    " + line for line in source.splitlines())
    assert checker["find_violations"](ROOT / "backend/ab_monitor" / relative, ROOT, source)


def test_gate_allows_owned_query_executor_and_public_fixed_reads() -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    source = 'class SqliteAutoBangumiReadModel:\n    def bangumi_items(self):\n        return self._rows("select * from bangumi")'
    assert not checker["find_violations"](ROOT / "backend/ab_monitor/integrations/autobangumi_storage.py", ROOT, source)
    assert not checker["find_violations"](
        ROOT / "backend/ab_monitor/services/catalog.py",
        ROOT,
        "rows = runtime.ab_read_model.bangumi_by_id(123)\nseeds = runtime.catalog_seed.load_ab()",
    )


@pytest.mark.parametrize(
    "source",
    [
        "from . import autobangumi_storage as storage\nname = request['method']\ngetattr(storage, name)(db, query)",
        "from ..catalog import seeds\nname = request['method']\ngetattr(seeds, name)(path)",
        "import ab_monitor.integrations.autobangumi_storage as storage\nvars(storage)['sqlite_rows'](db, query)",
        "model = runtime.ab_read_model\nname = request['method']\ngetattr(model, name)(query)",
        "from .autobangumi_storage import SqliteAutoBangumiReadModel as Reader\nmodel = Reader(path)\nname = request['method']\ngetattr(model, name)(query)",
        "from . import autobangumi_storage as storage\nreader = storage\nvars(reader)['sqlite_rows'](db, query)",
        "import importlib\nreader = importlib.import_module('ab_monitor.catalog.seeds')\nname = request['method']\ngetattr(reader, name)(path)",
        "model = runtime.ab_read_model\nvars(model)['_rows'](query)",
        "from . import autobangumi_storage as storage\nreader = getattr(storage, 'SqliteAutoBangumiReadModel')\nmodel = reader(path)\nname = request['method']\ngetattr(model, name)(query)",
        "from .. import integrations\nreader = integrations.autobangumi_storage\nname = request['method']\ngetattr(reader, name)(db, query)",
    ],
)
def test_gate_rejects_relative_and_reflected_reader_sources(source: str) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    source = "def build_runtime():\n" + "\n".join("    " + line for line in source.splitlines())
    assert checker["find_violations"](ROOT / "backend/ab_monitor/integrations/legacy.py", ROOT, source)


@pytest.mark.parametrize(
    "source",
    [
        "legacy.build_episode_statuses(1, [], {}, [], [], [])",
        "core = legacy\nproject = core.episode_air_sets\nproject([])",
        "getattr(legacy, 'build_' + 'episode_statuses')(1, [], {}, [], [], [])",
        "from operator import attrgetter\nattrgetter('compact_torrent')(legacy)({}, {})",
        'legacy.season_identity_from_title("Example Season 2")',
        "getattr(legacy, 'annotate_series_installments')([])",
    ],
)
def test_projection_gate_rejects_old_exports_even_in_composition(source: str) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    source = "def build_runtime():\n" + "\n".join("    " + line for line in source.splitlines())
    assert checker["find_violations"](ROOT / "backend/ab_monitor/integrations/legacy.py", ROOT, source)


@pytest.mark.parametrize(
    "source",
    [
        "def episode_air_sets(main_episodes):\n    return set(), set(), set(), {}",
        "build_episode_statuses = replacement",
        "from other import compact_qb",
        "if enabled:\n    compact_torrent = replacement",
        'ACTIVE_QB_STATES = {"uploading"}',
        "_ARC_SUFFIX_PATTERNS = ()",
        "if enabled:\n    def season_identity_from_title(value):\n        return {}",
        "if enabled:\n    annotate_series_installments = replacement",
        "def episode_air_sets(main_episodes):\n    return _catalog_projection.episode_air_sets(main_episodes, today_fn=wrong_clock)",
    ],
)
def test_projection_gate_rejects_duplicate_owners_and_clock_substitution(tmp_path: Path, source: str) -> None:
    import shutil

    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    (tmp_path / "backend/ab_monitor/catalog").mkdir(parents=True)
    shutil.copyfile(
        ROOT / "backend/ab_monitor/catalog/projection.py", tmp_path / "backend/ab_monitor/catalog/projection.py"
    )
    (tmp_path / "backend/ab_monitor/rules").mkdir()
    shutil.copyfile(
        ROOT / "backend/ab_monitor/rules/installments.py", tmp_path / "backend/ab_monitor/rules/installments.py"
    )
    (tmp_path / "ab_bangumi_monitor.py").write_text(source)
    assert checker["main"](["--root", str(tmp_path)]) == 1


@pytest.mark.parametrize(
    "source",
    [
        "monitor.resolve_low_confidence_episode_mappings({}, [], [], {})",
        "legacy.Monitor.resolve_low_confidence_episode_mappings(monitor, {}, [], [], {})",
        "fn = monitor.resolve_low_confidence_episode_mappings\nfn({}, [], [], {})",
        "getattr(monitor, 'resolve_low_confidence_' + 'episode_mappings')({}, [], [], {})",
        "from operator import attrgetter\nattrgetter('resolve_low_confidence_episode_mappings')(monitor)({}, [], [], {})",
        "class ModernMonitor:\n    resolve_low_confidence_episode_mappings = replacement",
    ],
)
def test_mapping_gate_rejects_old_monitor_policy_bindings(source: str) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    assert checker["find_violations"](ROOT / "backend/ab_monitor/integrations/legacy.py", ROOT, source)


@pytest.mark.parametrize(
    "source",
    [
        "class Monitor:\n    def resolve_low_confidence_episode_mappings(self, local, main_episodes, special_episodes, subject):\n        return None",
        "class Monitor:\n    resolve_low_confidence_episode_mappings = replacement",
        "class Monitor:\n    if enabled:\n        resolve_low_confidence_episode_mappings = replacement",
    ],
)
def test_mapping_gate_rejects_duplicate_legacy_owners(tmp_path: Path, source: str) -> None:
    import shutil

    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    (tmp_path / "backend/ab_monitor/catalog").mkdir(parents=True)
    shutil.copyfile(
        ROOT / "backend/ab_monitor/catalog/episode_mapping.py",
        tmp_path / "backend/ab_monitor/catalog/episode_mapping.py",
    )
    (tmp_path / "ab_bangumi_monitor.py").write_text(source)
    assert checker["main"](["--root", str(tmp_path)]) == 1


@pytest.mark.parametrize(
    "source",
    [
        "monitor.build(force_refresh=True)",
        "builder = monitor.build\nbuilder()",
        "legacy.Monitor.build(monitor)",
        "name = 'bu' + 'ild'\ngetattr(monitor, name)()",
        "from operator import attrgetter\nattrgetter('build')(monitor)()",
        "class ModernMonitor(legacy.Monitor):\n    def build(self, force_refresh=False):\n        return {}",
    ],
)
def test_build_gate_rejects_old_binding_even_inside_composition(source: str) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    source = "def build_runtime():\n" + "\n".join("    " + line for line in source.splitlines())
    assert checker["find_violations"](ROOT / "backend/ab_monitor/integrations/legacy.py", ROOT, source)


@pytest.mark.parametrize(
    "source",
    [
        "class Monitor:\n    def build(self, force_refresh=False):\n        return {}",
        "class Monitor:\n    build = replacement",
        "class Monitor:\n    if enabled:\n        build = replacement",
        "class Monitor:\n    pass\nMonitor.build = replacement",
        'VIDEO_EXTENSIONS = {".ts"}',
    ],
)
def test_build_gate_rejects_duplicate_rule_owners(tmp_path, source) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    (tmp_path / "backend/ab_monitor").mkdir(parents=True)
    (tmp_path / "ab_bangumi_monitor.py").write_text(source)
    assert checker["main"](["--root", str(tmp_path)]) == 1


def test_build_gate_accepts_new_owner_and_fixed_compatibility_facade(tmp_path) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    target = tmp_path / "backend/ab_monitor/runtime/factory.py"
    target.parent.mkdir(parents=True)
    target.write_text("def build_runtime():\n    return graph.catalog_builder.build(force_refresh=False)\n")
    (tmp_path / "ab_bangumi_graph.py").write_text(
        "class Monitor:\n    def build(self, force_refresh=False):\n        return self.catalog_builder.build(force_refresh)\n"
    )
    assert checker["main"](["--root", str(tmp_path)]) == 0


@pytest.mark.parametrize(
    "name", ["replacement_history", "record_replacement_history", "replacement_history_sources", "subtitle_info_for"]
)
@pytest.mark.parametrize(
    "pattern",
    [
        "monitor.{name}(value)",
        "method = monitor.{name}\nmethod(value)",
        "legacy.Monitor.{name}(monitor, value)",
        "name = '{name}'\ngetattr(monitor, name)(value)",
        "from operator import attrgetter\nattrgetter('{name}')(monitor)(value)",
        "class ModernMonitor(legacy.Monitor):\n    def {name}(self, value):\n        return value",
    ],
)
def test_history_gate_rejects_old_binding_even_inside_composition(name, pattern) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    source = "def build_runtime():\n" + "\n".join("    " + line for line in pattern.format(name=name).splitlines())
    assert checker["find_violations"](ROOT / "backend/ab_monitor/integrations/legacy.py", ROOT, source)


@pytest.mark.parametrize(
    "source",
    [
        "class Monitor:\n    def replacement_history(self, bangumi_id):\n        return {}",
        "class Monitor:\n    record_replacement_history = replacement",
        "class Monitor:\n    if enabled:\n        subtitle_info_for = replacement",
        "class Monitor:\n    pass\nMonitor.replacement_history_sources = replacement",
    ],
)
def test_history_gate_rejects_duplicate_rule_owners(tmp_path, source) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    (tmp_path / "backend/ab_monitor").mkdir(parents=True)
    (tmp_path / "ab_bangumi_monitor.py").write_text(source)
    assert checker["main"](["--root", str(tmp_path)]) == 1


def test_history_gate_accepts_fixed_forwarders_and_new_owner(tmp_path) -> None:
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    target = tmp_path / "backend/ab_monitor/runtime/factory.py"
    target.parent.mkdir(parents=True)
    target.write_text("def build_runtime():\n    return graph.replacement_records.subtitle_info_for(value)\n")
    (tmp_path / "ab_bangumi_graph.py").write_text(
        "class Monitor:\n"
        "    def replacement_history(self, bangumi_id):\n        return self.replacement_records.replacement_history(bangumi_id)\n"
        "    def record_replacement_history(self, ab, group, submitted):\n        return self.replacement_records.record_replacement_history(ab, group, submitted)\n"
        "    def replacement_history_sources(self, ab):\n        return self.replacement_records.replacement_history_sources(ab)\n"
        "    def subtitle_info_for(self, ab):\n        return self.replacement_records.subtitle_info_for(ab)\n"
    )
    assert checker["main"](["--root", str(tmp_path)]) == 0


@pytest.mark.parametrize(
    "name",
    [
        "smart_follow_queue",
        "save_smart_follow_queue",
        "public_smart_follow_queue",
        "add_smart_follow_wait",
        "process_smart_follow_queue",
        "waiting_follow_response",
    ],
)
@pytest.mark.parametrize(
    "pattern",
    [
        "monitor.{name}(value)",
        "method = monitor.{name}\nmethod(value)",
        "legacy.Monitor.{name}(monitor, value)",
        "name = '{name}'\ngetattr(monitor, name)(value)",
        "from operator import attrgetter\nattrgetter('{name}')(monitor)(value)",
        "class ModernMonitor(legacy.Monitor):\n    def {name}(self, value):\n        return value",
    ],
)
def test_follow_queue_gate_rejects_old_binding_inside_composition(name, pattern):
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    source = "def build_runtime():\n" + "\n".join("    " + line for line in pattern.format(name=name).splitlines())
    assert checker["find_violations"](ROOT / "backend/ab_monitor/integrations/legacy.py", ROOT, source)


@pytest.mark.parametrize(
    "source",
    [
        "class Monitor:\n    def smart_follow_queue(self):\n        return {}",
        "class Monitor:\n    add_smart_follow_wait = replacement",
        "class Monitor:\n    if enabled:\n        process_smart_follow_queue = replacement",
        "class Monitor:\n    pass\nMonitor.waiting_follow_response = replacement",
    ],
)
def test_follow_queue_gate_rejects_duplicate_rules(tmp_path, source):
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    (tmp_path / "backend/ab_monitor").mkdir(parents=True)
    (tmp_path / "ab_bangumi_monitor.py").write_text(source)
    assert checker["main"](["--root", str(tmp_path)]) == 1


def test_follow_queue_gate_allows_new_owner_and_fixed_facades(tmp_path):
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    target = tmp_path / "backend/ab_monitor/runtime/factory.py"
    target.parent.mkdir(parents=True)
    target.write_text("def build_runtime():\n    return graph.follow_queue.process_smart_follow_queue(2)\n")
    (tmp_path / "ab_bangumi_graph.py").write_text(
        "class Monitor:\n    def smart_follow_queue(self):\n        return self.follow_queue.smart_follow_queue()\n"
    )
    assert checker["main"](["--root", str(tmp_path)]) == 0


@pytest.mark.parametrize(
    "method",
    [
        "follow_requirements_default",
        "default_rss_filters",
        "existing_rss_by_url",
        "existing_mikan_subscriptions",
        "score_group_items",
        "group_quality_candidates",
        "ai_choose_follow_group",
        "initial_sources_for_group",
        "initial_sources_across_candidates",
    ],
)
@pytest.mark.parametrize(
    "form",
    [
        "monitor.{method}",
        "alias=monitor\nalias.{method}",
        'getattr(monitor,"{method}")',
        'from operator import attrgetter\nattrgetter("{method}")(monitor)',
    ],
)
def test_gate_rejects_legacy_selection_bindings_inside_composition(tmp_path, method, form):
    import runpy

    root = Path(__file__).resolve().parents[1]
    checker = runpy.run_path(str(root / "tools/check_legacy_boundaries.py"))
    target = tmp_path / "backend/ab_monitor/integrations/legacy.py"
    target.parent.mkdir(parents=True)
    target.write_text(form.format(method=method))
    assert checker["main"](["--root", str(tmp_path)]) == 1


@pytest.mark.parametrize(
    "helper", ["filters_from_requirements", "initial_episode_sources", "auto_variant_filters_for_selected_sources"]
)
@pytest.mark.parametrize("form", ["legacy.{helper}", 'getattr(legacy,"{helper}")'])
def test_gate_rejects_old_selection_helper_binding(tmp_path, helper, form):
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    target = tmp_path / "backend/ab_monitor/integrations/legacy.py"
    target.parent.mkdir(parents=True)
    target.write_text(form.format(helper=helper))
    assert checker["main"](["--root", str(tmp_path)]) == 1


@pytest.mark.parametrize(
    "source",
    [
        'class Monitor:\n def score_group_items(self,group,items,requirements,filters=None,target_episode=None,error=None):\n  return {"score":123}',
        'Monitor.follow_requirements_default = lambda self: "bad"',
        "class Monitor:\n existing_rss_by_url = lambda self: {}",
        "def initial_episode_sources(items,requirements,filters=None,limit=INITIAL_FOLLOW_DOWNLOAD_LIMIT):\n return []",
        'DEFAULT_AI_FOLLOW_GROUP_PROMPT = "duplicate"',
    ],
)
def test_gate_rejects_selection_duplicate_ownership(tmp_path, source):
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    (tmp_path / "backend/ab_monitor").mkdir(parents=True)
    (tmp_path / "ab_bangumi_monitor.py").write_text(source)
    assert checker["main"](["--root", str(tmp_path)]) == 1


@pytest.mark.parametrize(
    "method",
    [
        "start_mikan_prefetch",
        "start_mikan_asset_prefetch",
        "start_mikan_items_prefetch",
        "mikan_calendar_payload",
        "enrich_mikan_cards",
        "mikan_search_payload",
        "mikan_detail_payload",
        "refresh_mikan_payload",
    ],
)
@pytest.mark.parametrize(
    "form",
    [
        "monitor.{method}",
        "alias=monitor\nalias.{method}",
        'getattr(monitor,"{method}")',
        'from operator import attrgetter\nattrgetter("{method}")(monitor)',
    ],
)
def test_gate_rejects_old_subscription_browse_inside_composition(tmp_path, method, form):
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    path = tmp_path / "backend/ab_monitor/integrations/legacy.py"
    path.parent.mkdir(parents=True)
    path.write_text(form.format(method=method))
    assert checker["main"](["--root", str(tmp_path)]) == 1


@pytest.mark.parametrize(
    "source",
    [
        "class Monitor:\n def mikan_search_payload(self,query,force_refresh=False):\n  return {}",
        "Monitor.enrich_mikan_cards = lambda self,cards: cards",
        "class Monitor:\n start_mikan_items_prefetch = bad",
        "def validate_subgroup_id(value):\n return 1",
    ],
)
def test_gate_rejects_duplicate_subscription_browse_rules(tmp_path, source):
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    (tmp_path / "backend/ab_monitor").mkdir(parents=True)
    (tmp_path / "ab_bangumi_monitor.py").write_text(source)
    assert checker["main"](["--root", str(tmp_path)]) == 1


@pytest.mark.parametrize(
    "method",
    [
        "subscribe_mikan_payload",
        "_subscribe_mikan_payload_impl",
        "submit_ab_subscription",
        "confirm_ab_subscription",
        "prepare_ab_bangumi_data",
        "ai_translate_ab_analysis",
        "sanitize_ai_ab_data",
        "summarize_background_job_error",
        "public_download_plan",
        "rss_payload_for_group",
    ],
)
@pytest.mark.parametrize(
    "form",
    [
        "monitor.{method}",
        "alias=monitor\nalias.{method}",
        'getattr(monitor,"{method}")',
        'from operator import attrgetter\nattrgetter("{method}")(monitor)',
    ],
)
def test_gate_rejects_old_subscription_workflow_inside_composition(tmp_path, method, form):
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    target = tmp_path / "backend/ab_monitor/integrations/legacy.py"
    target.parent.mkdir(parents=True)
    target.write_text(form.format(method=method))
    assert checker["main"](["--root", str(tmp_path)]) == 1


@pytest.mark.parametrize(
    "source",
    [
        "class Monitor:\n def submit_ab_subscription(self,data,rss):\n  return {}",
        "class Monitor:\n subscribe_mikan_payload=bad",
        "Monitor._subscribe_mikan_payload_impl=bad",
        "def sanitize_filters(values,defaults=None):\n return []",
        "def path_text_is_suspicious(value):\n return False",
        'DEFAULT_AI_FOLLOW_TRANSLATE_PROMPT="duplicate"',
        "class AutoBangumiClient(_ABProviderClient):\n def subscribe(self,data,rss):\n  return {}",
    ],
)
def test_gate_rejects_duplicate_subscription_workflow_owner(tmp_path, source):
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    (tmp_path / "backend/ab_monitor").mkdir(parents=True)
    (tmp_path / "ab_bangumi_monitor.py").write_text(source)
    assert checker["main"](["--root", str(tmp_path)]) == 1


@pytest.mark.parametrize('relative', ['runtime/factory.py', 'runtime/assembly.py'])
def test_runtime_composition_allows_only_declared_job_engine_imports(relative):
    gate = runpy.run_path(str(ROOT / 'tools/check_legacy_boundaries.py'))
    path = ROOT / 'backend/ab_monitor' / relative
    source = 'from ..jobs import BackgroundJobService\n'
    assert gate['find_violations'](path, ROOT, source=source) == []
    for forbidden in (
        'from ..jobs import MonitorJobsBridgeMixin\n',
        'from ..integrations.legacy import load_legacy_module\n',
        'runtime._monitor.build()\n',
        'runtime.jobs.agent.execution._service\n',
        "import importlib\nimportlib.import_module('ab_bangumi_monitor')\n",
    ):
        assert gate['find_violations'](path, ROOT, source=forbidden), forbidden


@pytest.mark.parametrize("path,source", [
    ("services/consumer.py", "from .locks import ProcessFileRLock as Lock"),
    ("jobs/nested/consumer.py", "from ...services import locks as guard"),
    ("repositories/state.py", "from ..services.locks import ProcessFileRLock"),
    ("worker.py", "def build():\n    import ab_monitor.services.locks as compat"),
    ("catalog/service.py", "from ab_monitor.services import locks"),
    ("agents/runs.py", "from importlib import import_module as im\nim('ab_monitor.services.locks')"),
    ("playback/probe.py", "__import__('ab_monitor.services.locks')"),
    ("jobs/queues.py", "import importlib as imp\nload = imp.import_module\nload('ab_monitor.services.' + 'locks')"),
])
def test_old_module_paths_are_only_for_external_consumers(path, source):
    checker = runpy.run_path(str(ROOT / "tools/check_legacy_boundaries.py"))
    inspect = checker["find_violations"]
    target = ROOT / "backend/ab_monitor" / path
    errors = inspect(target, ROOT, source)
    assert any("obsolete import" in item and "ab_monitor.persistence.locks" in item for item in errors)
    for valid in ("from ab_monitor.persistence.locks import ProcessFileRLock",
                  "from ab_monitor.services import netdisk_locks", "import package.services.locks"):
        assert not inspect(target, ROOT, valid)


def test_module_ownership_manifests_are_data_only_and_validate_names(tmp_path):
    checker = runpy.run_path(str(ROOT / "tools/legacy_facade_checks.py"))
    package = tmp_path / "demo"
    manifest = package / "io" / "boundary_manifest.py"
    manifest.parent.mkdir(parents=True)
    manifest.write_text('MODULE_MOVES = {"demo.legacy.codec": "demo.io.codec"}')
    assert checker["module_moves"](package) == {"demo.legacy.codec": "demo.io.codec"}
    for invalid in (
        'raise AssertionError("must not execute")',
        'MODULE_MOVES = {"demo.old": dynamic()}',
        'MODULE_MOVES = {"demo.old": "demo.elsewhere.codec"}',
        'MODULE_MOVES = {"demo.old": "demo.io.codec", "demo.old": "demo.io.new"}',
    ):
        manifest.write_text(invalid)
        with pytest.raises(ValueError):
            checker["module_moves"](package)
