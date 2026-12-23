"""Pure compatibility response privacy and byte-range rules."""

from __future__ import annotations

import copy
import html
from typing import Any
from urllib.parse import urlparse

ERROR_RESPONSE_TEMPLATE = '''<!DOCTYPE HTML>
<html lang="en">
    <head>
        <meta charset="utf-8">
        <title>Error response</title>
    </head>
    <body>
        <h1>Error response</h1>
        <p>Error code: %(code)d</p>
        <p>Message: %(message)s.</p>
        <p>Error code explanation: %(code)s - %(explain)s.</p>
    </body>
</html>
'''


def origin_matches_host(origin: str, host: str) -> bool:
    """Compare with the actual Host. Forwarding headers are not authoritative."""
    try:
        parsed = urlparse(origin)
        return bool(
            parsed.scheme in {"http", "https"} and parsed.hostname and not parsed.username and not parsed.password
            and parsed.netloc.lower() == host.strip().lower()
        )
    except ValueError:
        return False


def same_origin_post_allowed(host: str, origin: str | None, referer: str | None) -> bool:
    host = host.split(",", 1)[0].strip().lower()
    if not host:
        return True
    for value in (origin, referer):
        origin_host = (urlparse(value).netloc or "").lower() if value else ""
        if origin_host and origin_host != host:
            return False
    return True


def unsupported_method_body(method: str) -> bytes:
    message = f"Unsupported method ({method!r})"
    explanation = "Server does not support this operation"
    return (ERROR_RESPONSE_TEMPLATE % {
        "code": 501, "message": html.escape(message, quote=False),
        "explain": html.escape(explanation, quote=False),
    }).encode("utf-8", "replace")


def parse_http_byte_range(header: str | None, size: int) -> tuple[int, int] | None:
    if not header:
        return None
    value = header.strip()
    if not value.startswith("bytes=") or "," in value:
        raise ValueError("unsupported range")
    spec = value[len("bytes=") :].strip()
    if "-" not in spec:
        raise ValueError("invalid range")
    start_text, end_text = spec.split("-", 1)
    if not start_text:
        suffix = int(end_text or "0")
        if suffix <= 0:
            raise ValueError("invalid range")
        start = max(0, size - suffix)
        end = size - 1
    else:
        start = int(start_text)
        end = int(end_text) if end_text else size - 1
    if start < 0 or end < start or start >= size:
        raise ValueError("range not satisfiable")
    return start, min(end, size - 1)


def redact_server_details(payload: dict[str, Any]) -> dict[str, Any]:
    value = copy.deepcopy(payload)
    private_keys = {
        "host_save_path",
        "save_path",
        # content_path 与 save_path 语义等价(save_path + 文件名), 此前漏列
        # 使非管理员目录路径脱敏被架空(安全审查 2026-11-05 P2)。
        "content_path",
        "download_path",
        "downloads_host",
        "downloader_path",
        "rss_link",
        "rss_url",
        "recent_video_files",
        "local_files",
        "matched_files",
        "path_alias",
        "debug",
        "debug_info",
        "query_debug",
        "trace",
        "local",
        "path",
        "paths",
        "path_exists",
        "file_path",
        "relative",
        "video_name",
    }

    def clean(node: Any) -> None:
        if isinstance(node, dict):
            for key in list(node):
                if key in private_keys:
                    node.pop(key, None)
                else:
                    clean(node[key])
            if isinstance(node.get("video_files"), list):
                node["video_files"] = [
                    {key: item[key] for key in ("index", "size", "manual_upload") if key in item}
                    for item in node["video_files"]
                    if isinstance(item, dict)
                ]
        elif isinstance(node, list):
            for item in node:
                clean(item)

    clean(value)
    return value


def scrub_internal_payload(value: Any, prefixes: tuple[str, ...]) -> Any:
    if not prefixes:
        return value
    if isinstance(value, str):
        for prefix in prefixes:
            if prefix in value:
                value = value.replace(prefix, "[server]")
        return value
    if isinstance(value, dict):
        return {key: scrub_internal_payload(item, prefixes) for key, item in value.items()}
    if isinstance(value, list):
        return [scrub_internal_payload(item, prefixes) for item in value]
    return value
