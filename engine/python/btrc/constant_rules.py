"""The build's queries for the constants of modules and of types.

    const value(path, name)  the whole number that a constant is, for a length and for a proof about an index
    const init(path, name)   whether it is stored in the program before that runs

And whether the target can write a value as data, for one that is stored so.
"""

import functools

from . import type_names
from .inference import Core
from .loader import HELPER, Language, split
from .symbol_table import CheckError, usable
from .templates import Slot


class Constants:
    def rules(self) -> dict:
        return {**super().rules(), "const value": self.const_value, "const init": self.const_static}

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

    def const_static(self, path: str, word: str, seen: tuple = ()):
        """Whether a module constant emits as a target compile-time static initializer."""
        if (path, word) in seen:
            return False
        [decl] = yield [("declaration", path, word, 0)]
        if decl is None or decl["declares"].get("kind") != "Variable":
            return False
        [made] = yield [("check", path, word, 0)]
        if not made or made["diagnostics"] or not made.get("static_ok"):
            return False
        if not (refs := made.get("const_refs")):
            return True
        vars_map, table = yield [("variables", path), ("table",)]
        asked = [(table["names"][vars_map[r]["module"]], r) for r in refs if r in vars_map]
        oks = yield [("const init", other, r, (*seen, (path, word))) for other, r in asked]
        return all(oks)


def static_init_cat(language: Language, target=None) -> str | None:
    """Category required by mutable static member variables (for example `staticInit`), if supported."""
    mem = {p.kind for f in language.features if "TypeName" in f.declares for p in f.parameters if p.takes == "code"}
    for f in language.features:
        if f.body is None and f.kind in mem and "Variable" in f.declares:
            vp = next((p for p in f.parameters if p.has("declares") and p.takes == "Variable"), None)
            val = next((p for p in f.parameters if p.takes == "value"), None)
            if vp is not None and not vp.has("immutable") and val is not None:
                if target is not None and all(e.partial for e in target.emits.get(f.name, ())):
                    return None
                return f.generics.get(val.kind)
    return None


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
