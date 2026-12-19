"""Two parsers over one token stream.

Declarations have a fixed syntax, the same in btrc and btrd. The first build stage reads only
declarations and skips each body by matching braces, so it never needs another file.

Bodies are parsed later, one function at a time, by a parser built from the patterns in
core.btrd and features/: a statement pattern is found by its first word and followed word by word,
and an operator is parsed by its precedence. The engine adds only blocks, variables, `return`,
calls, names and numbers.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import cached_property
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
    annotations: list[Annotation] = field(default_factory=list)  # @place: the argument must be a variable

    def annotation(self, name: str) -> Annotation | None:
        return next((annotation for annotation in self.annotations if annotation.name == name), None)

    def text(self) -> str:
        return " ".join([annotation.text() for annotation in self.annotations] + [self.type, self.name])


@dataclass
class Declaration:
    # "package", "target", "type", "class", "function", or in a class "field", "constructor" or "destructor"
    kind: str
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
    value: str | None = None  # a field's starting value, a literal as written
    lowering: tuple | None = None  # a shorthand's body as (tokens, tree), once the language has read it
    first: int = 0
    last: int = 0

    @cached_property
    def constrained(self) -> tuple[tuple[int, str], ...]:
        """Each parameter whose type is a type parameter that requires a category, by its index,
        with the category. Read once parsed."""
        constraints = {name: constraint for name, constraint in self.type_parameters if constraint is not None}
        return tuple((index, constraints[parameter.type]) for index, parameter in enumerate(self.parameters)
                     if parameter.type in constraints)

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
        if self.kind in ("package", "target", "type"):
            words.append(f"{self.kind} {self.name};")
        elif self.kind == "class":
            members = "".join(f"\n\t{member.signature()}" for member in self.members)
            words.append(f"class {self.name} {{{members}\n}}")
        elif self.kind == "field":
            words.append(f"{self.result} {self.name}" + (f" = {self.value};" if self.value is not None else ";"))
        elif self.kind in ("constructor", "destructor"):
            parameters = ", ".join(parameter.text() for parameter in self.parameters)
            words.append(f"{'~' if self.kind == 'destructor' else ''}{self.result}({parameters});")
        else:
            generics = ""
            if self.type_parameters:
                generics = "<" + ", ".join(name if constraint is None else f"{name} : {constraint}"
                                           for name, constraint in self.type_parameters) + ">"
            parameters = ", ".join(parameter.text() for parameter in self.parameters)
            words.append(f"{self.result} {self.name}{generics}({parameters});")
        return " ".join(words)

    def data(self) -> list:
        """The declaration as plain lists. A check job gets these, so it never parses a signature again."""
        return [self.kind, self.name, self.visibility, self.static, annotation_data(self.annotations),
                self.type_parameters, self.result,
                [[parameter.type, parameter.name, annotation_data(parameter.annotations)] for parameter in self.parameters],
                [member.data() for member in self.members], self.value]

    @staticmethod
    def load(data: list) -> Declaration:
        kind, name, visibility, static, annotations, type_parameters, result, parameters, members, value = data
        return Declaration(kind, name, visibility, static, [Annotation(*annotation) for annotation in annotations],
                           [tuple(parameter) for parameter in type_parameters], result, 0,
                           [Parameter(type, name, 0, [Annotation(*annotation) for annotation in parameter_annotations])
                            for type, name, parameter_annotations in parameters],
                           [Declaration.load(member) for member in members], value=value)


def annotation_data(annotations: list[Annotation]) -> list:
    return [[annotation.name, annotation.arguments, annotation.named] for annotation in annotations]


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
            if "__" in self.peek():
                raise ParseError(self.at, "a name can't contain `__`, which the engine keeps for the C names it makes")
            return self.advance()
        raise ParseError(self.at, f"expected a name, found {self.describe()}")

    def describe(self) -> str:
        return "the end of the file" if self.kind() == TokenKind.End else f"'{self.peek()}'"


class DeclarationParser(Parser):
    def __init__(self, tokens: Tokens, at: int = 0, owner: str | None = None):
        super().__init__(tokens, at)
        self.owner = owner  # the class whose members are being read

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
        if word in ("package", "target", "type"):
            self.advance()
            declaration = Declaration(word, self.dotted() if word == "package" else self.tokens.text(self.name()))
            self.expect(";")
        elif word == "class" and self.owner is None:
            self.advance()
            declaration = Declaration("class", self.tokens.text(self.name()))
            self.owner = declaration.name
            self.expect("{")
            while self.peek() != "}" and self.kind() != TokenKind.End:
                declaration.members.append(self.declaration())
            self.expect("}")
            self.owner = None
        elif self.owner is not None:
            declaration = self.member(static)
        else:
            declaration = self.function()
        declaration.visibility = visibility
        declaration.static = static
        declaration.annotations = annotations
        declaration.first = first
        declaration.last = self.at - 1
        return declaration

    def member(self, static: bool) -> Declaration:
        """A class member: a field, a method, the constructor (named after the class) or the
        destructor (`~` and the class's name)."""
        if self.peek() == "~" or (self.peek() == self.owner and self.peek(1) == "("):
            kind = "destructor" if self.accept("~") else "constructor"
            token = self.name()
            if self.tokens.text(token) != self.owner:
                raise ParseError(token, f"a destructor is named after its class: ~{self.owner}")
            if static:
                raise ParseError(token, f"a {kind} can't be static")
            declaration = Declaration(kind, ("~" if kind == "destructor" else "") + self.owner, result=self.owner,
                                      result_token=token)
            self.parameters(declaration)
            if kind == "destructor" and declaration.parameters:
                raise ParseError(token, "a destructor takes no parameters")
            declaration.body = self.skip_body()
            return declaration
        if self.peek(2) == "(" or self.peek(2) == "<":
            return self.function()
        result = self.name()
        declaration = Declaration("field", self.tokens.text(self.name()), result=self.tokens.text(result),
                                  result_token=result)
        if static:
            raise ParseError(result, "a field can't be static yet")
        if self.accept("="):
            if self.kind() not in (TokenKind.Number, TokenKind.Name) and self.peek() != "-":
                raise ParseError(self.at, f"a field starts as a number, `true` or `false`, found {self.describe()}")
            negative = self.accept("-")
            declaration.value = ("-" if negative else "") + self.tokens.text(self.advance())
        self.expect(";")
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
        self.parameters(declaration)
        if self.peek() == "{":
            declaration.body = self.skip_body()
        else:
            self.expect(";")
        return declaration

    def parameters(self, declaration: Declaration) -> None:
        self.expect("(")
        if not self.accept(")"):
            while True:
                annotations = []
                while self.peek() == "@":
                    annotations.append(self.annotation())
                type_token = self.name()
                name = self.tokens.text(self.name())
                declaration.parameters.append(Parameter(self.tokens.text(type_token), name, type_token, annotations))
                if self.accept(")"):
                    break
                self.expect(",")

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
    """Appends each node after its children, so the tree comes out children first."""

    def __init__(self, tokens: Tokens, language: Language, at: int):
        super().__init__(tokens, at)
        self.language = language
        self.tree = Tree()

    def block(self) -> int:
        opening, first = self.expect("{"), len(self.tree)
        while self.peek() != "}":
            if self.kind() == TokenKind.End:
                raise ParseError(self.at, "expected '}', found the end of the file")
            self.statement()
        self.expect("}")
        return self.tree.add(NodeKind.Block, opening, first)

    def statement(self) -> None:
        word, kind, first = self.peek(), self.kind(), len(self.tree)
        if word == "{" and kind == TokenKind.Symbol:
            self.block()
        elif kind == TokenKind.Name and word == "return":
            token = self.advance()
            if self.peek() != ";":
                self.expression()
            self.expect(";")
            self.tree.add(NodeKind.Return, token, first)
        elif kind == TokenKind.Name and word in self.language.statements:
            self.pattern(self.language.statements[word])
        else:
            self.simple()
            self.expect(";")

    def simple(self) -> None:
        """A statement that ends with `;`, without the `;`: a variable or an expression. A pattern's
        Statement hole takes one, as in `for (i32 i = 0; i < n; i += 1)`."""
        word, kind, first = self.peek(), self.kind(), len(self.tree)
        if kind == TokenKind.Name and word == "var":  # var total = 0
            self.advance()
            self.variable(first)
        elif kind == TokenKind.Name and self.kind(1) == TokenKind.Name:  # i32 total = 0
            self.tree.add(NodeKind.TypeName, self.advance())
            self.variable(first)
        else:
            token = self.at
            self.expression()
            self.tree.add(NodeKind.Evaluate, token, first)

    def variable(self, first: int) -> None:
        name = self.name()
        if self.tokens.text(name) in self.language.words:
            raise ParseError(name, f"'{self.tokens.text(name)}' is a reserved word, so it can't name a variable")
        self.expect("=")
        self.expression()
        self.tree.add(NodeKind.Variable, name, first)

    def pattern(self, step: Step) -> None:
        """Follows a statement pattern from its first word. Literal words must match, holes parse a
        block, a statement or an expression, and the statement ends where no next word matches,
        with a `;` unless it ends with a block."""
        token, first, last = self.advance(), len(self.tree), "literal"
        while True:
            if self.kind() != TokenKind.Text and self.peek() in step.literals:
                step, last = step.literals[self.tokens.text(self.advance())], "literal"
            elif step.hole is not None:
                last, step = step.hole
                if last == "block":
                    self.block()
                elif last == "statement":
                    self.simple()
                else:
                    self.expression()
            elif step.syntax is not None:
                break
            else:
                raise ParseError(self.at, f"expected {step.expected()}, found {self.describe()}")
        if last != "block":
            self.expect(";")
        self.tree.add(NodeKind.Feature, token, first, step.syntax.id)

    def expression(self, limit: int = 0) -> None:
        """Parses operators by precedence: an operator binds only if it binds tighter than `limit`,
        so `a - b - c` groups from the left."""
        first = len(self.tree)
        self.operand()
        while self.kind() in (TokenKind.Symbol, TokenKind.Name):
            syntax = self.language.infix.get(self.peek())
            if syntax is None or syntax.precedence <= limit:
                break
            token = self.advance()
            self.expression(syntax.precedence)
            self.tree.add(NodeKind.Feature, token, first, syntax.id)

    def operand(self) -> None:
        kind, word, first = self.kind(), self.peek(), len(self.tree)
        if kind == TokenKind.Number:
            self.tree.add(NodeKind.Number, self.advance())
            return
        if kind == TokenKind.Symbol and word == "(":
            self.advance()
            self.expression()
            self.expect(")")
            self.members(first)
            return
        syntax = self.language.prefix.get(word) if kind in (TokenKind.Symbol, TokenKind.Name) else None
        if syntax is not None:
            token = self.advance()
            if syntax.holes:
                self.expression(syntax.precedence)
            self.tree.add(NodeKind.Feature, token, first, syntax.id)
            return
        if kind == TokenKind.Name and self.peek(1) == "(":
            token = self.advance()
            self.arguments()
            self.tree.add(NodeKind.Call, token, first)
        elif kind == TokenKind.Name:
            self.tree.add(NodeKind.Name, self.advance())
        else:
            raise ParseError(self.at, f"expected an expression, found {self.describe()}")
        self.members(first)

    def members(self, first: int) -> None:
        """`.field` and `.method(arguments)` after an operand, as many as follow."""
        while self.peek() == "." and self.kind() == TokenKind.Symbol:
            self.advance()
            token = self.name()
            if self.peek() == "(":
                self.arguments()
                self.tree.add(NodeKind.Call, token, first, 1)
            else:
                self.tree.add(NodeKind.Field, token, first)

    def arguments(self) -> None:
        self.expect("(")
        if self.accept(")"):
            return
        while True:
            self.expression()
            if self.accept(")"):
                return
            self.expect(",")
