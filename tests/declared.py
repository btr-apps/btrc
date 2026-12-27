"""The declarations that tools/binder and tools/declaration-readers find, as objects for a test. The engine passes them on as text."""

from __future__ import annotations

import json
from dataclasses import KW_ONLY, dataclass, field, fields, is_dataclass
from pathlib import Path


@dataclass
class RawTypeRef:
    """Unified foreign type reference emitted by all 4 declaration readers."""

    raw: str
    base: str
    pointers: int = 0
    _: KW_ONLY
    is_const: bool = False
    nullable: bool | None = None
    array_len: int | None = None
    fn_ptr: RawFunc | None = None
    sal_dir: str = ""
    sal_count: str = ""
    ownership_attr: str = ""
    is_promise: bool = False
    seq_elem: str = ""
    in_nonnull_region: bool = False
    sal_bytes: bool = False
    inner_null: bool | None = None
    c_tag: str = ""
    top_const: bool = False
    mid_const: bool = False
    dims: tuple[int, ...] = ()  # the length of each dimension of an array, and 0 for one that the reader doesn't know

    @property
    def can_be_null(self) -> bool:
        """Whether it can be null: the header says so, or it says nothing about it."""
        return self.nullable is True or self.nullable is None and not self.in_nonnull_region


@dataclass
class RawParam:
    """One foreign function or method parameter, or a field of a struct."""

    name: str
    type: RawTypeRef
    _: KW_ONLY
    optional: bool = False
    bits: int | None = None  # the width of a bit field, which has no address


@dataclass
class RawFunc:
    """One foreign function, Objective-C method, JVM method, or Web IDL operation."""

    name: str
    result: RawTypeRef
    params: list[RawParam] = field(default_factory=list)
    _: KW_ONLY
    variadic: bool = False
    kind: str = "c_fn"
    owner: str = ""
    is_static: bool = False
    jni_sig: str = ""
    thread: str = ""
    availability: str = ""
    header: str = ""
    header_path: Path | None = None
    never_null: frozenset[int] = frozenset()
    symbol: str = ""  # its name in the library, where a macro gives it another one
    returns_own: bool = False  # `instancetype`: its result is of the class that gets the message
    consumes_self: bool = False  # it ends a reference to the object that gets the message
    method: dict[str, str] = field(default_factory=dict)  # where an object has it, as `@externMethodFn` says it


@dataclass
class RawConst:
    """One foreign macro, enum value, or global constant."""

    name: str
    value: str
    type_hint: str = ""
    header: str = ""
    nullable: bool | None = None
    is_macro: bool = False
    c_tag: str = ""
    in_nonnull: bool = False
    header_path: Path | None = None
    is_variable: bool = False
    availability: str = ""


@dataclass
class RawType:
    """One foreign typedef/alias, struct/dictionary, enum, or interface declaration."""

    name: str
    kind: str
    target: RawTypeRef | None = None
    fields: list[RawParam] = field(default_factory=list)
    variants: list[list] = field(default_factory=list)  # each name with its value
    underlying: str = ""
    closeable: bool = False
    eval_failed: bool = False
    header: str = ""
    c_tag: str = ""
    pack: int = 0  # what the address of a field is at most a multiple of, if the header has a limit


@dataclass
class RawUnit:
    """All declarations parsed from a set of foreign SDK headers, classfiles, or IDL files."""

    functions: dict[str, RawFunc] = field(default_factory=dict)
    types: dict[str, RawType] = field(default_factory=dict)
    tags: dict[str, RawType] = field(default_factory=dict)
    consts: dict[str, RawConst] = field(default_factory=dict)
    sized: dict[str, RawConst] = field(default_factory=dict)  # macros whose value only the C compiler knows
    c_included_paths: set[Path] = field(default_factory=set)
    extends: dict[str, list[str]] = field(default_factory=dict)  # a class's protocols, and its superclass at the end
    macros: frozenset[str] = frozenset()
    objc_types: set[str] = field(default_factory=set)  # the types and tags that only Objective-C headers declare
    classes: set[str] = field(default_factory=set)  # and the names of its classes and protocols
    is_objective_c: bool = False  # whether a header was read as Objective-C too
    parts: tuple[bytes, ...] = ()  # what the binder gets of it: the text of the headers, or the lines of another reader


FOUND = {each.__name__: each for each in (RawConst, RawFunc, RawParam, RawType, RawTypeRef)}


def declared(each: dict):
    """One object of a tool's answer, which says of which kind it is."""
    return FOUND.get(each.pop("is", ""), dict)(**each)


class Rows(dict):
    """The declarations of one kind by their names, each as the tool wrote it until something asks for it."""

    def __init__(self, text: bytes):
        super().__init__(line.split("\t", 1) for line in text.decode().split("\n")[:-1])

    def __getitem__(self, name: str):
        if type(row := super().__getitem__(name)) is str:
            row = self[name] = json.loads(row, object_hook=declared)
        return row

    def get(self, name: str, other=None):
        return self[name] if name in self else other

    def values(self) -> list:
        return [self[name] for name in self]

    def items(self) -> list[tuple]:
        return [(name, self[name]) for name in self]


def written(kinds: list[dict]) -> tuple[bytes, ...]:
    """The lines of a reader for declarations that a test has made itself, a part for each kind."""
    def plain(each):
        if is_dataclass(each):
            return {"is": type(each).__name__, **{one.name: plain(getattr(each, one.name)) for one in fields(each)}}
        return [*map(plain, each)] if isinstance(each, (list, tuple, frozenset)) else each

    return tuple("".join(f"{name}\t{json.dumps(plain(each))}\n" for name, each in kind.items()).encode() for kind in kinds)


def read(said: dict, kinds: list[bytes], seen: list = ()) -> RawUnit:
    """The answer of the binder about headers. The last of the texts that were read are the ones that it's about."""
    unit = RawUnit(*map(Rows, kinds[:5]), macros=frozenset(said["macros"]), objc_types={*said.get("objc_types", ())},
                   extends=said.get("extends", {}), classes={*said.get("classes", ())}, is_objective_c="extends" in said)
    unit.parts = tuple(each.text for each in seen[-len(said["included"]):])
    unit.c_included_paths = {path for _, path in said["included"][0]}
    return unit
