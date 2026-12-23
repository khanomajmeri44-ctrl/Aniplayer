from __future__ import annotations

import http.cookiejar
import json
import secrets
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any, cast

from ..capabilities.external import ContextExternalExecution, ExecutionControl
from ..persistence.execution import completed_external_operation
from ..persistence.receipts import qb_hashes_identity
from ..rules.paths import safe_basename
from ..rules.torrent_metadata import inspect_magnet_source, inspect_torrent_metadata
from .qb_ports import (
    Clock,
    QbConfiguration,
    QbCredentialConfiguration,
    QbCredentials,
    QbSavePaths,
    QbTransport,
    SystemClock,
)


class QbCredentialsFile:
    def __init__(self, configuration: QbCredentialConfiguration) -> None:
        self.configuration = configuration

    def read(self) -> tuple[str, str]:
        if not self.configuration.qb_username and not self.configuration.qb_password:
            raise ValueError("qB 凭据未配置，请到设置页或首装向导填写 qB 用户名和密码")
        return self.configuration.qb_username, self.configuration.qb_password


class QbClient:
    def __init__(self, *, configuration: QbConfiguration, credentials: QbCredentials,
                 save_paths: QbSavePaths, transport: QbTransport | None = None,
                 clock: Clock | None = None, execution: ExecutionControl | None = None,
                 boundary_factory: Callable[[], str] | None = None) -> None:
        self.configuration = configuration
        self.credentials = credentials
        self.save_paths = save_paths
        self.clock = clock if clock is not None else SystemClock()
        self.execution = execution if execution is not None else ContextExternalExecution()
        self.boundary_factory = boundary_factory if boundary_factory is not None else lambda: secrets.token_hex(12)
        self.cookiejar = http.cookiejar.CookieJar()
        self.opener: QbTransport = transport if transport is not None else urllib.request.build_opener(
            urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(self.cookiejar))
        self.authed_at = 0.0

    def _read_credentials(self) -> tuple[str, str]:
        return self.credentials.read()

    def _read_response(self, request: Any, timeout: float, receipt: Callable[[], None] | None = None) -> str:
        self.execution.checkpoint()
        response = self.opener.open(request, timeout=timeout)
        try:
            raw = cast(bytes, response.read())
            if receipt is not None:
                try:
                    receipt()
                finally:
                    self.execution.checkpoint()
            self.execution.checkpoint()
        finally:
            response.close()
        self.execution.checkpoint()
        return raw.decode("utf-8", "replace")

    def login(self) -> None:
        self.execution.checkpoint()
        if self.clock.time() - self.authed_at < 300:
            return
        username, password = self._read_credentials()
        data = urllib.parse.urlencode({"username": username, "password": password}).encode()
        req = urllib.request.Request(
            self.configuration.qb_url + "/api/v2/auth/login",
            data=data,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        self.execution.checkpoint()
        body = self._read_response(req, 10)
        if "Ok" not in body:
            raise RuntimeError("qBittorrent login failed")
        self.execution.commit(lambda: setattr(self, "authed_at", self.clock.time()))

    def get_json(self, path: str) -> Any:
        self.login()
        self.execution.checkpoint()
        return json.loads(self._read_response(self.configuration.qb_url + path, 15))

    def post_form(self, path: str, fields: dict[str, Any]) -> str:
        self.login()
        data = urllib.parse.urlencode(fields).encode()
        req = urllib.request.Request(
            self.configuration.qb_url + path,
            data=data,
            headers={"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"},
            method="POST",
        )
        self.execution.checkpoint()
        receipt: Callable[[], None] | None = None
        if path.startswith("/api/v2/torrents/"):
            def record_response() -> None:
                identity = qb_hashes_identity(fields.get("hashes"))
                if identity:
                    completed_external_operation("qb", path, identity)
            receipt = record_response
        return self._read_response(req, 20, receipt)

    def preferences(self) -> Any:
        return self.get_json("/api/v2/app/preferences")

    def set_preferences(self, values: dict[str, Any]) -> None:
        self.post_form("/api/v2/app/setPreferences", {"json": json.dumps(values, separators=(",", ":"))})

    def post_multipart(
        self,
        path: str,
        fields: dict[str, Any],
        files: list[tuple[str, str, bytes, str]],
    ) -> str:
        self.login()
        boundary = "----abmon" + self.boundary_factory()
        body = bytearray()
        for name, value in fields.items():
            body.extend(f"--{boundary}\r\n".encode())
            body.extend(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode())
            body.extend(str(value).encode("utf-8"))
            body.extend(b"\r\n")
        for field_name, filename, content, content_type in files:
            safe_name = safe_basename(filename)
            body.extend(f"--{boundary}\r\n".encode())
            body.extend(
                (
                    f'Content-Disposition: form-data; name="{field_name}"; '
                    f'filename="{safe_name}"\r\n'
                ).encode()
            )
            body.extend(f"Content-Type: {content_type}\r\n\r\n".encode())
            body.extend(content)
            body.extend(b"\r\n")
        body.extend(f"--{boundary}--\r\n".encode())
        req = urllib.request.Request(
            self.configuration.qb_url + path,
            data=bytes(body),
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            method="POST",
        )
        self.execution.checkpoint()
        return self._read_response(req, 30)

    def torrents(self, *, validate_inventory: bool = False) -> list[dict[str, Any]]:
        value = self.get_json("/api/v2/torrents/info")
        if validate_inventory and (
            not isinstance(value, list)
            or any(
                not isinstance(item, dict)
                or not isinstance(item.get("hash"), str)
                or not item["hash"]
                or item["hash"] != item["hash"].strip()
                for item in value
            )
        ):
            raise RuntimeError("qB returned an invalid torrent inventory")
        return value if isinstance(value, list) else []

    def torrent_files(self, torrent_hash: str) -> list[dict[str, Any]]:
        value = self.get_json(
            "/api/v2/torrents/files?hash=" + urllib.parse.quote(str(torrent_hash or ""), safe="")
        )
        return value if isinstance(value, list) else []

    def server_state(self) -> dict[str, Any]:
        value = self.get_json("/api/v2/sync/maindata")
        if isinstance(value, dict) and isinstance(value.get("server_state"), dict):
            return cast(dict[str, Any], value["server_state"])
        return {}

    def pause(self, torrent_hash: str) -> None:
        self.post_form("/api/v2/torrents/pause", {"hashes": torrent_hash})

    def delete(self, torrent_hash: str, delete_files: bool = False) -> None:
        self.post_form(
            "/api/v2/torrents/delete",
            {"hashes": torrent_hash, "deleteFiles": "true" if delete_files else "false"},
        )

    def resume(self, torrent_hash: str) -> None:
        fields = {"hashes": torrent_hash}
        try:
            self.post_form("/api/v2/torrents/resume", fields)
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise
            self.post_form("/api/v2/torrents/start", fields)

    def recheck(self, torrent_hash: str) -> None:
        self.post_form("/api/v2/torrents/recheck", {"hashes": torrent_hash})

    def reannounce(self, torrent_hash: str) -> None:
        self.post_form("/api/v2/torrents/reannounce", {"hashes": torrent_hash})

    def set_location(self, torrent_hash: str, location: str) -> None:
        self.post_form(
            "/api/v2/torrents/setLocation",
            {"hashes": torrent_hash, "location": location},
        )

    def force_start(self, torrent_hash: str, enabled: bool = True) -> None:
        self.post_form(
            "/api/v2/torrents/setForceStart",
            {"hashes": torrent_hash, "value": "true" if enabled else "false"},
        )

    def top_priority(self, torrent_hash: str) -> None:
        self.post_form("/api/v2/torrents/topPrio", {"hashes": torrent_hash})

    def set_file_priority(self, torrent_hash: str, file_index: int, priority: int) -> None:
        """Set one file's priority inside a torrent (0 = skip download)."""
        self.post_form(
            "/api/v2/torrents/filePrio",
            {"hash": torrent_hash, "id": str(int(file_index)), "priority": str(int(priority))},
        )


    def delete_tag_definition(self, tag: str) -> None:
        self.post_form("/api/v2/torrents/deleteTags", {"tags": tag})

    def add_url(self, url: str, save_path: str | None = None, *, tag: str | None = None) -> str:
        if any(ord(char) < 32 or ord(char) == 127 for char in url):
            raise ValueError("qB 下载链接包含无效控制字符")
        if url.lstrip().lower().startswith("magnet:"):
            url = inspect_magnet_source(url).url
        fields: dict[str, Any] = {
            "urls": url,
            "paused": "false",
            "autoTMM": "false",
        }
        if save_path:
            fields["savepath"] = self.save_paths.resolve(save_path) or save_path
        if tag:
            fields["tags"] = tag
        return self.post_form("/api/v2/torrents/add", fields)

    def add_torrent_bytes(
        self, content: bytes, filename: str, save_path: str | None = None, *,
        tag: str | None = None, stopped: bool = False,
    ) -> str:
        self.execution.checkpoint()
        inspect_torrent_metadata(content)
        self.execution.checkpoint()
        fields: dict[str, Any] = {
            "paused": "true" if stopped else "false",
            "autoTMM": "false",
        }
        if stopped:
            fields["stopped"] = "true"
        if save_path:
            fields["savepath"] = self.save_paths.resolve(save_path) or save_path
        if tag:
            fields["tags"] = tag
        return self.post_multipart(
            "/api/v2/torrents/add",
            fields,
            [("torrents", filename or "source.torrent", content, "application/x-bittorrent")],
        )
