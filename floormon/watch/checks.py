"""The five things that can be watched, how each is set up and how it is looked at.

backup  a folder where backup files arrive: is the newest one recent and of a usual size
cert    the TLS certificate a server shows: when it runs out
port    a service that should accept connections
dns     a name that should resolve
date    anything with a date to remember (domain, licence, warranty)

Every check only reads: it lists a folder (names, sizes and times, never
contents), opens a connection, or asks for a name.  What comes back from other
machines is cleaned and cut to size.
"""
from __future__ import annotations

import fnmatch
import ipaddress
import os
import re
import socket
import ssl
import stat
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from statistics import median
from typing import Any

from cryptography import x509
from cryptography.x509.oid import NameOID

KINDS = ("backup", "cert", "port", "dns", "date")
STATES = ("bad", "soon", "unknown", "ok")
NAME_MAX, PATH_MAX = 80, 260
FILES_MAX = 5000
SMALL_FRACTION = 0.5            # the newest file under half of the usual size is suspicious
USUAL_OF = 7                    # "usual" is the middle size of this many files before it
CONNECT_SEC = 5.0

_HOST = re.compile(r"(?=.{1,253}$)[A-Za-z0-9_]([A-Za-z0-9_-]{0,62}[A-Za-z0-9_])?"
                   r"(\.[A-Za-z0-9_]([A-Za-z0-9_-]{0,62}[A-Za-z0-9_])?)*\.?")
_DRIVE = re.compile(r"[A-Za-z]:\\")
_SHARE = re.compile(r"\\\\([^\\/?.][^\\/]*|\d{1,3}(?:\.\d{1,3}){3})\\[^\\/]+(\\.*)?")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029\u202a-\u202e\u2066-\u2069]+")


class WatchError(Exception):
    def __init__(self, code: str, status: int = 400) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


def clean(value: object, limit: int = 120) -> str:
    text = str(value or "").encode("utf-8", "replace").decode("utf-8")
    return _CONTROL.sub(" ", text).strip()[:limit]


# ── what IT types ───────────────────────────────────────────────────────────

def _number(data: dict, key: str, low: int, high: int, default: int) -> int:
    value = data.get(key, default)
    if type(value) is not int or not low <= value <= high:
        raise WatchError("bad_" + key)
    return value


def _text(data: dict, key: str, limit: int, *, required: bool = True) -> str:
    value = data.get(key, "")
    if not isinstance(value, str):
        raise WatchError("bad_" + key)
    value = value.strip()
    if (required and not value) or len(value) > limit or value != clean(value, limit):
        raise WatchError("bad_" + key)
    return value


def _host(data: dict) -> str:
    host = _text(data, "host", 253)
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        if not _HOST.fullmatch(host):
            raise WatchError("bad_host") from None
        return host
    if address.is_link_local or address.is_multicast or address.is_unspecified:
        raise WatchError("bad_host")
    return host


def _date(data: dict, key: str, *, required: bool = True) -> str:
    value = _text(data, key, 10, required=required)
    if value:
        try:
            if date.fromisoformat(value).isoformat() != value:
                raise ValueError
        except ValueError:
            raise WatchError("bad_" + key) from None
    return value


def _folder(data: dict) -> str:
    """A folder on this computer, or a share named by its full path."""
    path = _text(data, "path", PATH_MAX)
    if os.name == "nt":
        path = path.replace("/", "\\")
        if not (_DRIVE.match(path) or _SHARE.fullmatch(path)):
            raise WatchError("bad_path")
    elif not path.startswith("/"):
        raise WatchError("bad_path")
    if ".." in Path(path).parts:
        raise WatchError("bad_path")
    return path


def settings(data: object) -> dict:
    """The checked settings of one watched thing."""
    if not isinstance(data, dict) or data.get("kind") not in KINDS:
        raise WatchError("bad_kind")
    kind = data["kind"]
    found: dict = {"kind": kind, "name": _text(data, "name", NAME_MAX)}
    if kind == "backup":
        pattern = _text(data, "pattern", 80, required=False) or "*"
        if "/" in pattern or "\\" in pattern:
            raise WatchError("bad_pattern")
        found.update(path=_folder(data), pattern=pattern,
                     every_hours=_number(data, "every_hours", 1, 24 * 62, 26),
                     min_mb=_number(data, "min_mb", 0, 10_000_000, 0),
                     restore_every_days=_number(data, "restore_every_days", 0, 3660, 0),
                     last_restore=_date(data, "last_restore", required=False))
    elif kind in ("cert", "port"):
        found.update(host=_host(data), port=_number(data, "port", 1, 65535, 443))
        if kind == "cert":
            found["warn_days"] = _number(data, "warn_days", 1, 365, 30)
    elif kind == "dns":
        expect = _text(data, "expect", 45, required=False)
        if expect:
            try:
                expect = str(ipaddress.ip_address(expect))
            except ValueError:
                raise WatchError("bad_expect") from None
        found.update(host=_host(data), expect=expect)
    else:
        found.update(expires=_date(data, "expires"),
                     warn_days=_number(data, "warn_days", 1, 365, 30))
    return found


# ── looking ─────────────────────────────────────────────────────────────────

def _result(state: str, *codes: str, **facts: Any) -> dict:
    return {"state": state, "codes": list(codes), **facts}


def _private_share(path: str, resolve: Any = socket.getaddrinfo) -> bool:
    """A share is read only from an address on the local network: opening one elsewhere
    would hand this computer's Windows sign-in to whoever runs that server."""
    found = _SHARE.fullmatch(path)
    if not found:
        # a path that is not a plain share is local only if it is not UNC-like at all: the extended and
        # device forms (\\?\UNC\host\share, \\.\...) reach a server too and are never "local" here
        return not path.replace("/", "\\").startswith("\\\\")
    try:
        rows = resolve(found.group(1), 445)
        addresses = [ipaddress.ip_address(row[4][0].split("%")[0]) for row in rows]
    except (OSError, ValueError, UnicodeError):
        return False
    return bool(addresses) and all(
        (a.is_private or a.is_loopback or (a.version == 6 and a.is_link_local))
        and not (a.version == 4 and a.is_link_local) for a in addresses)


def look_backup(item: dict, now: datetime) -> dict:
    if os.name == "nt" and not _private_share(item["path"]):
        return _result("bad", "share_not_local")
    files = []
    try:
        with os.scandir(item["path"]) as entries:
            for count, entry in enumerate(entries):
                if count >= FILES_MAX:
                    break
                if not fnmatch.fnmatch(entry.name.lower(), item["pattern"].lower()):
                    continue
                try:
                    facts = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if stat.S_ISREG(facts.st_mode):
                    files.append((facts.st_mtime, facts.st_size, entry.name))
    except OSError:
        return _result("bad", "folder_unreachable")
    problems: list[tuple[str, str]] = []
    facts_out: dict = {"files": len(files)}
    if not files:
        problems.append(("bad", "backup_none"))
    else:
        files.sort(reverse=True)
        when, size, name = files[0]
        newest = datetime.fromtimestamp(when, timezone.utc)
        age = (now - newest).total_seconds() / 3600
        facts_out.update(newest_name=clean(name, 100), newest_at=newest.isoformat(),
                         age_hours=max(0, round(age)), size=size)
        if age > item["every_hours"]:
            problems.append(("bad", "backup_late"))
        before = [s for _, s, _ in files[1:1 + USUAL_OF]]
        if size == 0:
            problems.append(("bad", "backup_empty"))
        elif size < item["min_mb"] * 1024 * 1024 or (
                len(before) >= 3 and size < SMALL_FRACTION * median(before)):
            problems.append(("soon", "backup_small"))
    if item["restore_every_days"]:
        last = item["last_restore"]
        due = (date.fromisoformat(last) + timedelta(days=item["restore_every_days"])
               if last else None)
        facts_out["restore_due"] = due.isoformat() if due else ""
        if due is None or now.astimezone().date() > due:
            problems.append(("soon", "restore_due"))
    if not problems:
        return _result("ok", "backup_ok", **facts_out)
    worst = "bad" if any(s == "bad" for s, _ in problems) else "soon"
    return _result(worst, *[c for _, c in problems], **facts_out)


def _days_left(expires: date, today: date, warn: int, soon: str, passed: str, fine: str,
               **facts: Any) -> dict:
    days = (expires - today).days
    facts.update(expires=expires.isoformat(), days=days)
    if days < 0:
        return _result("bad", passed, **facts)
    if days <= warn:
        return _result("soon", soon, **facts)
    return _result("ok", fine, **facts)


def _handshake(host: str, port: int, context: ssl.SSLContext) -> bytes:
    with socket.create_connection((host, port), timeout=CONNECT_SEC) as raw:
        with context.wrap_socket(raw, server_hostname=host) as secured:
            return secured.getpeercert(binary_form=True)


def look_cert(item: dict, now: datetime, trust: ssl.SSLContext | None = None) -> dict:
    """The certificate is read even when this computer does not trust it, and that is said."""
    anything = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    anything.check_hostname = False
    anything.verify_mode = ssl.CERT_NONE        # reading only: trust is judged below
    try:
        der = _handshake(item["host"], item["port"], anything)
        certificate = x509.load_der_x509_certificate(der)
        expires = certificate.not_valid_after_utc.date()
        names = certificate.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
        issuers = certificate.issuer.get_attributes_for_oid(NameOID.COMMON_NAME)
    except (OSError, ssl.SSLError, ValueError, UnicodeError):
        return _result("bad", "unreachable")
    try:
        _handshake(item["host"], item["port"], trust or ssl.create_default_context())
        trusted = True
    except (OSError, ssl.SSLError, ValueError, UnicodeError):
        trusted = False
    return _days_left(
        expires, now.date(), item["warn_days"], "cert_soon", "cert_expired", "cert_ok",
        subject=clean(names[0].value if names else "", 100),
        issuer=clean(issuers[0].value if issuers else "", 100), trusted=trusted)


def look_port(item: dict, now: datetime) -> dict:
    try:
        with socket.create_connection((item["host"], item["port"]), timeout=CONNECT_SEC):
            return _result("ok", "port_open")
    except (OSError, ValueError, UnicodeError):
        return _result("bad", "port_closed")


def look_dns(item: dict, now: datetime, resolve: Any = socket.getaddrinfo) -> dict:
    try:
        rows = resolve(item["host"], None)
        found = sorted({clean(row[4][0], 45) for row in rows})[:8]
    except (OSError, ValueError, UnicodeError):
        return _result("bad", "dns_no_answer")
    if not found:
        return _result("bad", "dns_no_answer")
    if item["expect"] and item["expect"] not in found:
        return _result("bad", "dns_unexpected", addresses=found)
    return _result("ok", "dns_ok", addresses=found)


def look_date(item: dict, now: datetime) -> dict:
    return _days_left(date.fromisoformat(item["expires"]), now.astimezone().date(),
                      item["warn_days"], "date_soon", "date_passed", "date_ok")


LOOKS = {"backup": look_backup, "cert": look_cert, "port": look_port, "dns": look_dns,
         "date": look_date}
