"""TCP transport with MTProto's "intermediate" framing, optionally through a proxy."""
from __future__ import annotations

import asyncio
import struct
from typing import Optional

from ..errors import ConnectionLost, TransportError

INIT = b"\xee\xee\xee\xee"


class Transport:
    """A framed connection. Every packet is a 4 byte little-endian length and the payload."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self._r = reader
        self._w = writer
        self._lock = asyncio.Lock()

    @classmethod
    async def connect(cls, host: str, port: int, timeout: float = 10.0, proxy=None) -> "Transport":
        try:
            if proxy is not None:
                r, w = await proxy.open(host, port, timeout)
            else:
                r, w = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
        except (OSError, asyncio.TimeoutError) as e:
            raise ConnectionLost(f"cannot connect to {host}:{port}: {e}") from e
        w.write(INIT)
        await w.drain()
        return cls(r, w)

    async def send(self, payload: bytes) -> None:
        async with self._lock:
            try:
                self._w.write(struct.pack("<I", len(payload)) + payload)
                await self._w.drain()
            except (OSError, ConnectionError) as e:
                raise ConnectionLost(str(e)) from e

    async def recv(self) -> bytes:
        try:
            head = await self._r.readexactly(4)
            n = struct.unpack("<I", head)[0]
            if n == 4:  # a bare error code, e.g. -404 for an unknown auth key
                code = struct.unpack("<i", await self._r.readexactly(4))[0]
                raise TransportError(code)
            if n > 16 * 1024 * 1024:
                raise ConnectionLost(f"absurd frame length {n}")
            return await self._r.readexactly(n)
        except (asyncio.IncompleteReadError, OSError, ConnectionError) as e:
            raise ConnectionLost("connection closed") from e

    async def close(self) -> None:
        try:
            self._w.close()
            await self._w.wait_closed()
        except Exception:
            pass
