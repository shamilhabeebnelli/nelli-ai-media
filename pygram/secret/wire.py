"""Serialization of the decryptedMessageLayer types (layer 73)."""
from dataclasses import dataclass, field
from typing import List, Optional

LAYER = 73

ID_LAYER = 0x1BE31789
ID_MESSAGE73 = 0x91CC4674
ID_MESSAGE45 = 0x36B091DE
ID_MESSAGE17 = 0x204D3878
ID_SERVICE17 = 0x73164160
ID_MEDIA_EMPTY = 0x3DED6320
ID_VECTOR = 0x1CB5C415

FLAG_MEDIA = 1 << 9
FLAG_SILENT = 1 << 19
FLAG_ENTITIES = 1 << 7
FLAG_VIA_BOT = 1 << 11
FLAG_REPLY = 1 << 3

ID_ACT_RESEND = 0x8C1D2299
ID_ACT_NOTIFY_LAYER = 0xDD42EC7F
ID_ACT_TYPING = 0xECB7BC8D
ID_TYPING_ACTION = 0xA154D61D
ID_CANCEL_ACTION = 0x589A3DA5
ID_ACT_READ = 0x2A0979B4
ID_ACT_DELETE = 0x59E9A60B
ID_ACT_SCREENSHOT = 0xF3CD960C
ID_ACT_FLUSH = 0x68E9AA29
ID_ACT_SET_TTL = 0xA82BE788
ID_ACT_NOOP = 0xC4FCD6B9
ID_ACT_REQUEST_KEY = 0xC3D34584
ID_ACT_ACCEPT_KEY = 0x3B03B4FE
ID_ACT_ABORT_KEY = 0x8B1A2299
ID_ACT_COMMIT_KEY = 0x61D4D15E


class UnsupportedError(ValueError):
    """The wire payload uses a type or action we do not speak."""


class BadMessageError(ValueError):
    """The wire payload is malformed."""


@dataclass
class Action:
    """A decryptedMessageAction: service traffic inside a secret chat."""
    kind: str
    start_seq: int = 0
    end_seq: int = 0
    layer: int = 0
    typing: bool = False
    ids: List[int] = field(default_factory=list)
    ttl: int = 0
    exchange_id: int = 0
    g_a: bytes = b""
    g_b: bytes = b""
    key_fingerprint: int = 0


@dataclass
class Decoded:
    """A decrypted decryptedMessageLayer."""
    layer: int
    in_seq_no: int
    out_seq_no: int
    random_id: int
    text: str = ""
    ttl: int = 0
    silent: bool = False
    has_media: bool = False
    reply_to_id: int = 0
    service: Optional[Action] = None


class _Writer:
    def __init__(self):
        self.b = bytearray()

    def u32(self, v: int) -> None:
        self.b += v.to_bytes(4, "little")

    def i32(self, v: int) -> None:
        self.b += (v & 0xFFFFFFFF).to_bytes(4, "little")

    def i64(self, v: int) -> None:
        self.b += (v & 0xFFFFFFFFFFFFFFFF).to_bytes(8, "little")

    def bytes(self, v: bytes) -> None:
        n = len(v)
        if n < 254:
            self.b.append(n)
            hdr = 1
        else:
            self.b += bytes((254, n & 0xFF, (n >> 8) & 0xFF, (n >> 16) & 0xFF))
            hdr = 4
        self.b += v
        if pad := (-(hdr + n)) % 4:
            self.b += b"\0" * pad


class _Reader:
    def __init__(self, b: bytes):
        self.b = b
        self.pos = 0

    def _take(self, n: int) -> Optional[bytes]:
        if self.pos + n > len(self.b):
            raise BadMessageError("short read")
        v = self.b[self.pos:self.pos + n]
        self.pos += n
        return v

    def u32(self) -> int:
        return int.from_bytes(self._take(4), "little")

    def i32(self) -> int:
        return int.from_bytes(self._take(4), "little", signed=True)

    def i64(self) -> int:
        return int.from_bytes(self._take(8), "little", signed=True)

    def bytes(self) -> bytes:
        n = self._take(1)[0]
        hdr = 1
        if n == 254:
            l = self._take(3)
            n, hdr = l[0] | l[1] << 8 | l[2] << 16, 4
        v = self._take(n)
        if pad := (-(hdr + n)) % 4:
            self._take(pad)
        return v


def _rand(n: int) -> bytes:
    import os
    return os.urandom(n)


def wrap_layer(in_seq: int, out_seq: int, inner: bytes) -> bytes:
    w = _Writer()
    w.u32(ID_LAYER)
    w.bytes(_rand(15))
    w.i32(LAYER)
    w.i32(in_seq)
    w.i32(out_seq)
    return bytes(w.b) + inner


def text_message(in_seq: int, out_seq: int, random_id: int, text: str,
                 ttl: int = 0, reply_to: int = 0, silent: bool = False) -> bytes:
    """Serialize a decryptedMessageLayer holding a plain text message."""
    w = _Writer()
    w.u32(ID_MESSAGE73)
    flags = 0
    if silent:
        flags |= FLAG_SILENT
    if reply_to:
        flags |= FLAG_REPLY
    w.i32(flags)
    w.i64(random_id)
    w.i32(ttl)
    w.bytes(text.encode())
    if reply_to:
        w.i64(reply_to)
    return wrap_layer(in_seq, out_seq, bytes(w.b))


def service_message(in_seq: int, out_seq: int, random_id: int, a: Action) -> bytes:
    """Serialize a decryptedMessageLayer holding a service action."""
    w = _Writer()
    w.u32(ID_SERVICE17)
    w.i64(random_id)
    if a.kind == "resend":
        w.u32(ID_ACT_RESEND)
        w.i32(a.start_seq)
        w.i32(a.end_seq)
    elif a.kind == "notify_layer":
        w.u32(ID_ACT_NOTIFY_LAYER)
        w.i32(a.layer)
    elif a.kind == "typing":
        w.u32(ID_ACT_TYPING)
        w.u32(ID_TYPING_ACTION if a.typing else ID_CANCEL_ACTION)
    elif a.kind in ("read", "delete", "screenshot"):
        w.u32({"read": ID_ACT_READ, "delete": ID_ACT_DELETE, "screenshot": ID_ACT_SCREENSHOT}[a.kind])
        w.u32(ID_VECTOR)
        w.u32(len(a.ids))
        for v in a.ids:
            w.i64(v)
    elif a.kind == "flush":
        w.u32(ID_ACT_FLUSH)
    elif a.kind == "ttl":
        w.u32(ID_ACT_SET_TTL)
        w.i32(a.ttl)
    elif a.kind == "noop":
        w.u32(ID_ACT_NOOP)
    else:
        raise UnsupportedError(f"unknown action {a.kind!r}")
    return wrap_layer(in_seq, out_seq, bytes(w.b))


def parse(b: bytes) -> Decoded:
    """Decode a serialized decryptedMessageLayer."""
    r = _Reader(b)
    if r.u32() != ID_LAYER:
        raise UnsupportedError("not a decryptedMessageLayer")
    r.bytes()  # random_bytes
    d = Decoded(layer=r.i32(), in_seq_no=r.i32(), out_seq_no=r.i32(), random_id=0)
    mid = r.u32()
    if mid in (ID_MESSAGE73, ID_MESSAGE45):
        flags = r.i32()
        d.random_id = r.i64()
        d.ttl = r.i32()
        d.text = r.bytes().decode(errors="replace")
        d.silent = bool(flags & FLAG_SILENT)
        if flags & FLAG_MEDIA:
            d.has_media = True
            return d  # media, entities and what follows are not decoded
        if flags & FLAG_ENTITIES:
            return d
        if flags & FLAG_VIA_BOT:
            r.bytes()
        if flags & FLAG_REPLY:
            d.reply_to_id = r.i64()
    elif mid == ID_MESSAGE17:
        d.random_id = r.i64()
        d.ttl = r.i32()
        d.text = r.bytes().decode(errors="replace")
        d.has_media = r.u32() != ID_MEDIA_EMPTY
    elif mid == ID_SERVICE17:
        d.random_id = r.i64()
        d.service = _parse_action(r)
    else:
        raise UnsupportedError(f"unknown message id {mid:#x}")
    return d


def _parse_action(r: _Reader) -> Action:
    a = Action(kind="")
    aid = r.u32()
    if aid == ID_ACT_RESEND:
        a.kind, a.start_seq, a.end_seq = "resend", r.i32(), r.i32()
    elif aid == ID_ACT_NOTIFY_LAYER:
        a.kind, a.layer = "notify_layer", r.i32()
    elif aid == ID_ACT_TYPING:
        a.kind, a.typing = "typing", r.u32() == ID_TYPING_ACTION
    elif aid in (ID_ACT_READ, ID_ACT_DELETE, ID_ACT_SCREENSHOT):
        a.kind = {ID_ACT_READ: "read", ID_ACT_DELETE: "delete", ID_ACT_SCREENSHOT: "screenshot"}[aid]
        if r.u32() != ID_VECTOR:
            raise BadMessageError("expected vector")
        n = r.u32()
        if n < 0 or n > len(r.b) // 8:
            raise BadMessageError("bad vector length")
        a.ids = [r.i64() for _ in range(n)]
    elif aid == ID_ACT_FLUSH:
        a.kind = "flush"
    elif aid == ID_ACT_SET_TTL:
        a.kind, a.ttl = "ttl", r.i32()
    elif aid == ID_ACT_NOOP:
        a.kind = "noop"
    elif aid == ID_ACT_REQUEST_KEY:
        a.kind, a.exchange_id, a.g_a = "request_key", r.i64(), r.bytes()
    elif aid == ID_ACT_ACCEPT_KEY:
        a.kind, a.exchange_id, a.g_b, a.key_fingerprint = "accept_key", r.i64(), r.bytes(), r.i64()
    elif aid == ID_ACT_ABORT_KEY:
        a.kind, a.exchange_id = "abort_key", r.i64()
    elif aid == ID_ACT_COMMIT_KEY:
        a.kind, a.exchange_id, a.key_fingerprint = "commit_key", r.i64(), r.i64()
    else:
        raise UnsupportedError(f"unknown action {aid:#x}")
    return a
