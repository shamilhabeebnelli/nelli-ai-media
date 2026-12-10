"""Proxy transports: SOCKS5 and HTTP CONNECT tunnels for the MTProto connection.

A proxy wraps the plain TCP connection, so everything above it (the key
exchange, the encrypted session, secret chats) stays exactly the same.
"""
from __future__ import annotations

import asyncio
import base64
import ipaddress
import struct
from typing import Optional, Tuple, Union
from urllib.parse import unquote, urlsplit

from ..errors import ConnectionLost

DEFAULT_PORTS = {"socks5": 1080, "http": 8080}

# SOCKS5 reply codes, RFC 1928 section 6
REPLIES = {
    1: "general failure",
    2: "connection not allowed",
    3: "network unreachable",
    4: "host unreachable",
    5: "connection refused",
    6: "ttl expired",
    7: "command not supported",
    8: "address type not supported",
}


class Proxy:
    """Base class. Subclasses implement ``_open`` and return a raw stream pair."""

    scheme = ""

    def __init__(self, host: str, port: Optional[int] = None, username: Optional[str] = None,
                 password: Optional[str] = None):
        self.host = host
        self.port = int(port or DEFAULT_PORTS.get(self.scheme, 0))
        self.username = username
        self.password = password

    def __repr__(self) -> str:
        auth = ", auth" if self.username is not None else ""
        return f"{type(self).__name__}({self.host!r}, {self.port}{auth})"

    async def open(self, host: str, port: int, timeout: float = 10.0) -> Tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        """Open a tunnel to host:port and hand back the connected streams."""
        try:
            return await asyncio.wait_for(self._open(host, port), timeout)
        except asyncio.TimeoutError as e:
            raise ConnectionLost(f"proxy {self.host}:{self.port} timed out") from e
        except OSError as e:
            raise ConnectionLost(f"cannot reach proxy {self.host}:{self.port}: {e}") from e

    async def _open(self, host: str, port: int):
        raise NotImplementedError


class Socks5Proxy(Proxy):
    """SOCKS5, no auth or username/password (RFC 1928 and RFC 1929)."""

    scheme = "socks5"

    async def _open(self, host: str, port: int):
        r, w = await asyncio.open_connection(self.host, self.port)
        try:
            methods = [0x00]
            if self.username is not None:
                methods.append(0x02)
            w.write(bytes([5, len(methods), *methods]))
            await w.drain()
            ver, method = await r.readexactly(2)
            if ver != 5:
                raise ConnectionLost(f"socks5: {self.host}:{self.port} is not a SOCKS5 proxy")
            if method == 0xFF:
                raise ConnectionLost(f"socks5: {self.host}:{self.port} refused every auth method")
            if method == 0x02:
                user = (self.username or "").encode()
                pwd = (self.password or "").encode()
                if len(user) > 255 or len(pwd) > 255:
                    raise ConnectionLost("socks5: proxy username or password is too long")
                w.write(bytes([1, len(user)]) + user + bytes([len(pwd)]) + pwd)
                await w.drain()
                _, status = await r.readexactly(2)
                if status != 0:
                    raise ConnectionLost(f"socks5: {self.host}:{self.port} rejected the username or password")
            w.write(b"\x05\x01\x00" + socks_address(host) + struct.pack(">H", port))
            await w.drain()
            ver, rep, _, atyp = await r.readexactly(4)
            if ver != 5:
                raise ConnectionLost("socks5: bad reply from the proxy")
            if rep != 0:
                raise ConnectionLost(f"socks5: {REPLIES.get(rep, 'error ' + str(rep))} ({host}:{port})")
            if atyp == 1:
                await r.readexactly(4)
            elif atyp == 4:
                await r.readexactly(16)
            elif atyp == 3:
                length = (await r.readexactly(1))[0]
                await r.readexactly(length)
            else:
                raise ConnectionLost("socks5: unknown address type in the reply")
            await r.readexactly(2)  # bound port
            return r, w
        except (asyncio.IncompleteReadError, OSError) as e:
            w.close()
            raise ConnectionLost(f"socks5 handshake with {self.host}:{self.port} failed: {e}") from e


class HttpProxy(Proxy):
    """An HTTP proxy, using the CONNECT method with optional basic auth."""

    scheme = "http"

    async def _open(self, host: str, port: int):
        r, w = await asyncio.open_connection(self.host, self.port)
        target = f"{host}:{port}"
        lines = [f"CONNECT {target} HTTP/1.1", f"Host: {target}", "Proxy-Connection: keep-alive"]
        if self.username is not None:
            raw = f"{self.username}:{self.password or ''}".encode()
            lines.append("Proxy-Authorization: Basic " + base64.b64encode(raw).decode())
        w.write(("\r\n".join(lines) + "\r\n\r\n").encode())
        await w.drain()
        try:
            status = await r.readline()
            if not status:
                raise ConnectionLost(f"http proxy {self.host}:{self.port} closed the connection")
            parts = status.split()
            code = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
            while True:  # skip the response headers
                line = await r.readline()
                if line in (b"\r\n", b"\n", b""):
                    break
            if code != 200:
                raise ConnectionLost(f"http proxy {self.host}:{self.port} refused CONNECT to {target} "
                                     f"({code or 'no status'})")
            return r, w
        except (asyncio.IncompleteReadError, OSError) as e:
            w.close()
            raise ConnectionLost(f"http proxy handshake with {self.host}:{self.port} failed: {e}") from e
        except ConnectionLost:
            w.close()
            raise


def socks_address(host: str) -> bytes:
    """The SOCKS5 address block for a host name or IP literal."""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        name = host.encode("idna")
        if len(name) > 255:
            raise ConnectionLost(f"socks5: host name is too long: {host}")
        return b"\x03" + bytes([len(name)]) + name
    return (b"\x01" if ip.version == 4 else b"\x04") + ip.packed


def parse_proxy(value: Union[str, Proxy, Tuple[str, int], None]) -> Optional[Proxy]:
    """Turn ``socks5://user:pass@host:1080`` (or an existing Proxy) into a Proxy.

    A bare ``host:port`` is treated as SOCKS5, which is what most people mean.
    """
    if value is None or value == "":
        return None
    if isinstance(value, Proxy):
        return value
    if isinstance(value, (tuple, list)):
        if len(value) != 2:
            raise ValueError("a proxy tuple must be (host, port)")
        return Socks5Proxy(str(value[0]), int(value[1]))
    text = str(value).strip()
    if "://" not in text:
        text = "socks5://" + text
    parts = urlsplit(text)
    scheme = parts.scheme.lower()
    if scheme in ("socks5", "socks"):
        cls = Socks5Proxy
    elif scheme == "http":
        cls = HttpProxy
    elif scheme == "https":
        raise ValueError("https proxies are not supported yet, use http:// or socks5://")
    else:
        raise ValueError(f"unsupported proxy scheme {scheme!r}")
    if not parts.hostname:
        raise ValueError("the proxy address needs a host")
    return cls(
        parts.hostname,
        parts.port or DEFAULT_PORTS[cls.scheme],
        unquote(parts.username) if parts.username is not None else None,
        unquote(parts.password) if parts.password is not None else None,
    )
