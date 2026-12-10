"""The SRP password check Telegram uses for two-step verification."""
from __future__ import annotations

import hashlib
import os

from ..errors import PygramError


def _h(*parts: bytes) -> bytes:
    return hashlib.sha256(b"".join(parts)).digest()


def _salted(data: bytes, salt: bytes) -> bytes:
    return _h(salt, data, salt)


def _pad(n: int) -> bytes:
    return n.to_bytes(256, "big")


def password_hash(password: str, salt1: bytes, salt2: bytes) -> bytes:
    ph1 = _salted(_salted(password.encode(), salt1), salt1)
    return _salted(hashlib.pbkdf2_hmac("sha512", ph1, salt2, 100000), salt2)


def compute_check(algo, srp_b: bytes, srp_id: int, password: str, a: bytes | None = None):
    """Return (srp_id, A, M1) for ``auth.checkPassword``.

    ``algo`` is the ``PasswordKdfAlgoSHA256SHA256PBKDF2HMACSHA512iter100000SHA256ModPow`` of the account.
    """
    from ..session.auth import is_safe_prime  # local import: avoids a package cycle

    p = int.from_bytes(algo.p, "big")
    g = algo.g
    b_int = int.from_bytes(srp_b, "big")
    if not is_safe_prime(p, g) or p.bit_length() != 2048:
        raise PygramError("the server sent a password prime that is not a safe 2048-bit prime")
    if not 1 < b_int < p or len(srp_b) != 256:
        raise PygramError("invalid srp_B")
    x = int.from_bytes(password_hash(password, algo.salt1, algo.salt2), "big")
    k = int.from_bytes(_h(_pad(p), _pad(g)), "big")
    a_int = int.from_bytes(a if a is not None else os.urandom(256), "big")
    big_a = pow(g, a_int, p)
    if not 1 < big_a < p:
        raise PygramError("invalid client SRP value")
    u = int.from_bytes(_h(_pad(big_a), _pad(b_int)), "big")
    v = pow(g, x, p)
    t = (b_int - k * v) % p
    s = pow(t, a_int + u * x, p)
    key = _h(_pad(s))
    xor = bytes(i ^ j for i, j in zip(_h(_pad(p)), _h(_pad(g))))
    m1 = _h(xor, _h(algo.salt1), _h(algo.salt2), _pad(big_a), _pad(b_int), key)
    return srp_id, _pad(big_a), m1
