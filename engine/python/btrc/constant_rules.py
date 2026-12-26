"""The build's queries for the constants of modules and of types, and for the other names of types.

    const value(path, name)  the whole number that a constant is, for a length and for a proof about an index, or the
                             text in quotes, for a branch of a `switch`
    alias(path, name)        the type that another name for one stands for

And whether the target can write a value as data, for one that is stored so, and what the constants of a program need of
each other: effect_graph.verify finds one that needs itself.
"""

import functools

from . import layout, type_names
from .flow_analysis import every, marked, origin
from .inference import Core
from .loader import HELPER, TYPE_NAME
from .symbol_table import CheckError, Local, full, usable
from .templates import Slot


class Constants:
    def rules(self) -> dict:
        return {**super().rules(), "const value": self.const_value, "alias": self.alias}

    def const_value(self, path: str, word: str, seen: tuple = ()):
        """The whole number that a constant of a module or of a type is, if it is written as numbers, other such
        constants and the steps of @bounds, and none of them leaves the range of their types. A text is as written."""
        [own] = yield [("module variables", path)]
        if (path, word) in seen or not (text := own.get(word, {}).get("whole")):
            return None
        if text.startswith('"'):
            return text
        names, files, others = type_names.names(text), [path], []
        if names:
            table = yield from self.near(path)
            [scope] = yield [("scope", path)]
            files += reversed(scope["visible"])
            others = yield [("module variables", each) for each in files]
        found = [next(((file, there[name]["type"]) for file, there in zip(files, others)
                       if name in there and usable(table, path, file, there[name])), None) for name in names]
        if None in found:
            return None
        values = yield [("const value", file, name, (*seen, (path, word))) for name, (file, _) in zip(names, found)]
        if any(isinstance(each, str) for each in values):  # another text's name
            return values[0] if text == names[0] else None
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
        table = yield from self.near(path)
        scope, own = yield [("scope", path), ("exported types", path)]
        others = yield [("exported types", other) for other in scope["visible"]]
        found = {}
        for other, declared in zip([*scope["visible"], path], [*others, own]):
            for word, type in declared.items():
                if usable(table, path, other, type):
                    found[word] = [other, table["modules"][other], type.get("length", type.get("alias"))]
        return found


def needs(checker, declaration: Core) -> list[list]:
    """The constants that a declaration makes, each as its name, its token and the constants that its value reads."""
    language, out = checker.language, []
    for node in every(declaration):
        if "Variable" in node.feature.declares and node.feature.kind in language.structural:
            name, inside = marked(node, "declares"), [one for one in every(node) if one is not node]
            reads = {(each.module, each.text) for one in inside for each in one.values if isinstance(each, Local)}
            reads |= {(named.owner.module, f"{named.owner.word}.{named.name}") for one in inside
                      if (named := layout.static_field(checker.types, one)) and named.constant}
            owner = "" if node.feature.kind == language.top else f"{checker.table.own['name']}."
            out.append([owner + name.text, origin(node.word), sorted(map(list, reads), key=str)])
    return [each for each in out if each[2]]


@functools.cache
def _inits(target, count: int) -> list:
    """The templates for a value of one kind of type that have a form for data, of all those that a target has now."""
    return [e for name, emits in target.emits.items() for e in emits if not e.partial and "init" in e.named
            and [*e.when] == [target.language.by_name[name].result]]


def form(target, type) -> bool:
    """Whether the target writes a value of this type as data in another way than in code."""
    return target is not None and type is not None and any(
        each.takes(next(iter(each.when)), type) for each in _inits(target, len(target.emits)))


def static_node_ok(core: Core, types, target, ok_ctor: bool) -> bool:
    """Whether `core` emits as a target compile-time constant expression without runtime helper calls."""
    if core.feature.assigns or core.feature.otherwise or core.feature.generated == "defaultArgument" or (
            core.feature.annotation("extern")):
        return False
    type = types.get(core.type) if types is not None and core.type else None
    own = form(target, type)
    if ok_ctor and not own:
        return True
    try:
        emit = target.type_emit(type, types, core.word) if ok_ctor else target.emit(core, types)
    except CheckError:
        return False
    if ok_ctor:
        return "braceInit" in emit.named
    init = emit.named.get("init")
    if init is None and (emit.needs or emit.around or own) or emit.partial:
        return False
    calls = [part for _, line in (init or emit.template).lines for part, after in zip(line, [*line[1:], ""])
             if isinstance(part, Slot) and (
                 part.name == HELPER or part.named and isinstance(after, str) and after.lstrip().startswith("("))]
    return not calls
