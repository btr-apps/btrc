"""C structs as the header has them, for the functions that a binding has.

A struct of numbers, `bool`, arrays of them and such structs is a btrc `struct` with the same fields, if C and btrc put
them at the same places. Any other struct, and every union, is a class that has the C memory, with a property for each
field. A struct that C lends, which a function gives or a callback gets by its address, has a view instead
(bind_views.py). What a header can't say, such as which field counts what a pointer goes to, stands in
`[native.bindings.fields]` of the manifest."""

import re
from dataclasses import replace
from functools import partial, reduce

from .bind_com import find_method
from .bind_shared import check_bind, zero_literal
from .bind_rules import enum_scalar, fields_of, format_c_abi, function_named, resolve_alias, safe_ident
from .bind_values import buffer_elem, named_handle
from .conventions import ANON_TAG, RawParam, RawTypeRef, RawUnit

# What a manifest may say of a parameter whose struct comes from the header.
LEFT_TO_C = re.compile(r"(nullable_)?(raw_buffer|buffer:\w+)|nullable|out|")
STRUCTS = ("aggregate", "union_agg")


def elements(dims: tuple[int, ...]) -> int:
    """How many elements an array with these dimensions has, and 1 for what is no array."""
    return reduce(lambda a, b: a * b, dims, 1)


class Facts:
    """What a manifest says of the fields and parameters with a name, and which of it was needed. A `*` in a name
    stands for any letters, and one in what is said of it for the same letters."""

    def __init__(self, said: dict[str, str], elements: tuple = (), symbols: tuple = ()):
        self.elements = set(elements)  # what arrays of objects have in them
        self.named = {*elements, *symbols, *(key.rpartition(".")[0] for key in said)}
        self.said, self.unused = sorted(said.items(), key=lambda each: ("*" in each[0], "." not in each[0])), set(said)
        self.links = "any" in said.values()  # whether a field can point to any struct

    def of(self, owner: str, name: str, others) -> tuple[str, str]:
        """What is said of a field, and which of the other fields has the count."""
        for key, said in self.said:
            where, _, what = key.rpartition(".")
            hit = re.fullmatch(re.escape(what).replace(r"\*", "(.*)"), name) if where in ("", owner) else None
            if hit is None:
                continue
            kind, _, count = said.partition(":")
            wanted = count.replace("*", hit[1] if hit.groups() else "").lower()
            found = next((each for each in others if each.lower() == wanted), "")
            if kind != "handle" and count and not found:
                check_bind(bool(where), f"'{key}' names '{count}', which '{owner}' doesn't have")
                continue
            self.unused.discard(key)
            return (said, "") if kind == "handle" else (kind, found)
        return "", ""

    def of_params(self, fn, given: dict[str, str], cls) -> dict[str, str]:
        """What the names of a function's parameters say, in the words of `[native.bindings.overrides]`."""
        made, types = {}, {each.name: each.type for each in fn.params if each.name}
        for name, declared in types.items():
            kind, count = self.of(fn.name, name, types)
            before, ref = given.get(name, ""), cls._resolve_alias(declared)
            if kind == (left_out := cls.surf.part("host", "leftOut")) and not before:
                made[name] = left_out
            elif count and before in ("", "nullable") and ref.pointers == 1 and cls._int_len_type(
                    RawParam(count, types[count])) and (cls._match_handle(ref.raw, ref.c_tag) or not before
                                                        and buffer_elem(cls, ref)):
                made[name] = f"{'nullable_' * bool(before)}buffer:{count}"
        return made

    def check(self) -> None:
        """What a manifest says of a name that no field or parameter of the module has is out of date."""
        check_bind(bool(self.unused), f"no field or parameter is named '{min(self.unused, default='')}'")


class Structs:
    """The structs that a module needs. `made` has the entries of those that are values, each after those that
    it has as fields, and `classes` the others."""

    def __init__(self, cls):
        self.cls, self.conv, self.unit = cls, cls.conv, cls.unit
        self.made: dict[str, dict | None] = {}
        # the size of each type of a field, and what its address is a multiple of in btrc and in C
        self.layouts = {name: (size, align, align) for name, (size, align) in cls.surf.layouts.items()}
        self.classes: dict[str, str] = {}
        self.lent: dict[str, bool] = {}  # the structs that C lends, and whether btrc can write into all of them
        # a struct that the manifest names as the object behind a pointer is one, also if it has only numbers
        given = [said for each in cls.overrides.values() for said in each.get("parameters", {}).values()]
        self.objects = cls.facts.elements | {
            said.partition(":")[2] for said in (*given, *(said for _, said in cls.facts.said))
            if said.startswith(("handle:", "nullable_handle:"))}
        self.renamed = {said["of"]: name for name, said in cls.overrides.items()
                        if "of" in said and said["of"] not in cls.unit.functions}
        self.typedefs: dict[str, str] = {}  # a name for each tag that has one, the tag's own if that's a typedef too
        for name, each in cls.unit.types.items():
            to = each.target
            tag = each.c_tag if each.kind in STRUCTS else to.base if (
                to and to.c_tag and not to.pointers and to.array_len is None and to.fn_ptr is None) else ""
            if tag and (name == tag or tag not in self.typedefs):
                self.typedefs[tag] = name
        for name in sorted((cls.facts.named | self.objects) & cls.unit.types.keys()):  # the manifest's name comes first
            ref = self._leaf(RawTypeRef(name, name))
            if not ref.pointers and (tag := self._tag(ref)):
                self.typedefs[tag] = name

    def _tag(self, ref: RawTypeRef) -> str:
        """The tag of a struct, or the name of one that has no tag, or "" for any other type."""
        known = (self.unit.tags if ref.c_tag else self.unit.types).get(ref.base)
        return "" if known is None or known.kind not in STRUCTS else ref.base if ref.c_tag else known.c_tag or ref.base

    def _leaf(self, ref: RawTypeRef) -> RawTypeRef:
        return resolve_alias(ref, self.unit, self.conv, lambda _raw, _tag="": False)

    def name(self, c_type: str) -> str:
        """The name in btrc: the one in C, or the one that the manifest gives with `of`."""
        name = c_type.rpartition(" ")[2]
        return safe_ident(self.renamed.get(name, name), self.cls.reserved)

    def _known(self, ref: RawTypeRef) -> dict[str, str]:
        """What a convention or the manifest says of a type, or of the type that a pointer goes to."""
        return self.conv.type_maps.get(format_c_abi(ref.base, ref.c_tag, ""), {})

    def c_type(self, ref: RawTypeRef) -> str:
        """The one name that a module has a struct under, or "" for any other type."""
        known = (self.unit.tags if ref.c_tag else self.unit.types).get(ref.base)
        if known is None or known.kind not in STRUCTS or not known.fields or ref.base.startswith(ANON_TAG):
            return ""
        return self.typedefs.get(self._tag(ref)) or format_c_abi(ref.base, ref.c_tag, "")

    def struct(self, ref: RawTypeRef) -> dict | None:
        """The entry of a struct that is a value, or None for any other type."""
        if (c_type := self.c_type(ref)) and c_type not in self.made:
            self.made[c_type] = None
            known = (self.unit.tags if ref.c_tag else self.unit.types)[ref.base]
            kept = known.fields
            if known.kind == "union_agg":  # a value only if the manifest says which member is all of it
                member = self.cls.facts.of("", c_type.rpartition(" ")[2], [each.name for each in kept if each.name])[1]
                kept = [each for each in kept if each.name == member] or [None]
            fields = [None] if self.said("memory", c_type, kept) else [each and self._field(each) for each in kept]
            name = self.name(c_type)
            if all(fields) and name not in self.objects and self.as_in_c(name, fields, known.pack):
                del self.made[c_type]  # a struct comes after those that it has as fields
                self.made[c_type] = {"name": name, "c-type": c_type, "value": True,
                                     "fields": [each for each in fields if each["name"]]}
        return self.made.get(c_type)

    def as_in_c(self, name: str, fields: list[dict], pack: int) -> bool:
        """Whether a struct has the same size in btrc and in C, and each field at the same place. `pack` is the limit
        that the header has for the alignment of its fields, or 0."""
        end, most, c_most = 0, 1, 1
        for each in fields:
            size, align, c_align = self.layouts[each["type"]]
            if not each["name"]:  # a zero-width bit field may force the next member to another boundary
                if end % c_align:
                    return False
                continue
            c_align = min(c_align, pack or c_align)
            start = -(-end // align) * align
            if start != -(-end // c_align) * c_align:
                return False
            end, most, c_most = start + size * elements(each["dims"]), max(most, align), max(c_most, c_align)
        size = -(-end // most) * most
        self.layouts[name] = size, most, c_most
        return end > 0 and size == -(-end // c_most) * c_most

    def make(self, ref: RawTypeRef) -> None:
        """Makes a struct for a program, with all that its fields need: a value, or a class."""
        if self.struct(ref) is None and (c_type := self.c_type(ref)) and c_type not in self.classes:
            self.classes[c_type] = self.name(c_type)
            for each in self.follow(ref, c_type, "memory"):
                self.reach(each.type)

    def follow(self, ref, c_type, skip):
        """The fields whose types the surface needs, apart from those described as plain memory."""
        fields = fields_of(ref, self.unit)
        ignored = self.said(skip, c_type, fields)
        return [each for each in fields if each.name not in ignored]

    def said(self, what: str, c_type: str, fields: list[RawParam | None]) -> set[str]:
        """The names of the fields of a struct of which the manifest says this."""
        names, owner = [each.name for each in fields if each and each.name], c_type.rpartition(" ")[2]
        return {name for name in names if self.cls.facts.of(owner, name, names)[0] == what}

    def _field(self, field: RawParam) -> dict | None:
        ref = self._leaf(field.type)
        if not field.name and field.bits == 0 and (number := self._known(ref).get("to")) in self.cls.surf.ranges:
            return {"name": "", "type": number}
        if not field.name or field.bits is not None or ref.pointers or ref.fn_ptr is not None or 0 in ref.dims:
            return None
        known = self._known(ref)
        if not (value := known.get("element" if ref.dims else "to") or known.get("to") or enum_scalar(
                ref, self.conv, self.unit)) and (inner := self.struct(ref)) is not None:
            value = inner["name"]
        return {"name": field.name, "btrc": safe_ident(field.name, self.cls.reserved), "type": value,
                "dims": ref.dims} if value and value != self.cls.surf.part("module", "rawVoid") else None

    def whole(self, field: RawParam) -> str:
        """The type of a field that says how many there are of something, how large a struct is, or what it is."""
        made = self._field(field)
        check_bind(not made or bool(made["dims"]) or made["type"] not in self.cls.surf.ranges,
                   f"'{field.name}' is said to be a whole number, and it's none")
        return made["type"]

    def reach(self, declared: RawTypeRef, said: str = "") -> None:
        """Makes the struct that a type is or points to, unless the module has that type in another way."""
        ref = self._leaf(declared)
        if (ref.array_len is not None and said) or (ref.pointers and self.c_type(ref) in self.lent):
            return  # an array override or a view takes the place of the struct
        if LEFT_TO_C.fullmatch(said) and ref.pointers < 2 and ref.fn_ptr is None and not (
                self._known(ref) or self.cls.has_handle(ref) or self.cls.has_handle(declared)):
            self.make(ref)

    def lend(self, declared: RawTypeRef, stars: int = 1) -> None:
        """Notes the struct behind a pointer that C gives, and the structs that it leads to in turn."""
        ref = self._leaf(declared)
        if ref.pointers != stars or ref.fn_ptr is not None or not (c_type := self.c_type(ref)) or any(
                self.cls.has_handle(each) for each in (declared, *(
                    RawTypeRef(f"{one.base} *", one.base, 1, c_tag=one.c_tag) for one in (ref, declared)))):
            return
        known = c_type in self.lent
        self.lent[c_type] = self.lent.get(c_type, True) and not ref.is_const
        for each in () if known else self.follow(ref, c_type, "bytes"):
            inner = self._leaf(each.type)
            if inner.pointers or self._field(each) is None:
                self.lend(each.type, min(inner.pointers, 1))

    def names(self, symbol: str, opaque: bool = True) -> bool:
        """Makes the struct that a symbol of the manifest names, if it is one, or if it's a type that is C's own."""
        tag = None if symbol in self.unit.types else self.unit.tags.get(symbol)
        ref = self._leaf(RawTypeRef(symbol, symbol, c_tag=self.conv.first_token(
            "union_kw" if tag.kind == "union_agg" else "struct_kw") if tag else ""))
        if ref.pointers or not (c_type := self.c_type(ref)):
            known = self.unit.types.get(symbol)
            if known is None or known.kind != "type_alias" or not opaque:
                return False
            self.classes[symbol] = self.name(symbol)  # C's own business: memory of its size
            return True
        check_bind(c_type.rpartition(" ")[2] != symbol,
                   f"'{symbol}' is another name of '{c_type}', and that is the one to use")
        self.make(ref)
        return True

    def lent_by(self, fn, said: dict[str, str]) -> None:
        self.lend(fn.result)
        for each in fn.params:
            what, _, name = said.get(each.name, "").partition("handle:")
            struct = name.removesuffix(self.cls.surf.part("struct_view", "name"))
            if what == "out":
                self.lend(each.type, 2)
            elif name != struct and struct in self.unit.types:  # a view that the manifest names
                self.lend(RawTypeRef(f"{struct} *", struct, 1))

    def entries(self) -> list[dict]:
        classes = [{"name": name, "c-type": c_type} for c_type, name in self.classes.items()]
        views = [{"name": self.name(c_type) + self.cls.surf.part("struct_view", "name"), "c-type": c_type,
                  "lent": True, "read-only": not written}
                 for c_type, written in self.lent.items()]
        return [*filter(None, self.made.values()), *views, *classes]


def read(cls, symbols: list[str]) -> tuple[list[dict], list[str]]:
    """The entries of the structs that these symbols name and that their functions take or give, and the other symbols:
    without those that the module has in another way."""
    found, others, functions = Structs(cls), [], []
    for name in symbols:
        said = cls.overrides.get(name, {})
        of = said.get("of", name)
        fn = find_method(cls, of, True) or cls.unit.functions.get(of)
        if fn is None and found.names(of):
            continue
        others.append(name)
        fn = fn or (None if of in cls.unit.consts else find_method(cls, of))
        if fn is not None:
            fn = replace(fn, params=[replace(each, name=each.name or f"arg{at}") for at, each in enumerate(fn.params)])
            given = said.get("parameters", {})
            given = {each.name: given.get(each.name, given.get(f"arg{at}", "")) for at, each in enumerate(fn.params)}
            functions.append((fn, {**given, **cls.facts.of_params(fn, given, cls)}))
    for fn in filter(None, (function_named(each.get("sig-type", ""), cls.unit) for each in cls.callbacks)):
        for each in (fn.result, *(each.type for each in fn.params)):  # a structure comes by its address or by its value
            if found._leaf(each).pointers:
                found.lend(each)
            else:
                found.reach(each)
    for fn, said in functions:
        found.lent_by(fn, said)
    for fn, said in functions:
        found.reach(fn.result)
        for each in fn.params:
            found.reach(each.type, said.get(each.name, ""))
    for name in sorted(found.objects.union(*({of} for of, name in found.renamed.items() if name in found.objects))):
        if not cls.has_handle(RawTypeRef(f"{name} *", name, 1)):  # a COM interface is a struct in C too
            found.names(name, name not in cls.facts.elements)
    return found.entries(), others


def tags_of(unit: RawUnit, said: dict[str, str]) -> dict[str, tuple[str, int]]:
    """The enumerator with the name of each struct: VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO for a VkBufferCreateInfo."""
    facts, plain, ends, made = Facts(said), lambda text: text.replace("_", "").lower(), {}, {}
    for owner, known in unit.types.items() if "own name" in said.values() else ():
        names = [each.name for each in known.fields or () if each.name]
        for each in known.fields or ():
            if not each.name or facts.of(owner, each.name, names)[0] != "own name":
                continue
            kind, struct = plain(each.type.base), plain(owner)
            if kind not in ends:
                ends[kind] = {plain(name)[len(kind):]: (name, value) for name, value in unit.types[
                    each.type.base].variants if plain(name).startswith(kind)}
            places = [at for at in range(1, len(struct)) if kind.startswith(struct[:at]) and struct[at:] in ends[kind]]
            made |= {owner: ends[kind][struct[places[0]:]]} if places else {}
    return made


class Writer:
    """The fields shared by a class that owns a C struct and a view of one that C lends."""

    def __init__(self, structs, entry, classes):
        self.structs, self.cls, self.classes = structs, structs.cls, classes
        self.name, self.c_type, self.surf = entry["name"], entry["c-type"], self.cls.surf
        self.part, self.module = partial(self.surf.part, self.section), partial(self.surf.part, "module")
        self.name_of = partial(safe_ident, reserved=self.cls.reserved | self.reserved)
        tag, _, self.base = self.c_type.rpartition(" ")
        ref = structs._leaf(RawTypeRef(self.base, self.base, c_tag=tag))
        self.fields = {each.name: each for each in fields_of(ref, self.cls.unit) if each.name}
        self.said = {name: self.cls.facts.of(self.base, name, self.fields) for name in self.fields}

    def properties(self):
        made = {name: self.field(each, self.name_of(name), self.cls._resolve_alias(each.type),
                                 self.structs._field(each), *self.said[name]) for name, each in self.fields.items()}
        left = [name for name, written in made.items() if not written]
        return made, self.surf.part("struct_class", "left").format(names=", ".join(left)) if left else ""


class ClassWriter(Writer):
    """Writes the class of a struct that is no value, with a property for each field that btrc has a type for."""

    section = "struct_class"
    reserved = {"length", "start", "view", "byteSize", "rawHandle", "rawHandleRt"}

    def pointer(self, ref: RawTypeRef, kind: str, count: str) -> dict[str, str] | None:
        """What the property of a pointer or of a library's object keeps, and how it gets the address in it."""
        goes = lambda name, raw, address, given="": {"type": name, "raw": raw, "address": self.part(address),
                                                     "zero": zero_literal(self.surf, raw), "given": given}
        if kind == "any":
            return goes(self.part("anyStruct"), self.module("rawPtr"), "ofStruct")
        if ref.pointers == 1 and not count and (own := self.classes.get(self.structs.c_type(ref))):
            return goes(own, self.module("rawPtr"), "ofHandle")  # and not its view, which keeps nothing alive
        if (h := None if ref.dims else named_handle(self.cls, kind, ref, self.name, "") or self.cls._match_handle(
                ref.raw, ref.c_tag)) is not None:
            given = "given" * (h.ownership == "borrowed" and not h.memory)  # C can have written it as well
            return goes(h.name, h.raw_type, "ofHandle", given)
        element = count and ref.pointers == 1 and not ref.dims and (
            self.module("rawByte") if kind == "bytes" else buffer_elem(self.cls, ref))
        return {"type": self.cls._range(element, ref), "address": self.part("ofRange"),
                "raw": self.module("addrType").format(elem=element), "given": "",
                "zero": self.part("nowhere").format(elem=element)} if element else None

    def field(self, each, btrc, ref, value, kind, count) -> bool:
        """Writes what the class has for a field, and returns whether it has anything."""
        at = {"c_type": self.c_type, "btrc": btrc, "owner": self.name}
        write = lambda part, **more: self.part(part).format(field=each.name, **at, **more)
        if ref.fn_ptr is not None or each.bits is not None or 0 in ref.dims:
            return False
        ranges = self.cls.surf.ranges
        limit = ranges[self.structs.whole(self.fields[count])][1] if count else None
        at["limit"] = write("limit", limit=limit) if count and limit < ranges[self.module("rawI64")][1] else ""
        at["counted"] = write("counted", count=self.name_of(count)) if count else ""
        if kind == "memory":
            element = buffer_elem(self.cls, RawTypeRef(f"{ref.base} *", ref.base, 1)) if len(ref.dims) == 1 else ""
            element = element or self.module("rawByte")
            self.members.append(write("memory", type=self.module("rangeType").format(elem=element),
                                      seen="" if element == self.module("rawByte") else write("seen", type=element)))
        elif kind == "own name":
            check_bind(self.base not in self.tags, f"no value of '{ref.base}' has the name of '{self.base}'")
            self.made.append(write("set", type=self.structs.whole(each), value=self.tags[self.base]))
        elif kind == "size":
            self.made.append(write("set", type=(size := self.structs.whole(each)), value=write("size", type=size)))
        elif value and each.name not in self.counts:
            self.members.append(write("number", type=value["type"] + "".join(f"[{n}]" for n in ref.dims)))
        elif value:
            self.counts[each.name].append((write, value["type"]))  # its pointers can come after it
        elif kind == "text" and ref.pointers == 1 and not ref.dims and self.cls._buf_elem(ref) == self.module("rawU16"):
            memory, setter = self.part("ownStart"), ""
            # A const pointer, even one behind a typedef, stays read-only. Its pointee can be const independently.
            if not ref.top_const and (each.type.pointers or not each.type.is_const):
                self.kept.append(write("kept", type=self.module("rangeType").format(elem=self.module("rawU16"))))
                setter = write("wideSet", memory=memory)
            self.members.append(write("wide", memory=memory, set=setter))
        elif self.cls._has_rule("text", ref, "inp"):
            self.kept.append(write("kept", type=self.module("textType")))
            self.members.append(write("text"))
        elif ref.pointers == 2 and count and self.cls._buf_elem(ref) in self.cls.surf.bytes:
            kept = self.module("vecType").format(elem=self.module("textType"))
            self.kept += [write("keptList"), write("kept", type=kept)]
            self.members.append(write("texts"))
            self.counts[count].append(write("least", type=kept))
        elif not ref.pointers and (inner := self.classes.get(self.structs.c_type(ref))):
            self.kept.append(write("inner", type=inner))
            self.made.append(write("make", type=inner, count=elements(ref.dims)))
        elif goes := self.pointer(ref, kind, count):
            self.kept.append(write("kept", type=goes["type"]))
            if goes["given"]:
                null = self.surf.part(
                    "cb", "nullPointerCheck" if goes["raw"] == self.module("rawPtr") else "nullNumberCheck")
                goes["given"] = write("given", none=null, **{key: goes[key] for key in ("type", "raw")})
            self.members.append(write("pointer", **goes))
            if count:
                self.counts[count].append(write("least", type=goes["type"]))
        else:
            return False
        return True

    def text(self, lent: bool, tags: dict[str, int]) -> str:
        self.tags, self.kept, self.made, self.members = tags, [], [], []
        self.counts = {count: [] for _, count in self.said.values() if count}
        _, left = self.properties()
        for found in self.counts.values():
            write, kind = next(each for each in found if type(each) is tuple)
            self.members.append(write("count", type=kind, tests="".join(each for each in found if type(each) is str)))
        links = self.cls.facts.links
        return self.surf.main(self.section).format(
            name=self.name, c_type=self.c_type, implements=self.part("implements") if links else "",
            left=left, kept="".join(self.kept),
            start=self.part("start").format() if links else "", made="".join(self.made),
            members="".join([*self.members, *[self.part("view").format(name=self.name)] * lent]))


def write(cls, structs: list[dict], view_writer) -> list[str]:
    """Writes the classes and views of the module, using one index of the header's types."""
    owners = {each["c-type"].rpartition(" ")[2] for each in structs}
    cls._used_ov |= {name for name, said in cls.overrides.items() if said.get("of") in owners}
    classes = {each["c-type"]: each["name"] for each in structs if not each.keys() & {"value", "lent"}}
    views = {each["c-type"]: each["name"] for each in structs if "lent" in each}
    tags = {owner: number for owner, (_, number) in tags_of(cls.unit, dict(cls.facts.said)).items()}
    types = Structs(cls) if classes or views else None
    blocks = [ClassWriter(types, each, classes).text(each["c-type"] in views, tags)
              for each in structs if each["name"] in classes.values()]
    if blocks:
        blocks[:0] = [cls.surf.part("struct_class", "part"),
                      *[cls.surf.part("struct_class", "anyStructs")] * cls.facts.links]
    return blocks + [view_writer(types, each, views).text(each["read-only"]) for each in structs if "lent" in each]
