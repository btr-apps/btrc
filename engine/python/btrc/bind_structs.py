"""C structs as the header has them. A struct that a bound function takes or gives is made with all of its fields, in
their order and with their names. This reads those that hold only numbers, `bool` and such structs."""

from __future__ import annotations

from functools import partial

from .bind_checks import in_c
from .bind_rules import enum_scalar, format_c_abi, resolve_alias, safe_ident
from .conventions import ANON_TAG, RawTypeRef

LEFT_TO_C = ("", "nullable", "out")  # what a manifest may say of a parameter whose struct comes from the header


class Structs:
    """The entries of a module's structs, by the C type. An entry has the form of `[[native.bindings.records]]`."""

    def __init__(self, cls):
        self.cls, self.conv, self.unit = cls, cls.conv, cls.unit
        self.made: dict[str, dict | None] = {}
        self.typedefs: dict[str, str] = {}  # a name for each tag that has one, the tag's own if that's a typedef too
        for name, each in cls.unit.types.items():
            to = each.target
            tag = each.c_tag if each.kind == "aggregate" else to.base if (
                to and to.c_tag and not to.pointers and to.array_len is None and to.fn_ptr is None) else ""
            if tag and (name == tag or tag not in self.typedefs):
                self.typedefs[tag] = name

    def _leaf(self, ref: RawTypeRef) -> RawTypeRef:
        return resolve_alias(ref, self.unit, self.conv, lambda _raw, _tag="": False)

    def _known(self, ref: RawTypeRef) -> dict[str, str]:
        """What a convention or the manifest says of a type, or of the type that a pointer goes to."""
        return self.conv.type_maps.get(format_c_abi(ref.base, ref.c_tag, ""), {})

    def struct(self, ref: RawTypeRef) -> dict | None:
        """The entry of a struct's type, or None for a type that is something else or has a field that no number is."""
        known = (self.unit.tags if ref.c_tag else self.unit.types).get(ref.base)
        if known is None or known.kind != "aggregate" or not known.fields or ref.base.startswith(ANON_TAG):
            return None
        typedef = self.typedefs.get(ref.base if ref.c_tag else known.c_tag)
        c_type = typedef or format_c_abi(ref.base, ref.c_tag, "")
        if c_type not in self.made:
            self.made[c_type] = None
            fields = [each.bits is None and self._field(each.name, each.type) for each in known.fields]
            if all(fields):
                del self.made[c_type]  # a struct comes after those that it has as fields
                self.made[c_type] = {"name": safe_ident(typedef or ref.base, self.cls.reserved), "c-type": c_type,
                                     "by-value": True, "whole": True, "fields": fields}
        return self.made[c_type]

    def _field(self, name: str, declared: RawTypeRef) -> dict | None:
        ref = self._leaf(declared)
        if not name or ref.pointers or ref.array_len is not None or ref.fn_ptr is not None:
            return None
        made = self._known(ref).get("to") or enum_scalar(ref, self.conv, self.unit)
        if not made and (inner := self.struct(ref)) is not None:
            made = inner["name"]
        c_type = made and in_c(self.conv, self.unit, declared, {}, partial(self.cls.surf.part, "module"))
        return {"name": name, "btrc": safe_ident(name, self.cls.reserved), "type": made,
                "c-type": c_type} if made else None

    def of_function(self, fn, said: dict[str, str]) -> None:
        for name, declared in [("", fn.result), *((each.name, each.type) for each in fn.params)]:
            ref = self._leaf(declared)
            known = self._known(ref) or self.cls.has_handle(ref) or self.cls.has_handle(declared)
            if not known and ref.pointers < 2 and ref.array_len is None and ref.fn_ptr is None and said.get(
                    name, "") in LEFT_TO_C:
                self.struct(ref)


def plain(cls, symbols: list[str]) -> list[dict]:
    """The structs of numbers that these functions name, without those that the module has in another way."""
    found = Structs(cls)
    for name in symbols:
        if (fn := cls.unit.functions.get(name)) is not None:
            found.of_function(fn, (cls.overrides.get(name) or cls.overrides.get(fn.name) or {}).get("parameters", {}))
    return [each for each in found.made.values() if each]
