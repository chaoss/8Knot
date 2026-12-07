"""Encode/decode the share-link state payload (versioned binary id lists -> base64url)."""

from __future__ import annotations

import io
import gzip
import json
import zlib
import base64
from collections.abc import Callable

CURRENT_VERSION = 2

# v2 blobs start with one of these header bytes; v1 blobs are gzip (0x1f...).
_V2_RAW = 0x02
_V2_DEFLATED = 0x03
_GZIP_MAGIC = 0x1F

# The ?state= blob is attacker-controlled. Cap the decompressed size (zip-bomb
# guard) and the encoded input itself; a legitimate 200-repo payload is < 1 KiB.
# The encoded cap also bounds what we generate: gunicorn rejects request lines
# over 4094 bytes (its default limit_request_line), so a longer link would 400.
MAX_DECODED_BYTES = 64 * 1024
MAX_ENCODED_LEN = 4000

# Caps on payload collections — bounds the work a crafted link can cause.
_MAX_REPO_IDS = 10_000
_MAX_ORG_IDS = 1_000
_MAX_VARINT_BYTES = 10  # enough for any 64-bit id


def _v1_to_v2(payload: dict) -> dict:
    """v1 carried the anchor in the payload; v2 reads it from the URL fragment."""
    return {"v": 2, "repo_ids": payload.get("repo_ids", []), "org_ids": payload.get("org_ids", [])}


# Maps an OLD version -> a function upgrading a payload by one version (must
# bump "v"). decode_state walks this chain, so bumping CURRENT_VERSION does not
# break previously issued links: they are upgraded in memory on read.
MIGRATIONS: dict[int, Callable[[dict], dict]] = {1: _v1_to_v2}


def _migrate(payload: dict) -> dict | None:
    """Upgrade a payload to CURRENT_VERSION, or None if no path exists."""
    v = payload.get("v")
    while v != CURRENT_VERSION:
        migrate = MIGRATIONS.get(v)
        if migrate is None:
            return None
        payload = migrate(payload)
        new_v = payload.get("v")
        if new_v == v:  # a migration that doesn't advance would loop forever
            return None
        v = new_v
    return payload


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

    Gaps between sorted ids are small, so they take one or two bytes each
    instead of a full decimal id; pill order is not preserved. Returns None
    when the selection exceeds the caps decode_state enforces.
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
    blob = bytes([_V2_DEFLATED]) + packed if len(packed) < len(body) else bytes([_V2_RAW]) + body
    return base64.urlsafe_b64encode(blob).decode().rstrip("=")


def _decode_v1(data: bytes) -> dict | None:
    """gzip -> JSON payload of links issued before v2."""
    # Bounded read: detect oversize without materializing a bomb.
    with gzip.GzipFile(fileobj=io.BytesIO(data)) as f:
        raw = f.read(MAX_DECODED_BYTES + 1)
    if len(raw) > MAX_DECODED_BYTES:
        return None
    payload = json.loads(raw)
    return payload if isinstance(payload, dict) else None


def _decode_v2(data: bytes) -> dict | None:
    body = data[1:]
    if data[0] == _V2_DEFLATED:
        inflater = zlib.decompressobj(-15)
        body = inflater.decompress(body, MAX_DECODED_BYTES)
        if inflater.unconsumed_tail or inflater.unused_data or not inflater.eof:
            return None
    elif data[0] != _V2_RAW:
        return None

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
        lists.append(ids)
    if pos != len(body):  # trailing bytes mean a malformed blob
        return None
    return {"v": 2, "repo_ids": lists[0], "org_ids": lists[1]}


def _is_db_id(x) -> bool:
    """A non-negative int that fits Postgres bigint; bool is not an id."""
    return isinstance(x, int) and not isinstance(x, bool) and 0 <= x < 2**63


def _is_valid_shape(p: dict) -> bool:
    """Type-check every payload field so downstream consumers can rely on it.

    Valid JSON can still carry hostile shapes (lists where strings belong,
    unhashable values, ids past bigint) that would raise in downstream lookups.
    """
    repo_ids = p.get("repo_ids", [])
    if not isinstance(repo_ids, list) or len(repo_ids) > _MAX_REPO_IDS or not all(map(_is_db_id, repo_ids)):
        return False
    org_ids = p.get("org_ids", [])
    if not isinstance(org_ids, list) or len(org_ids) > _MAX_ORG_IDS or not all(map(_is_db_id, org_ids)):
        return False
    return True


def decode_state(encoded: str) -> dict | None:
    """Decode a ?state= blob into a validated payload dict, or None if invalid."""
    try:
        if not encoded or len(encoded) > MAX_ENCODED_LEN:
            return None

        padded = encoded + "=" * (-len(encoded) % 4)
        data = base64.urlsafe_b64decode(padded)
        if not data:
            return None

        payload = _decode_v1(data) if data[0] == _GZIP_MAGIC else _decode_v2(data)
        if payload is None:
            return None
        if payload.get("v") != CURRENT_VERSION:
            payload = _migrate(payload)  # old link: upgrade rather than reject
            if payload is None:
                return None
        if not _is_valid_shape(payload):
            return None
        return payload
    except Exception:
        return None
