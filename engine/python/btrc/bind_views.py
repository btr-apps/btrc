"""The views of C structs that C lends: a pointer that a function gives, that a callback gets, or in another view.

A view is a btrc struct with the address, so that realtime code can use it. It has a property for each field, as the
class of a struct that a program makes has (bind_structs.py), but it keeps nothing alive: C says how long the memory is
there."""

from functools import partial

from .bind_structs import Writer, elements
from .conventions import RawTypeRef


class ViewWriter(Writer):
    """Writes the view of one struct."""

    section = "struct_view"
    reserved = {"length", "getUnchecked", "rawHandle", "rawHandleRt"}

    def field(self, each, btrc, ref, value, kind, count) -> str:
        """The property of a field, or "" if btrc has no type for it."""
        at = dict(c_type=self.c_type, field=each.name, btrc=btrc)
        write = lambda part, **more: self.part(part).format(**at, **more)
        length = (write("count", count=count, type=self.structs.whole(self.fields[count])) if count
                  else elements(ref.dims))
        if ref.fn_ptr is not None or each.bits is not None or 0 in ref.dims and not count:
            return ""
        if len(ref.dims) == 1 and ref.base == "char" and not count:
            self.cls.used_views.add(view := self.surf.part("cb", "readViewName"))
            return write("letters", type=view, length=length)
        if value and not (ref.dims and count):
            made = value["type"] + "".join(f"[{n}]" for n in ref.dims)
            return write("number", type=made, set="" if self.read_only else write("set", type=made))
        if kind == "text" and ref.pointers == 1 and not ref.dims and self.cls._buf_elem(ref) == self.module("rawU16"):
            of_class = partial(self.surf.part, "struct_class")
            return of_class("wide").format(**at, memory=of_class("lentStart"), set="")
        if ref.pointers == 1 and not ref.dims and (kind == "bytes" or kind == "count" and self.cls._buf_elem(ref)):
            view = self.surf.part("cb", "readViewName" if ref.is_const else "writeViewName")
            self.cls.used_views.add(view)
            if kind == "count" and self.cls.conv.type_maps.get(ref.base, {}).get("to") != self.module("rawVoid"):
                element = self.cls._c_abi(RawTypeRef(ref.base, ref.base, c_tag=ref.c_tag))
                length += self.surf.part("cb", "viewSize").format(c_type=element)
            return write("memory", type=view, length=length)
        if self.cls._has_rule("text", ref, "inp"):
            return write("text")
        if ref.pointers < 2 and (view := self.classes.get(self.structs.c_type(ref))):
            return write("there" if ref.pointers else "inside", type=view, length=length)
        return ""

    def text(self, read_only) -> str:
        self.read_only = read_only
        made, left = self.properties()
        return self.surf.main(self.section).format(name=self.name, c_type=self.c_type,
                                                   members="".join(made.values()), left=left)
