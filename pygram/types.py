"""High-level, pyrogram-style types built on top of the raw TL layer.

Every type is a plain Python object with snake_case attributes, a ``from_raw``
constructor that folds the raw TL constructors into one friendly shape, and a
``to_dict`` for inspection. Nothing here talks to the network; the client
methods in :mod:`pygram.methods` build these from server replies.
"""
from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from .raw import types as raw


class Object:
    """Base of every high-level type."""

    _attrs: tuple = ()

    def to_dict(self) -> Dict[str, Any]:
        def conv(v):
            if isinstance(v, Object):
                return v.to_dict()
            if isinstance(v, list):
                return [conv(x) for x in v]
            return v
        return {k: conv(getattr(self, k)) for k in self._attrs}

    def __repr__(self) -> str:
        parts = ", ".join(f"{k}={getattr(self, k)!r}" for k in self._attrs if getattr(self, k) is not None)
        return f"{type(self).__name__}({parts})"

    def __eq__(self, other: object) -> bool:
        return type(self) is type(other) and self.to_dict() == other.to_dict()  # type: ignore[attr-defined]

    def __init__(self, **kw: Any):
        for k in self._attrs:
            setattr(self, k, kw.get(k))


class User(Object):
    _attrs = ("id", "first_name", "last_name", "username", "phone_number", "is_bot", "is_premium", "status")

    @classmethod
    def from_raw(cls, u) -> "User":
        return cls(id=u.id, first_name=u.first_name, last_name=u.last_name, username=u.username,
                   phone_number=u.phone, is_bot=bool(u.bot), is_premium=bool(getattr(u, "premium", False)),
                   status=type(u.status).__name__ if u.status else None)


class Chat(Object):
    _attrs = ("id", "type", "title", "first_name", "last_name", "username", "members_count")

    @classmethod
    def from_raw(cls, c) -> "Chat":
        if isinstance(c, raw.User):
            return cls(id=c.id, type="bot" if c.bot else "private", first_name=c.first_name,
                       last_name=c.last_name, username=c.username)
        if isinstance(c, raw.Channel):
            kind = "supergroup" if c.megagroup else ("channel" if c.broadcast else "group")
            return cls(id=-1000000000000 - c.id, type=kind, title=c.title, username=c.username,
                       members_count=c.participants_count)
        # types.Chat / ChatForbidden
        return cls(id=-c.id, type="group", title=c.title, members_count=getattr(c, "participants_count", None))

    @classmethod
    def from_peer(cls, peer, users=(), chats=()) -> "Chat":
        uid = cid = None
        if isinstance(peer, raw.PeerUser):
            uid = peer.user_id
        elif isinstance(peer, raw.PeerChat):
            cid = peer.chat_id
            return cls(id=-cid, type="group")
        elif isinstance(peer, raw.PeerChannel):
            cid = peer.channel_id
            return cls(id=-1000000000000 - cid, type="supergroup")
        for u in users:
            if uid is not None and u.id == uid:
                return cls.from_raw(u)
        for c in chats:
            if cid is not None and c.id == cid:
                return cls.from_raw(c)
        return cls(id=uid if uid is not None else -cid, type="private" if uid is not None else "group")


class MessageEntity(Object):
    _attrs = ("type", "offset", "length", "url", "user", "language")

    @classmethod
    def from_raw(cls, e) -> "MessageEntity":
        name = type(e).__name__
        kind = name[len("MessageEntity"):].lower() if name.startswith("MessageEntity") else name.lower()
        uid = getattr(e, "user_id", None)
        return cls(type={"texturl": "text_link", "mentionname": "text_mention", "pre": "pre_code"}.get(kind, kind),
                   offset=e.offset, length=e.length, url=getattr(e, "url", None),
                   user=uid, language=getattr(e, "language", None))


class PhotoSize(Object):
    _attrs = ("type", "width", "height", "size")

    @classmethod
    def from_raw(cls, s) -> "PhotoSize":
        return cls(type=s.type, width=getattr(s, "w", 0), height=getattr(s, "h", 0),
                   size=max(getattr(s, "sizes", [getattr(s, "size", 0)])))


class Photo(Object):
    _attrs = ("file_id", "width", "height", "file_size", "date", "sizes",
              "access_hash", "dc_id", "file_reference", "thumb")

    @classmethod
    def from_raw(cls, p) -> "Photo":
        sizes = [PhotoSize.from_raw(s) for s in p.sizes if hasattr(s, "type") or hasattr(s, "sizes")]
        big = max(sizes, key=lambda s: s.size, default=None)
        return cls(file_id=str(p.id), width=big.width if big else 0, height=big.height if big else 0,
                   file_size=big.size if big else 0, date=p.date, sizes=sizes,
                   access_hash=p.access_hash, dc_id=p.dc_id, file_reference=p.file_reference,
                   thumb=big.type if big else "")


class Document(Object):
    _attrs = ("file_id", "file_name", "mime_type", "file_size", "date", "thumbs",
              "access_hash", "dc_id", "file_reference")

    @classmethod
    def from_raw(cls, d) -> "Document":
        name = next((a.file_name for a in d.attributes if isinstance(a, raw.DocumentAttributeFilename)), None)
        thumbs = [PhotoSize.from_raw(s) for s in (d.thumbs or []) if hasattr(s, "type") or hasattr(s, "sizes")]
        return cls(file_id=str(d.id), file_name=name, mime_type=d.mime_type, file_size=d.size,
                   date=d.date, thumbs=thumbs, access_hash=d.access_hash, dc_id=d.dc_id,
                   file_reference=d.file_reference)


class Video(Object):
    _attrs = ("file_id", "width", "height", "duration", "file_name", "mime_type", "file_size", "thumbs",
              "access_hash", "dc_id", "file_reference")

    @classmethod
    def from_raw(cls, d) -> "Video":
        attr = next((a for a in d.attributes if isinstance(a, raw.DocumentAttributeVideo)), None)
        name = next((a.file_name for a in d.attributes if isinstance(a, raw.DocumentAttributeFilename)), None)
        thumbs = [PhotoSize.from_raw(s) for s in (d.thumbs or []) if hasattr(s, "type") or hasattr(s, "sizes")]
        return cls(file_id=str(d.id), width=attr.w if attr else 0, height=attr.h if attr else 0,
                   duration=attr.duration if attr else 0, file_name=name, mime_type=d.mime_type,
                   file_size=d.size, thumbs=thumbs, access_hash=d.access_hash, dc_id=d.dc_id,
                   file_reference=d.file_reference)


class Audio(Object):
    _attrs = ("file_id", "duration", "performer", "title", "file_name", "mime_type", "file_size",
              "access_hash", "dc_id", "file_reference")

    @classmethod
    def from_raw(cls, d) -> "Audio":
        attr = next((a for a in d.attributes if isinstance(a, raw.DocumentAttributeAudio)), None)
        name = next((a.file_name for a in d.attributes if isinstance(a, raw.DocumentAttributeFilename)), None)
        return cls(file_id=str(d.id), duration=attr.duration if attr else 0,
                   performer=getattr(attr, "performer", None), title=getattr(attr, "title", None),
                   file_name=name, mime_type=d.mime_type, file_size=d.size, access_hash=d.access_hash,
                   dc_id=d.dc_id, file_reference=d.file_reference)


class Voice(Object):
    _attrs = ("file_id", "duration", "mime_type", "file_size", "access_hash", "dc_id", "file_reference")

    @classmethod
    def from_raw(cls, d) -> "Voice":
        attr = next((a for a in d.attributes if isinstance(a, raw.DocumentAttributeAudio)), None)
        return cls(file_id=str(d.id), duration=attr.duration if attr else 0,
                   mime_type=d.mime_type, file_size=d.size, access_hash=d.access_hash, dc_id=d.dc_id,
                   file_reference=d.file_reference)


class Location(Object):
    _attrs = ("latitude", "longitude")

    @classmethod
    def from_raw(cls, g) -> "Location":
        return cls(latitude=g.lat, longitude=g.long)


class Contact(Object):
    _attrs = ("phone_number", "first_name", "last_name", "user_id")

    @classmethod
    def from_raw(cls, c) -> "Contact":
        return cls(phone_number=c.phone_number, first_name=c.first_name, last_name=c.last_name, user_id=c.user_id)


class InlineKeyboardButton(Object):
    _attrs = ("text", "url", "callback_data", "switch_inline_query")

    @classmethod
    def from_raw(cls, b) -> "InlineKeyboardButton":
        return cls(text=b.text, url=getattr(b, "url", None),
                   callback_data=b.data.decode(errors="replace") if getattr(b, "data", None) else None,
                   switch_inline_query=getattr(b, "query", None))


class InlineKeyboardMarkup(Object):
    _attrs = ("inline_keyboard",)

    def __init__(self, inline_keyboard: Optional[List[List[InlineKeyboardButton]]] = None, **kw: Any):
        super().__init__(inline_keyboard=inline_keyboard or [], **kw)

    @classmethod
    def from_raw(cls, m) -> "InlineKeyboardMarkup":
        rows = [[InlineKeyboardButton.from_raw(b) for b in row.buttons] for row in m.rows]
        return cls(inline_keyboard=rows)

    def to_raw(self):
        rows = []
        for row in self.inline_keyboard:
            buttons = []
            for b in row:
                if b.url:
                    buttons.append(raw.KeyboardButtonUrl(text=b.text, url=b.url))
                elif b.switch_inline_query is not None:
                    buttons.append(raw.KeyboardButtonSwitchInline(text=b.text, query=b.switch_inline_query))
                else:
                    buttons.append(raw.KeyboardButtonCallback(text=b.text, data=(b.callback_data or "").encode()))
            rows.append(raw.KeyboardButtonRow(buttons=buttons))
        return raw.ReplyInlineMarkup(rows=rows)


class CallbackQuery(Object):
    _attrs = ("id", "from_user", "message", "data", "chat_instance")

    @classmethod
    def from_raw(cls, q, users=(), chats=()) -> "CallbackQuery":
        return cls(id=q.query_id, from_user=Chat.from_peer(raw.PeerUser(user_id=q.user_id), users),
                   message=Message.from_raw(q.message, users, chats) if getattr(q, "message", None) else None,
                   data=q.data.decode(errors="replace") if getattr(q, "data", None) else None,
                   chat_instance=str(getattr(q, "chat_instance", "")))


class Message(Object):
    _attrs = ("id", "date", "edit_date", "chat", "from_user", "text", "caption", "entities", "caption_entities",
              "photo", "document", "video", "audio", "voice", "location", "contact", "reply_markup",
              "reply_to_message_id", "via_bot", "service")

    @classmethod
    def from_raw(cls, m, users=(), chats=()) -> "Message":
        if isinstance(m, raw.MessageService):
            return cls(id=m.id, date=m.date, chat=Chat.from_peer(m.peer_id, users, chats), service=type(m.action).__name__)
        kw: Dict[str, Any] = {}
        media = m.media
        if isinstance(media, raw.MessageMediaPhoto) and isinstance(media.photo, raw.Photo):
            kw["photo"] = Photo.from_raw(media.photo)
            kw["caption"] = m.message or None
            kw["caption_entities"] = [MessageEntity.from_raw(e) for e in (m.entities or [])] or None
        elif isinstance(media, raw.MessageMediaDocument) and isinstance(media.document, raw.Document):
            doc = media.document
            kinds = {type(a).__name__ for a in doc.attributes}
            if "DocumentAttributeVideo" in kinds:
                kw["video"] = Video.from_raw(doc)
            elif any(isinstance(a, raw.DocumentAttributeAudio) and a.voice for a in doc.attributes):
                kw["voice"] = Voice.from_raw(doc)
            elif "DocumentAttributeAudio" in kinds:
                kw["audio"] = Audio.from_raw(doc)
            else:
                kw["document"] = Document.from_raw(doc)
            kw["caption"] = m.message or None
            kw["caption_entities"] = [MessageEntity.from_raw(e) for e in (m.entities or [])] or None
        elif isinstance(media, raw.MessageMediaGeo):
            kw["location"] = Location.from_raw(media.geo)
        elif isinstance(media, raw.MessageMediaContact):
            kw["contact"] = Contact.from_raw(media)
        else:
            kw["text"] = m.message or None
            kw["entities"] = [MessageEntity.from_raw(e) for e in (m.entities or [])] or None
        from_user = None
        if m.from_id is not None:
            from_user = Chat.from_peer(m.from_id, users, chats)
        return cls(id=m.id, date=m.date, edit_date=m.edit_date, chat=Chat.from_peer(m.peer_id, users, chats),
                   from_user=from_user, reply_markup=InlineKeyboardMarkup.from_raw(m.reply_markup)
                   if isinstance(m.reply_markup, raw.ReplyInlineMarkup) else None,
                   reply_to_message_id=m.reply_to.reply_to_msg_id if m.reply_to else None,
                   via_bot=Chat.from_peer(raw.PeerUser(user_id=m.via_bot_id), users) if m.via_bot_id else None,
                   **kw)


class Update(Object):
    _attrs = ("message", "edited_message", "callback_query")

    @classmethod
    def from_raw(cls, u, users=(), chats=()) -> Optional["Update"]:
        if isinstance(u, (raw.UpdateNewMessage, raw.UpdateNewChannelMessage)):
            return cls(message=Message.from_raw(u.message, users, chats))
        if isinstance(u, (raw.UpdateEditMessage, raw.UpdateEditChannelMessage)):
            return cls(edited_message=Message.from_raw(u.message, users, chats))
        if isinstance(u, raw.UpdateBotCallbackQuery):
            return cls(callback_query=CallbackQuery.from_raw(u, users, chats))
        if isinstance(u, raw.UpdateShortMessage):
            return cls(message=Message(id=u.id, date=u.date, text=u.message or None,
                                       chat=Chat(id=u.user_id, type="private"),
                                       from_user=Chat(id=u.user_id, type="private")))
        if isinstance(u, (raw.Updates, raw.UpdatesCombined)):
            for x in u.updates:
                out = cls.from_raw(x, u.users, u.chats)
                if out:
                    return out
        return None
