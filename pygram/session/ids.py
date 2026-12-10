"""Message ids and the clock offset against the server."""
import time


class MsgIds:
    """Generates strictly increasing msg_ids that match the server's clock."""

    def __init__(self, offset: int = 0):
        self.offset = offset
        self._last = 0

    def now(self) -> float:
        return time.time() + self.offset

    def next(self) -> int:
        t = self.now()
        sec = int(t)
        frac = int((t - sec) * (1 << 32)) & ~3
        mid = (sec << 32) | frac
        if mid <= self._last:
            mid = self._last + 4
        self._last = mid
        return mid

    def set_server_time(self, server_time: int) -> None:
        self.offset = server_time - int(time.time())
        self._last = 0

    def sync_from_msg_id(self, msg_id: int) -> None:
        self.set_server_time(msg_id >> 32)
