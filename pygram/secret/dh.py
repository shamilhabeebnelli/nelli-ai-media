"""The Diffie-Hellman exchange behind secret-chat keys."""
import os

from ..crypto import sha1
from ..session.auth import is_safe_prime

KEY_SIZE = 256


class BadDHError(ValueError):
    """The peer's DH parameters failed the protocol checks."""


def check_params(p: bytes, g: int) -> None:
    """Reject anything but a 2048-bit safe prime with a known generator."""
    prime = int.from_bytes(p, "big")
    if len(p) != KEY_SIZE or not is_safe_prime(prime, g):
        raise BadDHError("dh params are not a safe prime")
    if g not in (2, 3, 4, 5, 6, 7):
        raise BadDHError("unsupported generator")


def new_exponent() -> bytes:
    """A fresh random DH exponent."""
    return os.urandom(KEY_SIZE)


def public(p: bytes, g: int, x: bytes) -> bytes:
    """g**x mod p, big-endian, KEY_SIZE bytes."""
    prime = int.from_bytes(p, "big")
    return pow(g, int.from_bytes(x, "big"), prime).to_bytes(KEY_SIZE, "big")


def check_public(p: bytes, v: bytes) -> None:
    """Reject peer public values outside (1, p-1), and within 2**(2048-64)
    of either end, where small-subgroup attacks live."""
    prime = int.from_bytes(p, "big")
    n = int.from_bytes(v, "big")
    margin = 1 << (2048 - 64)
    if n <= 1 or n >= prime - 1 or n < margin or n > prime - margin:
        raise BadDHError("public value out of range")


def shared_key(p: bytes, peer_public: bytes, x: bytes) -> bytes:
    """peer_public**x mod p, big-endian, KEY_SIZE bytes."""
    prime = int.from_bytes(p, "big")
    check_public(p, peer_public)
    return pow(int.from_bytes(peer_public, "big"), int.from_bytes(x, "big"), prime).to_bytes(KEY_SIZE, "big")


def fingerprint(key: bytes) -> int:
    """The key's visual fingerprint: low 64 bits of SHA-1, little-endian, signed."""
    h = sha1(key)
    return int.from_bytes(h[12:20], "little", signed=True)
