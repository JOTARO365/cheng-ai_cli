"""Just enough SNMP v2c to read a printer: GET and GET-NEXT.  Nothing is set.

The community is a weak shared word ("public" on most printers).  It travels in
clear text, which is how SNMP v2c works.  Replies are read with checked sizes.
"""
from __future__ import annotations

import random
import socket
import time

PORT = 161
GET, GET_NEXT, RESPONSE = 0xA0, 0xA1, 0xA2
_INTEGER, _OCTETS, _NULL, _OID, _SEQUENCE = 0x02, 0x04, 0x05, 0x06, 0x30
_UNSIGNED = (0x41, 0x42, 0x43, 0x46)         # counter32, gauge32, ticks, counter64
_END_OF_VIEW = (0x80, 0x81, 0x82)            # no such object / instance, end of MIB
DATAGRAM_MAX = 8192


class SnmpError(Exception):
    pass


def _length(size: int) -> bytes:
    if size < 0x80:
        return bytes([size])
    raw = size.to_bytes((size.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(raw)]) + raw


def tlv(tag: int, value: bytes) -> bytes:
    return bytes([tag]) + _length(len(value)) + value


def integer(number: int) -> bytes:
    return tlv(_INTEGER, number.to_bytes(number.bit_length() // 8 + 1, "big", signed=True))


def oid(dotted: str) -> bytes:
    numbers = [int(n) for n in dotted.split(".")]
    body = bytearray([40 * numbers[0] + numbers[1]])
    for number in numbers[2:]:
        chunk = [number & 0x7F]
        while number > 0x7F:
            number >>= 7
            chunk.append(0x80 | (number & 0x7F))
        body.extend(reversed(chunk))
    return tlv(_OID, bytes(body))


def request(kind: int, community: str, request_id: int, name: str) -> bytes:
    varbind = tlv(_SEQUENCE, oid(name) + tlv(_NULL, b""))
    pdu = tlv(kind, integer(request_id) + integer(0) + integer(0) + tlv(_SEQUENCE, varbind))
    return tlv(_SEQUENCE, integer(1) + tlv(_OCTETS, community.encode("utf-8")) + pdu)


def read_tlv(data: bytes, at: int) -> tuple[int, bytes, int]:
    """(tag, value, position after it)."""
    if at + 2 > len(data):
        raise SnmpError("cut short")
    tag, size = data[at], data[at + 1]
    at += 2
    if size & 0x80:
        count = size & 0x7F
        if not 1 <= count <= 3 or at + count > len(data):
            raise SnmpError("bad length")
        size = int.from_bytes(data[at:at + count], "big")
        at += count
    if at + size > len(data):
        raise SnmpError("cut short")
    return tag, data[at:at + size], at + size


def _expect(data: bytes, at: int, wanted: int) -> tuple[bytes, int]:
    tag, value, after = read_tlv(data, at)
    if tag != wanted:
        raise SnmpError("unexpected type")
    return value, after


def _oid_text(raw: bytes) -> str:
    if not raw or len(raw) > 128:
        raise SnmpError("bad object id")
    numbers = [min(raw[0] // 40, 2), raw[0] - 40 * min(raw[0] // 40, 2)]
    number = 0
    for byte in raw[1:]:
        number = (number << 7) | (byte & 0x7F)
        if not byte & 0x80:
            numbers.append(number)
            number = 0
    return ".".join(map(str, numbers))


def parse(reply: bytes) -> tuple[int, int, str, object]:
    """(request id, error status, object id, value).  Octet strings stay bytes."""
    message, _ = _expect(reply, 0, _SEQUENCE)
    _, at = _expect(message, 0, _INTEGER)
    _, at = _expect(message, at, _OCTETS)
    pdu, _ = _expect(message, at, RESPONSE)
    request_id, at = _expect(pdu, 0, _INTEGER)
    status, at = _expect(pdu, at, _INTEGER)
    _, at = _expect(pdu, at, _INTEGER)
    binds, _ = _expect(pdu, at, _SEQUENCE)
    bind, _ = _expect(binds, 0, _SEQUENCE)
    name, at = _expect(bind, 0, _OID)
    tag, raw, _ = read_tlv(bind, at)
    value: object = None
    if tag == _INTEGER:
        value = int.from_bytes(raw[:9], "big", signed=True)
    elif tag in _UNSIGNED:
        value = int.from_bytes(raw[:9], "big")
    elif tag == _OCTETS:
        value = bytes(raw)
    elif tag == _OID:
        value = _oid_text(raw)
    elif tag in _END_OF_VIEW:
        value = None
    return (int.from_bytes(request_id[:9], "big", signed=True),
            int.from_bytes(status[:9], "big", signed=True), _oid_text(name), value)


class Session:
    """Questions to one device over one socket, within a total time budget."""

    def __init__(self, host: str, community: str, *, port: int = PORT, timeout: float = 1.0,
                 budget: float = 5.0) -> None:
        self._community = community
        self._timeout = timeout
        self._deadline = time.monotonic() + budget
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._socket.connect((host, port))      # replies from anyone else are dropped
        self._next = random.SystemRandom().randrange(1, 2**30)

    def close(self) -> None:
        self._socket.close()

    def __enter__(self) -> "Session":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _ask(self, kind: int, name: str) -> tuple[str, object]:
        self._next += 1
        packet = request(kind, self._community, self._next, name)
        for _attempt in range(2):
            if time.monotonic() >= self._deadline:
                break
            self._socket.send(packet)
            until = min(self._deadline, time.monotonic() + self._timeout)
            while (left := until - time.monotonic()) > 0:
                self._socket.settimeout(left)
                try:
                    reply = self._socket.recv(DATAGRAM_MAX)
                    number, status, found, value = parse(reply)
                except socket.timeout:
                    break
                except SnmpError:
                    continue
                if number != self._next:
                    continue
                if status:
                    raise SnmpError(f"error status {status}")
                return found, value
        raise SnmpError("no answer")

    def get(self, name: str) -> object:
        found, value = self._ask(GET, name)
        return value if found == name else None

    def walk(self, prefix: str, limit: int = 16) -> list[tuple[str, object]]:
        """The rows under *prefix*: (what follows the prefix, value)."""
        rows: list[tuple[str, object]] = []
        current = prefix
        while len(rows) < limit:
            found, value = self._ask(GET_NEXT, current)
            if not found.startswith(prefix + ".") or found == current or value is None:
                break
            rows.append((found[len(prefix) + 1:], value))
            current = found
        return rows
