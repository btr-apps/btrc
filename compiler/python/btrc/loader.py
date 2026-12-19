"""Reads a language's files into tables, and refuses whatever it doesn't understand.

Every file is btrd, the form compiler/meta.btrd describes: annotations, then `word name;` for a
thing or `Result name<T>(Kind hole, ...)` for a feature. meta.btrd also declares every annotation
and every kind of hole, so a language can say only what some mechanism reads.

    load(directory)       a language: its sorts, types and features, and what its target spells
    package(source, ...)  the name a package.btrd declares
"""

from __future__ import annotations

import re
from pathlib import Path

from .lexer import ALONE, END, NAME, NUMBER, SYMBOL, TEXT, LexError, lex, place, unescape

META = Path(__file__).resolve().parents[2] / "meta.btrd"
MARKS = tuple("!#$%&()*+,-./:;<=>?@[]^`{|}~")  # btrd's own symbols: every mark by itself
PATTERN = re.compile(r"[A-Za-z_]\w*|\.\.\.|[()\[\]{},;]|[^\s\w()\[\]{},;]+")
LITERAL, ONE, SEVERAL = range(3)  # a pattern's parts: (LITERAL, text), (ONE, hole), (SEVERAL, hole, between)
VALUE = "Expression"  # the sort of everything that has a type
ANY = "any"


class LanguageError(RuntimeError):
    code = "E0003"


class Bare(str):
    """A bare word among an annotation's values, as opposed to a text in quotes."""


class Annotation:
    def __init__(self, name: str, where: str):
        self.name, self.where = name, where
        self.values: list = []  # its texts, numbers and bare words, in order
        self.named: dict = {}  # its values of the form `name = value`

    def texts(self) -> list[str]:
        return [value for value in self.values if type(value) is str]

    def words(self) -> set[str]:
        return {value for value in self.values if isinstance(value, Bare)}

    def text(self) -> str:
        if not self.values or type(self.values[0]) is not str:
            raise LanguageError(f"{self.where}: @{self.name} starts with a text in quotes")
        return self.values[0]

    def number(self, name: str) -> int | None:
        value = self.named.get(name)
        if value is not None and type(value) is not int:
            raise LanguageError(f"{self.where}: `{name}` of @{self.name} is a number")
        return value


class Hole:
    def __init__(self, name: str, kind: str, of: str | None, annotations: list[Annotation]):
        self.name, self.kind, self.annotations = name, kind, annotations
        self.of = of  # the T in `Kind<T>`
        self.takes = ""  # what fills it: `code`, a `value`, or one word of its kind

    def has(self, mark: str) -> bool:
        return any(annotation.name == mark for annotation in self.annotations)


class Feature:
    def __init__(self, name: str, result: str, generics: dict[str, str | None], holes: list[Hole],
                 annotations: list[Annotation], body: str | None, where: str):
        self.name, self.result, self.holes, self.annotations = name, result, holes, annotations
        self.generics = generics  # each type parameter, and the category it asks for
        self.body, self.where = body, where
        self.sort = VALUE
        self.parts: list[tuple] = []
        self.order: list[int] = []  # its holes, in the order the pattern has them
        self.precedence: int | None = None
        self.label = ""  # what a message calls it: its first word or symbol
        self.pattern = -1  # the overloads it is one of: the features that share its pattern
        self.tree: list | None = None  # a shorthand's body, once read

    def fact(self, name: str) -> Annotation | None:
        return next((annotation for annotation in self.annotations if annotation.name == name), None)


class Thing:
    def __init__(self, word: str, name: str, annotations: list[Annotation], where: str):
        self.word, self.name, self.annotations, self.where = word, name, annotations, where

    def all(self, name: str) -> list[Annotation]:
        return [annotation for annotation in self.annotations if annotation.name == name]


class Type:
    def __init__(self, name: str, categories: frozenset[str], lowest: int | None = None, highest: int | None = None):
        self.name, self.categories = name, categories
        self.lowest, self.highest = lowest, highest  # the whole numbers it holds, if it holds them


class Spelled:
    """What one target file says: the target itself, and each type and core feature it spells."""

    def __init__(self) -> None:
        self.target: Thing | None = None
        self.types: dict[str, Thing] = {}
        self.cores: dict[str, Thing] = {}


class Reader:
    """Reads one btrd file's declarations."""

    def __init__(self, source: str, shown: str):
        self.source, self.shown, self.position = source, shown, 0
        try:
            self.tokens = lex(source, MARKS)
        except LexError as error:
            raise LanguageError(f"{shown}:{place(source, error.offset)[0]}: {error}") from None

    def where(self) -> str:
        return f"{self.shown}:{place(self.source, self.tokens.starts[self.position])[0]}"

    def fail(self, expected: str) -> LanguageError:
        return LanguageError(f"{self.where()}: expected {expected}, found {self.tokens.shown(self.position)}")

    def skip(self, mark: str) -> bool:
        """Steps over a mark if it is next."""
        found = self.tokens.kinds[self.position] == SYMBOL and self.tokens.text(self.position) == mark
        if found:
            self.position += 1
        return found

    def mark(self, mark: str) -> None:
        if not self.skip(mark):
            raise self.fail(f"'{mark}'")

    def take(self, kind: int, expected: str) -> str:
        if self.tokens.kinds[self.position] != kind:
            raise self.fail(expected)
        self.position += 1
        return self.tokens.text(self.position - 1)

    def declarations(self) -> list:
        found = []
        while self.tokens.kinds[self.position] != END:
            where, annotations = self.where(), self.annotations()
            first, name = self.take(NAME, "a declaration"), self.take(NAME, "a name")
            found.append(Thing(first, name, annotations, where) if self.skip(";")
                         else self.feature(first, name, annotations, where))
        return found

    def annotations(self) -> list[Annotation]:
        found = []
        while self.skip("@"):
            annotation = Annotation(self.take(NAME, "an annotation's name"), self.where())
            found.append(annotation)
            if not self.skip("("):
                continue
            while not self.skip(")"):
                value = self.value()
                if isinstance(value, Bare) and self.skip("="):
                    annotation.named[str(value)] = self.value()
                else:
                    annotation.values.append(value)
                if not self.skip(","):
                    self.mark(")")
                    break
        return found

    def value(self):
        if self.skip("-"):
            return -int(self.take(NUMBER, "a number"))
        kind = self.tokens.kinds[self.position]
        if kind not in (TEXT, NUMBER, NAME):
            raise self.fail("a text, a number or a word")
        text = self.take(kind, "")
        return unescape(text) if kind == TEXT else int(text) if kind == NUMBER else Bare(text)

    def feature(self, result: str, name: str, annotations: list[Annotation], where: str) -> Feature:
        generics, holes, body = {}, [], None
        if self.skip("<"):
            while not generics or self.skip(","):
                parameter = self.take(NAME, "a type parameter")
                generics[parameter] = self.take(NAME, "a category") if self.skip(":") else None
            self.mark(">")
        self.mark("(")
        while not self.skip(")"):
            marks, kind, of = self.annotations(), self.take(NAME, "a hole's kind"), None
            if self.skip("<"):
                of = self.take(NAME, "a type")
                self.mark(">")
            holes.append(Hole(self.take(NAME, "a hole's name"), kind, of, marks))
            if not self.skip(","):
                self.mark(")")
                break
        if not self.skip(";"):
            self.mark("{")
            start, depth = self.tokens.starts[self.position], 1
            while depth:  # to the brace that closes the body, which the language's own lexer reads later
                if self.tokens.kinds[self.position] == END:
                    raise self.fail("'}'")
                if self.skip("{"):
                    depth += 1
                elif self.skip("}"):
                    depth -= 1
                else:
                    self.position += 1
            body = self.source[start:self.tokens.starts[self.position - 1]]
        return Feature(name, result, generics, holes, annotations, body, where)


class Meta:
    """What meta.btrd allows: where each annotation goes and the values it takes, and the kinds of hole."""

    def __init__(self) -> None:
        declared = [each for each in read(META, META.name) if isinstance(each, Thing)]
        self.kinds = {thing.name for thing in declared if thing.word == "kind"}
        self.rules: dict[str, tuple] = {}  # annotation -> (the places it goes, least, most, its values' names)
        for thing in declared:
            if thing.word == "annotation":
                on, takes, names = (thing.all(name) for name in ("on", "takes", "named"))
                least, most = (takes[0].values * 2)[:2] if takes else (0, 0)  # one number is both
                self.rules[thing.name] = (on[0].values, least, most, names[0].values if names else [])
        for thing in declared:
            self.check(thing.annotations, thing.word)

    def check(self, annotations: list[Annotation], place: str) -> None:
        for annotation in annotations:
            name, where, count = annotation.name, annotation.where, len(annotation.values)
            if name not in self.rules:
                raise LanguageError(f"{where}: there's no annotation @{name}")
            places, least, most, names = self.rules[name]
            if place not in places:
                raise LanguageError(f"{where}: @{name} goes on {' or '.join(f'`{each}`' for each in places)}, not on "
                                    f"`{place}`")
            if count < least or (most != ANY and count > most):
                raise LanguageError(f"{where}: @{name} takes {least if least == most else f'{least} to {most}'} "
                                    f"values, and this has {count}")
            for key in annotation.named:
                if ANY not in names and key not in names:
                    raise LanguageError(f"{where}: @{name} has no value named `{key}`")


class Language:
    def __init__(self, meta: Meta):
        self.meta = meta
        self.name = ""
        self.top = ""  # the sort a file is a list of
        self.sorts: list[str] = []
        self.types: dict[str, Type] = {}
        self.features: list[Feature] = []
        self.spelled: dict[str, Spelled] = {}  # by target
        self.symbols: tuple[str, ...] = ()
        self.words: frozenset[str] = frozenset()  # the words its patterns spell, which no name can be
        self.grammar = None  # the mechanisms that read these tables keep what they build here
        self.target = None

    def thing(self, thing: Thing, target: str | None) -> None:
        word, name, where = thing.word, thing.name, thing.where
        if target is not None and word in ("type", "core"):  # in a target's file, these spell the language's own
            self.meta.check(thing.annotations, "spelling")
            kept = self.spelled[target].types if word == "type" else self.spelled[target].cores
            if kept.setdefault(name, thing) is not thing:
                raise LanguageError(f"{where}: {target} already spells '{name}'")
            return
        self.meta.check(thing.annotations, word)
        if word == "target":
            self.spelled[name].target = thing
        elif word == "language" and not self.name:
            self.name, self.top = name, str(thing.all("files")[0].values[0]) if thing.all("files") else ""
        elif word == "sort" and name not in self.sorts and name != VALUE:
            self.sorts.append(name)
        elif word == "type" and name not in self.types:
            categories = frozenset(str(value) for each in thing.all("is") for value in each.values)
            limits = [value for each in thing.all("range") for value in each.values]
            if any(type(limit) is not int for limit in limits):
                raise LanguageError(f"{where}: @range takes two whole numbers")
            self.types[name] = Type(name, categories, *limits)
        else:
            raise LanguageError(f"{where}: a language's files can't declare this {word}, or it is declared twice")

    def shape(self, feature: Feature) -> None:
        """Works out what a feature's declaration says: its sort, and its pattern as parts."""
        where = f"{feature.where}: '{feature.name}'"
        syntax = feature.fact("core") or feature.fact("shorthand")
        if syntax is None or (feature.fact("shorthand") is None) != (feature.body is None):
            raise LanguageError(f"{where} is a @shorthand with a body, or a @core feature without one")
        feature.precedence = syntax.number("precedence")
        if feature.result in self.sorts:
            feature.sort = feature.result
        elif feature.result not in self.types and feature.result not in feature.generics:
            raise LanguageError(f"{where} gives {feature.result}, which is no sort, type or type parameter")
        categories = {category for type in self.types.values() for category in type.categories}
        for category in feature.generics.values():
            if category is not None and category not in categories:
                raise LanguageError(f"{where}: no type is {a(category)}")
        names = [hole.name for hole in feature.holes]
        for hole in feature.holes:
            typed = hole.kind in self.types or hole.kind in feature.generics
            hole.takes = "code" if hole.kind in self.sorts else "value" if typed else hole.kind
            known = hole.of is None or hole.of in feature.generics or hole.of in self.types
            if not (typed or hole.kind in self.sorts or hole.kind in self.meta.kinds) or not known:
                raise LanguageError(f"{where}: '{hole.name}' takes no sort, type, type parameter or kind there is")
            self.meta.check(hole.annotations, hole.takes)
        for word in PATTERN.findall(syntax.text()):
            parts = feature.parts
            if word != "...":
                parts.append((ONE, names.index(word)) if word in names else (LITERAL, word))
            elif parts and parts[-1][0] == ONE:
                parts[-1] = (SEVERAL, parts[-1][1], None)
            elif len(parts) > 1 and parts[-1][0] == LITERAL and parts[-2][0] == ONE:
                parts[-2:] = [(SEVERAL, parts[-2][1], parts[-1][1])]
            else:
                raise LanguageError(f"{where}: `...` follows a hole, or a hole and the mark between its pieces")
        feature.order = [part[1] for part in feature.parts if part[0] != LITERAL]
        if sorted(feature.order) != list(range(len(names))):
            raise LanguageError(f"{where}: its pattern names each of its holes once")
        literals = [part[1] for part in feature.parts if part[0] == LITERAL]
        feature.label = literals[0] if literals else feature.name
        for value in (feature.fact("ends").values if feature.fact("ends") else []):
            if value not in names:
                raise LanguageError(f"{where}: @ends names its holes, and '{value}' isn't one")


def load(directory: Path) -> Language:
    """A language folder's files, read and checked: every btrd file under it."""
    language = Language(Meta())
    for path in sorted(directory.rglob("*.btrd")):
        declarations = read(path, str(path.relative_to(directory)))
        targets = [each.name for each in declarations if isinstance(each, Thing) and each.word == "target"]
        if len(targets) > 1 or (targets and language.spelled.setdefault(targets[0], Spelled()).target is not None):
            raise LanguageError(f"{path.name}: a target is declared once, in a file of its own")
        for declaration in declarations:
            if isinstance(declaration, Thing):
                language.thing(declaration, targets[0] if targets else None)
            elif targets:
                raise LanguageError(f"{declaration.where}: a target's file holds no features")
            else:
                language.meta.check(declaration.annotations, "feature")
                language.features.append(declaration)
    if not language.name or language.top not in language.sorts:
        raise LanguageError(f"{directory.name}: a language declares `@files(Sort) language name;` and that sort")
    symbols, words = set(ALONE) | {"."}, set()
    for feature in language.features:
        language.shape(feature)
        spelled = [part[-1] for part in feature.parts if part[0] != ONE and part[-1] is not None]
        words.update(word for word in spelled if word[0].isalpha() or word[0] == "_")
        symbols.update(word for word in spelled if word not in words)
    language.symbols, language.words = tuple(sorted(symbols)), frozenset(words)
    return language


def read(path: Path, shown: str) -> list:
    """One btrd file's declarations."""
    try:
        return Reader(path.read_text(), shown).declarations()
    except OSError:
        raise LanguageError(f"{shown}: there's no such file") from None


def package(source: str, shown: str, meta: Meta) -> str:
    """The name a package's package.btrd declares."""
    declared = Reader(source, shown).declarations()
    if len(declared) != 1 or not isinstance(declared[0], Thing) or declared[0].word != "package":
        raise LanguageError(f"{shown}: a package file holds one declaration, `package Name;`")
    meta.check(declared[0].annotations, "package")
    return declared[0].name


def a(word: str) -> str:
    """A word with its article, as a message says it: a statement, an expression."""
    return f"an {word.lower()}" if word[0] in "AEIOUaeiou" else f"a {word.lower()}"
