"""Verified transport managers and bounded, explicitly owned idle connections."""

from __future__ import annotations

import base64
import hashlib
import ssl
import threading
import urllib.error
import urllib.parse
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any


def route_key(proxy: str | None, tls_host: str | None) -> str:
    # Include CA and credentials without retaining or reporting a plaintext key.
    material = "\0".join((str(proxy or ""), getattr(proxy, "ca_pem", ""), tls_host or ""))
    return hashlib.sha256(material.encode("utf-8", "surrogatepass")).hexdigest()


def transport_manager(proxy: str | None, tls_host: str | None, *, shared: bool = False) -> Any:
    import urllib3

    options: dict[str, Any] = {
        "retries": False,
        "cert_reqs": "CERT_REQUIRED",
        "ssl_context": ssl.create_default_context(),
    }
    if shared:
        # Bound idle retention; active request admission remains unchanged.
        options.update(num_pools=4, maxsize=4)
    if tls_host:
        options.update(server_hostname=tls_host, assert_hostname=tls_host)
    if not proxy:
        return urllib3.PoolManager(**options)
    parsed = urllib.parse.urlsplit(proxy)
    if parsed.scheme in {"socks5", "socks5h"}:
        from urllib3.contrib.socks import SOCKSProxyManager

        return SOCKSProxyManager(str(proxy), **options)
    if parsed.scheme not in {"http", "https"}:
        raise ValueError("unsupported proxy protocol")
    auth = {}
    if parsed.username is not None:
        value = urllib.parse.unquote(parsed.username) + ":" + urllib.parse.unquote(parsed.password or "")
        auth = {"Proxy-Authorization": "Basic " + base64.b64encode(value.encode()).decode()}
    authority = parsed.netloc.rsplit("@", 1)[-1]
    clean_url = urllib.parse.urlunsplit(parsed._replace(netloc=authority))
    context = ssl.create_default_context()
    ca = getattr(proxy, "ca_pem", "")
    if ca:
        context.load_verify_locations(cadata=ca)
    return urllib3.ProxyManager(clean_url, proxy_headers=auth, proxy_ssl_context=context, **options)


@dataclass
class _Entry:
    manager: Any
    borrowers: int = 0
    retired: bool = False


class ConnectionPools:
    def __init__(self, max_routes: int = 1):
        self._entries: OrderedDict[str, _Entry] = OrderedDict()
        self._lock = threading.Lock()
        self._closed = False
        self._max_routes = max(1, max_routes)

    @property
    def closed(self) -> bool:
        with self._lock:
            return self._closed

    def acquire(self, key: str, create: Callable[[], Any]) -> tuple[Any, Callable[[], None]]:
        clearing = []
        with self._lock:
            if self._closed:
                raise urllib.error.URLError("provider transport is closed")
            entry = self._entries.get(key)
            if entry is None:
                entry = _Entry(create())
                while len(self._entries) >= self._max_routes:
                    _old_key, old = self._entries.popitem(last=False)
                    old.retired = True
                    if old.borrowers == 0:
                        clearing.append(old.manager)
                self._entries[key] = entry
            self._entries.move_to_end(key)
            entry.borrowers += 1
        for manager in clearing:
            manager.clear()
        released = False

        def release() -> None:
            nonlocal released
            with self._lock:
                if released:
                    return
                released = True
                entry.borrowers -= 1
                clear = entry.retired and entry.borrowers == 0
            if clear:
                entry.manager.clear()

        return entry.manager, release

    def close(self) -> None:
        clearing = []
        with self._lock:
            self._closed = True
            for entry in self._entries.values():
                entry.retired = True
                if entry.borrowers == 0:
                    clearing.append(entry.manager)
            self._entries.clear()
        for manager in clearing:
            manager.clear()
