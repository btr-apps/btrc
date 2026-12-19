"""Type checks one function and writes its C.

Types flow both ways. A value's type comes up from the expression, and the type a place expects
goes down to the literals in it, so `i64 big = 3000000000;` needs no suffix. A function sees other
code only through the declarations the build hands it, never through their bodies, which is what
lets every function be checked at once and cached on its own.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .language import CODE_PIECES, Language, Type
from .lexer import Tokens
from .parser import Declaration
from .tree import NodeKind, Tree

# Identifiers C keeps for itself. A btrc name that collides gets a trailing underscore.
C_RESERVED = frozenset(
    "auto bool break case char const continue default do double else enum extern false float for goto if "
    "inline int long main register restrict return short signed sizeof static struct switch true typedef "
    "union unsigned void volatile while".split())

BARE_NUMBER = "this number has nothing to give it a type; write the type, as in `i64 count = 42;`"


class CheckError(Exception):
    def __init__(self, token: int, code: str, message: str):
        super().__init__(message)
        self.token = token
        self.code = code


@dataclass
class Value:
    type: Type | None  # None for a number that hasn't met a type yet
    c: str
    number: int | None = None

    def describe(self) -> str:
        return "a number" if self.type is None else self.type.name


@dataclass
class Overload:
    """A declaration chosen for a call, with its type parameters filled in."""
    declaration: Declaration
    module: str | None  # None for core features
    bindings: dict[str, Type]
    parameters: list[Type | None]  # None where the parameter is a code piece
    result: Type


def mangle(module: str, name: str) -> str:
    return module.replace(".", "_") + "_" + name


def render(template: str, values: dict[str, str]) -> str:
    """Fills an @emit template: {a} is a parameter's C, {T} and {T.math} come from a type."""
    def replace(match: re.Match) -> str:
        if match.group(1) not in values:
            raise KeyError(f"@emit(\"{template}\") names {{{match.group(1)}}}, which isn't a parameter or type")
        return values[match.group(1)]
    return re.sub(r"\{([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_]+)?)\}", replace, template)


def indent(text: str) -> str:
    return "\n".join("\t" + line if line else line for line in text.split("\n"))


class FunctionChecker:
    def __init__(self, language: Language, tokens: Tokens, tree: Tree, function: Declaration, module: str,
                 names: dict[str, list[tuple[str, Declaration]]]):
        self.language = language
        self.tokens = tokens
        self.tree = tree
        self.function = function
        self.module = module
        self.names = names  # what each name the body mentions resolves to, by module
        self.scopes: list[dict[str, Type]] = []
        self.needs: set[str] = set()  # prototypes of other modules' functions this one calls

    def check(self) -> tuple[str, str]:
        """Returns the function's C prototype and definition."""
        result = self.type_named(self.function.result, self.function.result_token)
        scope, parameters = {}, []
        for parameter in self.function.parameters:
            type = self.type_named(parameter.type, parameter.token)
            if type.name == "void":
                raise CheckError(parameter.token, "E0103", "a parameter can't be void")
            scope[parameter.name] = type
            parameters.append(f"{type.c} {self.c_name(parameter.name)}")
        self.result = result
        self.scopes = [scope]
        prototype = f"{result.c} {mangle(self.module, self.function.name)}({', '.join(parameters) or 'void'})"
        body = self.block(0)
        statements = self.tree.children(0)
        if result.name != "void" and (not statements or self.tree.kind(statements[-1]) != NodeKind.Return):
            raise CheckError(self.function.body[1], "E0109",
                             f"'{self.function.name}' returns {result.name}, so it must end with `return`")
        return prototype, f"{prototype} {body}"

    # Statements

    def block(self, node: int) -> str:
        self.scopes.append({})
        lines = [self.statement(child) for child in self.tree.children(node)]
        self.scopes.pop()
        return "{\n" + indent("\n".join(lines)) + "\n}" if lines else "{\n}"

    def statement(self, node: int) -> str:
        kind, token, children = self.tree.kind(node), self.tree.tokens[node], self.tree.children(node)
        if kind == NodeKind.Block:
            return self.block(node)
        if kind == NodeKind.Variable:
            return self.variable(token, children)
        if kind == NodeKind.Assign:
            name = self.text(token)
            return f"{self.c_name(name)} = {self.expect(children[0], self.local(name, token))};"
        if kind == NodeKind.Return:
            if not children:
                if self.result.name != "void":
                    raise CheckError(token, "E0103", f"expected a {self.result.name} after `return`")
                return "return;"
            if self.result.name == "void":
                raise CheckError(token, "E0103", f"'{self.function.name}' returns nothing, so `return` takes no value")
            return f"return {self.expect(children[0], self.result)};"
        if kind == NodeKind.Evaluate:
            value = self.expression(children[0])
            if value.type is None:
                raise CheckError(token, "E0104", BARE_NUMBER)
            return f"{value.c};"
        return self.feature(node, None).c

    def variable(self, token: int, children: list[int]) -> str:
        name = self.text(token)
        if any(name in scope for scope in self.scopes):
            raise CheckError(token, "E0111", f"'{name}' is already declared in this function")
        if self.tree.kind(children[0]) == NodeKind.TypeName:
            type_token = self.tree.tokens[children[0]]
            type = self.type_named(self.text(type_token), type_token)
            c = self.expect(children[1], type)
        else:
            value = self.expression(children[0])
            if value.type is None:
                raise CheckError(self.tree.tokens[children[0]], "E0104", BARE_NUMBER)
            type, c = value.type, value.c
        self.scopes[-1][name] = type
        return f"{type.c} {self.c_name(name)} = {c};"

    # Expressions

    def expression(self, node: int, expected: Type | None = None) -> Value:
        kind, token = self.tree.kind(node), self.tree.tokens[node]
        if kind == NodeKind.Number:
            return Value(None, "", int(self.text(token).replace("_", "")))
        if kind == NodeKind.Name:
            return Value(self.local(self.text(token), token), self.c_name(self.text(token)))
        if kind == NodeKind.Call:
            return self.call(node, expected)
        return self.feature(node, expected)

    def expect(self, node: int, type: Type) -> str:
        return self.convert(self.expression(node, type), type, node)

    def convert(self, value: Value, type: Type, node: int) -> str:
        """The C for a value in a place that needs `type`. A number literal takes the type here."""
        token = self.tree.tokens[node]
        if value.type is None:
            if "integer" not in type.categories:
                raise CheckError(token, "E0103", f"expected {type.name}, found a number")
            if not type.holds(value.number):
                raise CheckError(token, "E0105", f"{value.number} doesn't fit in {type.name}")
            return render(type.literal, {"value": str(value.number)})
        if value.type is not type:
            raise CheckError(token, "E0103", f"expected {type.name}, found {value.type.name}")
        return value.c

    def feature(self, node: int, expected: Type | None) -> Value:
        """A core pattern: picks the overload that fits the holes and fills its @emit template."""
        syntax = self.language.syntaxes[self.tree.data[node]]
        token, holes = self.tree.tokens[node], self.tree.children(node)
        candidates = [(None, feature) for feature in syntax.features]
        hints = self.hints(candidates, len(holes), expected)
        values = [None if syntax.features[0].parameters[index].type in CODE_PIECES
                  else self.expression(hole, hints[index]) for index, hole in enumerate(holes)]
        chosen = self.choose(candidates, values, expected, token, f"'{syntax.symbol}'")
        pieces = {name: self.block(hole) if value is None else self.convert(value, type, hole)
                  for name, hole, value, type in zip(syntax.holes, holes, values, chosen.parameters)}
        return Value(chosen.result, render(chosen.declaration.annotation("emit").arguments[0],
                                           self.template_values(chosen, pieces)))

    def call(self, node: int, expected: Type | None) -> Value:
        token, children = self.tree.tokens[node], self.tree.children(node)
        name = self.text(token)
        if self.tree.data[node]:  # Owner.method(arguments)
            owner_token = self.tree.tokens[children[0]]
            owner = self.text(owner_token)
            if any(owner in scope for scope in self.scopes):
                raise CheckError(owner_token, "E0101", f"'{owner}' is a value, and values have no methods yet")
            classes = [(module, declaration) for module, declaration in self.declared(owner, owner_token)
                       if declaration.kind == "class"]
            if not classes:
                raise CheckError(owner_token, "E0101", f"'{owner}' isn't a class")
            module, owner_class = classes[0]
            candidates = [(module, member) for member in owner_class.members
                          if member.kind == "function" and member.name == name and member.static]
            if not candidates:
                raise CheckError(token, "E0101", f"'{owner}' has no static method '{name}'")
            arguments = children[1:]
        else:
            if any(name in scope for scope in self.scopes):
                raise CheckError(token, "E0101", f"'{name}' is a value, not a function")
            candidates = [(module, declaration) for module, declaration in self.declared(name, token)
                          if declaration.kind == "function"]
            if not candidates:
                raise CheckError(token, "E0101", f"'{name}' isn't a function")
            arguments = children
        hints = self.hints(candidates, len(arguments), expected)
        values = [self.expression(argument, hint) for argument, hint in zip(arguments, hints)]
        chosen = self.choose(candidates, values, expected, token, f"'{name}'")
        argument_c = [self.convert(value, type, argument)
                      for value, type, argument in zip(values, chosen.parameters, arguments)]
        emit = chosen.declaration.annotation("emit")
        if emit is not None:
            parameters = {parameter.name: c for parameter, c in zip(chosen.declaration.parameters, argument_c)}
            return Value(chosen.result, render(emit.arguments[0], self.template_values(chosen, parameters)))
        if chosen.module != self.module:
            self.needs.add(self.prototype(chosen) + ";")
        return Value(chosen.result, f"{mangle(chosen.module, chosen.declaration.name)}({', '.join(argument_c)})")

    # Overloads

    def hints(self, candidates: list[tuple[str | None, Declaration]], count: int,
              expected: Type | None) -> list[Type | None]:
        """The type each argument should take, where every candidate agrees. A parameter typed like
        the result passes the expected type down, so `i64 big = 2 + 3;` types both literals."""
        fitting = [declaration for _, declaration in candidates if len(declaration.parameters) == count]
        hints = []
        for index in range(count):
            names = {declaration.parameters[index].type for declaration in fitting}
            if len(names) == 1 and names <= self.language.types.keys():
                hints.append(self.language.types[names.pop()])
            elif fitting and all(d.parameters[index].type == d.result for d in fitting):
                hints.append(expected)
            else:
                hints.append(None)
        return hints

    def choose(self, candidates: list[tuple[str | None, Declaration]], values: list[Value | None],
               expected: Type | None, token: int, label: str) -> Overload:
        viable, untyped = [], False
        for module, declaration in candidates:
            if len(declaration.parameters) != len(values):
                continue
            overload = self.match(module, declaration, values, expected, token)
            if overload == "untyped":
                untyped = True
            elif overload is not None:
                viable.append(overload)
        if len(viable) == 1:
            return viable[0]
        has_number = any(value is not None and value.type is None for value in values)
        if not viable and not untyped:
            found = ", ".join(value.describe() for value in values if value is not None)
            raise CheckError(token, "E0106", f"no {label} takes ({found})")
        if untyped or has_number:
            raise CheckError(token, "E0104", BARE_NUMBER)
        raise CheckError(token, "E0107", f"{label} could mean more than one declaration here")

    def match(self, module: str | None, declaration: Declaration, values: list[Value | None],
              expected: Type | None, token: int) -> Overload | str | None:
        """Fills the type parameters from the typed arguments, then from the expected result.
        Returns "untyped" when only number literals were left to decide a type."""
        generic = dict(declaration.type_parameters)
        bindings: dict[str, Type] = {}
        for parameter, value in zip(declaration.parameters, values):
            if parameter.type in generic and value is not None and value.type is not None:
                if bindings.setdefault(parameter.type, value.type) is not value.type:
                    return None
        if declaration.result in generic and declaration.result not in bindings and expected is not None:
            bindings[declaration.result] = expected
        for name, constraint in declaration.type_parameters:
            if name not in bindings:
                return "untyped"
            if constraint is not None and constraint not in bindings[name].categories:
                return None
        parameters: list[Type | None] = []
        for parameter, value in zip(declaration.parameters, values):
            if parameter.type in CODE_PIECES:
                parameters.append(None)
                continue
            type = bindings.get(parameter.type) or self.type_named(parameter.type, token)
            if value.type is None and not type.holds(value.number):
                return None
            if value.type is not None and value.type is not type:
                return None
            parameters.append(type)
        result = bindings.get(declaration.result) or self.type_named(declaration.result, token)
        return Overload(declaration, module, bindings, parameters, result)

    # Names

    def declared(self, name: str, token: int) -> list[tuple[str, Declaration]]:
        found = self.names.get(name) or []
        if not found:
            raise CheckError(token, "E0101", f"unknown name '{name}'")
        modules = sorted({module for module, _ in found})
        if len(modules) > 1:
            raise CheckError(token, "E0110", f"'{name}' is declared in both {' and '.join(modules)}")
        return found

    def local(self, name: str, token: int) -> Type:
        for scope in reversed(self.scopes):
            if name in scope:
                return scope[name]
        if self.names.get(name):
            raise CheckError(token, "E0101", f"'{name}' isn't a value")
        raise CheckError(token, "E0101", f"unknown name '{name}'")

    def type_named(self, name: str, token: int) -> Type:
        if name not in self.language.types:
            raise CheckError(token, "E0102", f"unknown type '{name}'")
        return self.language.types[name]

    # C

    def template_values(self, overload: Overload, pieces: dict[str, str]) -> dict[str, str]:
        values = dict(pieces)
        for name, type in overload.bindings.items():
            values[name] = type.c
            if type.math:
                values[f"{name}.math"] = type.math
        return values

    def prototype(self, overload: Overload) -> str:
        parameters = ", ".join(f"{type.c} {self.c_name(parameter.name)}"
                               for parameter, type in zip(overload.declaration.parameters, overload.parameters))
        return f"{overload.result.c} {mangle(overload.module, overload.declaration.name)}({parameters or 'void'})"

    def c_name(self, name: str) -> str:
        return name + "_" if name in C_RESERVED else name

    def text(self, token: int) -> str:
        return self.tokens.text(token)
