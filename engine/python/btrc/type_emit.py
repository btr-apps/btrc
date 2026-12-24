"""Types in a target's code: their names, their named templates and the helpers that are written for a type."""

from . import layout
from .loader import HELPER, TYPE_NAME, Type
from .reader import LanguageError
from .symbol_table import value_parts
from .templates import Slot


class TypeWriter:
    """Writes types for a `Writer`."""

    def symbol(self, type: Type) -> str:
        """The name in the target of a type that a program declares. An instance of a generic class
        has its type arguments in its name, as an instance of a generic function has."""
        return self.target.symbol(type.module, type.word, [*type.arguments.values()])

    def type(self, name: str, named: str | None, value: str = "", number: str = "") -> str:
        """A type in the target's code, or one of its named templates, filled: how the type is
        written, or how its values are retained and released, where {value} is the value and {n}
        tells one statement's temporaries apart."""
        if name in self.target.types:
            emit, needed, needs = self.target.types[name]
            self.includes.update(needed)
            self.needs.update(dict.fromkeys(needs))
            return emit.named[named] if named else emit.text()
        type = self.types[name]
        if name.isdecimal():
            return name
        if type.base_type is not None:
            return self.type(type.base_type, named, value, number)
        emit = self.target.type_emit(type, self.types, self.current_word)
        if type.instance_of is None:
            symbol, template = self.symbol(type), emit.named.get(named or "type")
            self.uses.add((type.module, type.word, 0, *type.arguments.values()))
        else:
            template, symbol = emit.named.get(named) if named else emit.template, self.target.identifier(name)
            if template is None and emit.template.passthrough and emit.template.slots[0].name in type.arguments:
                return self.type(type.arguments[emit.template.slots[0].name], named, value, number)  # like that type
        if template is None:
            raise LanguageError(f"{self.target.name}: '{emit.name}' has no `{named}`, which '{type.word}' needs")

        extra_deps: list[str] = []

        def fill(slot: Slot) -> str:
            return self.type_fill(type, slot, value, number, symbol, extra_deps)

        text = template.fill(fill)
        self.includes.update(emit.includes)
        filled_needs = [(section, needed.fill(fill)) for section, needed in (emit.needs if type.instance_of else [])]
        meta = (symbol, tuple(sorted({*self.type_deps(type), *extra_deps}))) if type.instance_of else None
        for section, body in filled_needs:
            self.needs[section, body] = meta
        return text

    def value_dep(self, name: str) -> str | None:
        """Symbol of a non-heap type whose layout/helpers must precede anything containing it by value."""
        found = self.types.get(name)
        if found is None or found.heap or found.native:
            return None
        if found.instance_of is not None:
            return self.target.identifier(found.name)
        return self.symbol(found) if found.shape is not None else None

    def type_deps(self, type: Type) -> list[str]:
        """Symbols whose layouts/helpers must precede `type`'s own layout/helpers."""
        deps: set[str] = set()
        if type.instance_of is not None:
            for arg in type.arguments.values():
                for each in (arg if isinstance(arg, tuple) else (arg,)):
                    if dep := self.value_dep(each):
                        deps.add(dep)
        elif type.shape is not None:
            if type.extends and (parent := self.types.get(type.extends)) is not None:
                deps.add(self.symbol(parent))
            deps.update(dep for ft in value_parts(type) if (dep := self.value_dep(ft)))
        return sorted(deps)

    def type_fill(self, type: Type, slot: Slot, value: str, number: str, symbol: str, deps: list[str]) -> str:
        """Fills one slot of a type's template, including nested generic types like `{Vec4<T>}`."""
        if slot.name == HELPER:
            return self.helper(slot.named)
        if slot.name in type.arguments:
            arg = type.arguments[slot.name]
            if isinstance(arg, tuple):
                items = [t for i, each in enumerate(arg) if (t := self.type_helper(slot.named, each, str(i)))]
                joined = "".join(slot.separator + t for t in items) if slot.prefix else slot.separator.join(items)
                return joined or slot.empty
            return self.type_helper(slot.named, arg)
        if "<" in slot.name:
            sub = TYPE_NAME.sub(lambda m: type.arguments.get(m.group(), m.group()), slot.name)
            flat = self.target.language.flat(sub)
            if dep := self.value_dep(flat):
                deps.append(dep)
            return self.type(flat, slot.named)
        if slot.name in ("stride", "align"):
            sz, al = layout.type_layout(self.types, type.name)
            return str(sz if slot.name == "stride" else al)
        return {"value": value, "n": number}.get(slot.name, symbol)

    def type_helper(self, name: str | None, type_name: str, number: str = "") -> str:
        """Fills a helper that is written for a type, or one of the type's own named templates."""
        if name not in self.target.type_helpers:
            return self.type(type_name, name)
        found = self.types[type_name]
        emit = next(each for each in self.target.type_helpers[name] if all(each.takes(g, found) for g in each.when))
        self.includes.update(emit.includes)

        def fill(slot: Slot) -> str:
            if slot.name == HELPER:
                return self.helper(slot.named)
            if slot.name == emit.param:
                return self.type(type_name, slot.named)
            return number

        for section, needed in emit.needs:
            self.needs[section, needed.fill(fill)] = None
        return emit.template.fill(fill)
