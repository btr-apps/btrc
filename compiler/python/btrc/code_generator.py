"""A checked unit as the target's text, by the target's templates alone.

A target's file gives every type and every core feature a template: text with slots for what fills
the feature's holes. Writing a unit is filling its templates from the inside out. This file reads
templates and fills them, and knows no target: any that writes expressions with operators and
parentheses is the same work.

Three things are left to it, so that no template has to say them:

    parentheses   an expression gets them where it lands only if the target would read the text
                  another way without them, or if the target's compiler asks for them (@clarify).
                  A template is read once for this: how tight it binds as a whole, and what each
                  slot can take as it stands, given the operators beside it (@binary, @unary). A
                  symbol after a name, a number or a closing bracket stands between two operands
    names         a variable is called what the program calls it, with a number after it when the
                  unit has that name already or the target keeps it for itself (@reserved, and
                  every word the target's own templates use)
    layout        the lines that fill a slot keep the indent of the slot's line, and a line whose
                  slots all came out empty is left out
"""

from __future__ import annotations

import re
from collections.abc import Callable

from .loader import VALUE, Annotation, Feature, Hole, Language, LanguageError, Spelled, Thing
from .symbol_table import Local
from .types import Core

SLOT = re.compile(r"\{\{|\}\}|\{(\w+)(?:\.(\w+))?(?::([^{}|]*)(?:\|([^{}]*))?)?\}")
FREE = 99  # a place that takes any expression as it stands
LAYOUT = ("module", "includes", "declarations", "definitions")  # what a @file template can name


class Slot:
    """A place in a template. `limit` is the loosest an expression can bind and still go there as
    it stands, `beside` the operators next to it, and `glue` an operator right before it that an
    expression starting with the same character would run into."""
    __slots__ = ("name", "facet", "between", "empty", "limit", "beside", "glue")

    def __init__(self, name: str, facet: str | None, between: str | None, empty: str | None):
        self.name, self.facet, self.between, self.empty = name, facet, between or "", empty or ""
        self.limit, self.beside, self.glue = FREE, [], ""


class Template:
    def __init__(self, text: str, target: Target):
        parts, position = [], 0
        for found in SLOT.finditer(text):
            parts += [text[position:found.start()], Slot(*found.groups()) if found.group(1) else found.group()[0]]
            position = found.end()
        parts.append(text[position:])
        self.slots = [part for part in parts if isinstance(part, Slot)]
        self.lines: list[list] = [[]]  # each line's text and slots; its first part is text, which holds its indent
        tokens = []
        for part in parts:
            if isinstance(part, Slot):
                self.lines[-1].append(part)
                tokens.append(part)
            else:
                first, *rest = part.split("\n")
                self.lines[-1].append(first)
                self.lines += [[each] for each in rest]
                tokens += target.scanner.findall(part)
        self.through = len(tokens) == 1 and len(self.slots) == 1  # one slot and nothing else: it is what fills it
        self.level, self.operator = target.scan(tokens)
        words = [token for token in tokens if isinstance(token, str)]
        target.spells.update(word for word in words if word[0].isalpha() or word[0] == "_")

    def fill(self, spell: Callable[[Slot], str]) -> str:
        """The text with `spell(slot)` in each slot."""
        made = []
        for line in self.lines:
            indent = line[0][:len(line[0]) - len(line[0].lstrip())]
            text = "".join(part if isinstance(part, str) else spell(part).replace("\n", "\n" + indent) for part in line)
            if text.strip() or len(line) == 1:
                made.append(text)
        return "\n".join(made)


def ends(token: Slot | str) -> bool:
    """Whether an operand can end with this token, so that a symbol after it stands between two."""
    return not isinstance(token, str) or token in (")", "]") or token[0].isalnum() or token[0] in "_\""


def only(thing: Thing, name: str) -> Annotation:
    """The one annotation of a name that a thing must have."""
    found = thing.all(name)
    if len(found) != 1:
        raise LanguageError(f"{thing.where}: '{thing.name}' needs one @{name}")
    return found[0]


class Target:
    """A target's file, read once: its operators, its templates, and what it keeps for itself."""

    def __init__(self, language: Language, name: str, spelled: Spelled):
        thing = spelled.target
        self.language, self.name = language, name
        self.flags = [text for each in thing.all("flags") for text in each.texts()]
        self.reserved = [re.compile(text) for each in thing.all("reserved") for text in each.texts()]
        self.separator = only(thing, "separator").text()
        self.binary: dict[str, tuple] = {}  # symbol -> (precedence, family, groups from the right, associative)
        for each in thing.all("binary"):
            words = each.words()
            if each.number("precedence") is None or words - {"associative", "right"}:
                raise LanguageError(f"{each.where}: @binary has a precedence, and takes the words `associative` and "
                                    f"`right`")
            for symbol in each.texts():
                self.binary[symbol] = (each.number("precedence"), each.named.get("family"), "right" in words,
                                       "associative" in words)
        self.unary = {symbol for each in thing.all("unary") for symbol in each.texts()}
        self.prefix = max([each.number("precedence") or 0 for each in thing.all("unary")], default=0)
        self.clarify = {tuple(each.texts()) for each in thing.all("clarify")}
        symbols = sorted({*self.binary, *self.unary}, key=len, reverse=True)
        self.scanner = re.compile("|".join([r'"(?:[^"\\]|\\.)*"', r"\w+", *map(re.escape, symbols), r"\S"]))
        self.spells: set[str] = set()  # the words its templates use, which no variable can be called
        layout = only(thing, "file")
        self.file, self.extension = Template(layout.text(), self), layout.named.get("extension", "")
        self.header = Template(only(thing, "header").text(), self)
        if any(slot.name not in LAYOUT for slot in self.file.slots):
            raise LanguageError(f"{layout.where}: a @file names {', '.join(LAYOUT)}")
        cores = {feature.name: feature for feature in language.features if feature.body is None}
        for missing in [*(set(language.types) ^ set(spelled.types)), *(set(cores) ^ set(spelled.cores))]:
            raise LanguageError(f"{thing.where}: {name} and the language don't both have '{missing}'")
        self.types = {type: (only(written, "emit"), includes(written)) for type, written in spelled.types.items()}
        self.templates: dict[str, Template] = {}
        self.declares: dict[str, Template] = {}  # the line that announces a function, for the features that have one
        self.includes = {feature: includes(written) for feature, written in spelled.cores.items()}
        for feature, written in spelled.cores.items():
            emit = only(written, "emit")
            if set(emit.named) - {"declare"}:
                raise LanguageError(f"{emit.where}: the @emit of a core feature has no named value but `declare`")
            self.templates[feature] = self.template(emit.text(), cores[feature], emit.where)
            if "declare" in emit.named:
                self.declares[feature] = self.template(emit.named["declare"], cores[feature], emit.where)

    def template(self, text: str, feature: Feature, where: str) -> Template:
        """A core feature's template, which can name only what the feature has."""
        made = Template(text, self)
        for slot in made.slots:
            if slot.name not in feature.generics and slot.name not in [hole.name for hole in feature.holes]:
                raise LanguageError(f"{where}: '{feature.name}' has no hole or type parameter '{slot.name}'")
            category = feature.generics.get(slot.name)
            for type in self.language.types.values() if slot.facet else []:
                written = self.types[type.name][0].named
                if (category is None or category in type.categories) and slot.facet not in written:
                    raise LanguageError(f"{where}: '{type.name}' has no `{slot.facet}`, which '{feature.name}' writes")
        return made

    def scan(self, tokens: list) -> tuple[int, str]:
        """Reads a template the way the target reads an expression, far enough to say how tight
        the whole binds and by which operator, and sets what each slot can take as it stands."""
        level, operator, depth = 0, "", 0
        for index, token in enumerate(tokens):
            before = tokens[index - 1] if index else ""
            after = tokens[index + 1] if index + 1 < len(tokens) else ""
            between = index > 0 and ends(before)  # whether a symbol here stands between two operands
            if isinstance(token, Slot):
                if isinstance(before, str) and before in self.binary and index > 1 and ends(tokens[index - 2]):
                    precedence, _, right, associative = self.binary[before]
                    token.limit = min(token.limit, precedence if right or associative else precedence - 1)
                    token.beside.append(before)
                elif isinstance(before, str) and (before in self.unary or before == ")"):
                    token.limit, token.glue = min(token.limit, self.prefix), before if before in self.unary else ""
                if isinstance(after, str) and after in self.binary:
                    precedence, _, right, _ = self.binary[after]
                    token.limit = min(token.limit, precedence - 1 if right else precedence)
                    token.beside.append(after)
                elif after in ("(", "["):
                    token.limit = min(token.limit, 1)
            elif token in ("(", "["):
                level = max(level, 1) if depth == 0 and between else level
                depth += 1
            elif token in (")", "]"):
                depth -= 1
                if depth == 0 and after and (after == "(" or ends(after)) and after not in (")", "]"):
                    level = max(level, self.prefix)  # a type in parentheses before an operand
            elif depth == 0 and between and token in self.binary and self.binary[token][0] >= level:
                level, operator = self.binary[token][0], token
            elif depth == 0 and not between and token in self.unary:
                level = max(level, self.prefix)
        return level, operator

    def symbol(self, module: str, name: str) -> str:
        """A function's name in the target: its module's parts and its own name."""
        return self.separator.join([*module.split("."), name])

    def module(self, name: str, headers: list[str], declarations: list[str], definitions: list[str]) -> str:
        """One module's file, by the target's @file layout."""
        values = {"module": [name], "includes": [self.header.fill(lambda slot: header) for header in headers],
                  "declarations": declarations, "definitions": definitions}
        text = self.file.fill(lambda slot: slot.between.join(values[slot.name]) or slot.empty)
        return re.sub(r"\n{3,}", "\n\n", text)


def includes(written: Thing) -> list[str]:
    return [text for each in written.all("include") for text in each.texts()]


def target(language: Language) -> Target:
    """The language's one target."""
    if len(language.spelled) != 1:
        raise LanguageError(f"{language.name}: a language has one target for now, and this has {len(language.spelled)}")
    [(name, spelled)] = language.spelled.items()
    return Target(language, name, spelled)


class Writer:
    """Writes one unit. It keeps the names it gave the unit's variables, the headers the text
    needs and the functions the text names."""

    def __init__(self, target: Target):
        self.target = target
        self.counts: dict[str, int] = {}
        self.includes: set[str] = set()
        self.calls: set[tuple] = set()

    def unit(self, core: Core) -> tuple[str, str]:
        """A unit's text, and the line that announces it to other code, if its feature has one."""
        text = self.written(core)[0]
        declare = self.target.declares.get(core.feature.name)
        return text, declare.fill(lambda slot: self.filled(core, slot)[0]) if declare else ""

    def written(self, core: Core) -> tuple[str, int, str]:
        """A piece's text, how tight it binds, and the operator it binds by."""
        template = self.target.templates[core.feature.name]
        self.includes.update(self.target.includes[core.feature.name])
        if template.through:
            return self.filled(core, template.slots[0])
        return template.fill(lambda slot: self.filled(core, slot)[0]), template.level, template.operator

    def filled(self, core: Core, slot: Slot) -> tuple[str, int, str]:
        """What goes in one slot of a piece's template."""
        feature = core.feature
        if slot.name in feature.generics:
            return self.type(core.types[slot.name], slot.facet), 0, ""
        index = [hole.name for hole in feature.holes].index(slot.name)
        hole, value = feature.holes[index], core.values[index]
        if isinstance(value, list):
            return slot.between.join(self.one(hole, each, slot)[0] for each in value) or slot.empty, 0, ""
        return self.one(hole, value, slot)

    def one(self, hole: Hole, value, slot: Slot) -> tuple[str, int, str]:
        """One thing that fills a hole, as the target writes it. An expression gets parentheses if
        the slot would read it another way without them."""
        if hole.takes == "Type":
            return self.type(value.text, slot.facet), 0, ""
        if hole.takes == "Variable":
            return self.local(value), 0, ""
        if hole.takes == "Function":
            self.calls.add((value["module"], value["name"], value["n"]))
            return self.target.symbol(value["module"], value["name"]), 0, ""
        if not isinstance(value, Core):
            return value.text, 0, ""
        text, level, operator = self.written(value)
        binary, family = self.target.binary, self.target.binary[operator][1] if operator else None
        clarified = any((binary[beside][1], family) in self.target.clarify
                        and not (beside == operator and binary[operator][3]) for beside in slot.beside)
        glued = slot.glue and text.startswith(slot.glue[-1])
        if value.feature.sort == VALUE and (level > slot.limit or clarified or glued):
            return f"({text})", 0, ""
        return text, level, operator

    def type(self, name: str, facet: str | None) -> str:
        emit, needed = self.target.types[name]
        self.includes.update(needed)
        return emit.named[facet] if facet else emit.text()

    def local(self, local: Local) -> str:
        """A variable's name in the target: its own, or its own and a number when the unit has that
        name already or the target keeps it."""
        if not local.spelled:
            count = self.counts[local.text] = self.counts.get(local.text, 0) + 1
            kept = local.text in self.target.spells or any(each.fullmatch(local.text) for each in self.target.reserved)
            local.spelled = local.text if count == 1 and not kept else f"{local.text}{self.target.separator}{count}"
        return local.spelled
