"""CDN downloads: file tokens, chunked reads and the AES-CTR decryption on top.

When a file lives on a CDN, ``upload.getFile`` answers with
``upload.fileCdnRedirect`` instead of the bytes: a data center id, a file
token, and a key and iv. The file is then read from that CDN data center with
``upload.getCdnFile``, which needs the token, and every chunk is encrypted with
AES-256-CTR where the counter starts at the chunk's offset in the file. When
the token expires the CDN answers ``upload.cdnFileReuploadNeeded`` with a
request token, and the client has to ask the main data center for a fresh file
token with ``upload.reuploadCdnFile``.
"""
from __future__ import annotations

import os
from typing import Optional, Union

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from .errors import PygramError
from .raw import functions, types as raw

PART = 512 * 1024  # the largest chunk upload.getCdnFile returns in one answer


def ctr_decrypt(data: bytes, key: bytes, iv: bytes, offset: int) -> bytes:
    """Decrypt a CDN chunk: AES-256-CTR with the counter advanced by ``offset``.

    The keystream is positioned by the offset in the *file*, not in the chunk,
    so a chunk read at 1 MiB decrypts differently from the same bytes at 0.
    """
    if len(key) != 32:
        raise ValueError("the CDN key is 32 bytes")
    if len(iv) != 16:
        raise ValueError("the CDN iv is 16 bytes")
    if offset < 0:
        raise ValueError("offset cannot be negative")
    block, skip = divmod(offset, 16)
    counter = (int.from_bytes(iv, "big") + block) % (1 << 128)
    decryptor = Cipher(algorithms.AES(key), modes.CTR(counter.to_bytes(16, "big"))).decryptor()
    stream = decryptor.update(b"\x00" * (skip + len(data)))
    return bytes(a ^ b for a, b in zip(data, stream[skip:]))


class CdnDownloader:
    """Read one file from a CDN data center.

    ``invoke`` is any coroutine function that sends raw requests to a client
    already connected to the CDN data center, so this class works the same
    whether the caller uses :class:`pygram.Client` or a bare session.
    """

    def __init__(self, invoke, redirect, limit: int = PART):
        self.invoke = invoke
        self.dc_id = redirect.dc_id
        self.token = redirect.file_token
        self.key = redirect.encryption_key
        self.iv = redirect.encryption_iv
        self.limit = limit
        self.reuploads = 0

    async def _reupload(self, request_token: bytes) -> None:
        """Ask the main data center for a fresh token and carry on."""
        self.reuploads += 1
        result = await self.invoke(functions.upload.ReuploadCdnFile(
            file_token=self.token, request_token=request_token))
        # result is a vector of file hashes; the fresh token arrives in the
        # next getCdnFile reply, so nothing else to do here.
        return result

    async def read(self, out=None) -> bytes:
        chunks = []
        offset = 0
        while True:
            answer = await self.invoke(functions.upload.GetCdnFile(
                file_token=self.token, offset=offset, limit=self.limit))
            if isinstance(answer, raw.upload.CdnFileReuploadNeeded):
                await self._reupload(answer.request_token)
                continue  # same offset, the token has been refreshed
            if not isinstance(answer, raw.upload.CdnFile):
                raise PygramError(f"unexpected CDN answer {type(answer).__name__}")
            plain = ctr_decrypt(answer.bytes, self.key, self.iv, offset)
            chunks.append(plain)
            offset += len(plain)
            if len(answer.bytes) < self.limit:
                break
        data = b"".join(chunks)
        if out is not None:
            with open(out, "wb") as fh:
                fh.write(data)
        return data


async def download_cdn(invoke, redirect, out: Optional[Union[str, os.PathLike]] = None) -> bytes:
    """Download a file from the CDN data center named in ``redirect``."""
    return await CdnDownloader(invoke, redirect).read(out=out)
