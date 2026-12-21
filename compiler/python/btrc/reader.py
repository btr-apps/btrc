"""Reads one btrd file into its declarations and features.

btrd is the format compiler/meta.btrd describes: annotations, then `keyword name;` for a
declaration, or `Result name<T>(Kind parameter, ...)` for a feature, which ends in `;` or in a
body in braces. The reader knows the format and not what any name in it means: loader.py checks
that, and builds a language's tables from what the reader gives it.
"""

from __future__ import annotations

from pathlib import Path

from .lexer import END, NAME, NUMBER, SYMBOL, STRING, LexError, lex, location, number, unescape

SYMBOLS = tuple("!#$%&()*+,-./:;<=>?@[]^`{|}~")  # btrd's own symbols: each punctuation character is one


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
        self.guard: bool | None = None  # with @where, True: it runs only where the feature's condition is true
        first = {annotation.name: annotation for annotation in reversed(annotations)}
        # `has(name)` is whether it has an annotation of that name, and `annotation(name)` is the first one or None.
        self.has, self.annotation = first.__contains__, first.get


class Feature:
    def __init__(self, name: str, result: str, of: str | None, generics: dict[str, str | None],
                 parameters: list[Parameter], annotations: list[Annotation], body: str | None, where: str):
        self.name, self.result, self.parameters, self.annotations = name, result, parameters, annotations
        self.by_name = {parameter.name: index for index, parameter in enumerate(parameters)}
        self.of = of  # the T in a result `Type<T>`: the type that the feature writes
        self.generics = generics  # each type parameter, and the category its type must be in
        self.body, self.where = body, where
        self.kind = ""  # the kind of code it is, which the loader sets
        self.parts: list[tuple] = []
        self.groups: list[tuple] = []  # the parts that a program can leave out: each as (its first part, the one after)
        self.repeats: set[int] = set()  # its parameters that a program writes any number of
        self.order: list[int] = []  # its parameters, in the order the pattern has them
        self.precedence: int | None = None
        self.right = False  # whether it is right-associative
        self.single: set[int] = set()  # its parameters that take one where another of its pattern takes several
        self.unwritten: list[int] = []  # its parameters that no program writes, which the type checker fills
        self.callee: int | None = None  # index of the written Function parameter this feature calls, if any
        self.categories: list[str] = []  # the categories of the type it declares, after the one its name requires: @is
        self.cast = self.table = self.exits = False  # @implicit(subtype), @generated(virtualTable), @ends/@leaves
        self.generated = self.logic = ""  # @generated role and @logic role
        self.declares: list[str] = []  # what each of its @declares parameters is: a `Function`, a `Variable`
        self.inherits = False  # whether it calls a constructor of the type that its type extends: @extended
        self.defaulted: list[int] = []  # its parameters for code that a program can leave out: @default
        self.label = ""  # its name in an error message: the keywords its pattern starts with, or its first symbol
        self.tree: list | None = None  # a shorthand's body, once parsed
        self.trees: list[list] | None = None  # structural shorthand's 1+ trees, expanded at parse time
        self.literal_fields: frozenset[str] = frozenset()  # literal @declares Field names inside `trees`
        self.steps: list | None = None  # an expression shorthand's statement steps, when its body has statements
        self.overloads: tuple[str, ...] = ()  # expression patterns this operator Function feature overloads
        self.overload_category: str | None = None  # category added to types declaring this operator for themselves
        self.derived = False  # whether this @shorthand is a derived @overload that yields to direct overloads
        self.setter_for: str | None = None  # the @assignable core feature whose assignments redirect here
        self.contextual: frozenset[str] = frozenset()  # identifier literals that stay free as program names
        self.accessor = ""  # @accessor role: "get", "set", or ""
        self.default_value = self.named_argument = self.default_argument = False  # default and named arguments
        self.loops = False  # whether it has a loop: a @loop parameter, or a body that uses a feature which has one
        self.condition: int | None = None  # where in the pattern's order the expression is that @where and @unless name
        # What a core feature assigns: each parameter that is a place, with the one for the value it keeps there.
        self.assigns: list[tuple] = []
        self.language = None  # the Language it is a feature of, once that is loaded
        self.prelude: tuple[str, ...] = ()  # the @prelude types this feature requires
        # `annotation(name)` is its first annotation of that name, or None.
        self.annotation = {annotation.name: annotation for annotation in reversed(annotations)}.get

    def optional(self, part: int) -> bool:
        """Whether a part of its pattern is one that a program can leave out."""
        return any(first <= part < after for first, after in self.groups)


class Declaration:
    """`keyword name;` with its annotations: a language, a kind, a type, a target, an annotation, a
    package or a dependency. A generic type is `type name<T>;`, with its type parameters."""

    def __init__(self, keyword: str, name: str, annotations: list[Annotation], where: str,
                 generics: dict[str, str | None] | None = None):
        self.keyword, self.name, self.annotations, self.where = keyword, name, annotations, where
        self.generics = generics or {}

    def all(self, name: str) -> list[Annotation]:
        return [annotation for annotation in self.annotations if annotation.name == name]

    def only(self, name: str) -> Annotation:
        """Its annotation of this name, of which it must have exactly one."""
        found = self.all(name)
        if len(found) != 1:
            raise LanguageError(f"{self.where}: '{self.name}' needs one @{name}")
        return found[0]


class Reader:
    """Reads one btrd file's declarations."""

    def __init__(self, source: str, file: str):
        self.source, self.file, self.position = source, file, 0
        self._line, self._at = 1, 0
        try:
            self.tokens = lex(source, SYMBOLS)
        except LexError as error:
            raise LanguageError(f"{file}:{location(source, error.offset)[0]}: {error}") from None

    def where(self) -> str:
        offset = self.tokens.starts[self.position]
        if offset >= self._at:
            self._line += self.source.count("\n", self._at, offset)
            self._at = offset
        else:
            self._line, self._at = self.source.count("\n", 0, offset) + 1, offset
        return f"{self.file}:{self._line}"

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
            while self.skip("."):  # a declaration's name can have parts, as a package's has
                name += "." + self.take(NAME, "a name")
            generics = self.generics()
            ended = self.skip(";")
            if ended and (of is not None or (generics and first != "type")):
                raise LanguageError(f"{where}: only a type takes type parameters, after its name")
            if not ended and "." in name:
                raise self.fail("';'")
            found.append(Declaration(first, name, annotations, where, generics) if ended
                         else self.feature(first, of, name, generics, annotations, where))
        return found

    def generics(self) -> dict[str, str | None]:
        """Type parameters, if they are next: `<T, U : category>`."""
        found = {}
        if self.skip("<"):
            while not found or self.skip(","):
                generic = self.take(NAME, "a type parameter")
                found[generic] = self.take(NAME, "a category") if self.skip(":") else None
            self.expect(">")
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
        while kind == NAME and self.skip("."):
            text += "." + self.take(NAME, "a name")
        return unescape(text) if kind == STRING else number(text) if kind == NUMBER else Bare(text)

    def feature(self, result: str, of: str | None, name: str, generics: dict, annotations: list[Annotation],
                where: str) -> Feature:
        parameters, body = [], None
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


def read(path: Path, file: str) -> list:
    """One btrd file's declarations."""
    try:
        return Reader(path.read_text(), file).declarations()
    except OSError:
        raise LanguageError(f"{file}: there's no such file") from None


def canonical(data: bytes) -> bytes:
    """The tokens of a btrd file without comments, preserving token adjacency."""
    try:
        tokens = lex(data.decode(), SYMBOLS)
    except (UnicodeDecodeError, LexError):
        return data
    out = []
    for index in range(len(tokens.kinds) - 1):
        if index and tokens.starts[index] > tokens.ends[index - 1]:
            out.append(" ")
        out.append(tokens.text(index))
    return "".join(out).encode()


def pack_ann(ann: Annotation) -> tuple:
    val = lambda v: (isinstance(v, Bare), str(v) if isinstance(v, Bare) else v)
    return ann.name, ann.where, [val(v) for v in ann.values], [(k, *val(v)) for k, v in ann.named.items()]


def unpack_ann(raw: tuple) -> Annotation:
    ann = Annotation(raw[0], raw[1])
    ann.values = [Bare(v) if bare else v for bare, v in raw[2]]
    ann.named = {k: Bare(v) if bare else v for k, bare, v in raw[3]}
    return ann


def pack(declarations: list) -> list:
    """Serializes parsed btrd declarations into marshal-safe tuples."""
    out = []
    for d in declarations:
        anns = [pack_ann(a) for a in d.annotations]
        if isinstance(d, Declaration):
            out.append((0, d.keyword, d.name, anns, d.where, list(d.generics.items())))
        else:
            params = [(p.name, p.kind, p.of, [pack_ann(a) for a in p.annotations]) for p in d.parameters]
            out.append((1, d.name, d.result, d.of, list(d.generics.items()), params, anns, d.body, d.where))
    return out


def unpack(raw: list) -> list:
    """Rebuilds Declaration and Feature objects from `pack()` tuples."""
    out = []
    for item in raw:
        if item[0] == 0:
            out.append(Declaration(item[1], item[2], [unpack_ann(a) for a in item[3]], item[4], dict(item[5])))
        else:
            params = [Parameter(n, k, of, [unpack_ann(a) for a in anns]) for n, k, of, anns in item[5]]
            out.append(Feature(item[1], item[2], item[3], dict(item[4]), params, [unpack_ann(a) for a in item[6]],
                               item[7], item[8]))
    return out
