"""The language, read from btrd.

types.btrd says what each built-in type is in C. core.btrd gives each core feature's pattern and
the C it becomes. targets.btrd holds the rest of what the engine writes in C. From the patterns the
engine builds its operator tables and a trie of statement words, so this file holds no operator,
statement or C spelling of its own.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .lexer import BASE_SYMBOLS, LexError, TokenKind, lex, line_and_column, symbol_runs
from .parser import Declaration, DeclarationParser, ParseError, SourceFile

# Parameter types that stand for a piece of code rather than a value.
CODE_PIECES = frozenset({"Block"})

# Words the engine's own syntax reserves. Pattern words are added as the patterns are read.
ENGINE_WORDS = frozenset({"class", "import", "package", "private", "public", "return", "static", "target", "type",
                          "var"})


class LanguageError(RuntimeError):
    code = "E0003"


@dataclass
class Type:
    name: str
    c: str
    math: str | None = None
    literal: str = "{value}"
    categories: frozenset[str] = frozenset()
    size: int | None = None
    include: str | None = None  # the C header that declares it

    def holds(self, value: int) -> bool:
        """Whether an integer literal fits, from the type's size and sign."""
        if "integer" not in self.categories or self.size is None:
            return False
        bits = self.size * 8
        if "signed" in self.categories:
            return -(1 << (bits - 1)) <= value < (1 << (bits - 1))
        return 0 <= value < (1 << bits)


@dataclass
class Syntax:
    id: int
    pattern: str
    words: list[tuple[str, str]]  # ("literal", word) or ("hole", parameter name)
    position: str  # "statement", "prefix" or "infix"
    precedence: int
    features: list[Declaration]  # the overloads that share this pattern

    @property
    def holes(self) -> list[str]:
        return [word for kind, word in self.words if kind == "hole"]

    @property
    def symbol(self) -> str:
        return next(word for kind, word in self.words if kind == "literal")


@dataclass
class Step:
    """One point in the statement trie: the words that may come next, or a hole, or the end."""
    literals: dict[str, Step] = field(default_factory=dict)
    hole: tuple[str, Step] | None = None  # "block" or "expression", and the step after it
    syntax: Syntax | None = None  # set when a pattern may end here

    def expected(self) -> str:
        options = [f"'{word}'" for word in self.literals]
        if self.hole is not None:
            options.append("a block" if self.hole[0] == "block" else "an expression")
        return " or ".join(options) or "the end of the statement"


@dataclass
class Target:
    """What the engine writes in C besides types and core features, from targets.btrd."""
    reserved: frozenset[str]  # names C keeps; a btrc name that is one gets a trailing underscore
    flags: list[str]
    banner: str  # the comment that opens each C file
    include: str  # one #include line
    main: dict[str, str]  # the C entry point, by the result type of btrc's main


@dataclass
class Language:
    types: dict[str, Type]
    target: Target
    syntaxes: list[Syntax]
    statements: dict[str, Step]
    prefix: dict[str, Syntax]
    infix: dict[str, Syntax]
    symbols: frozenset[str]
    words: frozenset[str]  # reserved words, which never name a declaration

    @staticmethod
    def load(directory: Path) -> Language:
        types = {declaration.name: read_type(declaration)
                 for declaration in read(directory / "types.btrd").declarations}
        groups: dict[str, list[Declaration]] = {}
        for declaration in read(directory / "core.btrd").declarations:
            core, emit = declaration.annotation("core"), declaration.annotation("emit")
            if core is None or emit is None:
                raise LanguageError(f"core.btrd: '{declaration.name}' needs @core and @emit")
            groups.setdefault(core.arguments[0], []).append(declaration)
        targets = [declaration for declaration in read(directory / "targets.btrd").declarations
                   if declaration.kind == "target"]
        if len(targets) != 1:
            raise LanguageError("targets.btrd: there must be one target")
        language = Language(types, read_target(targets[0]), [], {}, {}, {}, BASE_SYMBOLS, ENGINE_WORDS)
        for pattern, features in groups.items():
            language.add(pattern, features)
        return language

    def add(self, pattern: str, features: list[Declaration]) -> None:
        first = features[0]
        parameter_types = {parameter.name: parameter.type for parameter in first.parameters}
        tokens = lex(pattern, BASE_SYMBOLS | symbol_runs(pattern))
        words = [("hole" if tokens.kind(index) == TokenKind.Name and tokens.text(index) in parameter_types
                  else "literal", tokens.text(index)) for index in range(len(tokens) - 1)]
        holes = [word for kind, word in words if kind == "hole"]
        for feature in features:
            if [parameter.name for parameter in feature.parameters] != holes:
                raise LanguageError(f"core.btrd: the parameters of '{feature.name}' must be the holes "
                                    f"of \"{pattern}\", in the same order")
        precedences = {feature.annotation("core").named.get("precedence", 0) for feature in features}
        if len(precedences) > 1:
            raise LanguageError(f"core.btrd: every \"{pattern}\" needs the same precedence")
        shape = [kind for kind, _ in words]
        if shape[0] == "literal" and first.result == "void":
            position = "statement"
        elif shape in (["literal"], ["literal", "hole"]):
            position = "prefix"
        elif shape == ["hole", "literal", "hole"]:
            position = "infix"
        else:
            raise LanguageError(f"core.btrd: the engine can't parse a pattern shaped like \"{pattern}\" yet")
        syntax = Syntax(len(self.syntaxes), pattern, words, position, precedences.pop(), features)
        self.syntaxes.append(syntax)
        self.symbols = self.symbols | symbol_runs(pattern)
        self.words = self.words | {word for kind, word in words if kind == "literal" and word[0].isalpha()}
        if position == "statement":
            self.add_statement(syntax, parameter_types)
        else:
            table = self.prefix if position == "prefix" else self.infix
            operator = words[0][1] if position == "prefix" else words[1][1]
            if operator in table:
                raise LanguageError(f"core.btrd: \"{pattern}\" and \"{table[operator].pattern}\" start the same way")
            if holes and syntax.precedence <= 0:
                raise LanguageError(f"core.btrd: \"{pattern}\" needs a precedence")
            table[operator] = syntax

    def add_statement(self, syntax: Syntax, parameter_types: dict[str, str]) -> None:
        step = self.statements.setdefault(syntax.words[0][1], Step())
        for kind, word in syntax.words[1:]:
            if kind == "literal":
                step = step.literals.setdefault(word, Step())
                continue
            hole_kind = "block" if parameter_types[word] in CODE_PIECES else "expression"
            if step.hole is None:
                step.hole = (hole_kind, Step())
            elif step.hole[0] != hole_kind:
                raise LanguageError(f"core.btrd: \"{syntax.pattern}\" puts a {hole_kind} where another pattern "
                                    f"puts a {step.hole[0]}")
            step = step.hole[1]
        if step.syntax is not None:
            raise LanguageError(f"core.btrd: \"{syntax.pattern}\" is declared twice")
        step.syntax = syntax


def read(path: Path) -> SourceFile:
    source = path.read_text()
    try:
        return DeclarationParser(lex(source, BASE_SYMBOLS)).file()
    except (LexError, ParseError) as error:
        offset = error.offset if isinstance(error, LexError) else lex(source).starts[error.token]
        line, column = line_and_column(source, offset)
        raise LanguageError(f"{path.name}:{line}:{column}: {error}") from error


def read_type(declaration: Declaration) -> Type:
    c, size = declaration.annotation("c"), declaration.annotation("size")
    if c is None:
        raise LanguageError(f"types.btrd: '{declaration.name}' needs @c")
    return Type(
        name=declaration.name,
        c=c.arguments[0],
        math=c.named.get("math"),
        literal=c.named.get("literal", "{value}"),
        categories=frozenset(annotation.name for annotation in declaration.annotations
                             if not annotation.arguments and not annotation.named),
        size=size.arguments[0] if size else None,
        include=c.named.get("include"),
    )


def read_target(declaration: Declaration) -> Target:
    found = {name: declaration.annotation(name) for name in ("reserved", "flags", "banner", "include", "main")}
    missing = [f"@{name}" for name, annotation in found.items() if annotation is None]
    if missing:
        raise LanguageError(f"targets.btrd: '{declaration.name}' needs {', '.join(missing)}")
    return Target(frozenset(found["reserved"].arguments), list(found["flags"].arguments),
                  found["banner"].arguments[0], found["include"].arguments[0], dict(found["main"].named))
