"""The language, read from btrd.

types.btrd says what each built-in type is in C. core.btrd gives each core feature's pattern and
the C it becomes. Each file in features/ holds shorthands: features whose body, in btrc, is the
plainer code they stand for. targets.btrd holds the rest of what the engine writes in C. From the
patterns the engine builds its operator tables and a trie of statement words, so this file holds
no operator, statement or C spelling of its own.

A shorthand's body is read once the parser knows every pattern, so it may use any feature. Rules
that keep lowering safe are checked here, when the language loads, rather than at each use: every
value it takes appears once in its body, so it runs once, and no shorthand reaches itself.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .c import Grammar, Operator, TemplateError
from .lexer import BASE_SYMBOLS, LexError, TokenKind, lex, line_and_column, symbol_runs
from .parser import BodyParser, Declaration, DeclarationParser, ParseError
from .tree import NodeKind

# Parameter types that stand for a piece of code rather than a value: `{ ... }`, and one statement
# without its `;`, like `i32 i = 0` or `i += 1`.
CODE_PIECES = frozenset({"Block", "Statement"})

# Words the engine's own syntax reserves. Pattern words are added as the patterns are read.
ENGINE_WORDS = frozenset({"class", "import", "package", "private", "public", "return", "self", "static", "target",
                          "type", "var"})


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
    literal_tree: tuple | None = None  # `literal` as C, with a hole for the digits
    members: tuple[Type, ...] = ()  # for a type parameter checked on its own, every type it can be
    declaration: Declaration | None = None  # for a class, its declaration
    is_object: bool = False  # a class's type, which counts references

    @property
    def module(self) -> str:
        """For a class, which is named with its module, that module."""
        return self.name.rpartition(".")[0]

    @property
    def structure(self) -> str:
        """For a class, its C struct, whose name starts the names of its functions."""
        return self.name.replace(".", "_")

    def holds(self, value: int) -> bool:
        """Whether an integer literal fits, from the type's size and sign. A literal fits a type
        parameter only if it fits every type the parameter can be."""
        if self.members:
            return all(member.holds(value) for member in self.members)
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
    hole: tuple[str, Step] | None = None  # "block", "statement" or "expression", and the step after it
    syntax: Syntax | None = None  # set when a pattern may end here

    def expected(self) -> str:
        options = [f"'{word}'" for word in self.literals]
        if self.hole is not None:
            options.append({"block": "a block", "statement": "a statement"}.get(self.hole[0], "an expression"))
        return " or ".join(options) or "the end of the statement"


@dataclass
class Objects:
    """How objects live in C, from targets.btrd's @object."""
    count: str  # the field that counts references
    count_type: str  # its btrc type
    allocate: tuple  # C with a type hole, {type}
    failed: tuple
    free: tuple  # C with a value hole, {object}
    none: str
    include: str


@dataclass
class Target:
    """What the engine writes in C besides types and core features, from targets.btrd."""
    reserved: frozenset[str]  # names C keeps; a btrc name that is one gets a trailing underscore
    flags: list[str]
    banner: str  # the comment that opens each C file
    include: str  # one #include line
    entry: str  # the C entry point's declarator
    main: dict[str, list]  # its statements, with a hole for the call, by the result type of btrc's main
    grammar: Grammar
    objects: Objects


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
    # Shorthands that take only values, lowered once per set of types: the result type, the C
    # with a hole per value, and the headers it includes. The checker fills it in.
    lowered: dict = field(default_factory=dict)

    def parameter(self, name: str, constraint: str | None) -> Type:
        """A type parameter as a type of its own, for checking a generic function once for every
        type it can take: it has only the categories all of those types share."""
        members = tuple(type for type in self.types.values()
                        if type.name != "void" and (constraint is None or constraint in type.categories))
        categories = frozenset.intersection(*(type.categories for type in members)) if members else frozenset()
        return Type(name, name, name, categories=categories, literal_tree=("hole", "value"), members=members)

    @staticmethod
    def load(directory: Path) -> Language:
        types = {declaration.name: read_type(declaration)
                 for declaration in read(directory / "types.btrd")[1].declarations}
        groups: dict[str, tuple[str, list[Declaration]]] = {}
        for declaration in read(directory / "core.btrd")[1].declarations:
            core, emit = declaration.annotation("core"), declaration.annotation("emit")
            if core is None or emit is None:
                raise LanguageError(f"core.btrd: '{declaration.name}' needs @core and @emit")
            groups.setdefault(core.arguments[0], ("core.btrd", []))[1].append(declaration)
        shorthands = []
        for path in sorted((directory / "features").glob("*.btrd")):
            declarations = read(path)[1].declarations
            for declaration in declarations:
                shorthand = declaration.annotation("shorthand")
                if shorthand is None or declaration.body is None:
                    raise LanguageError(f"features/{path.name}: '{declaration.name}' needs @shorthand and a body")
                groups.setdefault(shorthand.arguments[0], (f"features/{path.name}", []))[1].append(declaration)
            shorthands.append((path, declarations))
        targets = [declaration for declaration in read(directory / "targets.btrd")[1].declarations
                   if declaration.kind == "target"]
        if len(targets) != 1:
            raise LanguageError("targets.btrd: there must be one target")
        target = read_target(targets[0])
        language = Language(types, target, [], {}, {}, {}, BASE_SYMBOLS, ENGINE_WORDS)
        for type in types.values():
            type.literal_tree = parse_template(target.grammar, f"types.btrd: '{type.name}'", type.literal,
                                               {"value": "value"}, False)
        for pattern, (where, features) in groups.items():
            language.add(where, pattern, features)
        for path, declarations in shorthands:
            # Lexed again now that every operator is known, so `+=` in a body is one token.
            tokens, file = read(path, language.symbols)
            for declaration, again in zip(declarations, file.declarations):
                language.read_body(path, tokens, declaration, again.body)
        language.refuse_cycles()
        return language

    def add(self, where: str, pattern: str, features: list[Declaration]) -> None:
        first = features[0]
        parameter_types = {parameter.name: parameter.type for parameter in first.parameters}
        tokens = lex(pattern, BASE_SYMBOLS | symbol_runs(pattern))
        words = [("hole" if tokens.kind(index) == TokenKind.Name and tokens.text(index) in parameter_types
                  else "literal", tokens.text(index)) for index in range(len(tokens) - 1)]
        holes = [word for kind, word in words if kind == "hole"]
        for feature in features:
            if [parameter.name for parameter in feature.parameters] != holes:
                raise LanguageError(f"{where}: the parameters of '{feature.name}' must be the holes "
                                    f"of \"{pattern}\", in the same order")
        if len(features) > 1 and any(parameter_types[hole] in CODE_PIECES for hole in holes):
            raise LanguageError(f"{where}: \"{pattern}\" takes a piece of code, so it can have only one declaration")
        precedences = {pattern_of(feature).named.get("precedence", 0) for feature in features}
        if len(precedences) > 1:
            raise LanguageError(f"{where}: every \"{pattern}\" needs the same precedence")
        shape = [kind for kind, _ in words]
        if shape[0] == "literal" and first.result == "void":
            position = "statement"
        elif shape in (["literal"], ["literal", "hole"]):
            position = "prefix"
        elif shape == ["hole", "literal", "hole"]:
            position = "infix"
        else:
            raise LanguageError(f"{where}: the engine can't parse a pattern shaped like \"{pattern}\" yet")
        for feature in features:
            if feature.annotation("emit") is not None:
                parse_template(self.target.grammar, f"{where}: '{feature.name}'", feature.annotation("emit").arguments[0],
                               template_holes(feature), position == "statement")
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
                raise LanguageError(f"{where}: \"{pattern}\" and \"{table[operator].pattern}\" start the same way")
            if holes and syntax.precedence <= 0:
                raise LanguageError(f"{where}: \"{pattern}\" needs a precedence")
            table[operator] = syntax

    def add_statement(self, syntax: Syntax, parameter_types: dict[str, str]) -> None:
        step = self.statements.setdefault(syntax.words[0][1], Step())
        for kind, word in syntax.words[1:]:
            if kind == "literal":
                step = step.literals.setdefault(word, Step())
                continue
            hole_kind = {"Block": "block", "Statement": "statement"}.get(parameter_types[word], "expression")
            if step.hole is None:
                step.hole = (hole_kind, Step())
            elif step.hole[0] != hole_kind:
                raise LanguageError(f"\"{syntax.pattern}\" puts a {hole_kind} where another pattern "
                                    f"puts a {step.hole[0]}")
            step = step.hole[1]
        if step.syntax is not None:
            raise LanguageError(f"\"{syntax.pattern}\" is declared twice")
        step.syntax = syntax

    def read_body(self, path: Path, tokens, declaration: Declaration, body: tuple[int, int]) -> None:
        """Parses a shorthand's body and checks the rules that make substituting it safe."""
        where = f"features/{path.name}: '{declaration.name}'"
        try:
            parser = BodyParser(tokens, self, body[0])
            parser.block()
        except ParseError as error:
            line, column = line_and_column(path.read_text(), tokens.starts[error.token])
            raise LanguageError(f"features/{path.name}:{line}:{column}: {error}") from error
        tree = parser.tree
        uses = {parameter.name: 0 for parameter in declaration.parameters}
        for node in range(len(tree)):
            kind = tree.kind(node)
            if kind == NodeKind.Call:
                raise LanguageError(f"{where}: a shorthand's body can't call functions yet")
            if kind == NodeKind.Name and tokens.text(tree.tokens[node]) in uses:
                uses[tokens.text(tree.tokens[node])] += 1
        statements = tree.children(len(tree) - 1)
        returns = [node for node in range(len(tree)) if tree.kind(node) == NodeKind.Return]
        if declaration.result == "void" and returns:
            raise LanguageError(f"{where}: returns nothing, so its body can't use `return`")
        if declaration.result != "void" and (len(statements) != 1 or tree.kind(statements[0]) != NodeKind.Return
                                             or not tree.children(statements[0])):
            raise LanguageError(f"{where}: a shorthand with a value must be one `return` of an expression")
        for parameter in declaration.parameters:
            count, place = uses[parameter.name], parameter.annotation("place") is not None
            if count == 0 or (count > 1 and not place):
                raise LanguageError(f"{where}: its body must use '{parameter.name}' "
                                    f"{'at least once' if place else 'once'}, and uses it {count} times")
        declaration.lowering = (tokens, tree)

    def refuse_cycles(self) -> None:
        """A shorthand whose body reaches its own pattern would never finish lowering."""
        uses = {syntax.id: {syntax_id for feature in syntax.features if feature.lowering
                            for node, syntax_id in enumerate(feature.lowering[1].data)
                            if feature.lowering[1].kind(node) == NodeKind.Feature}
                for syntax in self.syntaxes}
        state: dict[int, str] = {}

        def visit(syntax_id: int) -> None:
            state[syntax_id] = "visiting"
            for used in uses[syntax_id]:
                if state.get(used) == "visiting":
                    raise LanguageError(f"\"{self.syntaxes[used].pattern}\" reaches itself through its body")
                if used not in state:
                    visit(used)
            state[syntax_id] = "done"

        for syntax_id in uses:
            if syntax_id not in state:
                visit(syntax_id)


def pattern_of(declaration: Declaration):
    """The @core or @shorthand annotation that gives a feature its syntax."""
    return declaration.annotation("core") or declaration.annotation("shorthand")


def template_holes(declaration: Declaration) -> dict[str, str]:
    """What each placeholder in a declaration's @emit stands for: a value, a block or a type."""
    found = {name: "type" for name, _ in declaration.type_parameters}
    found.update({parameter.name: "block" if parameter.type in CODE_PIECES else "value"
                  for parameter in declaration.parameters})
    return found


def parse_template(grammar: Grammar, where: str, text: str, kinds: dict[str, str], statement) -> tuple | list:
    try:
        return grammar.template(text, kinds, statement)
    except TemplateError as error:
        raise LanguageError(f"{where}: {error}") from error


def read(path: Path, symbols: frozenset[str] | None = None) -> tuple:
    """A btrd file's tokens and declarations. Bodies are skipped, for read_body to parse later, so
    until the operators are known any run of operator characters may stand as one."""
    source, tokens = path.read_text(), None
    try:
        tokens = lex(source, BASE_SYMBOLS | symbol_runs(source) if symbols is None else symbols)
        return tokens, DeclarationParser(tokens).file()
    except (LexError, ParseError) as error:
        offset = error.offset if isinstance(error, LexError) else tokens.starts[error.token]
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
    names = ("reserved", "flags", "banner", "include", "entry", "main", "cast", "conditional", "object")
    found = {name: declaration.annotation(name) for name in names}
    missing = [f"@{name}" for name, annotation in found.items() if annotation is None]
    if missing:
        raise LanguageError(f"targets.btrd: '{declaration.name}' needs {', '.join(missing)}")

    def operators(kind: str) -> dict[str, Operator]:
        return {symbol: Operator(symbol, annotation.named["precedence"], annotation.named.get("family", ""),
                                 annotation.named.get("associative", False), annotation.named.get("right", False))
                for annotation in declaration.annotations if annotation.name == kind for symbol in annotation.arguments}

    clarify = frozenset(tuple(annotation.arguments) for annotation in declaration.annotations
                        if annotation.name == "clarify")
    grammar = Grammar(operators("binary"), operators("unary"), found["cast"].named["precedence"],
                      found["conditional"].named["precedence"], clarify)
    main = {result: parse_template(grammar, f"targets.btrd: @main({result})", text, {"call": "value"}, "list")
            for result, text in found["main"].named.items()}
    spelled = found["object"].named
    objects = Objects(spelled["count"], spelled["countType"],
                      parse_template(grammar, "targets.btrd: @object", spelled["allocate"], {"type": "type"}, False),
                      parse_template(grammar, "targets.btrd: @object", spelled["failed"], {}, False),
                      parse_template(grammar, "targets.btrd: @object", spelled["free"], {"object": "value"}, False),
                      spelled["none"], spelled["include"])
    return Target(frozenset(found["reserved"].arguments), list(found["flags"].arguments), found["banner"].arguments[0],
                  found["include"].arguments[0], found["entry"].arguments[0], main, grammar, objects)
