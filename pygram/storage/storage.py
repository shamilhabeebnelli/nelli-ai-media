from __future__ import annotations

import os
import sqlite3
from typing import Dict, Optional


class Storage:
    """Key/value state of one account: dc_id, auth_key, api_id, user_id, is_bot, test_mode."""

    def get(self, key: str) -> Optional[object]:
        raise NotImplementedError

    def set(self, key: str, value: object) -> None:
        raise NotImplementedError

    def delete(self, key: str) -> None:
        raise NotImplementedError

    def close(self) -> None:
        pass

    def clear(self) -> None:
        for k in ("dc_id", "auth_key", "user_id", "is_bot"):
            self.delete(k)


class MemoryStorage(Storage):
    def __init__(self):
        self.data: Dict[str, object] = {}

    def get(self, key):
        return self.data.get(key)

    def set(self, key, value):
        self.data[key] = value

    def delete(self, key):
        self.data.pop(key, None)


class FileStorage(Storage):
    """A SQLite file ``<workdir>/<name>.session``."""

    def __init__(self, name: str, workdir: str = "."):
        os.makedirs(workdir, exist_ok=True)
        self.path = os.path.join(workdir, name + ".session")
        self.db = sqlite3.connect(self.path)
        self.db.execute("CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v BLOB, t TEXT)")
        self.db.commit()

    def get(self, key):
        row = self.db.execute("SELECT v, t FROM kv WHERE k=?", (key,)).fetchone()
        if row is None:
            return None
        v, t = row
        return {"int": lambda: int(v), "bool": lambda: bool(v), "bytes": lambda: bytes(v)}.get(t, lambda: v)()

    def set(self, key, value):
        t = "bool" if isinstance(value, bool) else "int" if isinstance(value, int) else "bytes" if isinstance(value, bytes) else "str"
        self.db.execute("INSERT OR REPLACE INTO kv VALUES (?,?,?)", (key, value if t != "bool" else int(value), t))
        self.db.commit()

    def delete(self, key):
        self.db.execute("DELETE FROM kv WHERE k=?", (key,))
        self.db.commit()

    def close(self):
        self.db.close()
