"""OpenSubtitles transport rules; configuration and subtitle decisions live above it."""
from __future__ import annotations

import contextlib
import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from ..capabilities.external import ContextExternalExecution, ExecutionControl

USER_AGENT = 'AniPlayer/0.1 (AutoBangumi status dashboard)'

# 响应上限: OpenSubtitles 是第三方服务, API JSON 与字幕文件都不得无限读入
# 内存(安全审查 2026-11-05 P2, 与字体上传的 200MB/30MB 上限对齐量级)。
MAX_API_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_DOWNLOAD_BYTES = 32 * 1024 * 1024


def _default_target_gate(host: str) -> bool:
    """真实公网门: 惰性导入避免模块装配期拉起 proxy_guard 可选插件。"""
    from ..proxy_guard import confirmed_non_public_target

    return confirmed_non_public_target(host)


def _read_bounded(response: Any, max_bytes: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = response.read(256 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise ValueError('OpenSubtitles 响应超过安全大小限制')
        chunks.append(chunk)
    return b''.join(chunks)


@dataclass(frozen=True)
class OpenSubtitlesConfiguration:
    api_key: str
    base_url: str
    timeout_seconds: int


class SubtitleTransport(Protocol):
    def open(self, request: urllib.request.Request, *, timeout: int) -> Any: ...


class OpenSubtitlesProvider:
    def __init__(self, *, transport: Callable[[], SubtitleTransport],
                 execution: ExecutionControl | None = None,
                 target_gate: Callable[[str], bool] | None = None) -> None:
        self.transport = transport
        self.execution = execution if execution is not None else ContextExternalExecution()
        # 下载地址公网门(target: hostname -> True=拒绝)。默认真实门禁;
        # 假域名回放场景注入直通(与 RSS 旧门的注入惯例一致)。
        self.target_gate = target_gate if target_gate is not None else _default_target_gate

    def raw_request(self, url: str, headers: dict[str, str], *, data: bytes | None = None,
                    timeout: int = 20, max_bytes: int = MAX_API_RESPONSE_BYTES) -> bytes:
        """Compatibility transport; modern callers use fixed API operations below."""
        self.execution.checkpoint()
        response = None
        try:
            opener = self.transport()
            self.execution.checkpoint()
            response = opener.open(urllib.request.Request(url, data=data, headers=headers), timeout=timeout)
            # Retain the resource before the next checkpoint so cancellation
            # after open cannot abandon an owned network response.
            self.execution.checkpoint()
            value: bytes = _read_bounded(response, max_bytes)
            self.execution.checkpoint()
            return value
        except Exception:
            self.execution.checkpoint()
            raise
        finally:
            if response is not None:
                close = getattr(response, 'close', None)
                if callable(close):
                    with contextlib.suppress(Exception):
                        close()

    def api_request(self, configuration: OpenSubtitlesConfiguration, path: str, *,
                    data: dict[str, Any] | None = None, query: dict[str, Any] | None = None) -> Any:
        url = configuration.base_url + path
        if query:
            clean = {key: value for key, value in query.items() if value not in (None, '')}
            if clean:
                url += '?' + urllib.parse.urlencode(clean)
        headers = {'Api-Key': configuration.api_key, 'User-Agent': USER_AGENT, 'Accept': 'application/json'}
        body = None
        if data is not None:
            body = json.dumps(data).encode('utf-8')
            headers['Content-Type'] = 'application/json'
        try:
            raw = self.raw_request(url, headers, data=body, timeout=max(8, configuration.timeout_seconds))
        except urllib.error.HTTPError as error:
            self.execution.checkpoint()
            raise ValueError(f'OpenSubtitles HTTP {error.code}') from error
        except urllib.error.URLError:
            self.execution.checkpoint()
            raw = self.raw_request(url, headers, data=body, timeout=max(25, configuration.timeout_seconds))
        self.execution.checkpoint()
        try:
            result = json.loads(raw.decode('utf-8', 'replace') or '{}')
        except Exception:
            self.execution.checkpoint()
            raise
        self.execution.checkpoint()
        return result

    def download_bytes(self, configuration: OpenSubtitlesConfiguration, url: str) -> bytes:
        self.execution.checkpoint()
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme != 'https' or not parsed.netloc:
            raise ValueError('OpenSubtitles 返回了无效的字幕下载地址')
        # 下载地址来自第三方 API 响应: 确认解析到非公网地址即拒绝
        # (安全审查 2026-11-05 P2; confirmed_non_public_target 语义——
        # DNS 暂时失败不误杀, 由传输层重试语义兜底; 私网字面量/确认
        # 私网解析一律拒绝。钉扎级防护见 RSS 旁路同批修复)。
        if self.target_gate(parsed.hostname or ""):
            raise ValueError('OpenSubtitles 返回了非公网下载地址')
        headers = {'User-Agent': USER_AGENT}
        try:
            return self.raw_request(url, headers, timeout=max(12, configuration.timeout_seconds),
                                    max_bytes=MAX_DOWNLOAD_BYTES)
        except urllib.error.URLError:
            self.execution.checkpoint()
            return self.raw_request(url, headers, timeout=max(30, configuration.timeout_seconds),
                                    max_bytes=MAX_DOWNLOAD_BYTES)
