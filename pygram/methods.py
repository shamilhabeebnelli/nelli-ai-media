"""High-level client methods, mixed into :class:`pygram.Client`.

Each method wraps one or two raw TL calls and returns the friendly types from
:mod:`pygram.types`, so callers never touch the raw layer unless they want to.
"""
from __future__ import annotations

import time
from typing import List, Optional, Union

from .media import Source, download_file, upload_file
from .raw import functions, types as raw
from .types import Chat, InlineKeyboardMarkup, Message, Photo, Update, User


def _messages_from_updates(updates) -> List[Message]:
    users = getattr(updates, "users", []) or []
    chats = getattr(updates, "chats", []) or []
    out = []
    for u in getattr(updates, "updates", []) or []:
        if isinstance(u, (raw.UpdateNewMessage, raw.UpdateNewChannelMessage)):
            out.append(Message.from_raw(u.message, users, chats))
    if isinstance(updates, raw.UpdateShortSentMessage):
        out.append(Message(id=updates.id, date=updates.date))
    return out


class Methods:
    """The pyrogram-style method set. ``Client`` inherits this."""

    async def get_me(self) -> User:
        """Return the logged-in account as a :class:`~pygram.types.User`."""
        me = (await self.invoke(functions.users.GetUsers(id=[raw.InputUserSelf()])))[0]
        self.me = me
        return User.from_raw(me)

    async def get_chat(self, chat_id: Union[int, str]) -> Chat:
        """Fetch a chat by id or @username."""
        peer = await self.resolve_peer(chat_id)
        if isinstance(peer, raw.InputPeerUser):
            u = (await self.invoke(functions.users.GetUsers(id=[raw.InputUser(user_id=peer.user_id, access_hash=peer.access_hash)])))[0]
            return Chat.from_raw(u)
        if isinstance(peer, raw.InputPeerChat):
            c = (await self.invoke(functions.messages.GetChats(id=[peer.chat_id]))) .chats[0]
            return Chat.from_raw(c)
        c = (await self.invoke(functions.channels.GetChannels(id=[raw.InputChannel(channel_id=peer.channel_id, access_hash=peer.access_hash)]))).chats[0]
        return Chat.from_raw(c)

    async def send_message(self, chat_id: Union[int, str], text: str, *,
                           reply_to_message_id: Optional[int] = None,
                           reply_markup: Optional[InlineKeyboardMarkup] = None,
                           disable_web_page_preview: bool = False) -> Message:
        """Send a text message; returns the sent :class:`~pygram.types.Message`."""
        peer = await self.resolve_peer(chat_id)
        r = await self.invoke(functions.messages.SendMessage(
            peer=peer, message=text, random_id=int.from_bytes(__import__("os").urandom(8), "little", signed=True),
            reply_to=raw.InputReplyToMessage(reply_to_msg_id=reply_to_message_id) if reply_to_message_id else None,
            reply_markup=reply_markup.to_raw() if reply_markup else None,
            no_webpage=disable_web_page_preview or None))
        msgs = _messages_from_updates(r)
        if msgs:
            return msgs[0]
        return Message(id=getattr(r, "id", 0), date=getattr(r, "date", int(time.time())), text=text,
                       chat=Chat(id=chat_id if isinstance(chat_id, int) else 0, type="private"))

    async def edit_message_text(self, chat_id: Union[int, str], message_id: int, text: str, *,
                                reply_markup: Optional[InlineKeyboardMarkup] = None) -> Message:
        """Edit one of the account's own messages."""
        peer = await self.resolve_peer(chat_id)
        r = await self.invoke(functions.messages.EditMessage(
            peer=peer, id=message_id, message=text,
            reply_markup=reply_markup.to_raw() if reply_markup else None))
        msgs = _messages_from_updates(r)
        if msgs:
            return msgs[0]
        return Message(id=message_id, text=text)

    async def delete_messages(self, chat_id: Union[int, str], message_ids: Union[int, List[int]]) -> int:
        """Delete messages; returns how many were deleted."""
        ids = [message_ids] if isinstance(message_ids, int) else list(message_ids)
        peer = await self.resolve_peer(chat_id)
        if isinstance(peer, raw.InputPeerChannel):
            r = await self.invoke(functions.channels.DeleteMessages(channel=raw.InputChannel(
                channel_id=peer.channel_id, access_hash=peer.access_hash), id=ids))
            pts = getattr(r, "pts", None)
            return pts if isinstance(pts, int) else len(ids)
        r = await self.invoke(functions.messages.DeleteMessages(id=ids, revoke=True))
        return r.pts_count

    async def forward_messages(self, chat_id: Union[int, str], from_chat_id: Union[int, str],
                               message_ids: Union[int, List[int]]) -> List[Message]:
        """Forward messages between chats; returns the new messages."""
        ids = [message_ids] if isinstance(message_ids, int) else list(message_ids)
        to_peer = await self.resolve_peer(chat_id)
        from_peer = await self.resolve_peer(from_chat_id)
        r = await self.invoke(functions.messages.ForwardMessages(
            from_peer=from_peer, to_peer=to_peer, id=ids,
            random_id=[int.from_bytes(__import__("os").urandom(8), "little", signed=True) for _ in ids]))
        return _messages_from_updates(r)

    async def get_history(self, chat_id: Union[int, str], *, limit: int = 100, offset_id: int = 0) -> List[Message]:
        """Read chat history, newest first."""
        peer = await self.resolve_peer(chat_id)
        r = await self.invoke(functions.messages.GetHistory(peer=peer, offset_id=offset_id, offset_date=0,
                                                            add_offset=0, limit=limit, max_id=0, min_id=0, hash=0))
        return [Message.from_raw(m, r.users, r.chats) for m in r.messages]

    async def send_location(self, chat_id: Union[int, str], latitude: float, longitude: float, *,
                            reply_markup: Optional[InlineKeyboardMarkup] = None) -> Message:
        """Send a geo point."""
        peer = await self.resolve_peer(chat_id)
        r = await self.invoke(functions.messages.SendMedia(
            peer=peer, media=raw.InputMediaGeoPoint(geo_point=raw.InputGeoPoint(lat=latitude, long=longitude)),
            message="", random_id=int.from_bytes(__import__("os").urandom(8), "little", signed=True),
            reply_markup=reply_markup.to_raw() if reply_markup else None))
        msgs = _messages_from_updates(r)
        return msgs[0] if msgs else Message(id=0, location=None)

    async def send_contact(self, chat_id: Union[int, str], phone_number: str, first_name: str,
                           last_name: str = "") -> Message:
        """Send a contact card."""
        peer = await self.resolve_peer(chat_id)
        r = await self.invoke(functions.messages.SendMedia(
            peer=peer, media=raw.InputMediaContact(phone_number=phone_number, first_name=first_name,
                                                   last_name=last_name, vcard=""),
            message="", random_id=int.from_bytes(__import__("os").urandom(8), "little", signed=True)))
        msgs = _messages_from_updates(r)
        return msgs[0] if msgs else Message(id=0)

    async def answer_callback_query(self, callback_query_id: int, text: Optional[str] = None, *,
                                    show_alert: bool = False) -> bool:
        """Answer an inline-keyboard callback query."""
        r = await self.invoke(functions.messages.SetBotCallbackAnswer(
            query_id=callback_query_id, message=text, alert=show_alert or None, cache_time=0))
        return bool(r)

    # ---- media ----

    async def _send_media(self, chat_id, media, caption: str = "", *,
                          reply_to_message_id: Optional[int] = None,
                          reply_markup: Optional[InlineKeyboardMarkup] = None) -> Message:
        peer = await self.resolve_peer(chat_id)
        r = await self.invoke(functions.messages.SendMedia(
            peer=peer, media=media, message=caption,
            random_id=int.from_bytes(__import__("os").urandom(8), "little", signed=True),
            reply_to=raw.InputReplyToMessage(reply_to_msg_id=reply_to_message_id) if reply_to_message_id else None,
            reply_markup=reply_markup.to_raw() if reply_markup else None))
        msgs = _messages_from_updates(r)
        if msgs:
            return msgs[0]
        return Message(id=0, date=int(time.time()), caption=caption or None)

    async def send_photo(self, chat_id: Union[int, str], photo: Source, *, caption: str = "",
                         reply_to_message_id: Optional[int] = None,
                         reply_markup: Optional[InlineKeyboardMarkup] = None) -> Message:
        """Send a photo from a path or bytes."""
        file = await upload_file(self, photo)
        return await self._send_media(chat_id, raw.InputMediaUploadedPhoto(file=file), caption,
                                      reply_to_message_id=reply_to_message_id, reply_markup=reply_markup)

    async def send_document(self, chat_id: Union[int, str], document: Source, *, caption: str = "",
                            file_name: Optional[str] = None, mime_type: str = "application/octet-stream",
                            attributes: Optional[list] = None, progress=None) -> Message:
        """Send any file as a document."""
        file = await upload_file(self, document, file_name, progress=progress)
        attrs = list(attributes or [])
        if not any(isinstance(a, raw.DocumentAttributeFilename) for a in attrs):
            attrs.append(raw.DocumentAttributeFilename(file_name=file.name))
        media = raw.InputMediaUploadedDocument(file=file, thumb=None, mime_type=mime_type, attributes=attrs)
        return await self._send_media(chat_id, media, caption)

    async def send_stream(self, chat_id: Union[int, str], chunks, size: int, file_name: str, *,
                          caption: str = "", as_video: bool = False, mime_type: str = "application/octet-stream",
                          progress=None, reply_to_message_id: Optional[int] = None) -> Message:
        """Send a file straight from an async byte stream (e.g. an HTTP download), with no disk."""
        from .media import upload_stream
        file = await upload_stream(self, chunks, size, file_name, progress=progress)
        attrs = [raw.DocumentAttributeFilename(file_name=file_name)]
        if as_video:
            attrs.insert(0, raw.DocumentAttributeVideo(duration=0, w=0, h=0))
        media = raw.InputMediaUploadedDocument(file=file, thumb=None, mime_type=mime_type, attributes=attrs)
        return await self._send_media(chat_id, media, caption, reply_to_message_id=reply_to_message_id)

    async def send_video(self, chat_id: Union[int, str], video: Source, *, caption: str = "",
                         duration: int = 0, width: int = 0, height: int = 0,
                         file_name: Optional[str] = None, mime_type: str = "video/mp4", progress=None) -> Message:
        """Send a video (streamable)."""
        file = await upload_file(self, video, file_name, progress=progress)
        media = raw.InputMediaUploadedDocument(
            file=file, thumb=None, mime_type=mime_type,
            attributes=[raw.DocumentAttributeVideo(duration=duration, w=width, h=height),
                        raw.DocumentAttributeFilename(file_name=file.name)])
        return await self._send_media(chat_id, media, caption)

    async def send_audio(self, chat_id: Union[int, str], audio: Source, *, caption: str = "",
                         duration: int = 0, performer: Optional[str] = None, title: Optional[str] = None,
                         file_name: Optional[str] = None, mime_type: str = "audio/mpeg") -> Message:
        """Send a music track."""
        file = await upload_file(self, audio, file_name)
        media = raw.InputMediaUploadedDocument(
            file=file, thumb=None, mime_type=mime_type,
            attributes=[raw.DocumentAttributeAudio(duration=duration, voice=False, performer=performer, title=title),
                        raw.DocumentAttributeFilename(file_name=file.name)])
        return await self._send_media(chat_id, media, caption)

    async def send_voice(self, chat_id: Union[int, str], voice: Source, *, caption: str = "",
                         duration: int = 0, mime_type: str = "audio/ogg") -> Message:
        """Send a voice note."""
        file = await upload_file(self, voice)
        media = raw.InputMediaUploadedDocument(
            file=file, thumb=None, mime_type=mime_type,
            attributes=[raw.DocumentAttributeAudio(duration=duration, voice=True)])
        return await self._send_media(chat_id, media, caption)

    async def download_media(self, message: Message, path: Optional[str] = None) -> bytes:
        """Download the media of a :class:`~pygram.types.Message`; write to ``path`` when given."""
        media = message.photo or message.video or message.audio or message.voice or message.document
        if media is None:
            raise ValueError("the message has no downloadable media")
        file_ref = media.file_reference or b""
        if isinstance(media, Photo):
            location = raw.InputPhotoFileLocation(id=int(media.file_id), access_hash=media.access_hash or 0,
                                                  file_reference=file_ref, thumb_size=media.thumb or "")
        else:
            location = raw.InputDocumentFileLocation(id=int(media.file_id), access_hash=media.access_hash or 0,
                                                     file_reference=file_ref, thumb_size="")
        return await download_file(self, location, path)

    # ---- updates ----

    def parse_update(self, obj) -> Optional[Update]:
        """Fold a raw update object into a high-level :class:`~pygram.types.Update`."""
        return Update.from_raw(obj)
