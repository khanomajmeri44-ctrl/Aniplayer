from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any, cast

from ..capabilities.external import ExecutionControl
from ..integrations.model_client import OpenAICompatClient
from ..integrations.model_ports import ModelRoutesCallbacks, ModelTransport
from ..outbound_proxy import build_purpose_opener, proxy_for
from .effective import EffectiveConfigurationService
from .effective_ports import EffectiveRuntimeSettings, EffectiveSettingsStore, StatusCacheRead
from .files import FileConfigurationFacts
from .probes import AIConfigurationProbe


def file_service(settings: EffectiveRuntimeSettings, store: EffectiveSettingsStore, cache: StatusCacheRead,
                 fonts: Callable[[], list[dict[str, Any]]], rebuild_clients: Callable[[], None], *,
                 execution: ExecutionControl | None = None, qb_default_configured: bool = True) -> EffectiveConfigurationService:
    service = EffectiveConfigurationService(settings, store, cache,
                                         FileConfigurationFacts(lambda: settings.downloads_host),
                                         fonts, rebuild_clients, qb_default_configured=qb_default_configured)
    routes = ModelRoutesCallbacks(
        lambda base, enabled: proxy_for(settings, "ai_model", base, ai_proxy_enabled=enabled),
        lambda enabled: cast(ModelTransport, build_purpose_opener(settings, "ai_model", ai_proxy_enabled=enabled)))
    service.ai_probe = AIConfigurationProbe(store, lambda values: OpenAICompatClient(values, routes=routes, execution=execution), time.perf_counter)
    return service
