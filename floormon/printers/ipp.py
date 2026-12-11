"""One IPP question (RFC 8011 Get-Printer-Attributes).  Nothing is changed.

The answer comes from a device on the network, so it is read with care: sizes are
checked, and anything malformed means "no answer".
"""
from __future__ import annotations

import struct
import time

import httpx

PORT = 631
PATHS = ("/ipp/print", "/ipp/printer", "/")
REPLY_MAX = 256 * 1024
VALUES_MAX = 64
WANTED = ("printer-state", "printer-state-reasons", "printer-state-message",
          "printer-make-and-model", "queued-job-count", "marker-names", "marker-levels",
          "marker-types")

_OPERATION, _END = 0x01, 0x03
_INTEGER, _BOOLEAN, _ENUM = 0x21, 0x22, 0x23
_WITH_LANGUAGE = (0x35, 0x36)
_BEGIN_COLLECTION, _END_COLLECTION = 0x34, 0x37


class IppError(Exception):
    pass


def _attribute(tag: int, name: str, value: str) -> bytes:
    n, v = name.encode("ascii"), value.encode("utf-8")
    return struct.pack(">BH", tag, len(n)) + n + struct.pack(">H", len(v)) + v


def build_request(uri: str, request_id: int = 1) -> bytes:
    parts = [struct.pack(">BBHIB", 1, 1, 0x000B, request_id, _OPERATION),
             _attribute(0x47, "attributes-charset", "utf-8"),
             _attribute(0x48, "attributes-natural-language", "en"),
             _attribute(0x45, "printer-uri", uri)]
    for index, wanted in enumerate(WANTED):
        parts.append(_attribute(0x44, "requested-attributes" if index == 0 else "", wanted))
    return b"".join(parts) + bytes([_END])


def _value(tag: int, raw: bytes):
    if tag in (_INTEGER, _ENUM):
        if len(raw) != 4:
            raise IppError("bad integer")
        return struct.unpack(">i", raw)[0]
    if tag == _BOOLEAN:
        return raw == b"\x01"
    if tag < 0x20:                       # unsupported, unknown, no-value
        return None
    if tag in _WITH_LANGUAGE and len(raw) >= 4:
        skip = struct.unpack(">H", raw[:2])[0]
        raw = raw[4 + skip:]
    return raw.decode("utf-8", "replace")


def parse(reply: bytes) -> dict[str, list]:
    """{attribute name: [values]} of a successful reply."""
    if len(reply) < 9 or len(reply) > REPLY_MAX:
        raise IppError("bad length")
    status = struct.unpack(">H", reply[2:4])[0]
    if status >= 0x0400:
        raise IppError(f"status {status:#06x}")
    found: dict[str, list] = {}
    at, name, depth = 8, "", 0
    while at < len(reply):
        tag = reply[at]
        at += 1
        if tag == _END:
            return found
        if tag < 0x10:                   # the start of a group
            name = ""
            continue
        values = []
        for _ in range(2):               # name, then value, each with its length
            if at + 2 > len(reply):
                raise IppError("cut short")
            length = struct.unpack(">H", reply[at:at + 2])[0]
            at += 2
            if at + length > len(reply):
                raise IppError("cut short")
            values.append(reply[at:at + length])
            at += length
        label, raw = values
        if tag == _BEGIN_COLLECTION:     # nothing we ask for is a collection: skip them
            depth += 1
            continue
        if tag == _END_COLLECTION:
            depth = max(0, depth - 1)
            name = ""
            continue
        if depth:
            continue
        if label:
            name = label.decode("ascii", "replace")
            found.setdefault(name, [])
        if name and len(found[name]) < VALUES_MAX:
            found[name].append(_value(tag, raw))
    raise IppError("no end")


def ask(host: str, *, port: int = PORT, timeout: float = 2.5,
        total: float = 8.0) -> dict[str, list] | None:
    """The printer's attributes, or None if it does not answer IPP."""
    end = time.monotonic() + total               # the timeout above is for each step only
    with httpx.Client(timeout=timeout, follow_redirects=False, trust_env=False) as client:
        for path in PATHS:
            body = build_request(f"ipp://{host}:{port}{path}")
            try:
                with client.stream("POST", f"http://{host}:{port}{path}", content=body,
                                   headers={"content-type": "application/ipp"}) as reply:
                    if reply.status_code != 200:
                        continue
                    data = bytearray()
                    for chunk in reply.iter_bytes():
                        data.extend(chunk)
                        if time.monotonic() > end:
                            return None
                        if len(data) > REPLY_MAX:
                            raise IppError("too large")
                return parse(bytes(data))
            except IppError:
                continue
            except (httpx.ConnectError, httpx.ConnectTimeout):
                return None              # nothing listens: no other path will
            except (httpx.HTTPError, OSError):
                return None
    return None
