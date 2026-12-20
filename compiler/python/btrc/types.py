"""What each piece of a unit means, and the type of each expression.

A unit's tree goes in. What comes out holds core features only, each with the type that every one
of its type parameters stands for: the tree that the target's templates are filled from.

A node is read in two steps. First its expressions are checked, each by itself, and every overload
of its pattern is tried on them: one fits when its words name what they should and each expression
can have the type its hole asks for. Then the one that fits declares what it declares and checks
the code in its holes, in the pattern's order, so each piece of code sees the names before it. An
expression that follows code in the pattern can use what that code declares, so it is checked with
the code, in its turn, and takes no part in choosing the overload.

An expression whose type nothing inside it settles, like a number, waits. The overload it fills
settles it, or waits in turn for the place it lands in.
"""

from __future__ import annotations

from . import lowering
from .loader import VALUE, Feature, Language, a
from .symbol_table import CheckError, Frame, Local, SymbolTable, Word
from .parser import HOLE, MANY


class Core:
    """A feature put to use, a core one once its unit is checked. `values` holds what fills each of
    its holes: a Core, a list of them, or what the hole's word names: a variable, a function, or
    the word itself."""
    __slots__ = ("feature", "values", "word", "types", "type", "open", "category", "waiting")

    def __init__(self, feature: Feature, values: list, word: Word):
        self.feature, self.values, self.word = feature, values, word
        self.types: dict[str, str] = {}  # the type each type parameter stands for here
        self.type: str | None = None  # an expression's type, once it has one
        self.open: str | None = None  # the type parameter its type still waits on
        self.category: str | None = None  # what that type has to be
        self.waiting: list[tuple] = []  # (type parameter, an expression or a number that takes its type)

    def shown(self) -> str:
        """Its type as a message says it, or what it can still become."""
        return self.type or a(self.category or "value")


class Checker:
    def __init__(self, language: Language, table: SymbolTable):
        self.language, self.table = language, table
        self.result: str | None = None  # the type the unit's function gives
        self.declared: Word | None = None  # the word that names that function
        self.colors = 0  # the shorthands this unit has used so far: each use colors the words of its body

    def unit(self, tree: list) -> Core:
        return self.piece(tree, Frame(0, None, [], None))

    def piece(self, node: list, frame: Frame) -> Core:
        if node[0] == HOLE:
            return self.put(node, frame)
        overloads = self.language.grammar.patterns[node[1]]
        first, word = overloads[0], Word("", node[2], frame)
        given = self.given(first, node[4], frame)
        called = [each for index, each in zip(first.order, given)
                  if first.holes[index].takes == "Function" and not first.holes[index].has("declares")]
        if called and called[0].text not in self.table.functions:
            raise CheckError(called[0], "E0101", f"unknown name '{called[0].text}'")
        tried = []
        for feature in overloads:
            pieces = [None] * len(given)
            for index, each in zip(feature.order, given):
                pieces[index] = each
            for function in self.table.functions[called[0].text] if called else [None]:
                tried.append(self.fit(Core(feature, list(pieces), word), function))
        fits = [core for core in tried if isinstance(core, Core)]
        fewest = min((len(core.feature.generics) for core in fits), default=0)
        fits = [core for core in fits if len(core.feature.generics) == fewest]  # of several, those that say most
        if len(fits) == 1:
            return self.commit(fits[0])
        where, label = (called[0], called[0].text) if called else (word, first.label)
        if fits:
            raise CheckError(where, "E0107", f"'{label}' could mean more than one declaration here")
        precise = [miss for miss in tried if miss.code != "E0103"]
        if precise or (len(tried) == 1 and first.sort != VALUE):
            raise (precise or tried)[0]
        found = [each for piece in given for each in (piece if isinstance(piece, list) else [piece])]
        described = ", ".join(each.shown() for each in found if isinstance(each, Core))
        raise CheckError(where, "E0106", f"no '{label}' takes ({described})")

    def given(self, feature: Feature, pieces: list, frame: Frame) -> list:
        """A node's pieces as every overload of its pattern reads them, in the pattern's order: its
        expressions checked, its words as words, and its code as written, since what code means
        depends on what is declared before it. So does an expression that follows code."""
        found, waits = [], False
        for index, piece in zip(feature.order, pieces):
            takes = feature.holes[index].takes
            if takes == "code" or (waits and takes == "value"):
                found.append((piece, frame))
                waits = True
            elif takes in ("value", "Arguments"):
                found.append(self.code(piece, frame))
            elif piece[0] == HOLE:
                found.append(frame.passed[piece[1]])
            else:
                found.append(Word(piece[2], piece[1], frame))
        return found

    def code(self, piece: list, frame: Frame) -> Core | list[Core]:
        """Checks what fills a hole: one piece, or each of several. Where a shorthand's body names a
        hole of its own that repeats, the pieces the program put there take its place."""
        if piece[0] != MANY:
            return self.piece(piece, frame)
        found = []
        for each in piece[1]:
            made = self.piece(each, frame)
            found += made if isinstance(made, list) else [made]
        return found

    def put(self, node: list, frame: Frame) -> Core | list[Core]:
        """What the program put in the hole a shorthand's body names here. Its code is checked where
        the body puts it. So is an expression that had to wait for code, which then stays checked."""
        passed = frame.passed[node[1]]
        if not isinstance(passed, tuple):
            return passed
        made = self.code(*passed)
        if frame.feature.holes[node[1]].takes == "value":
            frame.passed[node[1]] = made
        return made

    def fit(self, core: Core, function: dict | None) -> Core | CheckError:
        """Tries one overload on a node's pieces. It fits when its words name what they should and
        its expressions can have the types its holes ask for. If it doesn't, the error says why."""
        feature, later = core.feature, []
        try:
            for index, hole in enumerate(feature.holes):
                piece = core.values[index]
                if hole.has("declares") or hole.takes in ("code", "Name", "Module"):
                    continue
                if hole.takes == "Type":
                    if piece.text not in self.language.types:
                        raise CheckError(piece, "E0102", f"unknown type '{piece.text}'")
                    self.bind(core, hole.of, piece.text, piece)
                elif hole.takes == "Variable":
                    core.values[index] = piece if isinstance(piece, Local) else self.table.variable(piece)
                    self.bind(core, hole.of, core.values[index].type, core.word)
                elif hole.takes == "Function":
                    core.values[index] = function
                    self.bind(core, hole.of, function["result"], piece)
                elif hole.takes == "Number":
                    later.append((hole.of, piece))
                elif hole.takes == "Arguments":
                    if len(piece) != len(function["takes"]):
                        raise CheckError(core.word, "E0103", f"'{function['name']}' takes {len(function['takes'])}, "
                                                             f"and here it gets {len(piece)}")
                    for wanted, each in zip(function["takes"], piece):
                        self.hold(core, wanted, each, later)
                else:
                    if hole.has("result") and self.result is None:
                        raise CheckError(core.word, "E0103", f"'{feature.label}' is for a function that gives a result")
                    if hole.has("result"):
                        core.types.setdefault(hole.kind, self.result)
                    for each in [] if isinstance(piece, tuple) else piece if isinstance(piece, list) else [piece]:
                        self.hold(core, hole.kind, each, later)  # one that follows code is held by `late`
            result = feature.result
            if result in feature.generics and result not in core.types:
                core.open, core.category = result, feature.generics[result]
            elif feature.sort == VALUE:
                core.type = core.types.get(result, result)
            self.able(core, later)
            core.waiting = later
        except CheckError as error:
            return error
        return core

    def able(self, core: Core, later: list) -> None:
        """What has no type yet must be able to take the one its hole asks for."""
        for wanted, value in later:
            type, fine = core.types.get(wanted, wanted), True
            found = value.category if isinstance(value, Core) else None
            if type in self.language.types:
                fine = found is None or found in self.language.types[type].categories
            elif wanted == core.open:
                fine = None in (found, core.category) or found == core.category
                core.category = core.category or found
            if not fine:
                expected = type if type in self.language.types else a(core.category)
                raise CheckError(value.word, "E0103", f"expected {expected}, found {value.shown()}")

    def late(self, core: Core, index: int) -> None:
        """Holds an expression that followed code, now that it is checked, against what its hole
        asks for. If the overload's own type waited on it, that is settled too."""
        value, later = core.values[index], []
        for each in value if isinstance(value, list) else [value]:
            self.hold(core, core.feature.holes[index].kind, each, later)
        self.able(core, later)
        if core.open in core.types:
            core.type, core.open = core.types[core.open], None
        core.waiting += later
        self.release(core)

    def hold(self, core: Core, wanted: str, value: Core, later: list) -> None:
        """Holds an expression against the type its hole asks for, now if it has a type, later if not."""
        if value.open is None:
            self.bind(core, wanted, value.type, value.word)
        else:
            later.append((wanted, value))

    def bind(self, core: Core, wanted: str | None, type: str, word: Word) -> None:
        """Holds a type against what a hole asks for: a type, or a type parameter, which the first
        type it meets settles."""
        generics = core.feature.generics
        if wanted in generics and wanted not in core.types:
            category, known = generics[wanted], self.language.types.get(type)
            if category is not None and (known is None or category not in known.categories):
                raise CheckError(word, "E0103", f"expected {a(category)}, found {type}")
            core.types[wanted] = type
        elif wanted is not None and core.types.get(wanted, wanted) != type:
            raise CheckError(word, "E0103", f"expected {core.types.get(wanted, wanted)}, found {type}")

    def commit(self, core: Core) -> Core:
        """Makes the overload that fits the node's meaning: settles what waited on its types, puts a
        shorthand's body in its place, declares what a core feature declares and checks the code in
        its holes, in the pattern's order."""
        feature = core.feature
        self.release(core)
        if feature.body is not None:
            return lowering.expand(self, core)
        for index in feature.order:
            hole, value = feature.holes[index], core.values[index]
            if hole.has("declares") and hole.takes == "Function":
                self.result, self.declared, core.values[index] = core.types.get(hole.of, hole.of), value, self.table.own
            elif hole.has("declares"):
                core.values[index] = self.table.declare(value, core.types.get(hole.of, hole.of))
            elif isinstance(value, tuple):  # code, or an expression that follows code
                if hole.has("scope"):
                    self.table.open()
                core.values[index] = self.code(*value)
                if hole.has("scope"):
                    self.table.close()
                if hole.takes == "value":
                    self.late(core, index)
        return core

    def release(self, core: Core) -> None:
        """Gives what waited on this overload's type parameters the types those stand for now. What
        waits on the type of the overload's own result goes on waiting, for the place it lands in."""
        waiting, core.waiting = core.waiting, []
        for wanted, value in waiting:
            type = core.types.get(wanted, wanted)
            if type in self.language.types:
                self.settle(value, type)
            elif wanted == core.open:
                core.waiting.append((wanted, value))
            else:
                category = core.feature.generics[wanted]
                where = value if isinstance(value, Word) else value.word
                raise CheckError(where, "E0104", f"nothing here says which {category + ' ' if category else ''}type "
                                                 f"this is")

    def settle(self, value: Core | Word, type: str) -> None:
        """Gives an expression that waited for its type the one its place asks for, and holds a
        number as written against what that type can hold."""
        if isinstance(value, Word):
            limits = self.language.types[type]
            if limits.lowest is None or not limits.lowest <= int(value.text) <= limits.highest:
                raise CheckError(value, "E0105", f"{value.text} doesn't fit in {type}")
        else:
            value.types[value.open], value.type, value.open = type, type, None
            self.release(value)
