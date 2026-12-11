"""Client methods for secret chats, mixed into :class:`pygram.Client`."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Dict, Optional, Union

from ..errors import PygramError
from ..raw import functions, types as raw
from .chat import Chat, DuplicateError, GapError, State, AbortError
from .crypt import BadMessageError
from .dh import BadDHError
from .wire import Action, UnsupportedError

STORE_KEY = "secret_chats"


@dataclass
class SecretMessage:
    """A message that arrived in a secret chat."""

    chat_id: int
    random_id: int
    date: int
    text: str = ""
    ttl: int = 0
    silent: bool = False
    has_media: bool = False
    reply_to_id: int = 0
    service: Optional[Action] = None


@dataclass
class SecretChatEvent:
    """A secret chat changed state: ``requested``, ``ready`` or ``discarded``."""

    chat_id: int
    kind: str
    user_id: int = 0


def _rand_i32() -> int:
    return int.from_bytes(os.urandom(4), "little", signed=True)


class SecretChats:
    """Start, accept, use and discard secret chats."""

    auto_accept_secret_chats = False

    def _secret_init(self) -> None:
        self._secret: Dict[int, Chat] = {}
        self._secret_loaded = False
        self._dh_config = None  # (p, g, version)

    # ---- storage ----

    def _secret_load(self) -> None:
        if self._secret_loaded:
            return
        self._secret_loaded = True
        raw_json = self.storage.get(STORE_KEY)
        if raw_json:
            for cid, snap in json.loads(raw_json).items():
                self._secret[int(cid)] = Chat.restore(snap)

    def _secret_save(self) -> None:
        self.storage.set(STORE_KEY, json.dumps({str(i): c.snapshot() for i, c in self._secret.items()}))

    def get_secret_chat(self, chat_id: int) -> Chat:
        """Return the local state of a secret chat."""
        self._secret_load()
        try:
            return self._secret[chat_id]
        except KeyError:
            raise PygramError(f"no secret chat {chat_id}") from None

    def get_secret_chats(self) -> list:
        """All known secret chats that are not discarded."""
        self._secret_load()
        return [c for c in self._secret.values() if c.state != State.DISCARDED]

    async def _get_dh_config(self):
        if self._dh_config is None:
            r = await self.invoke(functions.messages.GetDhConfig(version=0, random_length=0))
            if not isinstance(r, raw.messages.DhConfig):
                raise PygramError("server sent no dh config")
            self._dh_config = (bytes(r.p), r.g, r.version)
        return self._dh_config

    def _input_chat(self, c: Chat):
        return raw.InputEncryptedChat(chat_id=c.id, access_hash=c.access_hash)

    # ---- the public methods ----

    async def start_secret_chat(self, user: Union[int, str]) -> Chat:
        """Ask a user for a secret chat; it becomes ready when they accept."""
        self._secret_load()
        peer = await self.resolve_peer(user)
        if not isinstance(peer, raw.InputPeerUser):
            raise PygramError("secret chats are one to one; pass a user")
        p, g, _ = await self._get_dh_config()
        chat, ga = Chat.new_request(p, g, peer.user_id)
        r = await self.invoke(functions.messages.RequestEncryption(
            user_id=raw.InputUser(user_id=peer.user_id, access_hash=peer.access_hash),
            random_id=_rand_i32(), g_a=ga))
        if not isinstance(r, raw.EncryptedChatWaiting):
            raise PygramError("the server did not start the secret chat")
        chat.id, chat.access_hash = r.id, r.access_hash
        self._secret[chat.id] = chat
        self._secret_save()
        return chat

    async def accept_secret_chat(self, chat_id: int) -> Chat:
        """Accept a request made by another user."""
        c = self.get_secret_chat(chat_id)
        p, g, _ = await self._get_dh_config()
        gb, fp = c.accept(p, g)
        await self.invoke(functions.messages.AcceptEncryption(
            peer=self._input_chat(c), g_b=gb, key_fingerprint=fp))
        self._secret_save()
        return c

    async def discard_secret_chat(self, chat_id: int, delete_history: bool = False) -> None:
        """Close a secret chat on both sides."""
        c = self.get_secret_chat(chat_id)
        await self.invoke(functions.messages.DiscardEncryption(chat_id=c.id, delete_history=delete_history or None))
        c.discard()
        self._secret_save()

    async def send_secret_message(self, chat_id: int, text: str, *, ttl: int = 0,
                                  reply_to_message_id: int = 0, silent: bool = False) -> int:
        """Send text into a ready secret chat; returns its random id."""
        c = self.get_secret_chat(chat_id)
        payload, rid = c.seal_text(text, ttl, reply_to_message_id, silent)
        await self.invoke(functions.messages.SendEncrypted(
            peer=self._input_chat(c), random_id=rid, data=payload, silent=silent or None))
        self._secret_save()
        return rid

    async def send_secret_action(self, chat_id: int, action: Action) -> int:
        """Send a service message (typing, read receipts, ttl, resend, ...)."""
        c = self.get_secret_chat(chat_id)
        payload, rid = c.seal_service(action)
        await self.invoke(functions.messages.SendEncryptedService(
            peer=self._input_chat(c), random_id=rid, data=payload))
        self._secret_save()
        return rid

    async def send_secret_typing(self, chat_id: int, typing: bool = True) -> None:
        await self.send_secret_action(chat_id, Action("typing", typing=typing))

    async def mark_secret_read(self, chat_id: int, random_ids) -> None:
        await self.send_secret_action(chat_id, Action("read", ids=list(random_ids)))

    # ---- update handling, called from Client._dispatch ----

    async def _secret_update(self, obj) -> None:
        """Turn encryption updates into state changes and SecretMessage events."""
        if isinstance(obj, raw.UpdateEncryption):
            await self._on_encryption(obj.chat)
        elif isinstance(obj, raw.UpdateNewEncryptedMessage):
            await self._on_encrypted_message(obj.message)

    async def _on_encryption(self, tl) -> None:
        self._secret_load()
        if isinstance(tl, raw.EncryptedChatRequested):
            p, g, _ = await self._get_dh_config()
            try:
                c = Chat.new_incoming(tl.id, tl.access_hash, tl.admin_id, p, g, bytes(tl.g_a))
            except BadDHError:
                await self.invoke(functions.messages.DiscardEncryption(chat_id=tl.id))
                return
            self._secret[tl.id] = c
            self._secret_save()
            await self._dispatch(SecretChatEvent(tl.id, "requested", tl.admin_id))
            if self.auto_accept_secret_chats:
                await self.accept_secret_chat(tl.id)
                await self._dispatch(SecretChatEvent(tl.id, "ready", tl.admin_id))
        elif isinstance(tl, raw.EncryptedChat):
            c = self._secret.get(tl.id)
            if c is None or c.state != State.WAITING:
                return
            p, _, _ = await self._get_dh_config()
            try:
                c.confirm(tl.id, tl.access_hash, p, bytes(tl.g_a_or_b), tl.key_fingerprint)
            except (BadDHError, BadMessageError):
                await self.invoke(functions.messages.DiscardEncryption(chat_id=tl.id))
                self._secret_save()
                await self._dispatch(SecretChatEvent(tl.id, "discarded", c.user_id))
                return
            self._secret_save()
            await self._dispatch(SecretChatEvent(tl.id, "ready", c.user_id))
        elif isinstance(tl, raw.EncryptedChatDiscarded):
            c = self._secret.get(tl.id)
            if c is not None and c.state != State.DISCARDED:
                c.discard()
                self._secret_save()
                await self._dispatch(SecretChatEvent(tl.id, "discarded", c.user_id))

    async def _on_encrypted_message(self, m) -> None:
        self._secret_load()
        c = self._secret.get(m.chat_id)
        if c is None or c.state != State.READY:
            return
        try:
            d = c.open(bytes(m.bytes))
        except DuplicateError:
            return
        except GapError as e:
            await self.send_secret_action(c.id, Action("resend", start_seq=e.start, end_seq=e.end))
            return
        except AbortError:
            await self.discard_secret_chat(c.id)
            await self._dispatch(SecretChatEvent(c.id, "discarded", c.user_id))
            return
        except (BadMessageError, UnsupportedError, ValueError):
            return
        self._secret_save()
        await self._dispatch(SecretMessage(
            chat_id=c.id, random_id=d.random_id, date=m.date, text=d.text, ttl=d.ttl,
            silent=d.silent, has_media=d.has_media, reply_to_id=d.reply_to_id, service=d.service))
