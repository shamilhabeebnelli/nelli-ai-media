"""AES-256 in IGE mode (infinite garble extension), as MTProto uses it."""
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes


def _ecb(key: bytes, encrypt: bool):
    c = Cipher(algorithms.AES(key), modes.ECB())
    return c.encryptor() if encrypt else c.decryptor()


def _check(key: bytes, iv: bytes, data: bytes) -> None:
    if len(key) != 32 or len(iv) != 32:
        raise ValueError("IGE needs a 32 byte key and a 32 byte iv")
    if len(data) % 16:
        raise ValueError("IGE data must be a multiple of 16 bytes")


def ige_encrypt(data: bytes, key: bytes, iv: bytes) -> bytes:
    _check(key, iv, data)
    ecb = _ecb(key, True)
    y_prev, x_prev = iv[:16], iv[16:]
    out = bytearray()
    for i in range(0, len(data), 16):
        x = data[i:i + 16]
        y = bytes(a ^ b for a, b in zip(ecb.update(bytes(a ^ b for a, b in zip(x, y_prev))), x_prev))
        out += y
        y_prev, x_prev = y, x
    return bytes(out)


def ige_decrypt(data: bytes, key: bytes, iv: bytes) -> bytes:
    _check(key, iv, data)
    ecb = _ecb(key, False)
    y_prev, x_prev = iv[:16], iv[16:]
    out = bytearray()
    for i in range(0, len(data), 16):
        y = data[i:i + 16]
        x = bytes(a ^ b for a, b in zip(ecb.update(bytes(a ^ b for a, b in zip(y, x_prev))), y_prev))
        out += x
        y_prev, x_prev = y, x
    return bytes(out)
