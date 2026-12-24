"""The build's queries for the constants of modules and of types.

    const value(path, name)  the whole number that a constant is, for a length and for a proof about an index
    const init(path, name)   whether it is stored in the program before that runs
"""

from . import type_names
from .loader import split
from .symbol_table import usable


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
