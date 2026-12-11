"""One secret chat: DH state, sequence numbers, encrypt and decrypt."""
import base64
import json
from enum import Enum
from typing import Optional, Set

from . import crypt, dh
from .wire import Action, Decoded, parse, service_message, text_message

LAYER = 73
MIN_REMOTE_LAYER = 46


class State(str, Enum):
    """Lifecycle of a secret chat."""

    NEW = "new"          # parameters known, no key exchange started
    WAITING = "waiting"  # we requested the chat, waiting for the peer
    REQUESTED = "requested"  # the peer requested the chat, we may accept
    READY = "ready"      # shared key agreed, messages flow
    DISCARDED = "discarded"


class StateError(RuntimeError):
    """An operation that needs another state was attempted."""


class AbortError(RuntimeError):
    """The sequence numbers are inconsistent and the chat must be discarded."""


class DuplicateError(RuntimeError):
    """A message with an already seen sequence number arrived; drop it."""


class GapError(RuntimeError):
    """Messages are missing before the one that arrived. Ask the peer to
    resend the range start..end (wire sequence values)."""

    def __init__(self, start: int, end: int):
        super().__init__(f"missing messages {start}..{end}")
        self.start, self.end = start, end


class Chat:
    """One end-to-end encrypted chat, from the local side.

    Created with :meth:`new_request` to start a chat or
    :meth:`new_incoming` to register one the peer asked for, then moved
    through the key exchange with :meth:`accept` and :meth:`confirm`.
    """

    def __init__(self):
        self.id = 0
        self.access_hash = 0
        self.user_id = 0
        self.initiator = False     # the local user created the chat
        self.state = State.NEW
        self._exp = b""            # private exponent: a when we requested, b when we accepted
        self._ga = b""             # g_a received while requested
        self.key = b""
        self.fingerprint = 0
        self.in_raw = 0            # messages received and processed
        self.out_raw = 0           # messages sent
        self.remote = MIN_REMOTE_LAYER  # highest layer the other side announced

    @classmethod
    def new_request(cls, p: bytes, g: int, user_id: int) -> tuple:
        """Start a chat we initiate; returns (chat, g_a) for requestEncryption."""
        dh.check_params(p, g)
        c = cls()
        c.user_id, c.initiator, c.state = user_id, True, State.WAITING
        c._exp = dh.new_exponent()
        return c, dh.public(p, g, c._exp)

    @classmethod
    def new_incoming(cls, chat_id: int, access_hash: int, user_id: int,
                     p: bytes, g: int, ga: bytes) -> "Chat":
        """Register a chat the other side asked for; validates g_a."""
        dh.check_params(p, g)
        dh.check_public(p, ga)
        c = cls()
        c.id, c.access_hash, c.user_id = chat_id, access_hash, user_id
        c.state, c._ga = State.REQUESTED, ga
        return c

    def accept(self, p: bytes, g: int) -> tuple:
        """Answer an incoming request; returns (g_b, key fingerprint)."""
        if self.state != State.REQUESTED:
            raise StateError(f"accept needs state requested, not {self.state.value}")
        dh.check_params(p, g)
        self._exp = dh.new_exponent()
        self.key = dh.shared_key(p, self._ga, self._exp)
        self.fingerprint = dh.fingerprint(self.key)
        gb = dh.public(p, g, self._exp)
        self.state, self._ga = State.READY, b""
        return gb, self.fingerprint

    def confirm(self, chat_id: int, access_hash: int, p: bytes, gb: bytes, fingerprint: int) -> None:
        """Finish a chat we initiated, from the encryptedChat update. On a
        fingerprint mismatch the chat is discarded."""
        if self.state != State.WAITING:
            raise StateError(f"confirm needs state waiting, not {self.state.value}")
        try:
            dh.check_public(p, gb)
            key = dh.shared_key(p, gb, self._exp)
        except dh.BadDHError:
            self.state = State.DISCARDED
            raise
        if dh.fingerprint(key) != fingerprint:
            self.state = State.DISCARDED
            raise crypt.FingerprintError("key fingerprint mismatch")
        self.key, self.fingerprint = key, fingerprint
        self.id, self.access_hash = chat_id, access_hash
        self._exp = b""
        self.state = State.READY

    def discard(self) -> None:
        """Close the chat locally. Allowed in every state."""
        self.state = State.DISCARDED
        self.key, self._exp, self._ga = b"", b"", b""

    @property
    def _x_in(self) -> int:
        return 0 if self.initiator else 1

    @property
    def _x_out(self) -> int:
        return 1 - self._x_in

    def seal(self, build) -> bytes:
        """Encrypt one outgoing message. build(in_seq, out_seq) returns the
        serialized layer; the counters advance only when it succeeds."""
        if self.state != State.READY:
            raise StateError("chat is not ready")
        layer = build(2 * self.in_raw + self._x_in, 2 * self.out_raw + self._x_out)
        payload = crypt.encrypt(self.key, self.initiator, layer)
        self.out_raw += 1
        return payload

    def open(self, payload: bytes) -> Decoded:
        """Decrypt one incoming payload and apply the sequence number rules.
        Raises DuplicateError for repeats, GapError when messages are missing
        (nothing is consumed), and AbortError when the numbers are
        inconsistent."""
        if self.state != State.READY:
            raise StateError("chat is not ready")
        layer = crypt.decrypt(self.key, not self.initiator, payload)
        d = parse(layer)
        # Parity: the sender's out_seq_no carries our x_in, their in_seq_no our x_out.
        if d.out_seq_no & 1 != self._x_in or d.in_seq_no & 1 != self._x_out:
            raise AbortError("sequence parity mismatch")
        if d.in_seq_no >> 1 > self.out_raw:
            raise AbortError("peer claims messages we never sent")
        got = d.out_seq_no >> 1
        if got < self.in_raw:
            raise DuplicateError(f"seq {d.out_seq_no} already delivered")
        if got > self.in_raw:
            raise GapError(start=2 * self.in_raw + self._x_in, end=d.out_seq_no - 2)
        self.in_raw += 1
        if d.layer > self.remote:
            self.remote = d.layer
        if d.service is not None and d.service.kind == "notify_layer" and d.service.layer > self.remote:
            self.remote = d.service.layer
        return d

    def seal_text(self, text: str, ttl: int = 0, reply_to: int = 0, silent: bool = False) -> tuple:
        """Serialize and encrypt a text message; returns (payload, random_id)."""
        import os
        random_id = int.from_bytes(os.urandom(8), "little", signed=True)
        payload = self.seal(lambda i, o: text_message(i, o, random_id, text, ttl, reply_to, silent))
        return payload, random_id

    def seal_service(self, action: Action) -> tuple:
        """Serialize and encrypt a service message; returns (payload, random_id)."""
        import os
        random_id = int.from_bytes(os.urandom(8), "little", signed=True)
        payload = self.seal(lambda i, o: service_message(i, o, random_id, action))
        return payload, random_id

    def snapshot(self) -> dict:
        """A JSON-able snapshot for session storage. Pending exchanges keep
        their private material so a restart can still finish them."""
        return {
            "id": self.id,
            "access_hash": self.access_hash,
            "user_id": self.user_id,
            "initiator": self.initiator,
            "state": self.state.value,
            "exp": base64.b64encode(self._exp).decode(),
            "ga": base64.b64encode(self._ga).decode(),
            "key": base64.b64encode(self.key).decode(),
            "fingerprint": self.fingerprint,
            "in_raw": self.in_raw,
            "out_raw": self.out_raw,
            "remote": self.remote,
        }

    @classmethod
    def restore(cls, snap: dict) -> "Chat":
        c = cls()
        c.id = snap["id"]
        c.access_hash = snap["access_hash"]
        c.user_id = snap["user_id"]
        c.initiator = snap["initiator"]
        c.state = State(snap["state"])
        c._exp = base64.b64decode(snap.get("exp", ""))
        c._ga = base64.b64decode(snap.get("ga", ""))
        c.key = base64.b64decode(snap["key"])
        if c.state == State.READY and len(c.key) != crypt.KEY_SIZE:
            raise ValueError("snapshot has a short key")
        c.fingerprint = snap["fingerprint"]
        c.in_raw = snap["in_raw"]
        c.out_raw = snap["out_raw"]
        c.remote = snap["remote"]
        return c

    def dumps(self) -> str:
        return json.dumps(self.snapshot())

    @classmethod
    def loads(cls, s: str) -> "Chat":
        return cls.restore(json.loads(s))
