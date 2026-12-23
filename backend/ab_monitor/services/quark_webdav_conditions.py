"""Version conditions for mutating an approved WebDAV resource."""

from __future__ import annotations

from typing import TypeGuard
from unicodedata import category
from urllib.parse import unquote, urljoin, urlsplit
from xml.etree.ElementTree import ParseError

from ..rules.xml import parse_untrusted_xml
from .netdisk_files import strong_etag

_DAV = "{DAV:}"


def exact_netdisk_path(value: object, *, allow_root: bool = False) -> TypeGuard[str]:
    """Accept displayable cloud paths without altering any filename characters."""
    if not isinstance(value, str) or not value.startswith("/") or len(value) > 400:
        return False
    if value == "/":
        return allow_root
    if "//" in value or "\\" in value:
        return False
    if any(part in {".", ".."} or part.isspace() for part in value.strip("/").split("/")):
        return False
    return all(
        category(char) not in {"Cc", "Cf", "Cs", "Zl", "Zp"} or char in {"\u200c", "\u200d"}
        for char in value
    )


def require_version_etag(value: object) -> str:
    etag = strong_etag(value)
    if not etag or etag == '""' or any(
        not 33 <= ord(char) <= 126 or char in "[]\\" for char in etag[1:-1]
    ):
        raise ValueError("网盘未提供可验证的文件版本，请刷新目录后重新发起")
    return etag


def resource_version(body: bytes, url: str) -> str:
    """Read a strong ETag from the exact resource in a Depth: 0 response."""
    try:
        document = parse_untrusted_xml(body.decode("utf-8"))
        expected = urlsplit(url)
        tags: list[str] = []
        matches = 0
        if document.tag != f"{_DAV}multistatus":
            raise ValueError
        for response in document.findall(f"{_DAV}response"):
            href = response.findtext(f"{_DAV}href")
            if not href:
                continue
            resource = urlsplit(urljoin(url, href))
            if (
                resource.scheme != expected.scheme or resource.netloc != expected.netloc
                or resource.query or resource.fragment
                or unquote(resource.path, errors="strict").rstrip("/") != unquote(expected.path, errors="strict").rstrip("/")
            ):
                continue
            matches += 1
            for item in response.findall(f"{_DAV}propstat"):
                status = (item.findtext(f"{_DAV}status") or "").split()
                if len(status) >= 2 and status[1] == "200":
                    tags.extend(node.text or "" for node in item.findall(f"{_DAV}prop/{_DAV}getetag"))
        if matches != 1 or len(tags) != 1:
            raise ValueError
    except (ParseError, ValueError) as exc:
        raise ValueError("无法读取所选网盘文件的版本，请刷新目录后重新发起") from exc
    return require_version_etag(tags[0])
