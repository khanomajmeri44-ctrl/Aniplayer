"""Shared public-address classification helpers for SSRF gates.

The three independent SSRF gates (agents/network.py, proxy_guard.py,
outbound_proxy.py) must classify tunnelled IPv6 forms identically; this
module is dependency-free so every gate can import it without pulling
optional plugins or transport layers.
"""

from __future__ import annotations

import ipaddress

# NAT64 well-known prefix (RFC 6052). A DNS64/NAT64 gateway translates the
# embedded IPv4 target, so the embedded address — not the IPv6 form — is the
# real destination. Python's ``is_global`` classifies e.g. 64:ff9b::10.220.1.1
# as global, which would let the embedded private address slip past every
# gate; policy (agents/network.py tunnel notes) rejects it instead.
_NAT64_PREFIX = ipaddress.IPv6Network("64:ff9b::/96")
_SIX_TO_FOUR_PREFIX = ipaddress.IPv6Network("2002::/16")


def nat64_embedded_ipv4(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> ipaddress.IPv4Address | None:
    """Return the IPv4 target embedded in a NAT64 address, else ``None``."""
    if isinstance(ip, ipaddress.IPv6Address) and ip in _NAT64_PREFIX:
        return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    return None


def sixtofour_embedded_ipv4(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> ipaddress.IPv4Address | None:
    """Return the IPv4 target embedded in a 6to4 (RFC 3056) address, else ``None``.

    2002::/16 的低 32 位是内嵌 IPv4(2002:7f00:1:: = 127.0.0.1)。CPython
    把 2002::/16 归为 is_global, 若不按内嵌地址判定, 内嵌私网/回环可滑过
    全部门禁(安全审查 2026-11-05 P2; 此前注释声称不豁免但无实现)。
    """
    if isinstance(ip, ipaddress.IPv6Address) and ip in _SIX_TO_FOUR_PREFIX:
        # 内嵌 IPv4 紧跟 16 位前缀(bit 80-111), 不是低位 32 bit
        # (NAT64 /96 的掩码写法在这里会取出全零)。
        return ipaddress.IPv4Address((int(ip) >> 80) & 0xFFFFFFFF)
    return None
