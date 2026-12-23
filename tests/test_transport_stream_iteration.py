"""TransportResponse 行迭代回归: AI SSE 流式经受管传输不得静默降级。

历史缺陷(2026-11-30 审查实锤): TransportResponse 缺 ``__iter__``, 而
``OpenAICompatClient._chat_tools_stream_impl`` 用 ``iter(resp)`` 逐行消费
SSE——受管传输路径上每次流式调用都抛 TypeError 被吞掉, 静默降级非流式
(生产日志「AI streaming unavailable (TypeError)」连发的根因)。
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from ab_monitor.outbound_proxy import TransportResponse


class _FakeRaw:
    """最小 urllib3 HTTPResponse 形状: status/headers/行迭代/read/close。"""

    def __init__(self, lines: list[bytes]) -> None:
        self._lines = lines
        self.status = 200
        self.headers = {"Content-Type": "text/event-stream"}

    def __iter__(self):
        return iter(self._lines)

    def read(self, amount=None):
        return b"".join(self._lines)

    def close(self) -> None:
        self._lines = []


class _FakeManager:
    def clear(self) -> None:
        pass


def _response(lines: list[bytes]) -> TransportResponse:
    return TransportResponse(_FakeRaw(lines), manager=_FakeManager(), url="https://ai.example/v1")


def test_transport_response_supports_line_iteration() -> None:
    resp = _response([b"data: a\n\n", b"data: b\n\n"])
    assert list(resp) == [b"data: a\n\n", b"data: b\n\n"]


class _FixedOpener:
    def __init__(self, response: TransportResponse) -> None:
        self._response = response

    def open(self, request: Any, data: bytes | None = None, timeout: float = 20) -> TransportResponse:
        return self._response


def test_chat_tools_stream_consumes_managed_transport_without_fallback() -> None:
    from ab_monitor.integrations.model_client import OpenAICompatClient

    sse_lines = [
        b'data: {"choices":[{"delta":{"content":"he"}}]}\n\n',
        b'data: {"choices":[{"delta":{"content":"llo"}}]}\n\n',
        b"data: [DONE]\n\n",
    ]
    client = OpenAICompatClient({"ai": {"enabled": True, "api_key": "fixture-key", "model": "m"}})
    client.opener = _FixedOpener(_response(sse_lines))
    deltas: list[str] = []
    message = client.chat_tools_stream([], on_delta=deltas.append)
    # 流式真实生效(内容拼接 + 增量回调), 而不是降级后的非流式结果。
    assert message.get("content") == "hello"
    assert deltas == ["he", "hello"]
