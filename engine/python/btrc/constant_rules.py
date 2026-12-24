"""The build's queries for the constants of modules and of types, and for the other names of types.

    const value(path, name)  the whole number that a constant is, for a length and for a proof about an index
    const init(path, name)   whether it is stored in the program before that runs
    alias(path, name)        the type that another name for one stands for

And whether the target can write a value as data, for one that is stored so.
"""

import functools

from . import type_names
from .inference import Core
from .loader import HELPER, TYPE_NAME, Language, split
from .symbol_table import CheckError, full, usable
from .templates import Slot


class Constants:
    def rules(self) -> dict:
        return {**super().rules(), "const value": self.const_value, "const init": self.const_static,
                "alias": self.alias}

    def stored(self, type: str) -> bool:
        """Whether a constant of a type is data in the program: an array is, whose type has its length."""
        generic = self.language.generic.get(split(type)[0])
        return generic is not None and generic.layout is not None and generic.layout[0] in generic.generics

    def const_value(self, path: str, word: str, seen: tuple = ()):
        """The whole number that a constant of a module or of a type is, if it is written as numbers, other such
        constants and the steps of @bounds, and none of them leaves the range of their types."""
        [own] = yield [("module variables", path)]
        if (path, word) in seen or not (text := own.get(word, {}).get("whole")):
            return None
        names, files, others = type_names.names(text), [path], []
        if names:
            scope, table = yield [("scope", path), ("table",)]
            files += reversed(scope["visible"])
            others = yield [("module variables", each) for each in files]
        found = [next(((file, there[name]["type"]) for file, there in zip(files, others)
                       if name in there and usable(table, path, file, there[name])), None) for name in names]
        if None in found:
            return None
        values = yield [("const value", file, name, (*seen, (path, word))) for name, (file, _) in zip(names, found)]
        return type_names.whole(self.language.types, text, dict(zip(names, values)),
                                [own[word]["type"], *(type for _, type in found)])

    def alias(self, path: str, word: str, seen: tuple = ()):
        """The type that an alias stands for. One that stands for itself stays a name, which is no type."""
        [own] = yield [("exported types", path)]
        if (path, word) in seen:
            return word
        found = yield from self.nameable(path)
        return full((yield from self.aliased(found, own[word]["alias"], (*seen, (path, word)))), own[word]["alias"])

    def aliased(self, found: dict, text: str | None = None, seen: tuple = ()):
        """What a module can name, with the types of its aliases, or of those that are in a text."""
        words = [word for word, each in found.items() if isinstance(each[2], str)
                 and (text is None or word in TYPE_NAME.findall(text))]
        targets = yield [("alias", found[word][0], word, seen) for word in words]
        return {**found, **{word: [*found[word][:2], each] for word, each in zip(words, targets)}}

    def nameable(self, path: str):
        """What a module can name, as `types` has it, with the type of an alias as it is written."""
        scope, table, own = yield [("scope", path), ("table",), ("exported types", path)]
        others = yield [("exported types", other) for other in scope["visible"]]
        found = {}
        for other, declared in zip([*scope["visible"], path], [*others, own]):
            for word, type in declared.items():
                if usable(table, path, other, type):
                    found[word] = [other, table["modules"][other], type.get("length", type.get("alias"))]
        return found

    def const_static(self, path: str, word: str, seen: tuple = ()):
        """Whether a module constant emits as a target compile-time static initializer."""
        if (path, word) in seen:
            return False
        [decl] = yield [("declaration", path, word, 0)]
        if decl is None or decl["declares"].get("kind") != "Variable":
            return False
        [made] = yield [(*self.on, "check", path, word, 0)]
        if not made or made["diagnostics"] or not made.get("static_ok"):
            return False
        if not (refs := made.get("const_refs")):
            return True
        vars_map, table = yield [("variables", path), ("table",)]
        asked = [(table["names"][vars_map[r]["module"]], r) for r in refs if r in vars_map]
        return all((yield [(*self.on, "const init", other, r, (*seen, (path, word))) for other, r in asked]))


@functools.cache
def _inits(target, count: int) -> list:
    """The templates for one kind of type that have a form for data, of all those that a target has now."""
    return [e for emits in target.emits.values() for e in emits
            if not e.partial and len(e.when) == 1 and "init" in e.named]


def static_node_ok(core: Core, types, target, ok_ctor: bool) -> bool:
    """Whether `core` emits as a target compile-time constant expression without runtime helper calls."""
    if core.feature.assigns or core.feature.otherwise or core.feature.generated == "defaultArgument" or (
            core.feature.annotation("extern")):
        return False
    type = types.get(core.type) if types is not None and core.type else None
    form = target is not None and type is not None and any(  # whether its type has one for data
        each.takes(next(iter(each.when)), type) for each in _inits(target, len(target.emits)))
    if ok_ctor and not form:
        return True
    try:
        emit = target.type_emit(type, types, core.word) if ok_ctor else target.emit(core, types)
    except CheckError:
        return False
    if ok_ctor:
        return "braceInit" in emit.named
    init = emit.named.get("init")
    if init is None and (emit.needs or emit.around or form) or emit.partial:
        return False
    calls = [part for _, line in (init or emit.template).lines for part, after in zip(line, [*line[1:], ""])
             if isinstance(part, Slot) and (
                 part.name == HELPER or part.named and isinstance(after, str) and after.lstrip().startswith("("))]
    return not calls
