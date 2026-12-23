"""One Accept-Encoding policy for prebuilt assets, cached JSON and dynamic gzip."""

from __future__ import annotations

import re

from starlette.datastructures import Headers, MutableHeaders
from starlette.middleware.gzip import GZipMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send

_WEIGHT = re.compile(r"(?:0(?:\.[0-9]{0,3})?|1(?:\.0{0,3})?)")


def preferred_codings(headers: Headers, *supported: str) -> list[str]:
    """Return acceptable representations, in decreasing preference order.

    RFC 9110 sections 12.4.2 and 12.5.3. Identity is a fallback unless
    explicitly ranked or excluded. Server order breaks equal weights.
    """
    eligible = {*supported, "*", "identity"}
    weights: dict[str, int] = {}
    for field in headers.getlist("accept-encoding"):
        for part in field.lower().split(","):
            name, separator, params = part.partition(";")
            name = name.strip()
            if name == "x-gzip":
                name = "gzip"
            if name not in eligible:
                continue
            quality = 1000
            if separator:
                key, _, value = params.partition("=")
                value = value.strip()
                if key.strip() != "q" or not _WEIGHT.fullmatch(value):
                    quality = 0
                else:
                    quality = int(value[0]) * 1000 + int(value.partition(".")[2].ljust(3, "0"))
            # A repeated token cannot undo an explicit refusal.
            weights[name] = min(quality, weights.get(name, 1000))

    accepted = {name: weights.get(name, weights.get("*", 0)) for name in supported}
    accepted["identity"] = weights.get("identity", 0 if weights.get("*") == 0 else 1)
    return sorted((name for name, q in accepted.items() if q), key=accepted.__getitem__, reverse=True)


def prefers_gzip(headers: Headers) -> bool:
    choices = preferred_codings(headers, "gzip")
    return bool(choices) and choices[0] == "gzip"


class NegotiatedGZipMiddleware:
    """Keep Starlette's streaming, range and Vary handling with an exact gzip decision."""

    def __init__(self, app: ASGIApp, minimum_size: int, compresslevel: int) -> None:
        self.app = app
        self.minimum_size = minimum_size
        self.compresslevel = compresslevel
        self.default = GZipMiddleware(app, minimum_size=minimum_size, compresslevel=compresslevel)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        compress = prefers_gzip(headers)
        if ("gzip" in headers.get("accept-encoding", "")) == compress:
            await self.default(scope, receive, send)
            return

        # Only the compression selector gets normalized headers. The application
        # still sees the real preferences, including Brotli and repeated fields.
        async def original_request(_scope: Scope, receive: Receive, send: Send) -> None:
            await self.app(scope, receive, send)

        selector = dict(scope)
        MutableHeaders(scope=selector)["accept-encoding"] = "gzip" if compress else "identity"
        middleware = GZipMiddleware(original_request, minimum_size=self.minimum_size, compresslevel=self.compresslevel)
        await middleware(selector, receive, send)
