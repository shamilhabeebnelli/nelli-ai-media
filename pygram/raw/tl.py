"""TL schema parser and binary codec.

The schema (``schema.tl``) is parsed once at import. Constructors and methods
become Python classes on demand (see ``pygram.raw``), and every object knows
how to write itself and how to read itself back.
"""
from __future__ import annotations

import gzip
import os
import re
import struct
from dataclasses import dataclass
from io import BytesIO
from typing import Any, Dict, List, Optional, Tuple

VECTOR_ID = 0x1CB5C415
GZIP_ID = 0x3072CFA1
BOOL_TRUE = 0x997275B5
BOOL_FALSE = 0xBC799737
SCALARS = {"int", "long", "double", "string", "bytes", "int128", "int256", "Bool", "true"}


@dataclass
class Param:
    name: str
    type: str  # the type without the flag condition
    flag_field: Optional[str] = None  # "flags" or "flags2" when conditional
    flag_bit: Optional[int] = None

    @property
    def is_flags(self) -> bool:
        return self.type == "#"


@dataclass
class Constructor:
    id: int
    name: str  # predicate or method name as in the schema, e.g. messages.sendMessage
    params: List[Param]
    type: str  # result type
    is_method: bool

    @property
    def class_name(self) -> str:
        last = self.name.split(".")[-1]
        return "".join(p[:1].upper() + p[1:] for p in last.split("_"))

    @property
    def namespace(self) -> str:
        return self.name.rsplit(".", 1)[0] if "." in self.name else ""


_LINE = re.compile(r"^([\w.]+)#([0-9a-fA-F]+)\s*(.*?)\s*=\s*(.+?);\s*$")
_FLAG = re.compile(r"^(\w+)\.(\d+)\?(.+)$")


def parse_schema(text: str) -> List[Constructor]:
    """Parse the ``---types---`` / ``---functions---`` text form of a schema."""
    out: List[Constructor] = []
    is_method = False
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("//"):
            continue
        if line == "---types---":
            is_method = False
            continue
        if line == "---functions---":
            is_method = True
            continue
        m = _LINE.match(line)
        if not m:
            raise ValueError(f"cannot parse schema line: {line!r}")
        name, cid, rest, typ = m.groups()
        params: List[Param] = []
        for tok in rest.split():
            if ":" not in tok:
                continue  # generic markers like {X:Type}
            pname, ptype = tok.split(":", 1)
            fm = _FLAG.match(ptype)
            if fm:
                params.append(Param(pname, fm.group(3), fm.group(1), int(fm.group(2))))
            else:
                params.append(Param(pname, ptype))
        out.append(Constructor(int(cid, 16), name, params, typ, is_method))
    return out


class Reader:
    """Sequential reader over a bytes buffer."""

    def __init__(self, data: bytes):
        self.b = BytesIO(data)
        self.size = len(data)

    def tell(self) -> int:
        return self.b.tell()

    def left(self) -> int:
        return self.size - self.b.tell()

    def take(self, n: int) -> bytes:
        d = self.b.read(n)
        if len(d) != n:
            raise ValueError("unexpected end of TL data")
        return d

    def int(self) -> int:
        return struct.unpack("<i", self.take(4))[0]

    def uint(self) -> int:
        return struct.unpack("<I", self.take(4))[0]

    def long(self) -> int:
        return struct.unpack("<q", self.take(8))[0]

    def double(self) -> float:
        return struct.unpack("<d", self.take(8))[0]

    def bytes(self) -> bytes:
        n = self.take(1)[0]
        if n >= 254:
            n = int.from_bytes(self.take(3), "little")
            pad = (-n) % 4
        else:
            pad = (-(n + 1)) % 4
        d = self.take(n)
        self.take(pad)
        return d

    def string(self) -> str:
        return self.bytes().decode("utf-8", "replace")


def w_bytes(v: bytes) -> bytes:
    n = len(v)
    if n < 254:
        head = bytes([n])
        pad = (-(n + 1)) % 4
    else:
        head = b"\xfe" + n.to_bytes(3, "little")
        pad = (-n) % 4
    return head + v + b"\x00" * pad


class Schema:
    """Parsed schema with lookups by id and by name."""

    def __init__(self, ctors: List[Constructor]):
        self.all = ctors
        self.by_id: Dict[int, Constructor] = {}
        self.by_name: Dict[Tuple[bool, str], Constructor] = {}
        self.types: Dict[str, List[Constructor]] = {}
        for c in ctors:
            self.by_id.setdefault(c.id, c)
            self.by_name[(c.is_method, c.name)] = c
            if not c.is_method:
                self.types.setdefault(c.type, []).append(c)

    @classmethod
    def load(cls, path: Optional[str] = None) -> "Schema":
        path = path or os.path.join(os.path.dirname(__file__), "schema.tl")
        with open(path, encoding="utf-8") as f:
            return cls(parse_schema(f.read()))


_schema: Optional[Schema] = None


def schema() -> Schema:
    global _schema
    if _schema is None:
        _schema = Schema.load()
    return _schema


class TLObject:
    """Base class of every generated constructor and method class."""

    _ctor: Constructor
    QUALNAME = ""

    def __init__(__tl_self, **kwargs: Any):  # "self" is also a TL field name (user.self)
        obj = __tl_self
        names = {p.name for p in obj._ctor.params if not p.is_flags}
        for k in kwargs:
            if k not in names:
                raise TypeError(f"{obj.QUALNAME} has no field {k!r}")
        for p in obj._ctor.params:
            if p.is_flags:
                continue
            setattr(obj, p.name, kwargs.get(p.name, obj._default(p)))

    @staticmethod
    def _default(p: Param):
        if p.type == "true":
            return False
        if p.flag_field is not None:
            return None
        if p.type.startswith("Vector<") or p.type.startswith("vector<"):
            return []
        return None

    def __repr__(self) -> str:
        parts = []
        for p in self._ctor.params:
            if p.is_flags:
                continue
            v = getattr(self, p.name)
            if v is None or v is False:
                continue
            parts.append(f"{p.name}={v!r}")
        return f"{self.QUALNAME}({', '.join(parts)})"

    def __eq__(self, other: object) -> bool:
        return type(self) is type(other) and self.to_dict() == other.to_dict()  # type: ignore[attr-defined]

    def __hash__(self) -> int:
        return hash((self._ctor.id, repr(self)))

    def to_dict(self) -> Dict[str, Any]:
        return {p.name: getattr(self, p.name) for p in self._ctor.params if not p.is_flags}

    # ---- encoding ----

    def write(self) -> bytes:
        """Serialize with the constructor id first (a boxed value)."""
        return struct.pack("<I", self._ctor.id) + self.write_bare()

    def write_bare(self) -> bytes:
        out = bytearray()
        flags: Dict[str, int] = {}
        for p in self._ctor.params:
            if p.flag_field is None:
                continue
            v = getattr(self, p.name)
            on = bool(v) if p.type == "true" else v is not None
            if on:
                flags[p.flag_field] = flags.get(p.flag_field, 0) | (1 << p.flag_bit)  # type: ignore[operator]
        for p in self._ctor.params:
            if p.is_flags:
                out += struct.pack("<I", flags.get(p.name, 0))
                continue
            v = getattr(self, p.name)
            if p.flag_field is not None:
                if p.type == "true" or v is None:
                    continue
            out += write_value(p.type, v)
        return bytes(out)

    @classmethod
    def read_bare(cls, r: Reader) -> "TLObject":
        vals: Dict[str, Any] = {}
        flags: Dict[str, int] = {}
        for p in cls._ctor.params:
            if p.is_flags:
                flags[p.name] = r.uint()
                continue
            if p.flag_field is not None:
                if not flags.get(p.flag_field, 0) >> p.flag_bit & 1:  # type: ignore[operator]
                    vals[p.name] = False if p.type == "true" else None
                    continue
                if p.type == "true":
                    vals[p.name] = True
                    continue
            vals[p.name] = read_value(p.type, r)
        return cls(**vals)

    @classmethod
    def read(cls, r: Reader) -> "TLObject":
        cid = r.uint()
        if cid != cls._ctor.id:
            raise ValueError(f"expected {cls.QUALNAME} (0x{cls._ctor.id:08x}), got 0x{cid:08x}")
        return cls.read_bare(r)


# ---- value codec ----


def write_value(typ: str, v: Any) -> bytes:
    if typ == "int":
        return struct.pack("<i", v)
    if typ == "long":
        return struct.pack("<q", v)
    if typ == "double":
        return struct.pack("<d", v)
    if typ == "string":
        return w_bytes(v.encode() if isinstance(v, str) else v)
    if typ == "bytes":
        return w_bytes(v)
    if typ == "int128":
        if len(v) != 16:
            raise ValueError("int128 needs 16 bytes")
        return bytes(v)
    if typ == "int256":
        if len(v) != 32:
            raise ValueError("int256 needs 32 bytes")
        return bytes(v)
    if typ == "Bool":
        return struct.pack("<I", BOOL_TRUE if v else BOOL_FALSE)
    if typ == "true":
        return b""
    m = re.match(r"^[Vv]ector<(.+)>$", typ)
    if m:
        inner = m.group(1)
        head = struct.pack("<I", VECTOR_ID) if typ[0] == "V" else b""
        return head + struct.pack("<i", len(v)) + b"".join(write_value(inner, x) for x in v)
    # any other type is an object, boxed unless the schema type is lowercase (bare)
    if isinstance(v, TLObject):
        return v.write() if _boxed(typ) else v.write_bare()
    raise TypeError(f"cannot write {type(v).__name__} as {typ}")


def _boxed(typ: str) -> bool:
    """A type is boxed when its last name part is capitalised, so ``auth.SentCodeType`` is boxed."""
    return typ == "!X" or typ.rsplit(".", 1)[-1][:1].isupper()


def read_value(typ: str, r: Reader) -> Any:
    if typ == "int":
        return r.int()
    if typ == "long":
        return r.long()
    if typ == "double":
        return r.double()
    if typ == "string":
        return r.string()
    if typ == "bytes":
        return r.bytes()
    if typ == "int128":
        return r.take(16)
    if typ == "int256":
        return r.take(32)
    if typ == "Bool":
        cid = r.uint()
        if cid == BOOL_TRUE:
            return True
        if cid == BOOL_FALSE:
            return False
        raise ValueError(f"bad Bool 0x{cid:08x}")
    if typ.startswith("%"):  # bare version of a boxed type: its only constructor
        from . import class_for

        return class_for(schema().types[typ[1:]][0]).read_bare(r)
    m = re.match(r"^[Vv]ector<(.+)>$", typ)
    if m:
        if typ[0] == "V":
            cid = r.uint()
            if cid != VECTOR_ID:
                raise ValueError(f"expected vector id, got 0x{cid:08x}")
        n = r.int()
        return [read_value(m.group(1), r) for _ in range(n)]
    if not _boxed(typ):  # bare type: the constructor is fixed by the name
        c = schema().by_name.get((False, typ))
        if c is None:
            raise ValueError(f"unknown bare type {typ}")
        from . import class_for

        return class_for(c).read_bare(r)
    return read_object(r)


def read_object(r: Reader) -> Any:
    """Read a boxed object: constructor id, then its fields."""
    from . import class_for

    cid = r.uint()
    if cid == BOOL_TRUE:
        return True
    if cid == BOOL_FALSE:
        return False
    if cid == VECTOR_ID:
        n = r.int()
        return [read_object(r) for _ in range(n)]
    if cid == GZIP_ID:
        return read_object(Reader(gzip.decompress(r.bytes())))
    c = schema().by_id.get(cid)
    if c is None:
        raise ValueError(f"unknown constructor 0x{cid:08x}")
    return class_for(c).read_bare(r)


def decode_result(data: bytes, result_type: str) -> Any:
    """Decode the body of an rpc_result for a request whose schema result type is known.

    Vectors of plain numbers and strings carry no constructor ids for their items,
    so they need the declared type; everything else is self describing.
    """
    if len(data) >= 4 and struct.unpack("<I", data[:4])[0] == GZIP_ID:
        data = gzip.decompress(Reader(data[4:]).bytes())
    if result_type.startswith("Vector<"):
        inner = result_type[7:-1]
        if inner in SCALARS or inner.startswith("Vector<"):
            return read_value(result_type, Reader(data))
    return read_object(Reader(data))


def loads(data: bytes) -> Any:
    """Decode one boxed object from ``data``."""
    return read_object(Reader(data))
