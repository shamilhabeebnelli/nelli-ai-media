"""The raw Telegram API: every constructor and method of the TL schema.

Constructors live in ``pygram.raw.types`` and methods in ``pygram.raw.functions``,
grouped by namespace like Pyrogram does::

    from pygram.raw import functions, types
    functions.messages.SendMessage(peer=..., message="hi", random_id=1)
    types.InputPeerSelf()

Classes are built from ``schema.tl`` the first time they are used.
"""
from __future__ import annotations

from typing import Dict

from .tl import Constructor, Reader, Schema, TLObject, loads, read_object, schema

_classes: Dict[int, type] = {}


def class_for(c: Constructor) -> type:
    """Return (building it if needed) the class for a constructor."""
    cls = _classes.get(c.id)
    if cls is not None and cls._ctor is c:
        return cls
    ns = ("functions" if c.is_method else "types") + (("." + c.namespace) if c.namespace else "")
    cls = type(c.class_name, (TLObject,), {"_ctor": c, "QUALNAME": f"{ns}.{c.class_name}",
                                           "__module__": f"pygram.raw.{ns}"})
    _classes.setdefault(c.id, cls)
    return _classes[c.id] if _classes[c.id]._ctor is c else cls


_class_index: Dict[tuple, Constructor] = {}


def _by_class() -> Dict[tuple, Constructor]:
    if not _class_index:
        for c in schema().all:
            _class_index[(c.is_method, c.namespace, c.class_name)] = c  # the API schema comes last and wins over the MTProto one
    return _class_index


class _Namespace:
    """Attribute access to the classes of one namespace, e.g. ``functions.messages``."""

    def __init__(self, is_method: bool, prefix: str = ""):
        self._is_method = is_method
        self._prefix = prefix
        self._cache: Dict[str, object] = {}

    def __dir__(self):
        names = set()
        for c in schema().all:
            if c.is_method != self._is_method:
                continue
            if c.namespace == self._prefix:
                names.add(c.class_name)
            elif self._prefix == "" and c.namespace:
                names.add(c.namespace.split(".")[0])
            elif c.namespace.startswith(self._prefix + "."):
                names.add(c.namespace[len(self._prefix) + 1:].split(".")[0])
        return sorted(names)

    def __getattr__(self, name: str):
        if name.startswith("__"):
            raise AttributeError(name)
        if name in self._cache:
            return self._cache[name]
        sch = schema()
        if name[:1].isupper():
            c = _by_class().get((self._is_method, self._prefix, name))
            if c is not None:
                self._cache[name] = class_for(c)
                return self._cache[name]
        else:
            pre = (self._prefix + "." if self._prefix else "") + name + "."
            if any(c.is_method == self._is_method and c.name.startswith(pre) for c in sch.all):
                ns = _Namespace(self._is_method, pre[:-1])
                self._cache[name] = ns
                return ns
        raise AttributeError(f"no {'method' if self._is_method else 'constructor'} {name!r} in {self._prefix or 'the schema'}")


types = _Namespace(False)
functions = _Namespace(True)

__all__ = ["types", "functions", "TLObject", "loads", "Reader", "read_object", "schema", "Schema", "class_for"]
