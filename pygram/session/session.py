"""An encrypted MTProto 2.0 session: sending requests and routing what comes back."""
from __future__ import annotations

import asyncio
import os
import struct
import time
from typing import Any, Awaitable, Callable, Dict, Optional

from ..connection import Transport
from ..crypto import ige_decrypt, ige_encrypt, kdf_v2, sha256
from ..errors import ConnectionLost, rpc_error
from ..raw import Reader, TLObject, functions, read_object, types
from ..raw.tl import GZIP_ID, decode_result
from .auth import auth_key_id
from .ids import MsgIds

MSG_CONTAINER = 0x73F1F8DC
RPC_RESULT = 0xF35C6D01
RPC_ERROR = 0x2144CA19
UpdateHandler = Callable[[Any], Awaitable[None]]


class _Pending:
    def __init__(self, request: TLObject, body: bytes, fut: asyncio.Future):
        self.request = request
        self.body = body
        self.fut = fut
        self.msg_id = 0


class Session:
    """Owns one connection and its keys. ``invoke`` sends a request and returns its result."""

    def __init__(self, transport: Transport, auth_key: bytes, salt: int, ids: MsgIds,
                 on_update: Optional[UpdateHandler] = None):
        self.t = transport
        self.key = auth_key
        self.key_id = auth_key_id(auth_key)
        self.salt = salt
        self.ids = ids
        self.session_id = struct.unpack("<q", os.urandom(8))[0]
        self.on_update = on_update
        self._seq = 0
        self._pending: Dict[int, _Pending] = {}
        self._acks: list[int] = []
        self._task: Optional[asyncio.Task] = None
        self._closed: Optional[BaseException] = None
        self.done = asyncio.Event()

    # ---- lifecycle ----

    def start(self) -> None:
        self._task = asyncio.get_running_loop().create_task(self._read_loop())

    async def close(self) -> None:
        self._fail(ConnectionLost("session closed"))
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
        await self.t.close()

    def _fail(self, err: BaseException) -> None:
        if self._closed is None:
            self._closed = err
        for p in list(self._pending.values()):
            if not p.fut.done():
                p.fut.set_exception(err)
        self._pending.clear()
        self.done.set()

    @property
    def error(self) -> Optional[BaseException]:
        return self._closed

    # ---- sending ----

    def _next_seq(self, content: bool) -> int:
        n = self._seq * 2 + (1 if content else 0)
        if content:
            self._seq += 1
        return n

    def encrypt(self, msg_id: int, seq: int, body: bytes) -> bytes:
        plain = struct.pack("<qqqii", self.salt, self.session_id, msg_id, seq, len(body)) + body
        pad = 12 + (-(len(plain) + 12)) % 16
        plain += os.urandom(pad)
        msg_key = sha256(self.key[88:120], plain)[8:24]
        aes_key, iv = kdf_v2(self.key, msg_key, outgoing=True)
        return self.key_id + msg_key + ige_encrypt(plain, aes_key, iv)

    def decrypt(self, frame: bytes) -> tuple[int, int, bytes]:
        """Return (msg_id, seq_no, body) of a server frame, checking every field."""
        if len(frame) < 8 + 16 + 32 or (len(frame) - 24) % 16:
            raise ValueError("bad encrypted frame size")
        if frame[:8] != self.key_id:
            raise ValueError("frame for another auth key")
        msg_key = frame[8:24]
        aes_key, iv = kdf_v2(self.key, msg_key, outgoing=False)
        plain = ige_decrypt(frame[24:], aes_key, iv)
        if sha256(self.key[96:128], plain)[8:24] != msg_key:
            raise ValueError("msg_key mismatch")
        salt, sid, msg_id, seq, n = struct.unpack("<qqqii", plain[:32])
        if sid != self.session_id:
            raise ValueError("frame for another session")
        if n < 0 or 32 + n > len(plain) or len(plain) - 32 - n < 12 or len(plain) - 32 - n > 1024:
            raise ValueError("bad message length or padding")
        return msg_id, seq, plain[32:32 + n]

    async def _send(self, body: bytes, content: bool) -> int:
        mid = self.ids.next()
        await self.t.send(self.encrypt(mid, self._next_seq(content), body))
        return mid

    async def invoke(self, request: TLObject, timeout: float = 30.0) -> Any:
        if self._closed:
            raise self._closed
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        p = _Pending(request, request.write(), fut)
        await self._transmit(p)
        try:
            return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            if p.msg_id in self._pending:
                del self._pending[p.msg_id]
            raise

    async def _transmit(self, p: _Pending) -> None:
        p.msg_id = self.ids.next()
        self._pending[p.msg_id] = p
        try:
            await self.t.send(self.encrypt(p.msg_id, self._next_seq(True), p.body))
        except ConnectionLost as e:
            self._fail(e)
            raise

    async def _resend(self, old_id: int) -> None:
        p = self._pending.pop(old_id, None)
        if p and not p.fut.done():
            await self._transmit(p)

    async def ping(self) -> float:
        t0 = time.monotonic()
        await self.invoke(functions.Ping(ping_id=struct.unpack("<q", os.urandom(8))[0]))
        return time.monotonic() - t0

    # ---- receiving ----

    async def _read_loop(self) -> None:
        try:
            while True:
                frame = await self.t.recv()
                try:
                    msg_id, seq, body = self.decrypt(frame)
                except ValueError:
                    continue  # damaged or foreign frame: drop it, never act on it
                await self._handle(msg_id, seq, body)
                await self._flush_acks()
        except asyncio.CancelledError:
            raise
        except BaseException as e:  # noqa: BLE001 - every failure ends the session
            self._fail(e if isinstance(e, ConnectionLost) else ConnectionLost(str(e)))

    async def _flush_acks(self) -> None:
        if self._acks and not self._closed:
            ids, self._acks = self._acks, []
            await self._send(types.MsgsAck(msg_ids=ids).write(), content=False)

    async def _handle(self, msg_id: int, seq: int, body: bytes) -> None:
        if seq & 1:
            self._acks.append(msg_id)
        cid = struct.unpack("<I", body[:4])[0]
        if cid == MSG_CONTAINER:
            r = Reader(body[4:])
            for _ in range(r.int()):
                mid, mseq, n = r.long(), r.int(), r.int()
                await self._handle(mid, mseq, r.take(n))
            return
        if cid == RPC_RESULT:
            await self._rpc_result(Reader(body[4:]))
            return
        if cid == GZIP_ID:
            await self._handle(msg_id, 0, __import__("gzip").decompress(Reader(body[4:]).bytes()))
            return
        try:
            obj = read_object(Reader(body))
        except ValueError:
            return  # a constructor this schema does not know
        await self._dispatch(msg_id, obj)

    async def _rpc_result(self, r: Reader) -> None:
        req_id = r.long()
        rest = r.take(r.left())
        p = self._pending.pop(req_id, None)
        if p is None or p.fut.done():
            return
        if struct.unpack("<I", rest[:4])[0] == RPC_ERROR:
            rr = Reader(rest[4:])
            p.fut.set_exception(rpc_error(rr.int(), rr.string()))
            return
        try:
            p.fut.set_result(decode_result(rest, p.request._ctor.type))
        except Exception as e:  # noqa: BLE001
            p.fut.set_exception(e)

    async def _dispatch(self, msg_id: int, o: Any) -> None:
        if isinstance(o, types.Pong):
            p = self._pending.pop(o.msg_id, None)
            if p and not p.fut.done():
                p.fut.set_result(o)
        elif isinstance(o, types.BadServerSalt):
            self.salt = o.new_server_salt
            await self._resend(o.bad_msg_id)
        elif isinstance(o, types.BadMsgNotification):
            if o.error_code in (16, 17):  # clock skew: adopt the server's time, then retry
                self.ids.sync_from_msg_id(msg_id)
                await self._resend(o.bad_msg_id)
            elif o.error_code in (32, 33):
                self._seq += 64
                await self._resend(o.bad_msg_id)
            else:
                p = self._pending.pop(o.bad_msg_id, None)
                if p and not p.fut.done():
                    p.fut.set_exception(rpc_error(500, f"BAD_MSG_NOTIFICATION_{o.error_code}"))
        elif isinstance(o, types.NewSessionCreated):
            self.salt = o.server_salt
            if self.on_update:
                await self.on_update(o)
        elif isinstance(o, (types.MsgsAck, types.MsgDetailedInfo, types.MsgNewDetailedInfo)):
            return
        elif self.on_update:
            await self.on_update(o)
