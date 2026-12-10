"""Passphrase-encrypted session storage.

Every value is sealed with AES-256-GCM under a key derived from the
passphrase with scrypt. The salt is generated once and kept next to the data,
so the same passphrase reopens the file; a wrong one fails the GCM tag check
on the first read. On disk nothing is plaintext: keys stay visible (they name
fields, never values), every stored blob is ``nonce || ciphertext || tag``.
"""
from __future__ import annotations

import hashlib
import os
from typing import Optional

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from ..errors import PygramError
from .storage import FileStorage, Storage

_MAGIC = b"PG1"
_SALT_KEY = "__kdf_salt__"
_SCRYPT_N, _SCRYPT_R, _SCRYPT_P = 1 << 14, 8, 1


class EncryptedStorage(Storage):
    """A SQLite session file whose values are encrypted at rest.

    Drop-in for :class:`FileStorage`: ``EncryptedStorage(name, workdir,
    passphrase)`` reads and writes the same ``<name>.session`` layout, but a
    value leaves the process only sealed.
    """

    def __init__(self, name: str, workdir: str = ".", passphrase: str = ""):
        if not passphrase:
            raise PygramError("EncryptedStorage needs a passphrase")
        self._inner = FileStorage(name, workdir)
        salt = self._inner.get(_SALT_KEY)
        if salt is None:
            salt = os.urandom(16)
            self._inner.set(_SALT_KEY, salt)
        self._key = hashlib.scrypt(passphrase.encode(), salt=salt,
                                   n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, dklen=32)
        self._box = AESGCM(self._key)

    # ---- sealing ----
    def _seal(self, value) -> bytes:
        if isinstance(value, bool):
            tag, raw = b"b", b"\x01" if value else b"\x00"
        elif isinstance(value, int):
            tag, raw = b"i", value.to_bytes(8, "big", signed=True)
        elif isinstance(value, bytes):
            tag, raw = b"y", value
        else:
            tag, raw = b"s", str(value).encode()
        nonce = os.urandom(12)
        return _MAGIC + nonce + self._box.encrypt(nonce, tag + raw, None)

    def _open(self, blob: bytes):
        if not blob.startswith(_MAGIC):
            raise PygramError("not an encrypted session value")
        nonce, ct = blob[3:15], blob[15:]
        try:
            plain = self._box.decrypt(nonce, ct, None)
        except Exception:
            raise PygramError("wrong passphrase or corrupted session") from None
        tag, raw = plain[:1], plain[1:]
        if tag == b"b":
            return raw != b"\x00"
        if tag == b"i":
            return int.from_bytes(raw, "big", signed=True)
        if tag == b"y":
            return raw
        return raw.decode()

    # ---- Storage API ----
    def get(self, key: str) -> Optional[object]:
        v = self._inner.get(key)
        if v is None:
            return None
        return self._open(bytes(v))

    def set(self, key: str, value) -> None:
        self._inner.set(key, self._seal(value))

    def delete(self, key: str) -> None:
        self._inner.delete(key)

    def close(self) -> None:
        self._inner.close()
