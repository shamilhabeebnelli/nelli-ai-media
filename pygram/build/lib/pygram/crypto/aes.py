"""AES-256 in IGE mode (infinite garble extension), as MTProto uses it."""
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

try:  # native AES-IGE when available: about 15x faster than the pure-Python loop
    from tgcrypto import ige256_decrypt as _fast_decrypt, ige256_encrypt as _fast_encrypt
except Exception:  # noqa: BLE001
    _fast_encrypt = _fast_decrypt = None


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
    if _fast_encrypt is not None:
        return _fast_encrypt(data, key, iv)
    ecb = _ecb(key, True)
    up = ecb.update
    y_prev = int.from_bytes(iv[:16], "big")
    x_prev = int.from_bytes(iv[16:], "big")
    out = bytearray()
    for i in range(0, len(data), 16):
        x = int.from_bytes(data[i:i + 16], "big")
        y = int.from_bytes(up((x ^ y_prev).to_bytes(16, "big")), "big") ^ x_prev
        out += y.to_bytes(16, "big")
        y_prev, x_prev = y, x
    return bytes(out)


def ige_decrypt(data: bytes, key: bytes, iv: bytes) -> bytes:
    _check(key, iv, data)
    if _fast_decrypt is not None:
        return _fast_decrypt(data, key, iv)
    ecb = _ecb(key, False)
    up = ecb.update
    y_prev = int.from_bytes(iv[:16], "big")
    x_prev = int.from_bytes(iv[16:], "big")
    out = bytearray()
    for i in range(0, len(data), 16):
        y = int.from_bytes(data[i:i + 16], "big")
        x = int.from_bytes(up((y ^ x_prev).to_bytes(16, "big")), "big") ^ y_prev
        out += x.to_bytes(16, "big")
        y_prev, x_prev = y, x
    return bytes(out)
