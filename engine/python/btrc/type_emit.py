"""Types in a target's code: their names, their named templates and the helpers that are written for a type."""

from . import layout, read_only, releases
from .loader import HELPER, Type, renamed
from .reader import LanguageError
from .symbol_table import value_parts
from .templates import WRITTEN, Emit, Slot


class TypeWriter:
    """Writes types for a `Writer`."""

    def symbol(self, type: Type) -> str:
        """The name in the target of a type that a program declares. An instance of a generic class
        has its type arguments in its name, as an instance of a generic function has."""
        return self.target.symbol(type.module, type.word, [*type.arguments.values()])

    def type(self, name: str, named: str | None, value: str = "", number: str = "") -> str:
        """A type in the target's code, or one of its named templates, filled: how the type is
        written, or how its values are retained and released, where {value} is the value and {n}
        tells one statement's temporaries apart. `spelled` is the type as a program writes it, and `identifier` a name
        for it in the target's code."""
        if named in WRITTEN:
            return self.target.escape(self.target.language.spell(name)) if named == WRITTEN[0] else (
                self.target.identifier(name))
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
        if type.instance_of is not None:
            name = read_only.stored(self.types, name)
            type = self.types[name]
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
        if type.instance_of:
            filled = [(section, needed.fill(fill)) for section, needed in emit.needs]
            meta = symbol, tuple(sorted({*self.type_deps(type), *extra_deps}))
            self.needs.update(dict.fromkeys(filled, meta))
        return text

    def value_dep(self, name: str) -> str | None:
        """Symbol of a non-heap type whose layout/helpers must precede anything containing it by value."""
        found = self.types.get(name)
        found = found and self.types.get(found.base_type) or found
        if found is None or found.heap or found.native or found.instance_of is None and found.shape is None:
            return None
        return self.symbol(found) if found.instance_of is None else self.target.identifier(
            read_only.stored(self.types, found.name))

    def type_deps(self, type: Type) -> list[str]:
        """Symbols whose layouts/helpers must precede `type`'s own layout/helpers."""
        inside = releases.arguments(type) if type.instance_of is not None else value_parts(type)
        deps = [self.value_dep(each) for each in inside]
        if type.instance_of is None and type.shape is not None and type.extends and self.types.get(type.extends):
            deps.append(self.symbol(self.types[type.extends]))
        return sorted({*filter(None, deps)})

    def type_fill(self, type: Type, slot: Slot, value: str, number: str, symbol: str, deps: list[str]) -> str:
        """Fills one slot of a type's template, including nested generic types like `{Vec4<T>}`."""
        if slot.name == HELPER:
            return self.helper(slot.named)
        if slot.name in type.arguments:
            arg = type.arguments[slot.name]
            if isinstance(arg, tuple):
                items = [t for i, each in enumerate(arg) if (t := self.type_helper(slot.named, each, str(i)))]
                return slot.joined(items)
            return self.type_helper(slot.named, arg)
        if "<" in slot.name:
            flat = self.target.language.flat(renamed(slot.name, type.arguments))
            if dep := self.value_dep(flat):
                deps.append(dep)
            return self.type(flat, slot.named)
        if slot.name in ("stride", "align"):
            return str(layout.type_layout(self.types, type.name)[slot.name == "align"])
        return {"value": value, "n": number}.get(slot.name, symbol)

    def addressed(self, emit: Emit, named: str, type_name: str, value: str, **given: str) -> str:
        """What the template of a parameter that gets an address has for reading it, or for giving it a value."""
        given["name"] = value
        return emit.named[named].fill(lambda slot: given.get(slot.name) or self.type(type_name, slot.named))

    def type_helper(self, name: str | None, type_name: str, number: str = "", offset: int = 0) -> str:
        """Fills a helper that is written for a type, or one of the type's own named templates. `number` is the place of
        a value in the one that it is in, or its name, and `offset` how many bytes come before it."""
        if name not in self.target.type_helpers:
            return self.type(type_name, name)
        found = self.types[type_name]
        emit = next(each for each in self.target.type_helpers[name] if each.suits(self.types, lambda _: type_name))
        self.includes.update(emit.includes)

        def fill(slot: Slot) -> str:
            if slot.name == HELPER:
                return self.helper(slot.named)
            if slot.name == emit.param:
                return self.type_helper(slot.named, type_name)
            if slot.name == "fields":
                return slot.separator.join(self.type_helper(slot.named, *each) for each in layout.packed(
                    self.types, type_name))
            if slot.name == "count":
                return str(layout.length(self.types, type_name))
            sizes = {"size": layout.type_layout(self.types, type_name, True)[0], "offset": offset}
            return str(sizes.get(slot.name, number))

        for section, needed in emit.needs:
            self.needs[section, needed.fill(fill)] = None
        return emit.template.fill(fill)
