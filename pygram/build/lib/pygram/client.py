"""The high-level client: connect, log in, call methods, receive updates."""
from __future__ import annotations

import asyncio
import inspect
import os
import platform
from typing import Any, Awaitable, Callable, List, Optional, Tuple, Union

from . import LAYER, __version__
from .connection import Proxy, Transport, parse_proxy
from .crypto.srp import compute_check
from .errors import ConnectionLost, FloodWait, PygramError, RPCError
from .methods import Methods
from .raw import functions, types
from .secret.methods import SecretChats
from .session import MsgIds, Session, authorize
from .storage import EncryptedStorage, FileStorage, MemoryStorage, Storage
from .updates import UpdateTracker, get_difference

DC_ADDRESSES = {
    1: ("149.154.175.53", 443),
    2: ("149.154.167.50", 443),
    3: ("149.154.175.100", 443),
    4: ("149.154.167.91", 443),
    5: ("91.108.56.128", 443),
}
TEST_DC_ADDRESSES = {1: ("149.154.175.10", 443), 2: ("149.154.167.40", 443), 3: ("149.154.175.117", 443)}

Handler = Callable[[Any], Any]


class Client(Methods, SecretChats):
    """A Telegram client, in the style of ``pyrogram.Client``::

        app = Client("me", api_id=1, api_hash="...")
        async with app:
            await app.send_message("me", "hi")
    """

    def __init__(self, name: str, api_id: int = 0, api_hash: str = "", *, bot_token: Optional[str] = None,
                 phone_number: Optional[str] = None, workdir: str = ".", in_memory: bool = False,
                 test_mode: bool = False, sleep_threshold: int = 10, max_retries: int = 3,
                 server: Optional[Tuple[str, int]] = None, storage: Optional[Storage] = None,
                 passphrase: str = "", proxy: Optional[Union[str, Proxy]] = None,
                 cdn_dcs: Optional[dict] = None,
                 device_model: str = "", system_version: str = "", app_version: str = "",
                 lang_code: str = "en", keys=None):
        self.name = name
        self.api_id = api_id
        self.api_hash = api_hash
        self.bot_token = bot_token
        self.phone_number = phone_number
        self.test_mode = test_mode
        self.sleep_threshold = sleep_threshold
        self.max_retries = max_retries
        self.server = server  # overrides the address of every DC, for tests and proxies
        self.proxy = parse_proxy(proxy)  # SOCKS5 or HTTP CONNECT tunnel, None for a direct connection
        self.cdn_dcs = dict(cdn_dcs or {})  # CDN data center id -> (host, port)
        if storage is None:
            if in_memory:
                storage = MemoryStorage()
            elif passphrase:
                storage = EncryptedStorage(name, workdir, passphrase)
            else:
                storage = FileStorage(name, workdir)
        self.storage = storage
        self.device_model = device_model or platform.node() or "Pygram"
        self.system_version = system_version or f"{platform.system()} {platform.release()}"
        self.app_version = app_version or f"Pygram {__version__}"
        self.lang_code = lang_code
        self.keys = keys
        self.session: Optional[Session] = None
        self.dc_id = 0
        self.me: Optional[types.User] = None
        self._handlers: List[Tuple[Handler, Optional[Callable[[Any], bool]]]] = []
        self._initialised = False
        self._lock = asyncio.Lock()
        self._tasks: set = set()
        self._secret_init()
        self.update_tracker = UpdateTracker(self.storage)
        self._recovering = False

    # ---- connection ----

    def _address(self, dc_id: int) -> Tuple[str, int]:
        if self.server:
            return self.server
        return (TEST_DC_ADDRESSES if self.test_mode else DC_ADDRESSES)[dc_id]

    async def connect(self, dc_id: Optional[int] = None) -> None:
        """Open a session on a DC (the stored one, else DC 2), creating the auth key if needed."""
        dc_id = dc_id or self.storage.get("dc_id") or 2
        if self.session is not None:
            await self.session.close()
        host, port = self._address(dc_id)
        key = self.storage.get("auth_key") if self.storage.get("dc_id") == dc_id else None
        if key:
            t = await Transport.connect(host, port, proxy=self.proxy)
            ids = MsgIds()
            self.session = Session(t, key, 0, ids, self._on_raw_update)
        else:
            t, ids, res = await authorize(host, port, dc_id, keys=self.keys, proxy=self.proxy)
            self.storage.set("dc_id", dc_id)
            self.storage.set("auth_key", res.key)
            self.session = Session(t, res.key, res.salt, ids, self._on_raw_update)
        self.dc_id = dc_id
        self._initialised = False
        self.session.start()

    async def download_cdn_file(self, redirect, out=None):
        """Read a file from the CDN data center the server pointed us at.

        A redirect only names a data center id, so the client needs its address:
        pass ``cdn_dcs={2030: ("149.154.167.155", 443)}`` to the constructor.
        The CDN session is authorized with the same api_id/api_hash and closed
        again afterwards, leaving the main session untouched.
        """
        from .cdn import download_cdn

        address = self.cdn_dcs.get(redirect.dc_id)
        if address is None:
            raise PygramError(f"the file lives on CDN data center {redirect.dc_id}; "
                              "pass cdn_dcs={dc_id: (host, port)} to Client to follow the redirect")
        host, port = address
        transport, ids, result = await authorize(host, port, redirect.dc_id, keys=self.keys, proxy=self.proxy)
        session = Session(transport, result.key, result.salt, ids, lambda update: None)
        session.start()
        try:
            return await download_cdn(session.invoke, redirect, out=out)
        finally:
            await session.close()

    async def disconnect(self) -> None:
        for t in list(self._tasks):
            t.cancel()
        if self.session:
            await self.session.close()
            self.session = None

    # ---- raw calls ----

    async def invoke(self, request, retries: Optional[int] = None, timeout: float = 30.0):
        """Call a raw method. Handles FLOOD_WAIT (short ones), DC migration and reconnects."""
        if self.session is None:
            raise PygramError("the client is not connected")
        tries = self.max_retries if retries is None else retries
        while True:
            try:
                return await self._invoke_once(request, timeout)
            except FloodWait as e:
                if e.seconds > self.sleep_threshold or tries <= 0:
                    raise
                await asyncio.sleep(e.seconds + 1)
            except RPCError as e:
                if e.message.startswith(("PHONE_MIGRATE_", "NETWORK_MIGRATE_", "USER_MIGRATE_")) and e.value and tries > 0:
                    self.storage.delete("auth_key")
                    await self.connect(e.value)
                elif e.code >= 500 and tries > 0:
                    await asyncio.sleep(0.5)
                else:
                    raise
            except (ConnectionLost, asyncio.TimeoutError):
                if tries <= 0:
                    raise
                await self.connect(self.dc_id)
            tries -= 1

    async def _invoke_once(self, request, timeout):
        if self.session is None or self.session.error:
            await self.connect(self.dc_id or None)
        if not self._initialised:
            self._initialised = True
            request = functions.InvokeWithLayer(layer=LAYER, query=functions.InitConnection(
                api_id=self.api_id, device_model=self.device_model, system_version=self.system_version,
                app_version=self.app_version, system_lang_code=self.lang_code, lang_pack="",
                lang_code=self.lang_code, query=request))
        try:
            return await self.session.invoke(request, timeout)
        except BaseException:
            if not isinstance(request, functions.InvokeWithLayer):
                raise
            self._initialised = False
            raise

    # ---- login ----

    async def send_code(self, phone_number: str):
        """Ask Telegram to send a login code. Returns the ``auth.SentCode``."""
        self.phone_number = phone_number
        return await self.invoke(functions.auth.SendCode(
            phone_number=phone_number, api_id=self.api_id, api_hash=self.api_hash,
            settings=types.CodeSettings()))

    async def sign_in(self, phone_number: str, phone_code_hash: str, phone_code: str):
        r = await self.invoke(functions.auth.SignIn(
            phone_number=phone_number, phone_code_hash=phone_code_hash, phone_code=phone_code))
        return self._signed_in(r)

    async def check_password(self, password: str):
        """Finish a login that answered SESSION_PASSWORD_NEEDED."""
        pw = await self.invoke(functions.account.GetPassword())
        if not isinstance(pw.current_algo, types.PasswordKdfAlgoSHA256SHA256PBKDF2HMACSHA512iter100000SHA256ModPow):
            raise PygramError("unsupported password algorithm")
        srp_id, a, m1 = compute_check(pw.current_algo, pw.srp_B, pw.srp_id, password)
        r = await self.invoke(functions.auth.CheckPassword(
            password=types.InputCheckPasswordSRP(srp_id=srp_id, A=a, M1=m1)))
        return self._signed_in(r)

    async def sign_in_bot(self, bot_token: str):
        r = await self.invoke(functions.auth.ImportBotAuthorization(
            flags=0, api_id=self.api_id, api_hash=self.api_hash, bot_auth_token=bot_token))
        return self._signed_in(r)

    def _signed_in(self, r):
        if isinstance(r, types.auth.AuthorizationSignUpRequired):
            raise PygramError("this phone number is not registered; sign up in an official app first")
        user = r.user
        self.me = user
        self.storage.set("user_id", user.id)
        self.storage.set("is_bot", bool(getattr(user, "bot", False)))
        return user

    async def start(self, code_callback: Optional[Callable[[], Any]] = None,
                    password_callback: Optional[Callable[[], Any]] = None) -> "Client":
        """Connect and make sure the account is logged in.

        Uses the stored session when valid, else ``bot_token`` or ``phone_number`` with the callbacks
        (default: ask on the terminal).
        """
        await self.connect()
        if self.storage.get("user_id"):
            try:
                self.me = (await self.invoke(functions.users.GetUsers(id=[types.InputUserSelf()])))[0]
                return self
            except RPCError as e:
                if e.message not in ("AUTH_KEY_UNREGISTERED", "SESSION_REVOKED", "USER_DEACTIVATED"):
                    raise
                self.storage.clear()
                await self.connect()
        if self.bot_token:
            await self.sign_in_bot(self.bot_token)
            return self
        phone = self.phone_number or await _ask(None, "Phone number: ")
        sent = await self.send_code(phone)
        code = await _ask(code_callback, "Login code: ")
        try:
            await self.sign_in(phone, sent.phone_code_hash, code)
        except RPCError as e:
            if e.message != "SESSION_PASSWORD_NEEDED":
                raise
            await self.check_password(await _ask(password_callback, "Two-step password: "))
        return self

    async def stop(self) -> None:
        await self.disconnect()
        self.storage.close()

    async def __aenter__(self):
        return await self.start()

    async def __aexit__(self, *exc):
        await self.stop()

    # ---- high-level methods (the full set is built on top of invoke) ----

    async def resolve_peer(self, chat_id):
        if not isinstance(chat_id, (int, str)):
            return chat_id  # already an InputPeer
        if chat_id in ("me", "self"):
            return types.InputPeerSelf()
        if isinstance(chat_id, str):
            r = await self.invoke(functions.contacts.ResolveUsername(username=chat_id.lstrip("@")))
            for u in r.users:
                if u.id == getattr(r.peer, "user_id", None):
                    return types.InputPeerUser(user_id=u.id, access_hash=u.access_hash)
            for c in r.chats:
                if c.id == getattr(r.peer, "channel_id", None):
                    return types.InputPeerChannel(channel_id=c.id, access_hash=c.access_hash)
                if c.id == getattr(r.peer, "chat_id", None):
                    return types.InputPeerChat(chat_id=c.id)
            raise PygramError(f"cannot resolve {chat_id!r}")
        if chat_id == self.storage.get("user_id"):
            return types.InputPeerSelf()
        if chat_id < 0:
            return types.InputPeerChat(chat_id=-chat_id)
        raise PygramError("a bare user id needs an access hash; pass a username or an InputPeer")

    # ---- updates ----

    def add_handler(self, callback: Handler, predicate: Optional[Callable[[Any], bool]] = None) -> Handler:
        """Call ``callback(update)`` for each raw update that passes ``predicate``."""
        self._handlers.append((callback, predicate))
        return callback

    def on_update(self, predicate: Optional[Callable[[Any], bool]] = None):
        """Decorator form of add_handler."""
        def deco(fn):
            return self.add_handler(fn, predicate)
        return deco

    async def _on_raw_update(self, obj) -> None:
        if self.update_tracker.feed(obj) and self.me is not None:
            self._schedule_recovery()
        await self._dispatch(obj)

    async def _dispatch(self, obj) -> None:
        await self._secret_update(obj)
        for cb, pred in list(self._handlers):
            if pred is not None and not pred(obj):
                continue
            t = asyncio.get_running_loop().create_task(_call(cb, obj))
            self._tasks.add(t)
            t.add_done_callback(self._tasks.discard)

    def _schedule_recovery(self) -> None:
        if self._recovering:
            return
        self._recovering = True

        async def run():
            try:
                await self.recover_updates()
            finally:
                self._recovering = False

        t = asyncio.get_running_loop().create_task(run())
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)

    async def recover_updates(self) -> int:
        """Fetch and replay missed updates with ``updates.getDifference``."""
        async with self._lock:
            return await get_difference(self)


async def _call(cb, obj):
    r = cb(obj)
    if inspect.isawaitable(r):
        await r


async def _ask(cb, prompt: str):
    if cb is None:
        return await asyncio.get_running_loop().run_in_executor(None, input, prompt)
    r = cb()
    return await r if inspect.isawaitable(r) else r
