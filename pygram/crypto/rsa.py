"""Telegram's RSA keys and the two padding schemes used with them.

Keys 1 to 3 are labelled RSA_PAD. Key 0 and the last four use the legacy SHA-1
padding (key 0 was confirmed live against the production DC 2). ``authorize``
falls back to the other scheme when a server refuses a key.
"""
from __future__ import annotations

import base64
import os
import struct
from dataclasses import dataclass
from typing import List

from .aes import ige_encrypt
from .kdf import sha1, sha256

PEMS = [
    """-----BEGIN RSA PUBLIC KEY-----
MIIBCgKCAQEAruw2yP/BCcsJliRoW5eBVBVle9dtjJw+OYED160Wybum9SXtBBLX
riwt4rROd9csv0t0OHCaTmRqBcQ0J8fxhN6/cpR1GWgOZRUAiQxoMnlt0R93LCX/
j1dnVa/gVbCjdSxpbrfY2g2L4frzjJvdl84Kd9ORYjDEAyFnEA7dD556OptgLQQ2
e2iVNq8NZLYTzLp5YpOdO1doK+ttrltggTCy5SrKeLoCPPbOgGsdxJxyz5KKcZnS
Lj16yE5HvJQn0CNpRdENvRUXe6tBP78O39oJ8BTHp9oIjd6XWXAsp2CvK45Ol8wF
XGF710w9lwCGNbmNxNYhtIkdqfsEcwR5JwIDAQAB
-----END RSA PUBLIC KEY-----""",
    """-----BEGIN RSA PUBLIC KEY-----
MIIBCgKCAQEAvfLHfYH2r9R70w8prHblWt/nDkh+XkgpflqQVcnAfSuTtO05lNPs
pQmL8Y2XjVT4t8cT6xAkdgfmmvnvRPOOKPi0OfJXoRVylFzAQG/j83u5K3kRLbae
7fLccVhKZhY46lvsueI1hQdLgNV9n1cQ3TDS2pQOCtovG4eDl9wacrXOJTG2990V
jgnIKNA0UMoP+KF03qzryqIt3oTvZq03DyWdGK+AZjgBLaDKSnC6qD2cFY81UryR
WOab8zKkWAnhw2kFpcqhI0jdV5QaSCExvnsjVaX0Y1N0870931/5Jb9ICe4nweZ9
kSDF/gip3kWLG0o8XQpChDfyvsqB9OLV/wIDAQAB
-----END RSA PUBLIC KEY-----""",
    """-----BEGIN RSA PUBLIC KEY-----
MIIBCgKCAQEAs/ditzm+mPND6xkhzwFIz6J/968CtkcSE/7Z2qAJiXbmZ3UDJPGr
zqTDHkO30R8VeRM/Kz2f4nR05GIFiITl4bEjvpy7xqRDspJcCFIOcyXm8abVDhF+
th6knSU0yLtNKuQVP6voMrnt9MV1X92LGZQLgdHZbPQz0Z5qIpaKhdyA8DEvWWvS
Uwwc+yi1/gGaybwlzZwqXYoPOhwMebzKUk0xW14htcJrRrq+PXXQbRzTMynseCoP
Ioke0dtCodbA3qQxQovE16q9zz4Otv2k4j63cz53J+mhkVWAeWxVGI0lltJmWtEY
K6er8VqqWot3nqmWMXogrgRLggv/NbbooQIDAQAB
-----END RSA PUBLIC KEY-----""",
    """-----BEGIN RSA PUBLIC KEY-----
MIIBCgKCAQEAvmpxVY7ld/8DAjz6F6q05shjg8/4p6047bn6/m8yPy1RBsvIyvuD
uGnP/RzPEhzXQ9UJ5Ynmh2XJZgHoE9xbnfxL5BXHplJhMtADXKM9bWB11PU1Eioc
3+AXBB8QiNFBn2XI5UkO5hPhbb9mJpjA9Uhw8EdfqJP8QetVsI/xrCEbwEXe0xvi
fRLJbY08/Gp66KpQvy7g8w7VB8wlgePexW3pT13Ap6vuC+mQuJPyiHvSxjEKHgqe
Pji9NP3tJUFQjcECqcm0yV7/2d0t/pbCm+ZH1sadZspQCEPPrtbkQBlvHb4OLiIW
PGHKSMeRFvp3IWcmdJqXahxLCUS1Eh6MAQIDAQAB
-----END RSA PUBLIC KEY-----""",
    """-----BEGIN RSA PUBLIC KEY-----
MIIBCgKCAQEAwVACPi9w23mF3tBkdZz+zwrzKOaaQdr01vAbU4E1pvkfj4sqDsm6
lyDONS789sVoD/xCS9Y0hkkC3gtL1tSfTlgCMOOul9lcixlEKzwKENj1Yz/s7daS
an9tqw3bfUV/nqgbhGX81v/+7RFAEd+RwFnK7a+XYl9sluzHRyVVaTTveB2GazTw
Efzk2DWgkBluml8OREmvfraX3bkHZJTKX4EQSjBbbdJ2ZXIsRrYOXfaA+xayEGB+
8hdlLmAjbCVfaigxX0CDqWeR1yFL9kwd9P0NsZRPsmoqVwMbMu7mStFai6aIhc3n
Slv8kg9qv1m6XHVQY3PnEw+QQtqSIXklHwIDAQAB
-----END RSA PUBLIC KEY-----""",
    """-----BEGIN RSA PUBLIC KEY-----
MIIBCgKCAQEAxq7aeLAqJR20tkQQMfRn+ocfrtMlJsQ2Uksfs7Xcoo77jAid0bRt
ksiVmT2HEIJUlRxfABoPBV8wY9zRTUMaMA654pUX41mhyVN+XoerGxFvrs9dF1Ru
vCHbI02dM2ppPvyytvvMoefRoL5BTcpAihFgm5xCaakgsJ/tH5oVl74CdhQw8J5L
xI/K++KJBUyZ26Uba1632cOiq05JBUW0Z2vWIOk4BLysk7+U9z+SxynKiZR3/xdi
XvFKk01R3BHV+GUKM2RYazpS/P8v7eyKhAbKxOdRcFpHLlVwfjyM1VlDQrEZxsMp
NTLYXb6Sce1Uov0YtNx5wEowlREH1WOTlwIDAQAB
-----END RSA PUBLIC KEY-----""",
    """-----BEGIN RSA PUBLIC KEY-----
MIIBCgKCAQEAsQZnSWVZNfClk29RcDTJQ76n8zZaiTGuUsi8sUhW8AS4PSbPKDm+
DyJgdHDWdIF3HBzl7DHeFrILuqTs0vfS7Pa2NW8nUBwiaYQmPtwEa4n7bTmBVGsB
1700/tz8wQWOLUlL2nMv+BPlDhxq4kmJCyJfgrIrHlX8sGPcPA4Y6Rwo0MSqYn3s
g1Pu5gOKlaT9HKmE6wn5Sut6IiBjWozrRQ6n5h2RXNtO7O2qCDqjgB2vBxhV7B+z
hRbLbCmW0tYMDsvPpX5M8fsO05svN+lKtCAuz1leFns8piZpptpSCFn7bWxiA9/f
x5x17D7pfah3Sy2pA+NDXyzSlGcKdaUmwQIDAQAB
-----END RSA PUBLIC KEY-----""",
    """-----BEGIN RSA PUBLIC KEY-----
MIIBCgKCAQEAwqjFW0pi4reKGbkc9pK83Eunwj/k0G8ZTioMMPbZmW99GivMibwa
xDM9RDWabEMyUtGoQC2ZcDeLWRK3W8jMP6dnEKAlvLkDLfC4fXYHzFO5KHEqF06i
qAqBdmI1iBGdQv/OQCBcbXIWCGDY2AsiqLhlGQfPOI7/vvKc188rTriocgUtoTUc
/n/sIUzkgwTqRyvWYynWARWzQg0I9olLBBC2q5RQJJlnYXZwyTL3y9tdb7zOHkks
WV9IMQmZmyZh/N7sMbGWQpt4NMchGpPGeJ2e5gHBjDnlIf2p1yZOYeUYrdbwcS0t
UiggS4UeE8TzIuXFQxw7fzEIlmhIaq3FnwIDAQAB
-----END RSA PUBLIC KEY-----""",
]


@dataclass
class ServerKey:
    n: int
    e: int
    fingerprint: int  # signed 64 bit, as the server lists it
    legacy: bool


def _tl_bytes(v: bytes) -> bytes:
    n = len(v)
    if n < 254:
        return bytes([n]) + v + b"\x00" * ((-(n + 1)) % 4)
    return b"\xfe" + n.to_bytes(3, "little") + v + b"\x00" * ((-n) % 4)


def _read_der_int(b: bytes, i: int) -> tuple[int, int]:
    assert b[i] == 0x02
    i += 1
    n = b[i]
    i += 1
    if n & 0x80:
        k = n & 0x7F
        n = int.from_bytes(b[i:i + k], "big")
        i += k
    return int.from_bytes(b[i:i + n], "big"), i + n


def parse_pkcs1_pem(pem: str) -> tuple[int, int]:
    der = base64.b64decode("".join(l for l in pem.splitlines() if not l.startswith("-----")))
    i = 1  # SEQUENCE
    n = der[i]
    i += 1
    if n & 0x80:
        i += n & 0x7F
    modulus, i = _read_der_int(der, i)
    exponent, _ = _read_der_int(der, i)
    return modulus, exponent


def fingerprint_of(n: int, e: int) -> int:
    """Low 64 bits of SHA-1 over the TL serialization of (n, e)."""
    blob = _tl_bytes(n.to_bytes((n.bit_length() + 7) // 8, "big")) + _tl_bytes(e.to_bytes((e.bit_length() + 7) // 8, "big"))
    return struct.unpack("<q", sha1(blob)[-8:])[0]


def load_server_keys() -> List[ServerKey]:
    out = []
    for i, pem in enumerate(PEMS):
        n, e = parse_pkcs1_pem(pem)
        out.append(ServerKey(n, e, fingerprint_of(n, e), legacy=i == 0 or i >= 4))
    return out


def rsa_pad(data: bytes, key: ServerKey) -> bytes:
    """RSA_PAD from the MTProto 2.0 key exchange."""
    if len(data) > 144:
        raise ValueError("RSA_PAD data too long")
    while True:
        padded = data + os.urandom(192 - len(data))
        temp_key = os.urandom(32)
        with_hash = padded[::-1] + sha256(temp_key, padded)
        enc = ige_encrypt(with_hash, temp_key, b"\x00" * 32)
        h = sha256(enc)
        block = bytes(a ^ b for a, b in zip(temp_key, h)) + enc
        m = int.from_bytes(block, "big")
        if m >= key.n:
            continue
        return pow(m, key.e, key.n).to_bytes(256, "big")


def rsa_encrypt_legacy(data: bytes, key: ServerKey) -> bytes:
    """The older SHA-1 scheme: sha1(data) + data + random padding to 255 bytes."""
    if len(data) > 235:
        raise ValueError("data too long for legacy RSA")
    for _ in range(64):
        blk = sha1(data) + data
        blk += os.urandom(255 - len(blk))
        m = int.from_bytes(blk, "big")
        if m < key.n:
            return pow(m, key.e, key.n).to_bytes(256, "big")
    raise ValueError("could not fit data below the modulus")
