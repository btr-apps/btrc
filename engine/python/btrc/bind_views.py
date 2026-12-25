"""The views of C structs that C lends: a pointer that a function gives, that a callback gets, or in another view.

A view is a btrc struct with the address, so that realtime code can use it. It has a property for each field, as the
class of a struct that a program makes has (bind_structs.py), but it keeps nothing alive: C says how long the memory is
there."""

from functools import partial, reduce

from .bind_rules import fields_of, safe_ident
from .bind_structs import Facts, Structs
from .conventions import RawParam, RawTypeRef


class ViewWriter:
    """Writes the view of one struct."""

    def __init__(self, cls, facts: Facts, entry: dict, views: dict[str, str]):
        self.cls, self.views, self.structs, self.entry = cls, views, Structs(cls), entry
        self.part = partial(cls.surf.part, "struct_view")
        tag, _, base = entry["c-type"].rpartition(" ")
        self.fields = fields_of(self.structs._leaf(RawTypeRef(base, base, c_tag=tag)), cls.unit)
        names = [each.name for each in self.fields if each.name]
        self.said = {name: facts.of(base, name, names) for name in names}

    def field(self, each: RawParam, btrc: str) -> str:
        """The property of a field, or "" if btrc has no type for it."""
        ref, (kind, count) = self.cls._resolve_alias(each.type), self.said[each.name]
        value = self.structs._field(each)
        at = dict(c_type=self.entry["c-type"], field=each.name, btrc=btrc)
        write = lambda part, **more: self.part(part).format(**at, **more)
        if count:
            counted = next(field for field in self.fields if field.name == count)
            length = write("count", count=count, type=self.structs.whole(counted))
        else:
            length = reduce(lambda a, b: a * b, ref.dims, 1)
        if ref.fn_ptr is not None or each.bits is not None or 0 in ref.dims and not count:
            return ""
        if len(ref.dims) == 1 and ref.base == "char" and not count:
            self.cls.used_views.add(view := self.cls.surf.part("cb", "readViewName"))
            return write("letters", type=view, length=length)
        if value and not (ref.dims and count):
            made = value["type"] + "".join(f"[{n}]" for n in ref.dims)
            return write("number", type=made, set="" if self.entry["read-only"] else write("set", type=made))
        if kind == "text" and ref.pointers == 1 and not ref.dims and self.cls._buf_elem(ref) == self.cls._mp("rawU16"):
            of_class = partial(self.cls.surf.part, "struct_class")
            return of_class("wide").format(**at, memory=of_class("lentStart"), set="")
        if ref.pointers == 1 and not ref.dims and (kind == "bytes" or kind == "count" and self.cls._buf_elem(ref)):
            view = self.cls.surf.part("cb", "readViewName" if ref.is_const else "writeViewName")
            self.cls.used_views.add(view)
            if kind == "count" and self.cls.conv.type_maps.get(ref.base, {}).get("to") != self.cls._mp("rawVoid"):
                element = self.cls._c_abi(RawTypeRef(ref.base, ref.base, c_tag=ref.c_tag))
                length += self.cls.surf.part("cb", "viewSize").format(c_type=element)
            return write("memory", type=view, length=length)
        if self.cls._has_rule("text", ref, "inp"):
            return write("text")
        if ref.pointers < 2 and (view := self.views.get(self.structs.c_type(ref))):
            return write("there" if ref.pointers else "inside", type=view, length=length)
        return ""

    def text(self) -> str:
        own = self.cls.reserved | {"length", "getUnchecked", "rawHandle", "rawHandleRt"}
        made = {each.name: self.field(each, safe_ident(each.name, own)) for each in self.fields if each.name}
        left = [name for name, text in made.items() if not text]
        return self.cls.surf.main("struct_view").format(
            name=self.entry["name"], c_type=self.entry["c-type"], members="".join(made.values()),
            left=self.cls.surf.part("struct_class", "left").format(names=", ".join(left)) if left else "")


def write(cls, facts: Facts, structs: list[dict]) -> list[str]:
    """The views of a module."""
    views = {each["c-type"]: each["name"] for each in structs if "lent" in each}
    return [ViewWriter(cls, facts, each, views).text() for each in structs if "lent" in each]
