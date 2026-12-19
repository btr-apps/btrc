"""C as trees, and the one printer that writes them.

Every @emit template in btrd is parsed once into a tree of C, with holes where a feature's
arguments, blocks and types go. The checker fills the holes with the trees of the arguments, so a
function's C is one tree, and the printer writes it out. Parentheses come only from the printer:
it adds the ones C's precedence needs and the ones clang's warnings ask for, both read from
targets.btrd, and drops every other pair, including the template's own. Braces likewise: a block
directly inside another keeps its own only when it declares a variable, so a shorthand's body or
a `for`'s loop body doesn't nest braces for nothing.

A tree is nested tuples, first the kind:

    ("name", text)                  a name, number or macro
    ("string", text)                a string literal, quotes and escapes as written
    ("words", [node, ...])          strings and macros side by side: "%" PRId32 "\\n"
    ("cast", type, operand)         type is a ("name", text) once filled
    ("unary", operator, operand)
    ("binary", operator, left, right)
    ("conditional", test, then, otherwise)
    ("call", name, [argument, ...])
    ("arrow", object, field)        object->field
    ("hole", name), ("type", name)  only in templates: a value or a type to fill in

    ("expression", node)            node;
    ("declare", type, name, value)  type name = value; or type name; when value is None
    ("return", node or None)
    ("if", test, then, otherwise or None)
    ("while", test, body)
    ("block", [statement, ...])
    ("block hole", name)            only in templates
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

PRIMARY, POSTFIX = 0, 1  # a name or literal, and a call: nothing binds tighter
PUNCTUATION = ("(", ")", ",", ";", "?", ":")
PLACEHOLDER = r"\{[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)?\}"


class TemplateError(ValueError):
    pass


@dataclass(frozen=True)
class Operator:
    symbol: str
    precedence: int  # lower binds tighter, as in the C standard's table
    family: str = ""
    associative: bool = False  # `a && b && c` reads the same however it groups
    right: bool = False  # groups from the right, like `=`


@dataclass
class Grammar:
    """C's operators, from targets.btrd, and what the printer and the template parser need of them."""
    binary: dict[str, Operator]
    unary: dict[str, Operator]
    cast: int
    conditional: int
    clarify: frozenset[tuple[str, str]]  # (outer family, operand family) pairs clang wants parenthesized
    templates: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        symbols = sorted({*self.binary, *self.unary, *PUNCTUATION}, key=lambda symbol: (-len(symbol), symbol))
        self.scanner = re.compile(r'(\s+)|(' + PLACEHOLDER + r')|("(?:[^"\\]|\\.)*")|([A-Za-z_]\w*)|(\d[\w.]*)|('
                                  + "|".join(map(re.escape, symbols)) + r")|(.)", re.DOTALL)

    def template(self, text: str, holes: dict[str, str], statement: bool) -> tuple:
        """A template's tree, parsed once. `holes` gives each placeholder's kind: value, block or type.
        A statement template is one statement, or several when `statement` is "list"."""
        cache_key = (text, tuple(sorted(holes.items())), statement)
        if cache_key not in self.templates:
            self.templates[cache_key] = TemplateParser(self, text, holes).parse(statement)
        return self.templates[cache_key]


def fill(node, values: dict):
    """A template's tree with each hole replaced: a value or block hole by a tree, a type by its C."""
    if not isinstance(node, tuple):
        return [fill(item, values) for item in node] if isinstance(node, list) else node
    kind = node[0]
    if kind in ("hole", "block hole"):
        return values[node[1]]
    if kind == "type":
        return ("name", values[node[1]])
    if kind in ("name", "string"):
        return node
    return (kind, *(fill(part, values) for part in node[1:]))


def text(template: str, values: dict[str, str]) -> str:
    """Fills a line that isn't C code, like the banner comment or an #include."""
    for name, value in values.items():
        template = template.replace("{" + name + "}", value)
    return template


class TemplateParser:
    def __init__(self, grammar: Grammar, source: str, holes: dict[str, str]):
        self.grammar, self.source, self.holes = grammar, source, holes
        self.tokens: list[tuple[str, str]] = []  # (kind, text)
        for match in grammar.scanner.finditer(source):
            kind = ("space", "placeholder", "string", "word", "number", "symbol", "unknown")[match.lastindex - 1]
            if kind == "unknown":
                raise self.error(f"unexpected '{match.group()}'")
            if kind != "space":
                self.tokens.append((kind, match.group()))
        self.tokens.append(("end", ""))
        self.at = 0

    def error(self, message: str) -> TemplateError:
        return TemplateError(f'in "{self.source}": {message}')

    def peek(self, ahead: int = 0) -> tuple[str, str]:
        return self.tokens[min(self.at + ahead, len(self.tokens) - 1)]

    def take(self) -> tuple[str, str]:
        token = self.peek()
        self.at += 1
        return token

    def expect(self, symbol: str) -> None:
        if self.peek() != ("symbol", symbol):
            raise self.error(f"expected '{symbol}', found '{self.peek()[1] or 'the end'}'")
        self.at += 1

    def parse(self, statement) -> tuple | list:
        if statement == "list":
            result = []
            while self.peek()[0] != "end":
                result.append(self.statement())
        else:
            result = self.statement() if statement else self.expression()
        if self.peek()[0] != "end":
            raise self.error(f"unexpected '{self.peek()[1]}'")
        return result

    def hole(self, text: str) -> tuple[str, str]:
        name = text[1:-1]
        base = name.split(".")[0]
        kind = "type" if "." in name and self.holes.get(base) == "type" else self.holes.get(name)
        if kind is None:
            raise self.error(f"{text} isn't a parameter or type parameter")
        return kind, name

    # Statements

    def statement(self) -> tuple:
        kind, word = self.peek()
        if kind == "word" and word in ("if", "while"):
            self.take()
            self.expect("(")
            test = self.expression()
            self.expect(")")
            body = self.statement()
            if word == "while":
                return ("while", test, body)
            otherwise = None
            if self.peek() == ("word", "else"):
                self.take()
                otherwise = self.statement()
            return ("if", test, body, otherwise)
        if kind == "word" and word == "return":
            self.take()
            value = None if self.peek() == ("symbol", ";") else self.expression()
            self.expect(";")
            return ("return", value)
        if kind == "placeholder" and self.hole(word)[0] == "block":
            self.take()
            return ("block hole", word[1:-1])
        value = self.expression()
        self.expect(";")
        return ("expression", value)

    # Expressions

    def expression(self, limit: int = 15) -> tuple:
        """Parses operators that bind tighter than `limit`, so `a - b - c` groups from the left."""
        left = self.prefix()
        while True:
            kind, symbol = self.peek()
            if kind != "symbol":
                return left
            if symbol == "?" and self.grammar.conditional < limit:
                self.take()
                then = self.expression()
                self.expect(":")
                left = ("conditional", left, then, self.expression(self.grammar.conditional + 1))
                continue
            operator = self.grammar.binary.get(symbol)
            if operator is None or operator.precedence >= limit:
                return left
            self.take()
            right = self.expression(operator.precedence + (1 if operator.right else 0))
            left = ("binary", symbol, left, right)

    def arguments(self) -> list:
        """A call's arguments, from its `(`. A type alone is one too, as in `sizeof({type})`."""
        self.expect("(")
        arguments = []
        while self.peek() != ("symbol", ")"):
            if self.peek()[0] == "placeholder" and self.hole(self.peek()[1])[0] == "type" \
                    and self.peek(1) in (("symbol", ")"), ("symbol", ",")):
                arguments.append(("type", self.take()[1][1:-1]))
            else:
                arguments.append(self.expression())
            if self.peek() != ("symbol", ")"):
                self.expect(",")
        self.take()
        return arguments

    def prefix(self) -> tuple:
        kind, word = self.take()
        if kind == "symbol" and word == "(":
            if self.peek()[0] == "placeholder" and self.hole(self.peek()[1])[0] == "type" \
                    and self.peek(1) == ("symbol", ")"):
                cast_type = ("type", self.take()[1][1:-1])
                self.expect(")")
                return ("cast", cast_type, self.prefix())
            inner = self.expression()
            self.expect(")")
            return inner
        if kind == "symbol" and word in self.grammar.unary:
            return ("unary", word, self.prefix())
        if kind == "placeholder" and self.peek() == ("symbol", "(") and self.hole(word)[0] == "type":
            return ("call", ("type", word[1:-1]), self.arguments())  # {T.store}(...): a type's function
        if kind == "placeholder":
            hole_kind, name = self.hole(word)
            if hole_kind != "value":
                raise self.error(f"{word} is a {hole_kind}, so it can't stand as a value here")
            return ("hole", name)
        if kind == "number":
            return ("name", word)
        if kind == "word" and self.peek() == ("symbol", "("):
            return ("call", word, self.arguments())
        if kind == "string":
            words = [("string", word)]
            while self.peek()[0] == "string" or (self.peek()[0] == "word" and self.peek(1) != ("symbol", "(")):
                next_kind, next_word = self.take()
                words.append(("string" if next_kind == "string" else "name", next_word))
            return words[0] if len(words) == 1 else ("words", words)
        if kind == "word":
            return ("name", word)
        raise self.error(f"expected a value, found '{word or 'the end'}'")


class Printer:
    """Writes trees as C, one tab per level, with the parentheses the grammar needs and no others."""

    def __init__(self, grammar: Grammar):
        self.grammar = grammar

    # Expressions

    def precedence(self, node: tuple) -> int:
        kind = node[0]
        if kind == "binary":
            return self.grammar.binary[node[1]].precedence
        if kind == "conditional":
            return self.grammar.conditional
        if kind in ("cast", "unary"):
            return self.grammar.cast if kind == "cast" else self.grammar.unary[node[1]].precedence
        return POSTFIX if kind in ("call", "arrow") else PRIMARY

    def expression(self, node: tuple) -> str:
        kind = node[0]
        if kind in ("name", "string"):
            return node[1]
        if kind == "words":
            return " ".join(self.expression(word) for word in node[1])
        if kind == "call":
            name = node[1] if isinstance(node[1], str) else self.expression(node[1])
            return f"{name}({', '.join(self.expression(argument) for argument in node[2])})"
        if kind == "arrow":
            return f"{self.operand(node[1], POSTFIX)}->{node[2]}"
        if kind == "cast":
            return f"({node[1][1]}){self.operand(node[2], self.grammar.cast)}"
        if kind == "unary":
            operand = self.operand(node[2], self.grammar.unary[node[1]].precedence)
            if operand[:1] in "+-" and node[1] in "+-":
                operand = f"({operand})"  # `- -x`, not `--x`
            return node[1] + operand
        if kind == "conditional":
            limit = self.grammar.conditional
            test = self.expression(node[1])
            if self.precedence(node[1]) >= limit:
                test = f"({test})"
            return f"{test} ? {self.expression(node[2])} : {self.operand(node[3], limit)}"
        if kind == "binary":
            operator = self.grammar.binary[node[1]]
            return (f"{self.side(node[2], operator, right=False)} {operator.symbol} "
                    f"{self.side(node[3], operator, right=True)}")
        raise ValueError(f"no C for a {kind} node")

    def operand(self, node: tuple, limit: int) -> str:
        """An operand that must bind at least as tightly as `limit`."""
        printed = self.expression(node)
        return f"({printed})" if self.precedence(node) > limit else printed

    def side(self, node: tuple, operator: Operator, right: bool) -> str:
        printed = self.expression(node)
        precedence = self.precedence(node)
        needed = precedence > operator.precedence or (precedence == operator.precedence and right != operator.right)
        if not needed and node[0] == "binary":
            inner = self.grammar.binary[node[1]]
            same = inner.symbol == operator.symbol and operator.associative
            needed = (operator.family, inner.family) in self.grammar.clarify and not same
        return f"({printed})" if needed else printed

    # Statements

    def statement(self, node: tuple) -> str:
        kind = node[0]
        if kind == "expression":
            return f"{self.expression(node[1])};"
        if kind == "declare":
            declared = declarator(node[1], node[2])
            return f"{declared};" if node[3] is None else f"{declared} = {self.expression(node[3])};"
        if kind == "return":
            return "return;" if node[1] is None else f"return {self.expression(node[1])};"
        if kind == "block":
            statements = self.flatten(node[1])
            if not statements:
                return "{\n}"
            lines = "\n".join(self.statement(statement) for statement in statements)
            return "{\n" + "\n".join("\t" + line if line else line for line in lines.split("\n")) + "\n}"
        if kind == "if":
            printed = f"if ({self.expression(node[1])}) {self.statement(node[2])}"
            return printed if node[3] is None else f"{printed} else {self.statement(node[3])}"
        if kind == "while":
            return f"while ({self.expression(node[1])}) {self.statement(node[2])}"
        raise ValueError(f"no C for a {kind} statement")

    def flatten(self, statements: list) -> list:
        """A block's statements, with each inner block that declares nothing opened into them, and an
        inner block that's all there is."""
        found = []
        for statement in statements:
            if statement[0] == "block" and (len(statements) == 1
                                            or not any(inner[0] == "declare" for inner in statement[1])):
                found.extend(self.flatten(statement[1]))
            else:
                found.append(statement)
        return found

    def prototype(self, result: str, name: str, parameters: list[tuple[str, str]]) -> str:
        listed = ", ".join(declarator(type, parameter) for type, parameter in parameters)
        return f"{declarator(result, name)}({listed or 'void'})"

    def structure(self, name: str, fields: list[tuple[str, str]]) -> str:
        """A struct's definition, its fields in order."""
        return f"struct {name} {{\n" + "".join(f"\t{declarator(type, field)};\n" for type, field in fields) + "};"


def declarator(type: str, name: str) -> str:
    """A type and a name, as C writes them: `int32_t x`, but `Counter *x`."""
    return f"{type}{name}" if type.endswith("*") else f"{type} {name}"
