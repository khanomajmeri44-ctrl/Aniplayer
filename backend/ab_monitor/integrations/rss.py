from __future__ import annotations

import re
import ssl
import threading
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from collections.abc import Callable
from functools import partial
from typing import Any

from ..agents.network import pinned_public_target
from ..capabilities.cache import MetadataCache
from ..capabilities.external import ContextExternalExecution, ExecutionControl
from ..rules.episodes import (
    extract_rss_episode_label,
    extract_rss_episode_number,
    extract_rss_episode_span,
    extract_special_episode_number,
    is_collection_title,
)
from ..rules.sources import (
    MIKAN_PRIMARY_HOST,
    ab_filter_values,
    filter_matches_title,
    is_mikan_host,
    magnet_from_source,
    mikan_rss_ids,
    mikan_url_candidates,
    torrent_hash_from_url,
    torrent_url_candidates,
)
from ..rules.xml import parse_untrusted_xml, xml_child_attr, xml_child_text, xml_local_name
from .rss_ports import Clock, RssConfiguration, RssTransport, SystemClock

USER_AGENT = """AniPlayer/0.1 (AutoBangumi status dashboard)"""


class RssClient:
    MAX_FEED_BYTES = 8 * 1024 * 1024
    MAX_FEED_ITEMS = 5000
    MAX_TORRENT_BYTES = 32 * 1024 * 1024
    TORRENT_MEMORY_CACHE_BYTES = 2 * 1024 * 1024
    TORRENT_MEMORY_CACHE_ITEMS = 8
    TORRENT_MEMORY_CACHE_TTL = 10 * 60
    MIKAN_ROUTE_CACHE_TTL = 300.0
    FEED_META_CACHE_MAX = 256

    def __init__(self, *, configuration: RssConfiguration, cache: MetadataCache, transport: RssTransport,
                 purpose_transport: Callable[[str], RssTransport], clock: Clock | None = None,
                 execution: ExecutionControl | None = None) -> None:
        self.configuration = configuration
        self.cache = cache
        self.torrent_cache_lock = threading.Lock()
        self.torrent_memory_cache: dict[str, tuple[float, bytes]] = {}
        self._route_lock = threading.Lock()
        self._preferred_mikan_route: tuple[float, str, bool] | None = None
        self._last_feed_meta: dict[str, dict[str, Any]] = {}
        self.opener = transport
        self.purpose_transport = purpose_transport
        self.clock = clock if clock is not None else SystemClock()
        self.execution = execution if execution is not None else ContextExternalExecution()

    def _public_transport(self, purpose: str) -> RssTransport:
        return self.purpose_transport(purpose) if purpose != "general" else self.opener

    def last_feed_status(self, url: str) -> dict[str, Any] | None:
        with self._route_lock:
            meta = self._last_feed_meta.get((url or "").strip())
            return dict(meta) if meta is not None else None

    def _record_feed_status(self, url: str, meta: dict[str, Any]) -> None:
        key = (url or "").strip()
        if not key:
            return
        with self._route_lock:
            self._last_feed_meta[key] = dict(meta)
            while len(self._last_feed_meta) > self.FEED_META_CACHE_MAX:
                self._last_feed_meta.pop(next(iter(self._last_feed_meta)))

    def _mikan_routes(self, url: str, purpose: str) -> list[tuple[str, RssTransport, bool]]:
        primary = self._public_transport(purpose)
        direct = self.opener
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme.lower() != "https" or not is_mikan_host(parsed.netloc):
            return [(url, primary, primary is direct)]
        routes: list[tuple[str, RssTransport, bool]] = []
        for idx, candidate in enumerate(mikan_url_candidates(url)):
            host = urllib.parse.urlparse(candidate).netloc.lower()
            if idx == 0:
                routes.append((candidate, primary, primary is direct))
                if host != MIKAN_PRIMARY_HOST and primary is not direct:
                    routes.append((candidate, direct, True))
            elif host == MIKAN_PRIMARY_HOST:
                routes.append((candidate, primary, primary is direct))
            else:
                routes.append((candidate, direct, True))
                if primary is not direct:
                    routes.append((candidate, primary, False))
        now = self.clock.monotonic()
        with self._route_lock:
            preferred = self._preferred_mikan_route
        if preferred is not None and now - preferred[0] <= self.MIKAN_ROUTE_CACHE_TTL:
            pref_host, pref_direct = preferred[1], preferred[2]
            for idx, (candidate, _transport, use_direct) in enumerate(routes):
                if urllib.parse.urlparse(candidate).netloc.lower() == pref_host and use_direct == pref_direct:
                    routes.insert(0, routes.pop(idx))
                    break
        return routes

    def is_retryable(self, exc: BaseException) -> bool:
        if isinstance(exc, urllib.error.HTTPError):
            return exc.code == 429 or exc.code >= 500
        return isinstance(exc, (urllib.error.URLError, TimeoutError, ConnectionError, OSError, ssl.SSLError))

    def normalize_items(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        normalized = []
        for item in items or []:
            if not isinstance(item, dict):
                continue
            title = str(item.get("name") or "")
            value = dict(item)
            value["is_collection"] = is_collection_title(title)
            value["episode"] = extract_rss_episode_number(title)
            value["episode_label"] = extract_rss_episode_label(title)
            span = extract_rss_episode_span(title)
            value["episode_start"] = span[0] if span else None
            value["episode_end"] = span[1] if span else None
            normalized.append(value)
        return normalized

    def registered_purpose(self, url: str) -> str:
        value = self.cache.get_any("rss_proxy_purpose", url)
        return "mikan" if value == "mikan" else "general"

    def source_purpose(self, ab: dict[str, Any]) -> str:
        url = str(ab.get("rss_link") or "")
        # Old AB records retain the Mikan feed schema, even on custom mirrors.
        # This is a migration of feed provenance, not hostname-based routing.
        ids = mikan_rss_ids(url)
        if self.registered_purpose(url) == "mikan" or (urllib.parse.urlsplit(url).path.lower().rstrip("/") == "/rss/bangumi" and all(x and x > 0 for x in ids)):
            return "mikan"
        return "general"

    def feed_items(self, url: str, force_refresh: bool = False, *, purpose: str = "general") -> list[dict[str, Any]]:
        self.execution.checkpoint()
        url = (url or "").strip()
        if not url:
            return []
        if purpose == "mikan" and self.registered_purpose(url) != "mikan":
            self.execution.commit(partial(self.cache.set, "rss_proxy_purpose", url, "mikan"))
        if not force_refresh:
            cached = self.cache.get("rss", url, min(self.configuration.cache_ttl_seconds, 1800))
            if cached is not None:
                items = self.normalize_items(cached)
                self.remember_source_purpose(items, purpose)
                self._record_feed_status(url, {"stale": False, "error": None, "host": urllib.parse.urlparse(url).netloc.lower(), "cached": True})
                return items

        attempts = max(self.configuration.bgm_retries, 1)
        routes = self._mikan_routes(url, purpose)
        is_mikan_multi = len(routes) > 1
        last_exc: BaseException | None = None
        for attempt in range(attempts):
            retryable_in_round = False
            for candidate_url, transport, use_direct in routes:
                req = urllib.request.Request(
                    candidate_url,
                    headers={
                        "User-Agent": USER_AGENT,
                        "Accept": "application/rss+xml, application/xml, text/xml, */*",
                    },
                )
                try:
                    self.execution.checkpoint()
                    # 安全审查 2026-11-05 P1: 校验与连接共用同一轮解析(直连钉扎/
                    # 代理逐跳复核), 取代旧的"门禁解析+传输再解析"两轮窗口。
                    with transport.open_public(
                        req, timeout=self.configuration.bgm_timeout_seconds, pin_target=pinned_public_target
                    ) as response:
                        raw = response.read(self.MAX_FEED_BYTES + 1)
                        self.execution.checkpoint()
                    self.execution.checkpoint()
                    if len(raw) > self.MAX_FEED_BYTES:
                        raise ValueError("RSS feed is too large")
                    items = self.normalize_items(self.parse_feed(raw, base_url=candidate_url))
                    cover = self._feed_cover(raw, base_url=candidate_url)
                    if cover:
                        for item in items:
                            if not item.get("image"):
                                item["image"] = cover
                    self.remember_source_purpose(items, purpose)
                    self.execution.commit(partial(self.cache.set, "rss", url, items))
                    candidate_host = urllib.parse.urlparse(candidate_url).netloc.lower()
                    if is_mikan_multi:
                        with self._route_lock:
                            self._preferred_mikan_route = (self.clock.monotonic(), candidate_host, use_direct)
                    self._record_feed_status(url, {"stale": False, "error": None, "host": candidate_host, "direct": use_direct, "cached": False})
                    return items
                except InterruptedError:
                    raise
                except Exception as exc:
                    last_exc = exc
                    if self.is_retryable(exc):
                        retryable_in_round = True
                    if not is_mikan_multi and not self.is_retryable(exc):
                        break
            if not retryable_in_round or attempt >= attempts - 1:
                stale = self.cache.get_any("rss", url)
                if stale is not None:
                    items = self.normalize_items(stale)
                    self.remember_source_purpose(items, purpose)
                    self._record_feed_status(
                        url,
                        {"stale": True, "error": f"{type(last_exc).__name__}: {last_exc}", "host": None, "direct": False, "cached": True},
                    )
                    return items
                self._record_feed_status(
                    url,
                    {"stale": False, "error": f"{type(last_exc).__name__}: {last_exc}", "host": None, "direct": False, "cached": False},
                )
                assert last_exc is not None
                raise last_exc
            self.execution.wait(self.configuration.bgm_retry_delay_seconds * (attempt + 1))
        raise RuntimeError(f"RSS request failed: {last_exc}")

    def remember_source_purpose(self, items: list[dict[str, Any]], purpose: str) -> None:
        if purpose == "mikan":
            for item in items:
                if item.get("url") and self.registered_purpose(item["url"]) != "mikan":
                    self.execution.commit(partial(self.cache.set, "rss_proxy_purpose", item["url"], "mikan"))

    def fetch_bytes(self, url: str, *, purpose: str = "general") -> bytes:
        self.execution.checkpoint()
        # VULN-002: the default urllib opener would happily fetch file:// and
        # ftp://; only http(s) may leave the building from feed-derived URLs.
        allowed_schemes = {"http", "https"}
        candidates = [
            candidate
            for candidate in torrent_url_candidates(url)
            if urllib.parse.urlparse(candidate).scheme.lower() in allowed_schemes
        ]
        if not candidates:
            raise ValueError("unsupported download URL scheme")
        now = self.clock.monotonic()
        cached_content: bytes | None = None
        with self.torrent_cache_lock:
            expired = [
                key
                for key, (stored_at, _content) in self.torrent_memory_cache.items()
                if now - stored_at > self.TORRENT_MEMORY_CACHE_TTL
            ]
            for key in expired:
                self.torrent_memory_cache.pop(key, None)
            for candidate in candidates:
                cached = self.torrent_memory_cache.get(candidate)
                if cached:
                    cached_content = cached[1]
                    break
        self.execution.checkpoint()
        if cached_content is not None:
            return cached_content
        attempts = max(self.configuration.bgm_retries, 1)
        last_exc: BaseException | None = None
        primary_transport = self._public_transport(purpose)
        direct_transport = self.opener
        for candidate in candidates:
            host = urllib.parse.urlparse(candidate).netloc.lower()
            transports: list[RssTransport] = [primary_transport]
            if is_mikan_host(host) and host != MIKAN_PRIMARY_HOST and primary_transport is not direct_transport:
                transports = [direct_transport, primary_transport]
            for transport in transports:
                for attempt in range(attempts):
                    req = urllib.request.Request(
                        candidate,
                        headers={
                            "User-Agent": USER_AGENT,
                            "Accept": "application/x-bittorrent, application/octet-stream, */*",
                        },
                    )
                    try:
                        self.execution.checkpoint()
                        # 安全审查 2026-11-05 P1: 同 feed_items, 钉扎/逐跳复核见 open_public。
                        with transport.open_public(
                            req, timeout=self.configuration.bgm_timeout_seconds, pin_target=pinned_public_target
                        ) as response:
                            content = response.read(self.MAX_TORRENT_BYTES + 1)
                            self.execution.checkpoint()
                        self.execution.checkpoint()
                        if len(content) > self.MAX_TORRENT_BYTES:
                            raise ValueError("torrent metadata is too large")
                        if len(content) <= self.TORRENT_MEMORY_CACHE_BYTES:
                            self.execution.commit(partial(self._remember_torrent, candidate, content))
                        return content
                    except InterruptedError:
                        raise
                    except Exception as exc:
                        last_exc = exc
                        if not self.is_retryable(exc) or attempt >= attempts - 1:
                            break
                        self.execution.wait(self.configuration.bgm_retry_delay_seconds * (attempt + 1))
        if last_exc:
            raise last_exc
        raise ValueError("missing download URL")

    def _remember_torrent(self, candidate: str, content: bytes) -> None:
        with self.torrent_cache_lock:
            self.torrent_memory_cache[candidate] = (self.clock.monotonic(), content)
            while len(self.torrent_memory_cache) > self.TORRENT_MEMORY_CACHE_ITEMS:
                self.torrent_memory_cache.pop(next(iter(self.torrent_memory_cache)))

    @staticmethod
    def _absolute_image(value: str, base_url: str = "") -> str:
        raw = str(value or "").strip()
        if not raw:
            return ""
        try:
            absolute = urllib.parse.urljoin(base_url, raw)
            parsed = urllib.parse.urlsplit(absolute)
        except ValueError:
            return ""
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return ""
        if parsed.username or parsed.password:
            return ""
        return absolute

    def _item_image(self, node: ET.Element, link: str, base_url: str = "") -> str:
        candidates: list[str] = []
        for child in list(node):
            name = xml_local_name(child.tag).lower()
            if name == "enclosure":
                if (child.attrib.get("type") or "").lower().startswith("image/"):
                    candidates.append(child.attrib.get("url") or "")
            elif name in {"thumbnail", "image"}:
                candidates.append(
                    child.attrib.get("url")
                    or child.attrib.get("href")
                    or xml_child_text(child, "url")
                    or ""
                )
            elif name == "content" and (
                (child.attrib.get("medium") or "").lower() == "image"
                or (child.attrib.get("type") or "").lower().startswith("image/")
            ):
                candidates.append(child.attrib.get("url") or "")
            elif name == "link":
                relation = (child.attrib.get("rel") or "").lower()
                content_type = (child.attrib.get("type") or "").lower()
                if relation == "image" or (relation == "enclosure" and content_type.startswith("image/")):
                    candidates.append(child.attrib.get("href") or "")
        for name in ("description", "encoded", "content"):
            text = xml_child_text(node, name)
            if not text:
                continue
            match = re.search(r"<img\b[^>]*\bsrc\s*=\s*[\"']([^\"']+)[\"']", text, re.IGNORECASE)
            if match:
                candidates.append(match.group(1))
        for candidate in candidates:
            image = self._absolute_image(candidate, base_url or link)
            if image:
                return image
        return ""

    def _item_link(self, node: ET.Element) -> str:
        enclosure = xml_child_attr(node, "enclosure", "url")
        enclosure_type = xml_child_attr(node, "enclosure", "type").lower()
        if enclosure and not enclosure_type.startswith("image/"):
            return enclosure
        links = [child for child in list(node) if xml_local_name(child.tag).lower() == "link"]
        for child in links:
            relation = (child.attrib.get("rel") or "").lower()
            content_type = (child.attrib.get("type") or "").lower()
            href = child.attrib.get("href") or ""
            if relation == "enclosure" and href and not content_type.startswith("image/"):
                return href
        for child in links:
            relation = (child.attrib.get("rel") or "").lower()
            href = child.attrib.get("href") or ""
            if relation in {"enclosure", "alternate"} and href:
                return href
        for child in links:
            href = child.attrib.get("href") or (child.text or "").strip()
            if href:
                return href
        return ""

    def _feed_cover(self, raw: bytes, base_url: str = "") -> str:
        try:
            root = parse_untrusted_xml(raw)
        except Exception:
            return ""
        containers = [root]
        for child in list(root):
            if xml_local_name(child.tag).lower() in {"channel", "feed"}:
                containers.append(child)
        for container in containers:
            for child in list(container):
                name = xml_local_name(child.tag).lower()
                candidate = ""
                if name == "image":
                    candidate = child.attrib.get("href") or child.attrib.get("url") or xml_child_text(child, "url")
                elif name == "thumbnail":
                    candidate = child.attrib.get("url") or ""
                elif name in {"logo", "icon"}:
                    candidate = (child.text or "").strip()
                image = self._absolute_image(candidate, base_url)
                if image:
                    return image
        return ""

    @staticmethod
    def _sanitize_xml_fragment(value: str) -> str:
        value = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", value)
        return re.sub(
            r"&(?!#(?:x[0-9a-fA-F]+|\d+);|amp;|lt;|gt;|quot;|apos;)",
            "&amp;",
            value,
        )

    def _feed_item_nodes(self, raw: bytes) -> list[ET.Element]:
        if not raw:
            raise ValueError("RSS feed is empty")
        if len(raw) > self.MAX_FEED_BYTES:
            raise ValueError("RSS feed is too large")
        try:
            root = parse_untrusted_xml(raw)
            return [node for node in root.iter() if xml_local_name(node.tag) in {"item", "entry"}][: self.MAX_FEED_ITEMS]
        except ET.ParseError as original_error:
            # Some old Mikan feeds are cut off after valid items. Recover only
            # complete item/entry elements and still use ElementTree for their fields.
            text = self._sanitize_xml_fragment(raw.decode("utf-8-sig", errors="replace"))
            # 在原文上做大小写不敏感定位: str.lower() 对个别字符(İ/ẞ)不是
            # 等长映射, lower 里的 find 偏移与 text 切片会错位切出残缺片段。
            opening = re.compile(r"<(item|entry)\b", re.IGNORECASE)
            nodes: list[ET.Element] = []
            for match in opening.finditer(text):
                if len(nodes) >= self.MAX_FEED_ITEMS:
                    break
                opening_end = text.find(">", match.end())
                if opening_end < 0:
                    break
                tag = match.group(1)
                close = re.search(rf"</{re.escape(tag)}\s*>", text[opening_end + 1 :], re.IGNORECASE)
                if close is None:
                    continue
                fragment_end = opening_end + 1 + close.end()
                try:
                    nodes.append(parse_untrusted_xml(text[match.start() : fragment_end]))
                except ET.ParseError:
                    continue
            if not nodes:
                raise original_error
            return nodes

    def parse_feed(self, raw: bytes, *, base_url: str = "") -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for node in self._feed_item_nodes(raw):
            title = xml_child_text(node, "title")
            link = self._item_link(node)
            guid = xml_child_text(node, "guid") or xml_child_text(node, "id")
            pubdate = (
                xml_child_text(node, "pubDate")
                or xml_child_text(node, "published")
                or xml_child_text(node, "updated")
            )
            special_episode = extract_special_episode_number(title)
            episode_kind = "sp" if special_episode is not None else "tv"
            episode = special_episode if special_episode is not None else extract_rss_episode_number(title)
            episode_label = f"SP{special_episode:g}" if special_episode is not None else extract_rss_episode_label(title)
            info_hash = torrent_hash_from_url(link)
            span = extract_rss_episode_span(title)
            item = {
                "source_type": "rss",
                "name": title,
                "url": link,
                "guid": guid,
                "pubdate": pubdate,
                "episode": episode,
                "episode_label": episode_label,
                "episode_kind": episode_kind,
                "hash": info_hash,
                "magnet": magnet_from_source(title, link, info_hash),
                "is_collection": is_collection_title(title),
                "episode_start": span[0] if span else None,
                "episode_end": span[1] if span else None,
            }
            image = self._item_image(node, link, base_url)
            if image:
                item["image"] = image
            items.append(item)
        return items

    def collection_sources(self, ab: dict[str, Any], force_refresh: bool = False) -> list[dict[str, Any]]:
        rss_link = ab.get("rss_link") or ""
        filters = ab_filter_values(ab.get("filter"))
        sources = []
        for item in self.feed_items(rss_link, force_refresh=force_refresh, purpose=self.source_purpose(ab)):
            if not item.get("is_collection") or not item.get("episode_start") or not item.get("episode_end"):
                continue
            if filters and any(filter_matches_title(str(item.get("name") or ""), item_filter) for item_filter in filters):
                continue
            source = dict(item)
            source["bangumi_id"] = int(ab["id"])
            source["rss_link"] = rss_link
            sources.append(source)
        return sources

    def episode_sources(self, ab: dict[str, Any], force_refresh: bool = False) -> list[dict[str, Any]]:
        rss_link = ab.get("rss_link") or ""
        filters = ab_filter_values(ab.get("filter"))
        sources = []
        for item in self.feed_items(rss_link, force_refresh=force_refresh, purpose=self.source_purpose(ab)):
            if item.get("is_collection") or item.get("episode") is None:
                continue
            if filters and any(filter_matches_title(str(item.get("name") or ""), item_filter) for item_filter in filters):
                continue
            source = dict(item)
            source["bangumi_id"] = int(ab["id"])
            source["rss_link"] = rss_link
            sources.append(source)
        return sources

    def single_episode_sources(self, ab: dict[str, Any], force_refresh: bool = False) -> list[dict[str, Any]]:
        """Map unnumbered releases only after the caller proves this is a one-episode title."""
        rss_link = ab.get("rss_link") or ""
        filters = ab_filter_values(ab.get("filter"))
        sources = []
        for item in self.feed_items(rss_link, force_refresh=force_refresh, purpose=self.source_purpose(ab)):
            if item.get("is_collection") or item.get("episode") is not None or item.get("episode_kind") == "sp":
                continue
            if filters and any(filter_matches_title(str(item.get("name") or ""), item_filter) for item_filter in filters):
                continue
            source = dict(item)
            source["episode"] = 1
            source["episode_label"] = "1"
            source["episode_inferred_from_single_release"] = True
            source["bangumi_id"] = int(ab["id"])
            source["rss_link"] = rss_link
            sources.append(source)
        return sources
