"""Encode/decode the share-link ?state= payload: versioned, delta-encoded id lists -> base64url."""

from __future__ import annotations

import zlib
import base64
from collections.abc import Callable

CURRENT_VERSION = 1

# The ?state= blob is attacker-controlled. Cap the decompressed size (zip-bomb
# guard) and the encoded input itself; a legitimate 200-repo payload is < 1 KiB.
# The encoded cap also bounds what we generate: gunicorn rejects request lines
# over 4094 bytes (its default limit_request_line), so a longer link would 400.
MAX_DECODED_BYTES = 64 * 1024
MAX_ENCODED_LEN = 4000

# Caps on payload collections — bounds the work a crafted link can cause.
_MAX_REPO_IDS = 10_000
_MAX_ORG_IDS = 1_000
_MAX_ID = 2**63 - 1  # Postgres bigint; larger ids would fail the lookup query
_MAX_VARINT_BYTES = 10


def _varint(n: int) -> bytes:
    """LEB128-encode a non-negative int."""
    out = bytearray()
    while n > 0x7F:
        out.append((n & 0x7F) | 0x80)
        n >>= 7
    out.append(n)
    return bytes(out)


def _read_varint(buf: bytes, pos: int) -> tuple[int, int]:
    """Read one LEB128 int at pos; raises on a truncated or overlong value."""
    n = 0
    for i in range(_MAX_VARINT_BYTES):
        b = buf[pos + i]
        n |= (b & 0x7F) << (7 * i)
        if not b & 0x80:
            return n, pos + i + 1
    raise ValueError("varint too long")


def encode_state(repo_ids: list[int], org_ids: list[int]) -> str | None:
    """Pack each id list as a count plus gaps between its sorted ids, deflated when that is shorter.

    Byte 0 is ``CURRENT_VERSION << 1 | deflated``. Pill order is not preserved.
    Returns None when the selection exceeds the caps decode_state enforces.
    """
    body = bytearray()
    for ids, cap in ((repo_ids, _MAX_REPO_IDS), (org_ids, _MAX_ORG_IDS)):
        ids = sorted(set(ids))
        if len(ids) > cap:
            return None
        body += _varint(len(ids))
        prev = 0
        for i in ids:
            body += _varint(i - prev)
            prev = i
    if len(body) > MAX_DECODED_BYTES:
        return None
    deflater = zlib.compressobj(9, zlib.DEFLATED, -15)
    packed = deflater.compress(bytes(body)) + deflater.flush()
    deflated = len(packed) < len(body)
    blob = bytes([CURRENT_VERSION << 1 | deflated]) + (packed if deflated else body)
    return base64.urlsafe_b64encode(blob).decode().rstrip("=")


def _parse_v1(body: bytes) -> dict | None:
    pos = 0
    lists = []
    for cap in (_MAX_REPO_IDS, _MAX_ORG_IDS):
        count, pos = _read_varint(body, pos)
        if count > cap:
            return None
        ids, prev = [], 0
        for _ in range(count):
            gap, pos = _read_varint(body, pos)
            prev += gap
            ids.append(prev)
        if prev > _MAX_ID:
            return None
        lists.append(ids)
    if pos != len(body):  # trailing bytes mean a malformed blob
        return None
    return {"repo_ids": lists[0], "org_ids": lists[1]}


# Format version -> body parser. A format change bumps CURRENT_VERSION and keeps
# the old parser here (returning the same dict shape) so issued links still open.
_PARSERS: dict[int, Callable[[bytes], dict | None]] = {1: _parse_v1}


def decode_state(encoded: str) -> dict | None:
    """Decode a ?state= blob into ``{"repo_ids": [...], "org_ids": [...]}``, or None if invalid."""
    try:
        if not encoded or len(encoded) > MAX_ENCODED_LEN:
            return None
        data = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
        parse = _PARSERS.get(data[0] >> 1)
        if parse is None:
            return None
        body = data[1:]
        if data[0] & 1:
            # Bounded inflate: detect oversize without materializing a bomb.
            inflater = zlib.decompressobj(-15)
            body = inflater.decompress(body, MAX_DECODED_BYTES)
            if inflater.unconsumed_tail or inflater.unused_data or not inflater.eof:
                return None
        return parse(body)
    except Exception:
        return None
