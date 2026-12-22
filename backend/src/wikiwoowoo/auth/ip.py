"""The client's IP address behind trusted proxies, and hashing of identifiers."""

from __future__ import annotations

import hashlib
import ipaddress

from fastapi import Request


def _parse_trusted_proxies(
    forwarded_allow_ips: str,
) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for raw in forwarded_allow_ips.split(","):
        item = raw.strip()
        if not item:
            continue
        if item == "*":
            networks.append(ipaddress.ip_network("0.0.0.0/0"))
            networks.append(ipaddress.ip_network("::/0"))
            continue
        try:
            networks.append(ipaddress.ip_network(item, strict=False))
        except ValueError:
            continue
    return networks


def _is_trusted(ip_str: str, networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network]) -> bool:
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    return any(addr in net for net in networks)


def extract_client_ip(request: Request, forwarded_allow_ips: str) -> str:
    """Return the caller's address; ``X-Forwarded-For`` counts only from trusted proxies."""
    peer_host = request.client.host if request.client else "127.0.0.1"
    trusted = _parse_trusted_proxies(forwarded_allow_ips)
    if trusted and _is_trusted(peer_host, trusted):
        xff = request.headers.get("x-forwarded-for", "")
        if xff:
            parts = [p.strip() for p in xff.split(",") if p.strip()]
            # From the right, the first address that is not one of our proxies is the client.
            for candidate in reversed(parts):
                if not _is_trusted(candidate, trusted):
                    return candidate
            return parts[0]
    return peer_host


def hash_identifier(value: str, salt: str) -> bytes:
    """Hash an IP address or email, so the plain value is never stored."""
    return hashlib.sha256(f"{salt}:{value}".encode()).digest()
