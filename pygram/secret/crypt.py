"""MTProto 2.0 end-to-end message encryption for secret chats."""
import os
import random

from ..crypto import ige_decrypt, ige_encrypt, sha256
from .dh import fingerprint

KEY_SIZE = 256


class BadMessageError(ValueError):
    """An encrypted payload is malformed or failed its integrity check."""


class FingerprintError(BadMessageError):
    """The payload was sealed with another key."""


def _derive_key_iv(key: bytes, msg_key: bytes, x: int) -> tuple:
    """MTProto 2.0 secret-chat key schedule. x is 0 for messages sent by the
    chat's originator and 8 for the other direction."""
    a = sha256(msg_key, key[x:x + 36])
    b = sha256(key[40 + x:40 + x + 36], msg_key)
    return a[:8] + b[8:24] + a[24:], b[:8] + a[8:24] + b[24:]


def _rand_pad(data_len: int) -> bytes:
    """12..1024 bytes, making the total a multiple of 16."""
    pad = 12 + random.SystemRandom().randrange(1013)
    while (data_len + pad) % 16 != 0:
        pad += 1
    if pad > 1024:
        pad -= 16
    return os.urandom(pad)


def encrypt(key: bytes, from_originator: bool, layer: bytes) -> bytes:
    """Seal a serialized decryptedMessageLayer for sending. Returns the key
    fingerprint, the message key and the ciphertext for sendEncrypted."""
    assert len(key) == KEY_SIZE
    data = len(layer).to_bytes(4, "little") + layer
    data += _rand_pad(len(data))
    x = 0 if from_originator else 8
    msg_key = sha256(key[88 + x:88 + x + 32], data)[8:24]
    aes_key, iv = _derive_key_iv(key, msg_key, x)
    ct = ige_encrypt(data, aes_key, iv)
    return (fingerprint(key) & 0xFFFFFFFFFFFFFFFF).to_bytes(8, "little") + msg_key + ct


def decrypt(key: bytes, from_originator: bool, payload: bytes) -> bytes:
    """Open a payload received from the other side; from_originator says
    whether the sender created the chat. Checks the fingerprint and the
    message key before returning the serialized decryptedMessageLayer."""
    assert len(key) == KEY_SIZE
    if len(payload) < 24 + 16 or (len(payload) - 24) % 16 != 0:
        raise BadMessageError("bad payload length")
    fp = int.from_bytes(payload[:8], "little", signed=True)
    if fp != fingerprint(key):
        raise FingerprintError("sealed with another key")
    msg_key = payload[8:24]
    x = 0 if from_originator else 8
    aes_key, iv = _derive_key_iv(key, msg_key, x)
    data = ige_decrypt(payload[24:], aes_key, iv)
    if sha256(key[88 + x:88 + x + 32], data)[8:24] != msg_key:
        raise BadMessageError("msg key mismatch")
    n = int.from_bytes(data[:4], "little")
    if 4 + n > len(data) or not (12 <= len(data) - 4 - n <= 1024):
        raise BadMessageError("bad inner length")
    return data[4:4 + n]
