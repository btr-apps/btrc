"""C structs as the header has them, for the functions that a binding has.

A struct of numbers, `bool`, arrays of them and such structs is a btrc `struct` with the same fields. Any other struct,
and every union, is a class that has the C memory, with a property for each field. What a header can't say, such as
which field counts what a pointer goes to, stands in `[native.bindings.fields]` of the manifest."""

from __future__ import annotations

import re
from functools import partial
from math import prod

from .bind_checks import in_c
from .bind_com import find_method
from .bind_report import check_bind, zero_literal
from .bind_rules import enum_scalar, fields_of, format_c_abi, resolve_alias, safe_ident
from .bind_valrec import buffer_elem
from .conventions import ANON_TAG, RawParam, RawTypeRef, RawUnit

# What a manifest may say of a parameter whose struct comes from the header.
LEFT_TO_C = re.compile(r"(nullable_)?(raw_buffer|buffer:\w+)|nullable|out|")


class Facts:
    """What a manifest says of the fields and parameters with a name, and which of it was needed. A `*` in a name
    stands for any letters, and one in what is said of it for the same letters."""

    def __init__(self, said: dict[str, str]):
        self.said, self.unused = sorted(said.items(), key=lambda each: ("*" in each[0], "." not in each[0])), set(said)
        self.links = "struct" in said.values()  # whether a field can point to any struct

    def of(self, owner: str, name: str, others: list[str]) -> tuple[str, str]:
        """What is said of a field, and which of the other fields has the count."""
        for key, said in self.said:
            where, _, what = key.rpartition(".")
            hit = re.fullmatch(re.escape(what).replace(r"\*", "(.*)"), name) if where in ("", owner) else None
            if hit is None:
                continue
            kind, _, count = said.partition(":")
            wanted = count.replace("*", hit[1] if hit.groups() else "").lower()
            found = next((each for each in others if each.lower() == wanted), "")
            check_bind(bool(where and count and not found), f"'{key}' names '{count}', which '{owner}' doesn't have")
            if found or not count:
                self.unused.discard(key)
                return kind, found
        return "", ""

    def of_params(self, fn, given: dict[str, str], cls) -> dict[str, str]:
        """What the names of a function's parameters say, in the words of `[native.bindings.overrides]`."""
        made, types = {}, {each.name: each.type for each in fn.params if each.name}
        for name, declared in types.items():
            kind, count = self.of(fn.name, name, list(types))
            before, ref = given.get(name, ""), cls._resolve_alias(declared)
            if kind == "null" and not before:
                made[name] = cls.surf.part("host", "leftOut")
            elif count and before in ("", "nullable") and ref.pointers == 1 and cls._int_len_type(
                    RawParam(count, types[count])) and (cls._match_handle(ref.raw, ref.c_tag) or not before
                                                        and buffer_elem(cls, ref)):
                made[name] = f"{'nullable_' * bool(before)}buffer:{count}"
        return made

    def check(self) -> None:
        """What a manifest says of a name that no field or parameter of the module has is out of date."""
        check_bind(bool(self.unused), f"no field or parameter is named '{min(self.unused, default='')}'")


class Structs:
    """The structs that a module needs. `made` has the entries of those that are values, in the form of
    `[[native.bindings.records]]` and each after those that it has as fields, and `classes` the others."""

    def __init__(self, cls):
        self.cls, self.conv, self.unit = cls, cls.conv, cls.unit
        self.made: dict[str, dict | None] = {}
        self.classes: dict[str, RawTypeRef] = {}
        # a struct that the manifest names as the object behind a pointer is one, also if it has only numbers
        self.objects = {said.partition(":")[2] for each in cls.overrides.values()
                        for said in each.get("parameters", {}).values() if "handle:" in said}

    def _leaf(self, ref: RawTypeRef) -> RawTypeRef:
        return resolve_alias(ref, self.unit, self.conv, lambda _raw, _tag="": False)

    def _known(self, ref: RawTypeRef) -> dict[str, str]:
        """What a convention or the manifest says of a type, or of the type that a pointer goes to."""
        return self.conv.type_maps.get(format_c_abi(ref.base, ref.c_tag, ""), {})

    def struct(self, ref: RawTypeRef) -> dict | None:
        """The entry of a struct that is a value, or None for any other type. Notes one that has to be a class."""
        known = (self.unit.tags if ref.c_tag else self.unit.types).get(ref.base)
        if known is None or known.kind not in ("aggregate", "union_agg") or not known.fields or ref.base.startswith(
                ANON_TAG):
            return None
        named = self.unit.types.get(ref.base)  # C has a tag's own typedef in most headers, and `struct x` without one
        ends = named and self._leaf(RawTypeRef(ref.base, ref.base))
        tag = "" if named is known or ends and (ends.base, ends.c_tag, ends.pointers) == (
            ref.base, ref.c_tag, 0) else ref.c_tag
        c_type = format_c_abi(ref.base, tag, "")
        if c_type not in self.made:
            self.made[c_type] = None
            fields = [self._field(each) for each in known.fields]
            if known.kind == "aggregate" and all(fields) and ref.base not in self.objects:
                del self.made[c_type]  # a struct comes after those that it has as fields
                self.made[c_type] = {"name": safe_ident(ref.base, self.cls.reserved), "c-type": c_type,
                                     "by-value": True, "whole": True, "fields": fields}
            else:
                self.classes[c_type] = RawTypeRef(ref.base, ref.base, c_tag=tag)
                for each in fields_of(ref, self.unit):
                    self.reach(each.type)
        return self.made[c_type]

    def _field(self, field: RawParam) -> dict | None:
        ref = self._leaf(field.type)
        if not field.name or field.bits is not None or ref.pointers or ref.fn_ptr is not None or 0 in ref.dims:
            return None
        known, made = self._known(ref), ""
        if not (value := known.get("element" if ref.dims else "to") or known.get("to") or enum_scalar(
                ref, self.conv, self.unit)) and (inner := self.struct(ref)) is not None:
            value = inner["name"]
        if value and value != self.cls.surf.part("module", "rawVoid"):
            made = in_c(self.conv, self.unit, field.type, {}, partial(self.cls.surf.part, "module"))
        return {"name": field.name, "btrc": safe_ident(field.name, self.cls.reserved), "type": value, "c-type": made,
                "dims": ref.dims} if made else None

    def reach(self, declared: RawTypeRef, said: str = "") -> None:
        """Makes the struct that a type is or points to, unless the module has that type in another way."""
        ref = self._leaf(declared)
        if LEFT_TO_C.fullmatch(said) and ref.pointers < 2 and ref.fn_ptr is None and not (
                self._known(ref) or self.cls.has_handle(ref) or self.cls.has_handle(declared)):
            self.struct(ref)

    def names(self, symbol: str) -> bool:
        """Makes the struct that a symbol of the manifest names, if it is one."""
        ref = self._leaf(RawTypeRef(symbol, symbol))
        known = self.unit.types.get(symbol)
        check_bind(known is not None and known.kind == "type_alias" and not ref.c_tag and not ref.pointers
                   and self.unit.types.get(ref.base) is not None and bool(self.unit.types[ref.base].fields),
                   f"'{symbol}' is another name of '{ref.base}', and that is the one to use")
        return not ref.pointers and (self.struct(ref) is not None or format_c_abi(
            ref.base, ref.c_tag, "") in self.classes or symbol in self.classes)

    def of_function(self, fn, said: dict[str, str]) -> None:
        for name, declared in [("", fn.result), *((each.name, each.type) for each in fn.params)]:
            if self._leaf(declared).array_len is None:
                self.reach(declared, said.get(name, ""))

    def entries(self) -> list[dict]:
        classes = [{"name": safe_ident(ref.base, self.cls.reserved), "c-type": c_type, "whole": True}
                   for c_type, ref in self.classes.items()]
        return [*filter(None, self.made.values()), *classes]


def read(cls, symbols: list[str]) -> tuple[list[dict], list[str]]:
    """The entries of the structs that these symbols name and that their functions take or give, and the other symbols:
    without those that the module has in another way."""
    found, others = Structs(cls), []
    for name in symbols:
        said = cls.overrides.get(name, {})
        of = said.get("of", name)
        fn = find_method(cls, of, True) or cls.unit.functions.get(of) or (
            None if found.names(name) or of in cls.unit.consts else find_method(cls, of))
        if fn is not None:
            given = said.get("parameters", {})
            found.of_function(fn, {**given, **cls.facts.of_params(fn, given, cls)})
        if fn is not None or not found.names(name):
            others.append(name)
    for name in sorted(found.objects):
        found.names(name)
    return found.entries(), others


def tag_of(unit: RawUnit, owner: str, ref: RawTypeRef) -> tuple[str, int]:
    """The enumerator that has the name of a struct: VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO for a VkBufferCreateInfo."""
    known, plain = unit.types.get(ref.base), lambda text: text.replace("_", "").lower()
    kind, struct = plain(ref.base), plain(owner)
    ends = {plain(name)[len(kind):]: (name, value) for name, value in (known.variants if known else ())
            if plain(name).startswith(kind)}
    end = max((each for each in ends if each and struct.endswith(each) and kind.startswith(
        struct[:len(struct) - len(each)])), key=len, default="")
    check_bind(not end, f"no value of '{ref.base}' has the name of '{owner}'")
    return ends[end]


def tags_in(unit: RawUnit, said: dict[str, str], structs: list[str]) -> set[str]:
    """The names of the enumerators that these structs have as their own."""
    facts, made = Facts(said), set()
    for owner in structs:
        fields = fields_of(RawTypeRef(owner, owner), unit)
        names = [each.name for each in fields if each.name]
        made |= {tag_of(unit, owner, each.type)[0] for each in fields
                 if each.name and facts.of(owner, each.name, names)[0] == "struct name"}
    return made


class ClassWriter:
    """Writes the class of a struct that is no value, with a property for each field that btrc has a type for."""

    def __init__(self, cls, facts: Facts, entry: dict, classes: dict[str, str], floats: frozenset[str]):
        self.cls, self.surf, self.facts, self.classes, self.floats = cls, cls.surf, facts, classes, floats
        self.part, self.module = partial(cls.surf.part, "struct_class"), partial(cls.surf.part, "module")
        self.name, self.c_type, self.structs = entry["name"], entry["c-type"], Structs(cls)
        tag, _, base = self.c_type.rpartition(" ")
        self.fields = fields_of(RawTypeRef(base, base, c_tag=tag), cls.unit)
        names = [each.name for each in self.fields if each.name]
        self.said = {name: facts.of(self.name, name, names) for name in names}
        self.counts = {count: [] for _, count in self.said.values() if count}
        self.kept, self.made, self.members = [], [], []

    def pointer(self, ref: RawTypeRef, kind: str, count: str) -> dict[str, str] | None:
        """What the property of a pointer or of a library's object keeps, and how it gets the address in it."""
        goes = lambda name, raw, address: {"type": name, "raw": raw, "address": self.part(address),
                                           "zero": zero_literal(self.surf, raw, self.floats)}
        if kind == "struct":
            return goes(self.part("anyStruct"), self.module("rawPtr"), "ofStruct")
        if (h := None if ref.dims else self.cls._match_handle(ref.raw, ref.c_tag)) is not None:
            return goes(h.name, h.raw_type, "ofHandle")
        element = count and ref.pointers == 1 and not ref.dims and (
            self.module("rawByte") if kind == "bytes" else buffer_elem(self.cls, ref))
        return {"type": self.module("rangeType").format(elem=element), "address": self.part("ofRange"),
                "raw": self.module("addrType").format(elem=element),
                "zero": self.part("null").format(elem=element)} if element else None

    def field(self, each: RawParam, btrc: str) -> bool:
        """Writes what the class has for a field, and returns whether it has anything."""
        ref, (kind, count) = self.cls._resolve_alias(each.type), self.said[each.name]
        value = self.structs._field(each)
        inner = None if ref.pointers or value else self.classes.get(format_c_abi(ref.base, ref.c_tag, ""))
        at = {"c_type": self.c_type, "field": each.name, "btrc": btrc, "owner": self.name}
        write = lambda part, **more: self.part(part).format(**at, **more)
        if ref.fn_ptr is not None or each.bits is not None or 0 in ref.dims:
            return False
        if count:
            limit = self.cls.type_ranges[self.structs._field(next(f for f in self.fields if f.name == count))["type"]][1]
            at |= {"limit": write("limit", limit=limit) if limit < self.cls.type_ranges[self.module("rawI64")][1] else "",
                   "counted": write("counted", count=safe_ident(
                count, self.cls.reserved))}
        else:
            at |= {"limit": "", "counted": ""}
        if kind in ("struct name", "size"):
            self.made.append(write("set", type=value["type"], value=tag_of(self.cls.unit, self.name, ref)[1]
                                   if kind == "struct name" else write("size", type=value["type"])))
        elif value and each.name not in self.counts:
            self.members.append(write("number", type=value["type"] + "".join(f"[{n}]" for n in ref.dims)))
        elif value:
            self.counts[each.name].append((write, value["type"]))  # its pointers can come after it
        elif self.cls._has_rule("text", ref, "inp"):
            self.kept.append(write("kept", type=self.module("rangeType").format(elem=self.module("rawByte"))))
            self.members.append(write("text"))
        elif ref.pointers == 2 and count and self.cls._buf_elem(ref) in self.cls.byte_types:
            kept = self.module("vecType").format(elem=self.module("rangeType").format(elem=self.module("rawByte")))
            self.kept += [write("keptList"), write("kept", type=kept)]
            self.members.append(write("texts"))
            self.counts[count].append(write("least", type=kept))
        elif inner:
            self.kept.append(write("inner", type=inner))
            self.made.append(write("make", type=inner, count=prod(ref.dims)))
        elif goes := self.pointer(ref, kind, count):
            self.kept.append(write("kept", type=goes["type"]))
            self.members.append(write("pointer", **goes))
            if count:
                self.counts[count].append(write("least", type=goes["type"]))
        else:
            return False
        return True

    def text(self) -> str:
        used, left = {"length", "start", "rawHandle", "rawHandleRt"}, []
        for each in self.fields:
            btrc = safe_ident(each.name, self.cls.reserved)
            if not each.name or btrc in used or not self.field(each, btrc):
                left += [each.name] * bool(each.name)
            used.add(btrc)
        for found in self.counts.values():
            write, kind = next(each for each in found if type(each) is tuple)
            self.members.append(write("count", type=kind, tests="".join(each for each in found if type(each) is str)))
        links = self.facts.links
        return self.surf.main("struct_class").format(
            name=self.name, c_type=self.c_type, implements=self.part("implements") if links else "",
            left=self.part("left").format(names=", ".join(left)) if left else "", kept="".join(self.kept),
            start=self.part("start").format() if links else "", made="".join(self.made), members="".join(self.members))


def write(cls, facts: Facts, records: list[dict], floats: frozenset[str]) -> list[str]:
    """The classes of a module's structs."""
    classes = {each["c-type"]: each["name"] for each in records if each.get("whole") and "by-value" not in each}
    texts = [ClassWriter(cls, facts, each, classes, floats).text() for each in records if each["name"] in classes.values()]
    return [cls.surf.part("struct_class", "part"), *[cls.surf.part("struct_class", "anyStructs")] * facts.links,
            *texts] if texts else []
