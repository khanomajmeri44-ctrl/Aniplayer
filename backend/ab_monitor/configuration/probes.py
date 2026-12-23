from __future__ import annotations

from collections.abc import Callable
from typing import Any, Protocol

from .effective_ports import EffectiveSettingsStore
from .service import build_test_ai_settings


class AIProbeClient(Protocol):
    base_url: str
    model: str
    def test_chat(self) -> dict[str, Any]: ...


class AIConfigurationProbe:
    def __init__(self, store: EffectiveSettingsStore, model: Callable[[dict[str, Any]], AIProbeClient],
                 clock: Callable[[], float]) -> None:
        self.store, self.model, self.clock = store, model, clock

    def test(self, payload: dict[str, Any]) -> dict[str, Any]:
        settings = build_test_ai_settings(self.store.private_payload(), payload)
        client = self.model(settings)
        started = self.clock()
        response = client.test_chat()
        elapsed_ms = int((self.clock() - started) * 1000)
        return {
            'ok': True,
            'message': '模型可用，测试请求已成功返回。',
            'elapsed_ms': elapsed_ms,
            'base_url': client.base_url,
            'model': client.model,
            'response': response,
        }
