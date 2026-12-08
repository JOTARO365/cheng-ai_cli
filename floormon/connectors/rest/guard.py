"""SSRF guard for outgoing requests (T-58).  A request goes out only if every one of these holds, and again for every redirect:

 - the scheme is https (http only when the config says so for that host) · no user:password in the address · a plain port
 - the host is on the allowlist (exact name or a subdomain of an entry) — no other host, whatever it resolves to
 - EVERY address the name resolves to is public: not loopback, private, link-local (169.254.x.x including the cloud metadata address), multicast,
   reserved, unspecified, or an IPv4 address inside an IPv6 one (mapped/6to4/Teredo forms are unwrapped and checked)
 - the connection then goes to the address that was checked (`pinned`), so a second lookup cannot give another answer (DNS rebinding)
 - the answer is read up to a size limit, within a time limit, and at most N redirects, each one checked like the first request."""
from __future__ import annotations

import ipaddress
import socket
from dataclasses import dataclass
from typing import Callable
from urllib.parse import urljoin, urlsplit


class Blocked(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Policy:
    allow_hosts: frozenset[str]
    allow_http_hosts: frozenset[str] = frozenset()
    max_bytes: int = 1_000_000
    timeout_s: float = 10.0
    max_redirects: int = 3
    ports: frozenset[int] = frozenset({443})


def _unwrap(ip: ipaddress._BaseAddress) -> list[ipaddress._BaseAddress]:
    found = [ip]
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped:
            found.append(ip.ipv4_mapped)
        if ip.sixtofour:
            found.append(ip.sixtofour)
        if ip.teredo:
            found.extend(ip.teredo)
        raw = int(ip)
        if raw >> 32 == 0:                                   # ::a.b.c.d (compatible form)
            found.append(ipaddress.IPv4Address(raw & 0xFFFFFFFF))
    return found


def is_public(ip: ipaddress._BaseAddress) -> bool:
    return all(not (a.is_private or a.is_loopback or a.is_link_local or a.is_multicast or a.is_reserved or a.is_unspecified or not a.is_global)
               for a in _unwrap(ip))


def host_allowed(host: str, allow: frozenset[str]) -> bool:
    host = host.lower().rstrip(".")
    return any(host == a or host.endswith("." + a) for a in allow)


def check_url(url: object, policy: Policy, resolve: Callable[[str], list[str]] | None = None) -> tuple[str, str]:
    """Return (url, pinned_ip) for a request that may go out, or raise Blocked."""
    if not isinstance(url, str) or len(url) > 2000 or any(c in url for c in "\r\n\t \\"):
        raise Blocked("bad_url")
    parts = urlsplit(url)
    host = (parts.hostname or "").lower().rstrip(".")
    if parts.scheme not in ("https", "http") or not host or parts.username is not None or parts.password is not None:
        raise Blocked("bad_url")
    if parts.scheme == "http" and host not in policy.allow_http_hosts:
        raise Blocked("http_not_allowed")
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        raise Blocked("bad_url") from None
    if port not in policy.ports and not (parts.scheme == "http" and port == 80):
        raise Blocked("port_not_allowed")
    if not host_allowed(host, policy.allow_hosts):
        raise Blocked("host_not_allowed")
    try:
        literal = ipaddress.ip_address(host.strip("[]"))
        addresses = [str(literal)]
    except ValueError:
        try:
            addresses = (resolve or _resolve)(host)
        except OSError:
            raise Blocked("cannot_resolve") from None
    if not addresses:
        raise Blocked("cannot_resolve")
    for a in addresses:
        try:
            if not is_public(ipaddress.ip_address(a)):
                raise Blocked("address_not_public")        # one bad answer among good ones is enough: the name is refused
        except ValueError:
            raise Blocked("cannot_resolve") from None
    return url, addresses[0]


def _resolve(host: str) -> list[str]:
    return sorted({info[4][0] for info in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)})


def fetch(url: str, policy: Policy, send: Callable[[str, str, float], tuple[int, dict, bytes]], resolve: Callable[[str], list[str]] | None = None) -> tuple[int, bytes]:
    """`send(url, pinned_ip, timeout)` makes one request WITHOUT following redirects and returns (status, headers, body up to max_bytes+1)."""
    for _ in range(policy.max_redirects + 1):
        url, ip = check_url(url, policy, resolve)
        status, headers, body = send(url, ip, policy.timeout_s)
        if len(body) > policy.max_bytes:
            raise Blocked("too_big")
        if status in (301, 302, 303, 307, 308):
            where = {k.lower(): v for k, v in headers.items()}.get("location")
            if not where:
                raise Blocked("bad_redirect")
            url = urljoin(url, where)
            continue
        return status, body
    raise Blocked("too_many_redirects")
