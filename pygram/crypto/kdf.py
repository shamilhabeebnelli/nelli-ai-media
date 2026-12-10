"""Hashes and the MTProto 2.0 key derivation."""
import hashlib


def sha1(*parts: bytes) -> bytes:
    h = hashlib.sha1()
    for p in parts:
        h.update(p)
    return h.digest()


def sha256(*parts: bytes) -> bytes:
    h = hashlib.sha256()
    for p in parts:
        h.update(p)
    return h.digest()


def kdf_v2(auth_key: bytes, msg_key: bytes, outgoing: bool) -> tuple[bytes, bytes]:
    """Return (aes_key, aes_iv). ``outgoing`` is client to server (x = 0), else x = 8."""
    x = 0 if outgoing else 8
    a = sha256(msg_key, auth_key[x:x + 36])
    b = sha256(auth_key[40 + x:76 + x], msg_key)
    return a[0:8] + b[8:24] + a[24:32], b[0:8] + a[8:24] + b[24:32]
