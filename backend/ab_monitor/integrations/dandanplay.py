from __future__ import annotations

import asyncio
import base64
import email.utils
import hashlib
import math
import time
from dataclasses import dataclass
from typing import Any, ClassVar
from urllib.parse import urljoin, urlparse

import httpx

from ..danmaku_timing import measure
from ..outbound_proxy import AsyncPurposeClient


class DandanplayError(RuntimeError):
    def __init__(self, message: str, *, status_code: int = 0, auth_error: bool = False):
        super().__init__(message)
        self.status_code = status_code
        self.auth_error = auth_error


@dataclass(frozen=True, slots=True)
class DandanplayConfig:
    enabled: bool
    app_id: str
    secrets: tuple[str, ...]
    username: str
    version: str
    base_url: str = "https://api.dandanplay.net"

    @classmethod
    def from_settings(cls, value: dict[str, Any]) -> DandanplayConfig:
        secrets = tuple(
            secret
            for secret in (
                str(value.get("app_secret_1") or "").strip(),
                str(value.get("app_secret_2") or "").strip(),
            )
            if secret
        )
        return cls(
            enabled=bool(value.get("enabled", True)),
            app_id=str(value.get("app_id") or "").strip(),
            secrets=secrets,
            username=str(value.get("username") or "").strip()[:80],
            version=str(value.get("version") or "1.0").strip()[:32] or "1.0",
        )

    @property
    def configured(self) -> bool:
        return self.enabled and bool(self.app_id and self.secrets)


class DandanplayClient:
    MAX_RESPONSE_BYTES = 25 * 1024 * 1024
    RETRYABLE_STATUS_CODES: ClassVar[set[int]] = {408, 425, 429, 500, 502, 503, 504}
    REDIRECT_STATUS_CODES: ClassVar[set[int]] = {301, 302, 303, 307, 308}
    MAX_ATTEMPTS = 3
    MAX_CLOCK_SKEW_SECONDS = 24 * 60 * 60
    _clock_offset_seconds: ClassVar[float] = 0.0

    def __init__(self, client: httpx.AsyncClient | AsyncPurposeClient, config: DandanplayConfig):
        self.client = client
        self.config = config

    @classmethod
    def _sync_clock_from_response(cls, response: httpx.Response) -> bool:
        """Use the authenticated API server's Date header when the host clock is wrong."""
        raw_date = str(response.headers.get("date") or "").strip()
        if not raw_date:
            return False
        try:
            server_time = email.utils.parsedate_to_datetime(raw_date).timestamp()
        except (TypeError, ValueError, OverflowError):
            return False
        offset = server_time - time.time()
        if not math.isfinite(offset) or abs(offset) > cls.MAX_CLOCK_SKEW_SECONDS:
            return False
        cls._clock_offset_seconds = offset
        return True

    @staticmethod
    def signature(app_id: str, timestamp: int, path: str, secret: str) -> str:
        raw = f"{app_id}{timestamp}{path}{secret}".encode()
        return base64.b64encode(hashlib.sha256(raw).digest()).decode("ascii")

    @staticmethod
    def _safe_redirect(url: str) -> str:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        if parsed.scheme != "https" or not (host == "dandanplay.net" or host.endswith(".dandanplay.net")):
            raise DandanplayError("Dandanplay returned an unsafe redirect")
        return url

    @classmethod
    def _decode(cls, response: httpx.Response) -> dict[str, Any]:
        try:
            length = int(response.headers.get("content-length") or 0)
        except ValueError as exc:
            raise DandanplayError("Dandanplay returned an invalid content length") from exc
        if length > cls.MAX_RESPONSE_BYTES or len(response.content) > cls.MAX_RESPONSE_BYTES:
            raise DandanplayError("Dandanplay response is too large")
        try:
            payload = response.json()
        except ValueError as exc:
            raise DandanplayError("Dandanplay returned invalid JSON", status_code=response.status_code) from exc
        if not isinstance(payload, dict):
            raise DandanplayError("Dandanplay returned an invalid payload", status_code=response.status_code)
        if payload.get("success") is False:
            raise DandanplayError(str(payload.get("errorMessage") or "Dandanplay request failed"))
        return payload

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        allow_redirect: bool = False,
    ) -> dict[str, Any]:
        if not self.config.configured:
            raise DandanplayError("Dandanplay is not configured")
        last_error: DandanplayError | None = None
        for secret in self.config.secrets:
            auth_failed = False
            for attempt in range(self.MAX_ATTEMPTS):
                timestamp = int(time.time() + self._clock_offset_seconds)
                headers = {
                    "X-AppId": self.config.app_id,
                    "X-Timestamp": str(timestamp),
                    "X-Signature": self.signature(self.config.app_id, timestamp, path, secret),
                    "User-Agent": f"AniPlayer/{self.config.version}",
                    "Accept": "application/json",
                    "Accept-Encoding": "gzip",
                }
                try:
                    with measure("provider_api") as timing:
                        response = await self.client.request(
                            method,
                            self.config.base_url + path,
                            params=params,
                            json=json_body,
                            headers=headers,
                        )
                        timing["status_code"] = response.status_code
                        timing["response_bytes"] = len(response.content)
                        if "aniplayer_wire_bytes" in response.extensions:
                            timing["wire_bytes"] = response.extensions["aniplayer_wire_bytes"]
                        timing.update(response.extensions.get('aniplayer_thread_timing', {}))
                except httpx.HTTPError as exc:
                    if attempt + 1 < self.MAX_ATTEMPTS:
                        with measure("retry_wait"):
                            await asyncio.sleep(0.15 * (attempt + 1))
                        continue
                    raise DandanplayError(f"Dandanplay network error: {type(exc).__name__}") from exc
                if response.status_code in {401, 403}:
                    error_message = response.headers.get("x-error-message") or ""
                    if not error_message:
                        try:
                            body = response.json()
                            if isinstance(body, dict):
                                error_message = str(body.get("errorMessage") or "")
                        except ValueError:
                            pass
                    error_message = error_message or "Dandanplay authentication failed"
                    if (
                        error_message.strip().casefold() == "invalid timestamp"
                        and attempt + 1 < self.MAX_ATTEMPTS
                        and self._sync_clock_from_response(response)
                    ):
                        continue
                    last_error = DandanplayError(
                        error_message,
                        status_code=response.status_code,
                        auth_error=True,
                    )
                    auth_failed = True
                    break
                if response.status_code in self.REDIRECT_STATUS_CODES and allow_redirect:
                    location = self._safe_redirect(urljoin(str(response.url), response.headers.get("location") or ""))
                    try:
                        with measure("provider_cdn") as timing:
                            redirected = await self.client.get(
                                location,
                                headers={"User-Agent": f"AniPlayer/{self.config.version}", "Accept": "application/json",
                                         "Accept-Encoding": "gzip"},
                            )
                            timing["status_code"] = redirected.status_code
                            timing["response_bytes"] = len(redirected.content)
                            if "aniplayer_wire_bytes" in redirected.extensions:
                                timing["wire_bytes"] = redirected.extensions["aniplayer_wire_bytes"]
                            timing.update(redirected.extensions.get('aniplayer_thread_timing', {}))
                    except httpx.HTTPError as exc:
                        if attempt + 1 < self.MAX_ATTEMPTS:
                            with measure("retry_wait"):
                                await asyncio.sleep(0.15 * (attempt + 1))
                            continue
                        raise DandanplayError(f"Dandanplay CDN error: {type(exc).__name__}") from exc
                    if redirected.status_code in self.RETRYABLE_STATUS_CODES and attempt + 1 < self.MAX_ATTEMPTS:
                        with measure("retry_wait"):
                            await asyncio.sleep(0.15 * (attempt + 1))
                        continue
                    if redirected.status_code >= 400:
                        raise DandanplayError("Dandanplay CDN request failed", status_code=redirected.status_code)
                    with measure("provider_decode"):
                        return self._decode(redirected)
                if response.status_code in self.RETRYABLE_STATUS_CODES and attempt + 1 < self.MAX_ATTEMPTS:
                    retry_after = response.headers.get("retry-after") or ""
                    try:
                        delay = max(0.0, min(2.0, float(retry_after)))
                    except ValueError:
                        delay = 0.15 * (attempt + 1)
                    with measure("retry_wait"):
                        await asyncio.sleep(delay)
                    continue
                if response.status_code >= 400:
                    raise DandanplayError("Dandanplay request failed", status_code=response.status_code)
                with measure("provider_decode"):
                    return self._decode(response)
            if auth_failed:
                continue
        raise last_error or DandanplayError("Dandanplay authentication failed", auth_error=True)

    async def match(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._request("POST", "/api/v2/match", json_body=payload)

    async def search_episodes(self, anime: str, episode: str) -> dict[str, Any]:
        return await self._request(
            "GET",
            "/api/v2/search/episodes",
            params={"anime": anime, "episode": episode},
        )

    async def comments(self, episode_id: int, *, from_id: int = 0) -> dict[str, Any]:
        return await self._request(
            "GET",
            f"/api/v2/comment/{int(episode_id)}",
            params={"from": max(0, int(from_id)), "withRelated": "true", "chConvert": 1},
            allow_redirect=True,
        )

    async def post_comment(
        self, episode_id: int, user_token: str, comment: dict[str, Any]
    ) -> dict[str, Any]:
        """Send one comment as the signed-in user (official POST /comment/{id}).

        弹弹play 发送弹幕走用户个人 Api Token(Bearer), 与匿名读取的 App 签名
        通道分离; 请求体 {p,v,c,m} 由调用方按官方规范构造并已在此校验长度。
        """
        text = str(comment.get("m") or "")
        if not text.strip() or len(text) > 100:
            raise DandanplayError("弹幕内容必须为 1-100 个字符")
        mode = int(comment.get("v") or 0)
        if mode not in (0, 1, 2):
            raise DandanplayError("弹幕模式只支持滚动/顶部/底部")
        color = int(comment.get("c") or 16777215)
        if not 0 <= color <= 0xFFFFFF:
            raise DandanplayError("弹幕颜色无效")
        position = float(comment.get("p") or 0)
        if position < 0:
            raise DandanplayError("弹幕时间无效")
        return await self._user_request(
            "POST", f"/api/v2/comment/{int(episode_id)}", user_token,
            json_body={"p": position, "v": mode, "c": color, "m": text},
        )

    async def renew_user_token(self, token: str) -> str:
        data = await self._user_request("GET", "/api/v2/login/renew", token)
        renewed = data.get("token")
        if not isinstance(renewed, str) or not renewed or len(renewed) > 4096 or not renewed.isascii() or not renewed.isprintable() or " " in renewed:
            raise DandanplayError("弹弹play没有返回有效的登录凭据", auth_error=True)
        return renewed

    async def _user_request(
        self, method: str, path: str, token: str, *, json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not token or not token.strip():
            # 空白串也曾穿透旧守卫 (回归用例 _token="   " 锁定该行为)。
            raise DandanplayError("尚未登录弹弹play账号", auth_error=True)
        timestamp = int(time.time() + self._clock_offset_seconds)
        headers = {
            "X-AppId": self.config.app_id,
            "X-Timestamp": str(timestamp),
            "Authorization": f"Bearer {token}",
            "User-Agent": f"AniPlayer/{self.config.version}",
            "Accept": "application/json",
            "Accept-Encoding": "gzip",
        }
        if method == "GET" and self.config.secrets:
            headers["X-Signature"] = self.signature(self.config.app_id, timestamp, path, self.config.secrets[0])
        if isinstance(self.client, AsyncPurposeClient) and self.client.follow_redirects:
            raise DandanplayError("弹弹play账号请求不支持重定向")
        options: dict[str, Any] = {"json": json_body, "headers": headers}
        if isinstance(self.client, httpx.AsyncClient):
            options["follow_redirects"] = False
        try:
            with measure("provider_api") as timing:
                response = await self.client.request(method, self.config.base_url + path, **options)
                timing["status_code"] = response.status_code
                timing["response_bytes"] = len(response.content)
        except httpx.HTTPError as exc:
            raise DandanplayError("无法连接弹弹play") from exc
        if response.status_code in (401, 403):
            raise DandanplayError("弹弹play登录已失效，请重新连接账号", auth_error=True)
        if not response.is_success:
            raise DandanplayError("弹弹play暂时无法完成请求", status_code=response.status_code)
        data = self._decode(response)
        if str(data.get("errorCode", 0)) not in ("0", ""):
            raise DandanplayError(str(data.get("errorMessage") or "弹弹play拒绝了请求")[:120])
        return data
