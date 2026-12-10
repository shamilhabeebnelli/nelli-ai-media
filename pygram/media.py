"""Media upload and download on top of the raw ``upload`` methods.

Uploads split the file into 512 KB parts (``upload.saveFilePart``, or
``upload.saveBigFilePart`` past :data:`BIG_FILE_MIN`) and return the
``InputFile`` to attach to an ``InputMedia``. Downloads loop
``upload.getFile`` until a short chunk ends the file.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import os
from typing import Optional, Union

from .errors import PygramError
from .raw import functions, types as raw

PART = 512 * 1024  # the largest part size upload.saveFilePart accepts
BIG_FILE_MIN = 10 * 1024 * 1024  # past this, upload.saveBigFilePart is required

Source = Union[str, os.PathLike, bytes, bytearray]


MAX_PARTS = 4000  # Telegram's cap: 4000 parts of 512 KB, about 1.95 GiB (2000 MiB)
MAX_UPLOAD = MAX_PARTS * PART


def _open_source(source: Source, file_name: Optional[str]):
    """Return (reader, size, name). Paths are streamed from disk, never loaded whole."""
    if isinstance(source, (str, os.PathLike)):
        return open(source, "rb"), os.path.getsize(source), (file_name or os.path.basename(source))
    data = bytes(source)
    return io.BytesIO(data), len(data), (file_name or "file")


def read_source(source: Source, file_name: Optional[str]):
    fh, _size, name = _open_source(source, file_name)
    with fh:
        return fh.read(), name


async def upload_file(client, source: Source, file_name: Optional[str] = None, *,
                      progress=None, workers: int = 4):
    """Upload ``source`` (a path or bytes) and return its ``InputFile``.

    Paths are read in 512 KB parts, so memory stays flat for multi-GB files. ``progress`` is an
    optional ``callable(sent_bytes, total_bytes)`` (sync or async). Up to ``workers`` parts are
    in flight at once. The ceiling is :data:`MAX_UPLOAD` (4000 parts).
    """
    fh, size, name = _open_source(source, file_name)
    with fh:
        total = max(1, -(-size // PART))
        if total > MAX_PARTS:
            raise PygramError(f"{name!r} is {size} bytes; Telegram accepts at most {MAX_UPLOAD} per file")
        file_id = int.from_bytes(os.urandom(8), "little", signed=True)
        big = size > BIG_FILE_MIN
        md5 = hashlib.md5()
        sent = 0
        queue: "asyncio.Queue" = asyncio.Queue(maxsize=max(1, workers) * 2)
        failure: list = []

        async def worker():
            nonlocal sent
            while True:
                item = await queue.get()
                if item is None:
                    return
                i, chunk = item
                if failure:
                    continue
                try:
                    if big:
                        ok = await client.invoke(functions.upload.SaveBigFilePart(
                            file_id=file_id, file_part=i, file_total_parts=total, bytes=chunk))
                    else:
                        ok = await client.invoke(functions.upload.SaveFilePart(
                            file_id=file_id, file_part=i, bytes=chunk))
                    if not ok:
                        raise PygramError(f"the server refused part {i} of {name!r}")
                    sent += len(chunk)
                    if progress is not None:
                        r = progress(min(sent, size), size)
                        if asyncio.iscoroutine(r):
                            await r
                except Exception as exc:  # noqa: BLE001
                    failure.append(exc)

        tasks = [asyncio.ensure_future(worker()) for _ in range(max(1, workers))]
        try:
            i = 0
            while True:
                chunk = fh.read(PART)
                if not chunk and i > 0:
                    break
                if not big:
                    md5.update(chunk)
                await queue.put((i, chunk))
                i += 1
                if not chunk or failure:
                    break
            for _ in tasks:
                await queue.put(None)
            await asyncio.gather(*tasks)
        finally:
            for t in tasks:
                t.cancel()
        if failure:
            raise failure[0]
    if big:
        return raw.InputFileBig(id=file_id, parts=total, name=name)
    return raw.InputFile(id=file_id, parts=total, name=name, md5_checksum=md5.hexdigest())


async def download_file(client, location, out: Optional[Union[str, os.PathLike]] = None,
                        limit: int = PART) -> bytes:
    """Download the file at ``location``; write it to ``out`` when given and return the bytes."""
    chunks = []
    offset = 0
    while True:
        f = await client.invoke(functions.upload.GetFile(location=location, offset=offset, limit=limit))
        if isinstance(f, raw.upload.FileCdnRedirect):
            return await client.download_cdn_file(f, out=out)
        chunks.append(f.bytes)
        offset += len(f.bytes)
        if len(f.bytes) < limit:
            break
    data = b"".join(chunks)
    if out is not None:
        with open(out, "wb") as fh:
            fh.write(data)
    return data


async def upload_stream(client, chunks, size: int, file_name: str, *, progress=None, workers: int = 4):
    """Upload from an async iterator of byte chunks without touching disk.

    ``size`` is the exact byte count (for example the Content-Length of a download), since
    Telegram needs the part count up front. Chunks of any size are re-cut into 512 KB parts, so
    memory stays at about ``workers * 2`` parts. Returns the ``InputFile`` like :func:`upload_file`.
    """
    total = max(1, -(-size // PART))
    if total > MAX_PARTS:
        raise PygramError(f"{file_name!r} is {size} bytes; Telegram accepts at most {MAX_UPLOAD} per file")
    file_id = int.from_bytes(os.urandom(8), "little", signed=True)
    big = size > BIG_FILE_MIN
    md5 = hashlib.md5()
    queue: "asyncio.Queue" = asyncio.Queue(maxsize=max(1, workers) * 2)
    failure: list = []
    sent = 0

    async def worker():
        nonlocal sent
        while True:
            item = await queue.get()
            if item is None:
                return
            i, part = item
            if failure:
                continue
            try:
                if big:
                    ok = await client.invoke(functions.upload.SaveBigFilePart(
                        file_id=file_id, file_part=i, file_total_parts=total, bytes=part))
                else:
                    ok = await client.invoke(functions.upload.SaveFilePart(file_id=file_id, file_part=i, bytes=part))
                if not ok:
                    raise PygramError(f"the server refused part {i} of {file_name!r}")
                sent += len(part)
                if progress is not None:
                    r = progress(min(sent, size), size)
                    if asyncio.iscoroutine(r):
                        await r
            except Exception as exc:  # noqa: BLE001
                failure.append(exc)

    tasks = [asyncio.ensure_future(worker()) for _ in range(max(1, workers))]
    try:
        buf = bytearray()
        i = 0
        got = 0
        async for piece in chunks:
            got += len(piece)
            if got > size:
                raise PygramError(f"stream for {file_name!r} is longer than the declared {size} bytes")
            buf += piece
            while len(buf) >= PART:
                part = bytes(buf[:PART])
                del buf[:PART]
                if not big:
                    md5.update(part)
                await queue.put((i, part))
                i += 1
            if failure:
                break
        if not failure:
            if buf or i == 0:
                part = bytes(buf)
                if not big:
                    md5.update(part)
                await queue.put((i, part))
                i += 1
            if got != size or i != total:
                raise PygramError(f"stream for {file_name!r} ended at {got} of {size} bytes")
        for _ in tasks:
            await queue.put(None)
        await asyncio.gather(*tasks)
    finally:
        for t in tasks:
            t.cancel()
    if failure:
        raise failure[0]
    if big:
        return raw.InputFileBig(id=file_id, parts=total, name=file_name)
    return raw.InputFile(id=file_id, parts=total, name=file_name, md5_checksum=md5.hexdigest())
