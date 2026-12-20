#!/usr/bin/env python3
"""Strata release verification helpers (stdlib only).

- SHA-256 checks against the official ``SHA256SUMS.txt`` release asset.
- Ed25519 signature check of ``strata-feed.json`` against the official feed
  key (``terminal/strata_control/update_keys.json`` in the Strata repo),
  the same trust chain ``strata update`` uses at runtime.

The Ed25519 implementation follows RFC 8032 and is covered by a self-test
against the official test vectors (``--selftest``).
"""
from __future__ import annotations

import base64
import hashlib
import json
import sys
from pathlib import Path

# --------------------------------------------------------------------------
# Ed25519 (RFC 8032), pure Python
# --------------------------------------------------------------------------

_P = 2**255 - 19
_L = 2**252 + 27742317777372353535851937790883648493
_D = -121665 * pow(121666, _P - 2, _P) % _P
_SQRT_M1 = pow(2, (_P - 1) // 4, _P)  # sqrt(-1) mod p


def _inv(x: int) -> int:
    return pow(x, _P - 2, _P)


def _sqrt_x(y: int) -> int | None:
    """Recover the canonical (even) x for a curve y, or None if not on curve."""
    xx = (y * y - 1) * _inv(_D * y * y + 1) % _P
    x = pow(xx, (_P + 3) // 8, _P)
    if (x * x - xx) % _P != 0:
        x = x * _SQRT_M1 % _P
    if (x * x - xx) % _P != 0:
        return None
    if x % 2 != 0:
        x = _P - x
    return x


_BY = 4 * _inv(5) % _P
_B: tuple[int, int] | None = None
_bx = _sqrt_x(_BY)
if _bx is not None:
    _B = (_bx, _BY)


def _decode_point(data: bytes) -> tuple[int, int] | None:
    """Decompress a 32-byte Ed25519 point (little-endian, high bit = x sign)."""
    if len(data) != 32:
        return None
    y = int.from_bytes(data, "little") & (2**255 - 1)
    sign = (data[31] >> 7) & 1
    if y >= _P:
        return None
    x = _sqrt_x(y)
    if x is None:
        return None
    if (x % 2) != sign:
        x = _P - x
    return (x, y)


def _add(p: tuple[int, int] | None, q: tuple[int, int] | None) -> tuple[int, int] | None:
    """Affine addition on the twisted Edwards curve a*x^2 + y^2 = 1 + d*x^2*y^2
    with a = -1 (RFC 8032 section 3):
        x3 = (x1*y2 + x2*y1) / (1 + d*x1*x2*y1*y2)
        y3 = (y1*y2 - a*x1*x2) / (1 - d*x1*x2*y1*y2)
    """
    if p is None:
        return q
    if q is None:
        return p
    x1, y1 = p
    x2, y2 = q
    xy = x1 * x2 % _P * y1 % _P * y2 % _P
    denom_x = (1 + _D * xy) % _P
    if denom_x == 0:
        return None  # point at infinity (identity)
    x3 = (x1 * y2 + x2 * y1) * _inv(denom_x) % _P
    denom_y = (1 - _D * xy) % _P
    if denom_y == 0:
        return None
    y3 = (y1 * y2 + x1 * x2) * _inv(denom_y) % _P  # -a = 1
    return (x3, y3)


def _double(p: tuple[int, int] | None) -> tuple[int, int] | None:
    """Affine doubling (addition with P == Q):
        x3 = 2*x*y / (1 + d*x^2*y^2)
        y3 = (y^2 + x^2) / (1 - d*x^2*y^2)
    """
    if p is None:
        return None
    x, y = p
    x2y2 = x * x % _P * y % _P * y % _P
    denom_x = (1 + _D * x2y2) % _P
    if denom_x == 0:
        return None
    x3 = 2 * x * y * _inv(denom_x) % _P
    denom_y = (1 - _D * x2y2) % _P
    if denom_y == 0:
        return None
    y3 = (y * y + x * x) * _inv(denom_y) % _P
    return (x3, y3)


def _scalarmult(p: tuple[int, int] | None, k: int) -> tuple[int, int] | None:
    k %= _L
    result: tuple[int, int] | None = None
    addend = p
    while k:
        if k & 1:
            result = _add(result, addend)
        addend = _double(addend)
        k >>= 1
    return result


def ed25519_verify(public_key: bytes, message: bytes, signature: bytes) -> bool:
    """RFC 8032 verification: check [8]s*B == [8]R + [8]h*A (cofactor-multiplied,
    as in the RFC's reference implementation)."""
    if len(public_key) != 32 or len(signature) != 64:
        return False
    a = _decode_point(public_key)
    r = _decode_point(signature[:32])
    if a is None or r is None:
        return False
    s = int.from_bytes(signature[32:], "little")
    if s >= _L:
        return False
    h = int.from_bytes(
        hashlib.sha512(signature[:32] + public_key + message).digest(), "little"
    ) % _L
    lhs = _scalarmult(_B, s)
    rhs = _add(r, _scalarmult(a, h))
    for _ in range(3):  # [2^c] with c = 3 (cofactor of edwards25519)
        lhs = _double(lhs)
        rhs = _double(rhs)
    return lhs == rhs


# --------------------------------------------------------------------------
# Release verification
# --------------------------------------------------------------------------


def sha256_file(path: Path, chunk: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            block = fh.read(chunk)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def parse_sha256sums(text: str) -> dict[str, str]:
    """Parse a standard ``<sha256>  <filename>`` sums file."""
    sums: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) >= 2 and len(parts[0]) == 64:
            sums[parts[1].lstrip("*")] = parts[0].lower()
    return sums


def verify_sha256(path: Path, expected: str) -> bool:
    return sha256_file(path) == expected.lower()


def verify_feed_signature(feed_path: Path, sig_path: Path, keys_path: Path) -> bool:
    """Verify strata-feed.json.sig ({"alg","key_id","value"(b64)}) against the
    official key set. Returns False on any mismatch; raises on malformed files."""
    sig = json.loads(sig_path.read_text(encoding="utf-8"))
    if sig.get("alg") != "ed25519":
        raise ValueError(f"unsupported feed signature algorithm: {sig.get('alg')!r}")
    keys = json.loads(keys_path.read_text(encoding="utf-8"))
    pub_b64 = None
    for key in keys.get("keys", []):
        if key.get("key_id") == sig.get("key_id"):
            pub_b64 = key.get("public")
            break
    if not pub_b64:
        raise ValueError(f"no feed key matches key_id {sig.get('key_id')!r}")
    public = base64.b64decode(pub_b64)
    signature = base64.b64decode(sig["value"])
    return ed25519_verify(public, feed_path.read_bytes(), signature)


# --------------------------------------------------------------------------
# Self test: RFC 8032 section 7.1 test vectors
# --------------------------------------------------------------------------

_RFC_VECTORS = [
    (
        "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a",
        b"",
        "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb882"
        "1590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b",
    ),
    (
        "3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c",
        b"\x72",
        "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da"
        "085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00",
    ),
]


def selftest() -> int:
    ok = True
    for i, (pk_hex, msg, sig_hex) in enumerate(_RFC_VECTORS, 1):
        result = ed25519_verify(
            bytes.fromhex(pk_hex), msg, bytes.fromhex(sig_hex)
        )
        print(f"RFC 8032 vector {i}: {'PASS' if result else 'FAIL'}")
        ok = ok and result
    # Negative control: flipping one signature bit must fail.
    pk_hex, msg, sig_hex = _RFC_VECTORS[0]
    bad = bytearray(bytes.fromhex(sig_hex))
    bad[0] ^= 0x01
    neg = ed25519_verify(bytes.fromhex(pk_hex), msg, bytes(bad))
    print(f"negative control: {'PASS' if not neg else 'FAIL'}")
    ok = ok and not neg
    return 0 if ok else 1


def main(argv: list[str]) -> int:
    if argv and argv[0] == "--selftest":
        return selftest()
    print(__doc__)
    print("usage: verify_release.py --selftest")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
