"""Where the database is: one address "host:port" (for example 192.168.1.1:5432), checked before anything connects.

Setting: FM_PG_ADDR (host:port, host alone means 5432).  The older FM_PG_HOST / FM_PG_PORT still work when FM_PG_ADDR is not set.  The host is an IPv4 address, an IPv6 address in
brackets ([::1]:5432) or a plain host name; nothing else is accepted (no user, no path, no spaces, no option text), so a typed address cannot add settings to the connection.
A database on another machine carries the passwords over the network, so for any address that is not this computer the connection must use TLS: sslmode defaults to
"require" and "disable"/"allow"/"prefer" are refused.  This checks the text only; it does not prove the server is the right one and does not open a connection."""
from __future__ import annotations

import ipaddress
import os
import re
from dataclasses import dataclass

_NAME = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$")
SSL_OK_REMOTE = ("require", "verify-ca", "verify-full")
SSL_ALL = ("disable", "allow", "prefer") + SSL_OK_REMOTE
DEFAULT_PORT = 5432


class TargetError(ValueError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Target:
    host: str
    port: int
    sslmode: str

    @property
    def local(self) -> bool:
        return is_local(self.host)

    def addr(self) -> str:
        return f"[{self.host}]:{self.port}" if ":" in self.host else f"{self.host}:{self.port}"


def is_local(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def parse(text: object, *, sslmode: object = "") -> Target:
    """"192.168.1.1:5432", "db.example.com", "[::1]:5433" -> Target.  Anything else raises TargetError."""
    if not isinstance(text, str):
        raise TargetError("bad_address")
    raw = text
    if not raw or any(c.isspace() or c in "@/\?#%'\"=;,&" or ord(c) < 32 or ord(c) > 126 for c in raw):
        raise TargetError("bad_address")
    port_text = ""
    if raw.startswith("["):
        host, close, rest = raw[1:].partition("]")
        if not close:
            raise TargetError("bad_address")
        if rest and not rest.startswith(":"):
            raise TargetError("bad_address")
        port_text = rest[1:]
        try:
            if ipaddress.ip_address(host).version != 6:
                raise TargetError("bad_address")
        except ValueError:
            raise TargetError("bad_address") from None
    else:
        host, sep, port_text = raw.partition(":")
        if ":" in port_text:
            raise TargetError("ipv6_needs_brackets")
        if not sep:
            port_text = ""
        if re.fullmatch(r"[0-9.]+", host):
            try:
                ipaddress.IPv4Address(host)
            except ValueError:
                raise TargetError("bad_address") from None
        elif not _NAME.fullmatch(host):
            raise TargetError("bad_address")
    if port_text == "" and raw.endswith(":"):
        raise TargetError("bad_port")
    if port_text and (not port_text.isascii() or not port_text.isdigit() or len(port_text) > 5):
        raise TargetError("bad_port")
    port = int(port_text) if port_text else DEFAULT_PORT
    if not 1 <= port <= 65535:
        raise TargetError("bad_port")
    mode = str(sslmode or "").strip().lower()
    if mode and mode not in SSL_ALL:
        raise TargetError("bad_sslmode")
    if is_local(host):
        return Target(host, port, mode or "prefer")
    if mode and mode not in SSL_OK_REMOTE:
        raise TargetError("remote_needs_tls")
    return Target(host, port, mode or "require")


def from_env(env: dict | None = None) -> Target:
    e = os.environ if env is None else env
    addr = (e.get("FM_PG_ADDR") or "").strip()      # a value read from a file or a shell may end in a line break
    if not addr:
        host, port = (e.get("FM_PG_HOST") or "127.0.0.1").strip(), (e.get("FM_PG_PORT") or str(DEFAULT_PORT)).strip()
        addr = f"[{host}]:{port}" if ":" in host and not host.startswith("[") else f"{host}:{port}"
    return parse(addr, sslmode=e.get("FM_PG_SSLMODE", ""))
