"""Two parsers over one token stream.

Declarations have a fixed syntax, the same in btrc and btrd. The first build stage reads only
declarations and skips each body by matching braces, so it never needs another file.

Bodies are parsed later, one function at a time, by a parser built from the patterns in
core.btrd: a statement pattern is found by its first word and followed word by word, and an
operator is parsed by its precedence. The engine adds only blocks, variables, assignment,
`return`, calls, names and numbers.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from .lexer import TokenKind, Tokens
from .tree import NodeKind, Tree

if TYPE_CHECKING:
    from .language import Language, Step


class ParseError(Exception):
    def __init__(self, token: int, message: str):
        super().__init__(message)
        self.token = token


class Word(str):
    """A bare name used as an annotation argument, as in @core(implicit)."""


def render_value(value: object) -> str:
    if isinstance(value, Word):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'


def unescape(text: str) -> str:
    characters, index = [], 0
    while index < len(text):
        if text[index] == "\\" and index + 1 < len(text):
            characters.append({"n": "\n", "t": "\t"}.get(text[index + 1], text[index + 1]))
            index += 2
        else:
            characters.append(text[index])
            index += 1
    return "".join(characters)


@dataclass
class Annotation:
    name: str
    arguments: list = field(default_factory=list)
    named: dict = field(default_factory=dict)

    def text(self) -> str:
        parts = [render_value(value) for value in self.arguments]
        parts += [f"{name} = {render_value(value)}" for name, value in self.named.items()]
        return f"@{self.name}({', '.join(parts)})" if parts else f"@{self.name}"


@dataclass
class Parameter:
    type: str
    name: str
    token: int = 0  # the type's token, for messages


@dataclass
class Declaration:
    kind: str  # "package", "type", "class" or "function"
    name: str
    visibility: str = "package"  # "public", "package" or "private"
    static: bool = False
    annotations: list[Annotation] = field(default_factory=list)
    type_parameters: list[tuple[str, str | None]] = field(default_factory=list)
    result: str | None = None
    result_token: int = 0
    parameters: list[Parameter] = field(default_factory=list)
    members: list[Declaration] = field(default_factory=list)
    body: tuple[int, int] | None = None  # the tokens of the body's braces
    first: int = 0
    last: int = 0

    def annotation(self, name: str) -> Annotation | None:
        return next((annotation for annotation in self.annotations if annotation.name == name), None)

    def signature(self) -> str:
        """The declaration as btrd, spaced one way and without a body. Interfaces are made of these,
        so reformatting a file never changes its interface."""
        words = [annotation.text() for annotation in self.annotations]
        if self.visibility != "package":
            words.append(self.visibility)
        if self.static:
            words.append("static")
        if self.kind in ("package", "type"):
            words.append(f"{self.kind} {self.name};")
        elif self.kind == "class":
            members = "".join(f"\n\t{member.signature()}" for member in self.members)
            words.append(f"class {self.name} {{{members}\n}}")
        else:
            generics = ""
            if self.type_parameters:
                generics = "<" + ", ".join(name if constraint is None else f"{name} : {constraint}"
                                           for name, constraint in self.type_parameters) + ">"
            parameters = ", ".join(f"{parameter.type} {parameter.name}" for parameter in self.parameters)
            words.append(f"{self.result} {self.name}{generics}({parameters});")
        return " ".join(words)


@dataclass
class SourceFile:
    imports: list[tuple[str, int]]  # module name and the token of `import`
    declarations: list[Declaration]


class Parser:
    def __init__(self, tokens: Tokens, at: int = 0):
        self.tokens = tokens
        self.at = at

    def kind(self, ahead: int = 0) -> TokenKind:
        return self.tokens.kind(min(self.at + ahead, len(self.tokens) - 1))

    def peek(self, ahead: int = 0) -> str:
        return self.tokens.text(min(self.at + ahead, len(self.tokens) - 1))

    def advance(self) -> int:
        index = self.at
        if self.kind() != TokenKind.End:
            self.at += 1
        return index

    def accept(self, text: str) -> bool:
        if self.peek() == text and self.kind() != TokenKind.Text:
            self.at += 1
            return True
        return False

    def expect(self, text: str) -> int:
        if self.peek() == text and self.kind() != TokenKind.Text:
            return self.advance()
        raise ParseError(self.at, f"expected '{text}', found {self.describe()}")

    def name(self) -> int:
        if self.kind() == TokenKind.Name:
            return self.advance()
        raise ParseError(self.at, f"expected a name, found {self.describe()}")

    def describe(self) -> str:
        return "the end of the file" if self.kind() == TokenKind.End else f"'{self.peek()}'"


class DeclarationParser(Parser):
    def file(self) -> SourceFile:
        imports = []
        while self.peek() == "import":
            token = self.advance()
            imports.append((self.dotted(), token))
            self.expect(";")
        declarations = []
        while self.kind() != TokenKind.End:
            declarations.append(self.declaration())
        return SourceFile(imports, declarations)

    def dotted(self) -> str:
        parts = [self.tokens.text(self.name())]
        while self.accept("."):
            parts.append(self.tokens.text(self.name()))
        return ".".join(parts)

    def declaration(self) -> Declaration:
        first = self.at
        annotations = []
        while self.peek() == "@":
            annotations.append(self.annotation())
        visibility = "package"
        if self.peek() in ("public", "private"):
            visibility = self.tokens.text(self.advance())
        static = self.accept("static")
        word = self.peek()
        if word == "package":
            self.advance()
            declaration = Declaration("package", self.dotted())
            self.expect(";")
        elif word == "type":
            self.advance()
            declaration = Declaration("type", self.tokens.text(self.name()))
            self.expect(";")
        elif word == "class":
            self.advance()
            declaration = Declaration("class", self.tokens.text(self.name()))
            self.expect("{")
            while self.peek() != "}" and self.kind() != TokenKind.End:
                declaration.members.append(self.declaration())
            self.expect("}")
        else:
            declaration = self.function()
        declaration.visibility = visibility
        declaration.static = static
        declaration.annotations = annotations
        declaration.first = first
        declaration.last = self.at - 1
        return declaration

    def function(self) -> Declaration:
        result = self.name()
        declaration = Declaration("function", self.tokens.text(self.name()),
                                  result=self.tokens.text(result), result_token=result)
        if self.accept("<"):
            while True:
                name = self.tokens.text(self.name())
                constraint = self.tokens.text(self.name()) if self.accept(":") else None
                declaration.type_parameters.append((name, constraint))
                if self.accept(">"):
                    break
                self.expect(",")
        self.expect("(")
        if not self.accept(")"):
            while True:
                type_token = self.name()
                name = self.tokens.text(self.name())
                declaration.parameters.append(Parameter(self.tokens.text(type_token), name, type_token))
                if self.accept(")"):
                    break
                self.expect(",")
        if self.peek() == "{":
            declaration.body = self.skip_body()
        else:
            self.expect(";")
        return declaration

    def skip_body(self) -> tuple[int, int]:
        """Finds the end of a body by counting braces, without parsing what's inside."""
        opening = self.expect("{")
        depth = 1
        while depth:
            if self.kind() == TokenKind.End:
                raise ParseError(opening, "this '{' is never closed")
            if self.kind() == TokenKind.Symbol:
                depth += {"{": 1, "}": -1}.get(self.peek(), 0)
            closing = self.advance()
        return opening, closing

    def annotation(self) -> Annotation:
        self.expect("@")
        annotation = Annotation(self.tokens.text(self.name()))
        if self.accept("("):
            while not self.accept(")"):
                if self.kind() == TokenKind.Name and self.peek(1) == "=":
                    name = self.tokens.text(self.advance())
                    self.advance()
                    annotation.named[name] = self.value()
                else:
                    annotation.arguments.append(self.value())
                if self.peek() != ")":
                    self.expect(",")
        return annotation

    def value(self) -> object:
        kind, index = self.kind(), self.at
        text = self.tokens.text(index)
        if kind == TokenKind.Text:
            self.advance()
            return unescape(text[1:-1])
        if kind == TokenKind.Number:
            self.advance()
            return int(text.replace("_", ""))
        if kind == TokenKind.Name:
            self.advance()
            return {"true": True, "false": False}.get(text, Word(text))
        raise ParseError(index, f"expected a value, found {self.describe()}")


class BodyParser(Parser):
    def __init__(self, tokens: Tokens, language: Language, at: int):
        super().__init__(tokens, at)
        self.language = language
        self.tree = Tree()

    def block(self) -> int:
        node = self.tree.begin(NodeKind.Block, self.expect("{"))
        while self.peek() != "}":
            if self.kind() == TokenKind.End:
                raise ParseError(self.at, "expected '}', found the end of the file")
            self.statement()
        self.expect("}")
        self.tree.end(node)
        return node

    def statement(self) -> None:
        word, kind = self.peek(), self.kind()
        if word == "{" and kind == TokenKind.Symbol:
            self.block()
            return
        if kind != TokenKind.Name:
            self.evaluate()
            return
        if word == "return":
            node = self.tree.begin(NodeKind.Return, self.advance())
            if self.peek() != ";":
                self.expression()
            self.expect(";")
            self.tree.end(node)
        elif word == "var":
            self.advance()
            node = self.tree.begin(NodeKind.Variable, self.name())
            self.expect("=")
            self.expression()
            self.expect(";")
            self.tree.end(node)
        elif word in self.language.statements:
            self.pattern(self.language.statements[word])
        elif self.kind(1) == TokenKind.Name:  # i32 total = 0;
            type_token = self.advance()
            node = self.tree.begin(NodeKind.Variable, self.name())
            self.tree.begin(NodeKind.TypeName, type_token)
            self.expect("=")
            self.expression()
            self.expect(";")
            self.tree.end(node)
        elif self.peek(1) == "=":
            node = self.tree.begin(NodeKind.Assign, self.advance())
            self.advance()
            self.expression()
            self.expect(";")
            self.tree.end(node)
        else:
            self.evaluate()

    def evaluate(self) -> None:
        node = self.tree.begin(NodeKind.Evaluate, self.at)
        self.expression()
        self.expect(";")
        self.tree.end(node)

    def pattern(self, step: Step) -> None:
        """Follows a statement pattern from its first word. Literal words must match, holes parse a
        block or an expression, and the statement ends where no next word matches."""
        node = self.tree.begin(NodeKind.Feature, self.advance())
        while True:
            if self.kind() != TokenKind.Text and self.peek() in step.literals:
                step = step.literals[self.tokens.text(self.advance())]
            elif step.hole is not None:
                hole_kind, step = step.hole
                if hole_kind == "block":
                    self.block()
                else:
                    self.expression()
            elif step.syntax is not None:
                break
            else:
                raise ParseError(self.at, f"expected {step.expected()}, found {self.describe()}")
        self.tree.data[node] = step.syntax.id
        self.tree.end(node)

    def expression(self, limit: int = 0) -> int:
        """Parses operators by precedence: an operator binds only if it binds tighter than `limit`,
        so `a - b - c` groups from the left."""
        first = len(self.tree)
        self.operand()
        while self.kind() in (TokenKind.Symbol, TokenKind.Name):
            syntax = self.language.infix.get(self.peek())
            if syntax is None or syntax.precedence <= limit:
                break
            node = self.tree.wrap(first, NodeKind.Feature, self.advance(), syntax.id)
            self.expression(syntax.precedence)
            self.tree.end(node)
        return first

    def operand(self) -> None:
        kind, word = self.kind(), self.peek()
        if kind == TokenKind.Number:
            self.tree.begin(NodeKind.Number, self.advance())
            return
        if kind == TokenKind.Symbol and word == "(":
            self.advance()
            self.expression()
            self.expect(")")
            return
        syntax = self.language.prefix.get(word) if kind in (TokenKind.Symbol, TokenKind.Name) else None
        if syntax is not None:
            node = self.tree.begin(NodeKind.Feature, self.advance(), syntax.id)
            if syntax.holes:
                self.expression(syntax.precedence)
            self.tree.end(node)
            return
        if kind != TokenKind.Name:
            raise ParseError(self.at, f"expected an expression, found {self.describe()}")
        if self.peek(1) == "(":
            node = self.tree.begin(NodeKind.Call, self.advance())
            self.arguments()
            self.tree.end(node)
        elif self.peek(1) == "." and self.kind(2) == TokenKind.Name and self.peek(3) == "(":
            receiver = self.advance()
            self.advance()
            node = self.tree.begin(NodeKind.Call, self.advance(), 1)
            self.tree.begin(NodeKind.Name, receiver)
            self.arguments()
            self.tree.end(node)
        else:
            self.tree.begin(NodeKind.Name, self.advance())

    def arguments(self) -> None:
        self.expect("(")
        if self.accept(")"):
            return
        while True:
            self.expression()
            if self.accept(")"):
                return
            self.expect(",")
