"""Reads a language's files into tables, and reports an error for anything it doesn't know.

Every file is btrd, the format compiler/meta.btrd describes: annotations, then `keyword name;` for
a declaration or `Result name<T>(Kind parameter, ...)` for a feature. meta.btrd also declares every
annotation and every kind of parameter, so a language can use only what the compiler reads.

    load(directory)       a language: its kinds, types and features, and its target's templates
    package(source, ...)  the name a package.btrd declares
"""

from __future__ import annotations

import re
from pathlib import Path

from .lexer import ALONE, END, NAME, NUMBER, SYMBOL, STRING, LexError, lex, location, number, unescape

META = Path(__file__).resolve().parents[2] / "meta.btrd"
SYMBOLS = tuple("!#$%&()*+,-./:;<=>?@[]^`{|}~")  # btrd's own symbols: each punctuation character is one
PATTERN = re.compile(r"[A-Za-z_]\w*|\.\.\.|[()\[\]{},;]|[^\s\w()\[\]{},;]+")
# A pattern's parts: (LITERAL, text), (ONE, parameter) and (SEVERAL, parameter, separator).
LITERAL, ONE, SEVERAL = range(3)
VALUE = "Expression"  # the kind of all code that has a type
TYPE = "Type"  # the kind of the code that writes a type
ANY = "any"


class LanguageError(RuntimeError):
    code = "E0003"


class Bare(str):
    """An identifier among an annotation's values, as opposed to a string in quotes."""


class Annotation:
    def __init__(self, name: str, where: str):
        self.name, self.where = name, where
        self.values: list = []  # its strings, numbers and identifiers, in order
        self.named: dict = {}  # its values of the form `name = value`

    def texts(self) -> list[str]:
        return [value for value in self.values if type(value) is str]

    def words(self) -> set[str]:
        return {value for value in self.values if isinstance(value, Bare)}

    def text(self) -> str:
        if not self.values or type(self.values[0]) is not str:
            raise LanguageError(f"{self.where}: the first value of @{self.name} is a string in quotes")
        return self.values[0]

    def number(self, name: str) -> int | None:
        value = self.named.get(name)
        if value is not None and type(value) is not int:
            raise LanguageError(f"{self.where}: `{name}` of @{self.name} is a number")
        return value


class Parameter:
    def __init__(self, name: str, kind: str, of: str | None, annotations: list[Annotation]):
        self.name, self.kind, self.annotations = name, kind, annotations
        self.of = of  # the T in `Kind<T>`
        self.takes = ""  # what a program writes for it: `code`, a `value`, or one name or number of its kind
        first = {annotation.name: annotation for annotation in reversed(annotations)}
        # `has(name)` is whether it has an annotation of that name, and `annotation(name)` is the first one or None.
        self.has, self.annotation = first.__contains__, first.get


class Feature:
    def __init__(self, name: str, result: str, of: str | None, generics: dict[str, str | None],
                 parameters: list[Parameter], annotations: list[Annotation], body: str | None, where: str):
        self.name, self.result, self.parameters, self.annotations = name, result, parameters, annotations
        self.of = of  # the T in a result `Type<T>`: the type that the feature writes
        self.generics = generics  # each type parameter, and the category its type must be in
        self.body, self.where = body, where
        self.kind = VALUE
        self.parts: list[tuple] = []
        self.order: list[int] = []  # its parameters, in the order the pattern has them
        self.precedence: int | None = None
        self.right = False  # whether it is right-associative
        self.single: set[int] = set()  # its parameters that take one where another of its pattern takes several
        self.label = ""  # its name in an error message: the keywords its pattern starts with, or its first symbol
        self.pattern = -1  # the number of its pattern, which its overloads share
        self.tree: list | None = None  # a shorthand's body, once parsed
        # `annotation(name)` is its first annotation of that name, or None.
        self.annotation = {annotation.name: annotation for annotation in reversed(annotations)}.get


class Declaration:
    """`keyword name;` with its annotations: a language, a kind, a type, a target, an annotation or
    a package."""

    def __init__(self, keyword: str, name: str, annotations: list[Annotation], where: str):
        self.keyword, self.name, self.annotations, self.where = keyword, name, annotations, where

    def all(self, name: str) -> list[Annotation]:
        return [annotation for annotation in self.annotations if annotation.name == name]


class Type:
    reference_counted = False
    abstract = False  # whether it stands for every type a type parameter can be: see symbol_table.TypeParameter
    fields: dict = {}  # a type that a program declares has members: see symbol_table.UserType
    functions: dict = {}

    def __init__(self, name: str, categories: frozenset[str], lowest: int | float | None = None,
                 highest: int | float | None = None, mantissa: int | None = None):
        self.name, self.word, self.described, self.categories = name, name, name, categories
        self.lowest, self.highest = lowest, highest  # its range, if it is a number type
        self.mantissa = mantissa  # a floating-point type's precision in bits; a type without one has whole numbers only
        self.void = False  # whether it has no values

    def holds(self, other: Type) -> bool:
        """Whether every value of another number type is exactly a value of this one."""
        numbers = None not in (self.lowest, other.lowest) and not (self.abstract or other.abstract)
        if not numbers or not self.lowest <= other.lowest <= other.highest <= self.highest:
            return False
        if self.mantissa is None or other.mantissa is not None:
            return other.mantissa is None if self.mantissa is None else other.mantissa <= self.mantissa
        exact = 2 ** self.mantissa  # a floating-point type holds every whole number up to this one
        return -exact <= other.lowest and other.highest <= exact


class TargetFile:
    """What one target's file declares: the target itself, and the templates of each type and each
    core feature. One with @when is for the types of a category; the one without is for the rest."""

    def __init__(self) -> None:
        self.target: Declaration | None = None
        self.types: dict[str, list[Declaration]] = {}
        self.cores: dict[str, list[Declaration]] = {}


class Reader:
    """Reads one btrd file's declarations."""

    def __init__(self, source: str, file: str):
        self.source, self.file, self.position = source, file, 0
        try:
            self.tokens = lex(source, SYMBOLS)
        except LexError as error:
            raise LanguageError(f"{file}:{location(source, error.offset)[0]}: {error}") from None

    def where(self) -> str:
        return f"{self.file}:{location(self.source, self.tokens.starts[self.position])[0]}"

    def fail(self, expected: str) -> LanguageError:
        return LanguageError(f"{self.where()}: expected {expected}, found {self.tokens.quoted(self.position)}")

    def skip(self, symbol: str) -> bool:
        """Steps over a symbol if it is next."""
        found = self.tokens.kinds[self.position] == SYMBOL and self.tokens.text(self.position) == symbol
        if found:
            self.position += 1
        return found

    def expect(self, symbol: str) -> None:
        if not self.skip(symbol):
            raise self.fail(f"'{symbol}'")

    def take(self, kind: int, expected: str) -> str:
        if self.tokens.kinds[self.position] != kind:
            raise self.fail(expected)
        self.position += 1
        return self.tokens.text(self.position - 1)

    def declarations(self) -> list:
        found = []
        while self.tokens.kinds[self.position] != END:
            where, annotations = self.where(), self.annotations()
            (first, of), name = self.kind("a declaration"), self.take(NAME, "a name")
            found.append(Declaration(first, name, annotations, where) if self.skip(";")
                         else self.feature(first, of, name, annotations, where))
        return found

    def kind(self, expected: str) -> tuple[str, str | None]:
        """A kind as a signature writes it: `Name`, or `Name<kinds>`, as the name and the text
        inside the angle brackets."""
        name, inside = self.take(NAME, expected), []
        if not self.skip("<"):
            return name, None
        while not inside or self.skip(","):
            head, of = self.kind("a type")
            inside.append(f"{head}<{of}>" if of else head)
        self.expect(">")
        return name, ",".join(inside)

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
                    self.expect(")")
                    break
        return found

    def value(self):
        if self.skip("-"):
            return -number(self.take(NUMBER, "a number"))
        kind = self.tokens.kinds[self.position]
        if kind not in (STRING, NUMBER, NAME):
            raise self.fail("a string, a number or a name")
        text = self.take(kind, "")
        return unescape(text) if kind == STRING else number(text) if kind == NUMBER else Bare(text)

    def feature(self, result: str, of: str | None, name: str, annotations: list[Annotation], where: str) -> Feature:
        generics, parameters, body = {}, [], None
        if self.skip("<"):
            while not generics or self.skip(","):
                generic = self.take(NAME, "a type parameter")
                generics[generic] = self.take(NAME, "a category") if self.skip(":") else None
            self.expect(">")
        self.expect("(")
        while not self.skip(")"):
            own, (kind, inside) = self.annotations(), self.kind("a parameter's kind")
            parameters.append(Parameter(self.take(NAME, "a parameter's name"), kind, inside, own))
            if not self.skip(","):
                self.expect(")")
                break
        if not self.skip(";"):
            self.expect("{")
            start, depth = self.tokens.starts[self.position], 1
            while depth:  # to the brace that closes the body, which the language's own lexer reads later on
                if self.tokens.kinds[self.position] == END:
                    raise self.fail("'}'")
                if self.skip("{"):
                    depth += 1
                elif self.skip("}"):
                    depth -= 1
                else:
                    self.position += 1
            body = self.source[start:self.tokens.starts[self.position - 1]]
        return Feature(name, result, of, generics, parameters, annotations, body, where)


class Meta:
    """What meta.btrd declares: where each annotation may be written, the values it takes, and the
    built-in kinds of parameter."""

    def __init__(self) -> None:
        declared = [each for each in read(META, META.name) if isinstance(each, Declaration)]
        self.kinds = {declaration.name for declaration in declared if declaration.keyword == "kind"}
        # annotation -> (where it may be written, least, most, the names of its named values, its words)
        self.rules: dict[str, tuple] = {}
        for declaration in declared:
            if declaration.keyword == "annotation":
                on, takes, names, words = (declaration.all(name) for name in ("on", "takes", "named", "words"))
                least, most = (takes[0].values * 2)[:2] if takes else (0, 0)  # one number is both
                self.rules[declaration.name] = (on[0].values, least, most, names[0].values if names else [],
                                                words[0].values if words else None)
        for declaration in declared:
            self.check(declaration.annotations, declaration.keyword)

    def check(self, annotations: list[Annotation], on: str) -> None:
        """Reports an annotation that isn't declared, is written where it may not be, or has the
        wrong values. `on` is what the annotations are written on."""
        for annotation in annotations:
            name, where, count = annotation.name, annotation.where, len(annotation.values)
            if name not in self.rules:
                raise LanguageError(f"{where}: there's no annotation @{name}")
            allowed, least, most, names, words = self.rules[name]
            if on not in allowed:
                raise LanguageError(f"{where}: @{name} goes on {' or '.join(f'`{each}`' for each in allowed)}, not on "
                                    f"`{on}`")
            if count < least or (most != ANY and count > most):
                raise LanguageError(f"{where}: @{name} takes {least if least == most else f'{least} to {most}'} "
                                    f"values, and this has {count}")
            for key in annotation.named:
                if ANY not in names and key not in names:
                    raise LanguageError(f"{where}: @{name} has no value named `{key}`")
            for word in sorted(annotation.words() - set(words)) if words is not None else []:
                raise LanguageError(f"{where}: @{name} has no word `{word}`")


class Language:
    def __init__(self, meta: Meta):
        self.meta = meta
        self.name = ""
        self.top = ""  # the kind a file is a list of
        self.kinds: list[str] = []
        self.types: dict[str, Type] = {}
        self.features: list[Feature] = []
        self.targets: dict[str, TargetFile] = {}  # by target
        self.symbols: tuple[str, ...] = ()
        self.keywords: frozenset[str] = frozenset()  # the words in its patterns, which no name can be
        self.grammar = None  # the parser, the lowering and the code generator each store here what they build once
        self.target = None

    def declare(self, declaration: Declaration, target: str | None) -> None:
        keyword, name, where = declaration.keyword, declaration.name, declaration.where
        if target is not None and keyword in ("type", "core"):  # in a target's file, these carry its templates
            self.meta.check(declaration.annotations, "template")
            templates = self.targets[target].types if keyword == "type" else self.targets[target].cores
            others = templates.setdefault(name, [])
            if keyword == "type" and declaration.all("when"):
                raise LanguageError(f"{where}: @when goes on a template of a core feature, and '{name}' is a type")
            if not declaration.all("when") and not all(each.all("when") for each in others):
                raise LanguageError(f"{where}: {target} already has a template for '{name}'")
            others.append(declaration)
            return
        self.meta.check(declaration.annotations, keyword)
        if keyword == "target":
            self.targets[name].target = declaration
        elif keyword == "language" and not self.name:
            self.name, self.top = name, str(declaration.all("files")[0].values[0]) if declaration.all("files") else ""
        elif keyword == "kind" and name not in self.kinds and name != VALUE:
            self.kinds.append(name)
        elif keyword == "type" and name not in self.types:
            categories = frozenset(str(value) for each in declaration.all("is") for value in each.values)
            limits = [value for each in declaration.all("range") for value in each.values] or [None, None]
            mantissa = [value for each in declaration.all("mantissa") for value in each.values]
            if any(type(limit) not in (int, float, type(None)) for limit in limits) or any(
                    type(bits) is not int for bits in mantissa):
                raise LanguageError(f"{where}: @range takes two numbers, and @mantissa a whole number")
            self.types[name] = Type(name, categories, *limits, *mantissa)
            self.types[name].void = bool(declaration.all("void"))
        elif keyword in ("language", "kind", "type"):
            raise LanguageError(f"{where}: '{name}' is already declared")
        else:
            raise LanguageError(f"{where}: a language's files don't declare a `{keyword}`")

    def resolve(self, feature: Feature) -> None:
        """Checks a feature's declaration and works out its kind and the parts of its pattern."""
        where = f"{feature.where}: '{feature.name}'"
        shorthand, implicit = feature.annotation("shorthand"), feature.annotation("implicit")
        syntax = feature.annotation("core") or shorthand
        if (syntax is None) == (implicit is None) or (shorthand is None) != (feature.body is None):
            raise LanguageError(f"{where} is a @shorthand with a body, or a @core or an @implicit feature without one")
        feature.precedence = syntax.number("precedence") if syntax else None
        feature.right = syntax is not None and "right" in syntax.words()
        if (feature.result == TYPE) != (feature.of is not None) or (feature.of and syntax is shorthand):
            raise LanguageError(f"{where}: a feature that writes a type is a @core feature with the result `Type<T>`")
        if feature.result in self.kinds or feature.result == TYPE:
            feature.kind = feature.result
        elif feature.result not in self.types and feature.result not in feature.generics:
            raise LanguageError(f"{where}: its result, {feature.result}, is no kind, type or type parameter")
        for category in feature.generics.values():
            if category is not None and category not in self.categories:
                raise LanguageError(f"{where}: no type is {a(category)}")
        names = [parameter.name for parameter in feature.parameters]
        for parameter in feature.parameters:
            typed = parameter.kind in self.types or parameter.kind in feature.generics
            parameter.takes = "code" if parameter.kind in self.kinds else "value" if typed else parameter.kind
            known = parameter.of is None or parameter.of in feature.generics or parameter.of in self.types
            if not (typed or parameter.kind in self.kinds or parameter.kind in self.meta.kinds) or not known:
                raise LanguageError(f"{where}: the kind of '{parameter.name}' is no kind, type or type parameter")
            self.meta.check(parameter.annotations, parameter.takes)
            member_of = parameter.annotation("memberOf")
            if member_of is not None and str(member_of.values[0]) not in names:
                raise LanguageError(f"{where}: @memberOf names another of its parameters")
        if implicit and (feature.kind != VALUE or [each.takes for each in feature.parameters] != ["value"]):
            raise LanguageError(f"{where}: an @implicit feature is an expression made from one expression")
        for word in PATTERN.findall(syntax.text() if syntax else ""):
            parts = feature.parts
            if word != "...":
                parts.append((ONE, names.index(word)) if word in names else (LITERAL, word))
            elif parts and parts[-1][0] == ONE:
                parts[-1] = (SEVERAL, parts[-1][1], None)
            elif len(parts) > 1 and parts[-1][0] == LITERAL and parts[-2][0] == ONE:
                parts[-2:] = [(SEVERAL, parts[-2][1], parts[-1][1])]
            else:
                raise LanguageError(f"{where}: `...` follows a parameter, or a parameter and its separator")
        feature.order = [part[1] for part in feature.parts if part[0] != LITERAL]
        written = [index for index, parameter in enumerate(feature.parameters) if not parameter.has("self")]
        if syntax is not None and sorted(feature.order) != written:
            raise LanguageError(f"{where}: its pattern names each of its parameters once, except the object of "
                                f"a member function")
        literals = [part[1] for part in feature.parts if part[0] == LITERAL]
        leading = []  # the words the pattern starts with, and the dots between them, as in `Console.print`
        for part in feature.parts:
            if part[0] != LITERAL or not (part[1] == "." or part[1][0].isalpha()):
                break
            leading.append(part[1])
        feature.label = "".join(leading) or (literals[0] if literals else feature.name)
        for value in (feature.annotation("ends").values if feature.annotation("ends") else []):
            if value not in names:
                raise LanguageError(f"{where}: @ends names its parameters, and '{value}' isn't one")


def load(directory: Path) -> Language:
    """A language folder's files, read and checked: every btrd file under it."""
    language, names = Language(Meta()), set()
    for path in sorted(directory.rglob("*.btrd")):
        declarations = read(path, str(path.relative_to(directory)))
        targets = [each.name for each in declarations if isinstance(each, Declaration) and each.keyword == "target"]
        if len(targets) > 1 or (targets and language.targets.setdefault(targets[0], TargetFile()).target is not None):
            raise LanguageError(f"{path.name}: a target is declared once, in a file of its own")
        for declaration in declarations:
            if isinstance(declaration, Declaration):
                language.declare(declaration, targets[0] if targets else None)
            elif targets:
                raise LanguageError(f"{declaration.where}: a target's file declares no features")
            elif declaration.name in names:
                raise LanguageError(f"{declaration.where}: '{declaration.name}' is already declared")
            else:
                language.meta.check(declaration.annotations, "feature")
                language.features.append(declaration)
                names.add(declaration.name)
    if not language.name or language.top not in language.kinds:
        raise LanguageError(f"{directory.name}: a language declares `@files(Kind) language name;` and that kind")
    # Every category: those the built-in types are in, and those of the types that programs declare.
    language.categories = {category for type in language.types.values() for category in type.categories}
    language.categories |= {feature.generics.get(parameter.of) for feature in language.features
                            for parameter in feature.parameters
                            if parameter.kind == "TypeName" and parameter.has("declares")}
    symbols, keywords = set(ALONE) | {"."}, set()
    for feature in language.features:
        language.resolve(feature)
        literals = [part[-1] for part in feature.parts if part[0] != ONE and part[-1] is not None]
        keywords.update(literal for literal in literals if literal[0].isalpha() or literal[0] == "_")
        symbols.update(literal for literal in literals if literal not in keywords)
    language.symbols, language.keywords = tuple(sorted(symbols)), frozenset(keywords)
    language.implicit = [feature for feature in language.features if feature.annotation("implicit") is not None]
    return language


def read(path: Path, file: str) -> list:
    """One btrd file's declarations."""
    try:
        return Reader(path.read_text(), file).declarations()
    except OSError:
        raise LanguageError(f"{file}: there's no such file") from None


def package(source: str, file: str, meta: Meta) -> str:
    """The name a package's package.btrd declares."""
    declared = Reader(source, file).declarations()
    if len(declared) != 1 or not isinstance(declared[0], Declaration) or declared[0].keyword != "package":
        raise LanguageError(f"{file}: a package file has one declaration, `package Name;`")
    meta.check(declared[0].annotations, "package")
    return declared[0].name


def a(word: str) -> str:
    """A word with its article, for an error message: a statement, an expression."""
    return f"an {word.lower()}" if word[0] in "AEIOUaeiou" else f"a {word.lower()}"
