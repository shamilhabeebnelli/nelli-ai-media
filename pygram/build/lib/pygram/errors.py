"""Errors raised by Pygram."""
import re


class PygramError(Exception):
    """Base class of every Pygram error."""


class ConnectionLost(PygramError):
    """The connection closed or failed while a request was waiting."""


class TransportError(PygramError):
    """The server answered with a bare transport error code, for example 404."""

    def __init__(self, code: int):
        super().__init__(f"transport error {code}")
        self.code = code


class AuthKeyError(PygramError):
    """The key exchange failed or a check on the server's answer did not hold."""


class RPCError(PygramError):
    """An error answer from Telegram, such as ``FLOOD_WAIT_5`` (code 420)."""

    def __init__(self, code: int, message: str):
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message

    @property
    def value(self):
        """The number in names like FLOOD_WAIT_5 or PHONE_MIGRATE_2, else None."""
        m = re.search(r"_(\d+)$", self.message)
        return int(m.group(1)) if m else None


class FloodWait(RPCError):
    """Telegram asks to wait ``value`` seconds."""

    @property
    def seconds(self) -> int:
        return self.value or 0


def rpc_error(code: int, message: str) -> RPCError:
    """Build the most specific RPCError for an error answer."""
    if message.startswith(("FLOOD_WAIT_", "SLOWMODE_WAIT_", "FLOOD_PREMIUM_WAIT_")):
        return FloodWait(code, message)
    return RPCError(code, message)
