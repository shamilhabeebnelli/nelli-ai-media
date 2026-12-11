"""The MTProto 2.0 authorization key exchange."""
from __future__ import annotations

import os
import struct
from dataclasses import dataclass
from typing import List, Optional

from ..connection import Transport
from ..crypto import factorize, ige_decrypt, ige_encrypt, load_server_keys, rsa_encrypt_legacy, rsa_pad, sha1
from ..crypto.rsa import ServerKey
from ..errors import AuthKeyError
from ..raw import Reader, functions, loads, types
from .ids import MsgIds

TWO_POW_2048_64 = 1 << (2048 - 64)


@dataclass
class AuthResult:
    key: bytes  # 256 bytes
    salt: int
    time_offset: int


def is_safe_prime(p: int, g: int) -> bool:
    """Telegram's checks on the DH prime and generator."""
    if p.bit_length() != 2048 or not _probably_prime(p) or not _probably_prime((p - 1) // 2):
        return False
    return {2: p % 8 == 7, 3: p % 3 == 2, 4: True, 5: p % 5 in (1, 4),
            6: p % 24 in (19, 23), 7: p % 7 in (3, 5, 6)}.get(g, False)


def _probably_prime(n: int, rounds: int = 24) -> bool:
    if n < 2:
        return False
    for sp in (2, 3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37):
        if n % sp == 0:
            return n == sp
    d, s = n - 1, 0
    while d % 2 == 0:
        d //= 2
        s += 1
    import random

    for _ in range(rounds):
        a = random.randrange(2, n - 1)
        x = pow(a, d, n)
        if x in (1, n - 1):
            continue
        for _ in range(s - 1):
            x = x * x % n
            if x == n - 1:
                break
        else:
            return False
    return True


def _be(n: int) -> bytes:
    return n.to_bytes((n.bit_length() + 7) // 8 or 1, "big")


async def plain_call(t: Transport, ids: MsgIds, body: bytes) -> bytes:
    await t.send(b"\x00" * 8 + struct.pack("<qI", ids.next(), len(body)) + body)
    p = await t.recv()
    if len(p) < 20:
        raise AuthKeyError("short plain reply")
    n = struct.unpack("<I", p[16:20])[0]
    if n > len(p) - 20:
        raise AuthKeyError("bad plain reply length")
    return p[20:20 + n]


async def generate_auth_key(t: Transport, ids: MsgIds, dc_id: int,
                            keys: Optional[List[ServerKey]] = None,
                            legacy: Optional[bool] = None) -> AuthResult:
    """Run the key exchange over ``t``. ``dc_id`` carries +10000 for test servers.

    ``legacy`` forces the padding scheme (True: SHA-1 scheme, False: RSA_PAD);
    None uses the one recorded for the chosen key.
    """
    keys = keys if keys is not None else load_server_keys()
    nonce = os.urandom(16)
    res = loads(await plain_call(t, ids, functions.ReqPqMulti(nonce=nonce).write()))
    if not isinstance(res, types.ResPQ) or res.nonce != nonce:
        raise AuthKeyError("unexpected reply to req_pq_multi")
    server_nonce = res.server_nonce
    pq = int.from_bytes(res.pq, "big")
    if pq.bit_length() > 64:
        raise AuthKeyError("pq too large")
    p, q = factorize(pq)
    key = next((k for fp in res.server_public_key_fingerprints for k in keys if k.fingerprint == fp), None)
    if key is None:
        raise AuthKeyError("server offered no known RSA key")
    new_nonce = os.urandom(32)
    inner = types.PQInnerDataDc(pq=res.pq, p=_be(p), q=_be(q), nonce=nonce, server_nonce=server_nonce,
                                new_nonce=new_nonce, dc=dc_id).write()
    use_legacy = key.legacy if legacy is None else legacy
    enc = rsa_encrypt_legacy(inner, key) if use_legacy else rsa_pad(inner, key)
    dh = loads(await plain_call(t, ids, functions.ReqDHParams(
        nonce=nonce, server_nonce=server_nonce, p=_be(p), q=_be(q),
        public_key_fingerprint=key.fingerprint, encrypted_data=enc).write()))
    if not isinstance(dh, types.ServerDHParamsOk):
        raise AuthKeyError(f"key exchange refused: {type(dh).__name__}")
    tmp_key = sha1(new_nonce, server_nonce) + sha1(server_nonce, new_nonce)[:12]
    tmp_iv = sha1(server_nonce, new_nonce)[12:20] + sha1(new_nonce, new_nonce) + new_nonce[:4]
    dec = ige_decrypt(dh.encrypted_answer, tmp_key, tmp_iv)
    rd = Reader(dec[20:])
    ans = loads_from(rd)
    if sha1(dec[20:20 + rd.tell()]) != dec[:20]:
        raise AuthKeyError("server answer hash mismatch")
    if not isinstance(ans, types.ServerDHInnerData) or ans.nonce != nonce or ans.server_nonce != server_nonce:
        raise AuthKeyError("bad server_DH_inner_data")
    g = ans.g
    dh_prime = int.from_bytes(ans.dh_prime, "big")
    ga = int.from_bytes(ans.g_a, "big")
    if not is_safe_prime(dh_prime, g):
        raise AuthKeyError("server DH prime failed checks")
    if not TWO_POW_2048_64 < ga < dh_prime - TWO_POW_2048_64:
        raise AuthKeyError("g_a out of range")
    ids.set_server_time(ans.server_time)
    b = int.from_bytes(os.urandom(256), "big")
    gb = pow(g, b, dh_prime)
    if not TWO_POW_2048_64 < gb < dh_prime - TWO_POW_2048_64:
        raise AuthKeyError("g_b out of range")
    cd = types.ClientDHInnerData(nonce=nonce, server_nonce=server_nonce, retry_id=0, g_b=_be(gb)).write()
    cdh = sha1(cd) + cd
    cdh += os.urandom((-len(cdh)) % 16)
    fin = loads(await plain_call(t, ids, functions.SetClientDHParams(
        nonce=nonce, server_nonce=server_nonce, encrypted_data=ige_encrypt(cdh, tmp_key, tmp_iv)).write()))
    auth_key = pow(ga, b, dh_prime).to_bytes(256, "big")
    if not isinstance(fin, types.DhGenOk):
        raise AuthKeyError(f"key exchange ended with {type(fin).__name__}")
    h = sha1(auth_key)
    if fin.new_nonce_hash1 != sha1(new_nonce, b"\x01", h[:8])[4:]:
        raise AuthKeyError("new_nonce_hash1 mismatch")
    salt = struct.unpack("<q", bytes(a ^ b_ for a, b_ in zip(new_nonce[:8], server_nonce[:8])))[0]
    return AuthResult(auth_key, salt, ids.offset)


def loads_from(r: Reader):
    from ..raw import read_object

    return read_object(r)


def auth_key_id(key: bytes) -> bytes:
    return sha1(key)[-8:]


async def authorize(host: str, port: int, dc_id: int, keys: Optional[List[ServerKey]] = None, proxy=None):
    """Connect and run the key exchange, trying the other padding scheme when the
    server refuses the first. Returns (transport, ids, AuthResult)."""
    from ..errors import ConnectionLost, TransportError

    last: Optional[Exception] = None
    for legacy in (None, True, False):
        t = await Transport.connect(host, port, proxy=proxy)
        ids = MsgIds()
        try:
            return t, ids, await generate_auth_key(t, ids, dc_id, keys, legacy)
        except (TransportError, ConnectionLost, AuthKeyError) as e:
            last = e
            await t.close()
    raise AuthKeyError(f"key exchange failed: {last}")
