"""Type checks one function and writes its C.

Types flow both ways in one pass. Arguments that have a type of their own bind a declaration's type
parameters, the type the context expects binds the rest, and number literals take the type of the
parameter they land in, so `i64 big = 3000000000;` needs no suffix. A function sees other code only
through the declarations the build hands it, never through their bodies, which is what lets every
function be checked at once and cached on its own.

The checker notes every name it looks up outside the function, found or not. Its result depends
on the function's tokens and on what those names mean, and on nothing else, so the build keys the
result on exactly that.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .language import CODE_PIECES, Language, Type
from .lexer import Tokens
from .parser import Declaration
from .tree import NodeKind, Tree

BARE_NUMBER = "this number has nothing to give it a type; write the type, as in `i64 count = 42;`"
PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_]+)?)\}")
C_OPERATORS = frozenset("+-*/%<>=!&|^?:,")


class CheckError(Exception):
    def __init__(self, token: int, code: str, message: str):
        super().__init__(message)
        self.token = token
        self.code = code


@dataclass
class Value:
    type: Type | None  # None for a number literal, which takes its type from where it lands
    c: str


@dataclass
class Fit:
    """A declaration the arguments fit, with its type parameters bound and each argument's C."""
    module: str | None  # None for core features
    declaration: Declaration
    bindings: dict[str, Type]
    types: list[Type | None]  # each parameter's type; None for a block
    result: Type
    pieces: dict[str, str]  # each parameter's C, by name


def mangle(module: str, name: str) -> str:
    return module.replace(".", "_") + "_" + name


def bare(c: str) -> bool:
    """Whether C can stand as an operand without parentheses: outside parentheses and quotes it holds
    only a name, a number, a call, a cast or a prefix operator."""
    depth, quoted, escaped = 0, False, False
    for index, character in enumerate(c):
        if quoted:
            quoted, escaped = escaped or character != '"', not escaped and character == "\\"
        elif character == '"':
            quoted = True
        elif character in "([":
            depth += 1
        elif character in ")]":
            depth -= 1
        elif depth == 0 and index > 0 and (character.isspace() or character in C_OPERATORS):
            return False
    return True


def render(template: str, values: dict[str, str]) -> str:
    """Fills a template: {a} is a parameter's C, {T} and {T.math} a type's. A value that holds an
    operator gets parentheses unless the template already sets it off with parentheses or commas."""
    def fill(match: re.Match) -> str:
        if match.group(1) not in values:
            raise KeyError(f'"{template}" names {{{match.group(1)}}}, which isn\'t a parameter or type')
        value = values[match.group(1)]
        before, after = template[:match.start()].rstrip()[-1:], template[match.end():].lstrip()[:1]
        if value.startswith("{") or bare(value) or (before in ("(", ",") and after in (")", ",")):
            return value
        return f"({value})"
    return PLACEHOLDER.sub(fill, template)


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
        self.names = names  # what each name it may look up resolves to, by module
        self.reads: set[str] = set()  # the names it looked up, which its result depends on
        self.scopes: list[dict[str, Type]] = []
        self.needs: set[str] = set()  # prototypes of other modules' functions this one calls
        self.includes: set[str] = set()  # C headers the C uses

    def check(self) -> tuple[str, str]:
        """Returns the function's C prototype and definition."""
        result = self.type_named(self.function.result, self.function.result_token)
        scope, parameters = {}, []
        for parameter in self.function.parameters:
            type = self.type_named(parameter.type, parameter.token)
            if type.name == "void":
                raise CheckError(parameter.token, "E0103", "a parameter can't be void")
            scope[parameter.name] = type
            parameters.append(f"{self.c_type(type)} {self.c_name(parameter.name)}")
        self.result, self.scopes = result, [scope]
        prototype = f"{self.c_type(result)} {mangle(self.module, self.function.name)}({', '.join(parameters) or 'void'})"
        root = len(self.tree) - 1
        body = self.block(root)
        statements = self.tree.children(root)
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
        if type.name == "void":
            raise CheckError(token, "E0103", f"'{name}' can't be void")
        self.scopes[-1][name] = type
        return f"{self.c_type(type)} {self.c_name(name)} = {c};"

    # Expressions

    def expression(self, node: int, expected: Type | None = None) -> Value:
        kind, token = self.tree.kind(node), self.tree.tokens[node]
        if kind == NodeKind.Number:
            return Value(None, self.text(token).replace("_", ""))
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
            if not type.holds(int(value.c)):
                raise CheckError(token, "E0105", f"{value.c} doesn't fit in {type.name}")
            self.c_type(type)
            return render(type.literal, {"value": value.c})
        if value.type is not type:
            raise CheckError(token, "E0103", f"expected {type.name}, found {value.type.name}")
        return value.c

    def feature(self, node: int, expected: Type | None) -> Value:
        """A core pattern: picks the overload its holes fit and fills that one's @emit."""
        syntax = self.language.syntaxes[self.tree.data[node]]
        fit = self.resolve([(None, feature) for feature in syntax.features], self.tree.children(node), expected,
                           self.tree.tokens[node], f"'{syntax.symbol}'")
        return self.emit(fit)

    def call(self, node: int, expected: Type | None) -> Value:
        token, children = self.tree.tokens[node], self.tree.children(node)
        name = self.text(token)
        if self.tree.data[node]:  # Owner.method(arguments)
            owner_token, arguments = self.tree.tokens[children[0]], children[1:]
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
        else:
            if any(name in scope for scope in self.scopes):
                raise CheckError(token, "E0101", f"'{name}' is a value, not a function")
            candidates = [(module, declaration) for module, declaration in self.declared(name, token)
                          if declaration.kind == "function"]
            if not candidates:
                raise CheckError(token, "E0101", f"'{name}' isn't a function")
            arguments = children
        fit = self.resolve(candidates, arguments, expected, token, f"'{name}'")
        if fit.declaration.annotation("emit") is not None:
            return self.emit(fit)
        if fit.module != self.module:
            self.needs.add(self.prototype(fit) + ";")
        argument_c = ", ".join(fit.pieces[parameter.name] for parameter in fit.declaration.parameters)
        return Value(fit.result, f"{mangle(fit.module, fit.declaration.name)}({argument_c})")

    # Overloads

    def resolve(self, candidates: list[tuple[str | None, Declaration]], holes: list[int], expected: Type | None,
                token: int, label: str) -> Fit:
        """Picks the one declaration the arguments fit. Each argument is checked once on its own; an
        argument that can't get a type that way, like a number literal, is checked again against each
        candidate's parameter, so its type comes from where it lands."""
        sample = next((declaration for _, declaration in candidates if len(declaration.parameters) == len(holes)), None)
        found = [... if sample is not None and sample.parameters[index].type in CODE_PIECES else self.synthesize(hole)
                 for index, hole in enumerate(holes)]
        fits, failures = [], []
        for module, declaration in candidates:
            if len(declaration.parameters) != len(holes):
                continue
            saved = set(self.includes), set(self.needs)
            try:
                fits.append(self.fit(module, declaration, holes, found, expected, token, label))
            except CheckError as error:
                self.includes, self.needs = saved
                failures.append(error)
        if len(fits) == 1:
            return fits[0]
        if len(fits) > 1:
            if any(value is None for value in found):
                raise CheckError(token, "E0104", BARE_NUMBER)
            raise CheckError(token, "E0107", f"{label} could mean more than one declaration here")
        if len(failures) == 1:
            raise failures[0]
        raise self.no_fit(label, found, token)

    def synthesize(self, node: int) -> Value | None:
        """An argument's value from the argument alone, or None when only a parameter can type it."""
        if self.tree.kind(node) == NodeKind.Number:
            return None
        try:
            return self.expression(node)
        except CheckError as error:
            if error.code == "E0104":
                return None
            raise

    def fit(self, module: str | None, declaration: Declaration, holes: list[int], found: list, expected: Type | None,
            token: int, label: str) -> Fit:
        for parameter, hole in zip(declaration.parameters, holes):
            if parameter.annotation("place") is not None and self.tree.kind(hole) != NodeKind.Name:
                raise CheckError(self.tree.tokens[hole], "E0108", "only a variable can be assigned to")
        generic = dict(declaration.type_parameters)
        bindings: dict[str, Type] = {}
        for parameter, value in zip(declaration.parameters, found):
            if isinstance(value, Value) and parameter.type in generic:
                if bindings.setdefault(parameter.type, value.type) is not value.type:
                    raise self.no_fit(label, found, token)
        if declaration.result in generic and expected is not None:
            bindings.setdefault(declaration.result, expected)
        for name, constraint in declaration.type_parameters:
            if name not in bindings:
                raise CheckError(token, "E0104", BARE_NUMBER)
            if constraint is not None and constraint not in bindings[name].categories:
                raise self.no_fit(label, found, token)
        types, pieces = [], {}
        for parameter, hole, value in zip(declaration.parameters, holes, found):
            if value is ...:
                types.append(None)
                continue
            type = bindings.get(parameter.type) or self.type_named(parameter.type, token)
            types.append(type)
            pieces[parameter.name] = self.expect(hole, type) if value is None else self.convert(value, type, hole)
        for parameter, hole, value in zip(declaration.parameters, holes, found):
            if value is ...:
                pieces[parameter.name] = self.block(hole)
        result = bindings.get(declaration.result) or self.type_named(declaration.result, token)
        return Fit(module, declaration, bindings, types, result, pieces)

    def no_fit(self, label: str, found: list, token: int) -> CheckError:
        described = ", ".join("a block" if value is ... else "a number" if value is None else value.type.name
                              for value in found)
        return CheckError(token, "E0106", f"no {label} takes ({described})")

    # Names

    def declared(self, name: str, token: int) -> list[tuple[str, Declaration]]:
        self.reads.add(name)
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
        self.reads.add(name)
        if self.names.get(name):
            raise CheckError(token, "E0101", f"'{name}' isn't a value")
        raise CheckError(token, "E0101", f"unknown name '{name}'")

    def type_named(self, name: str, token: int) -> Type:
        if name in self.language.types:
            return self.language.types[name]
        self.reads.add(name)
        if self.names.get(name):
            raise CheckError(token, "E0102", f"'{name}' isn't a type a value can have yet")
        raise CheckError(token, "E0102", f"unknown type '{name}'")

    # C

    def emit(self, fit: Fit) -> Value:
        template = fit.declaration.annotation("emit").arguments[0]
        include = fit.declaration.annotation("include")
        if include is not None:
            self.includes.update(include.arguments)
        values = dict(fit.pieces)
        for name, type in fit.bindings.items():
            if "{" + name in template:
                values[name] = self.c_type(type)
                values[f"{name}.math"] = type.math or type.c
        return Value(fit.result, render(template, values))

    def prototype(self, fit: Fit) -> str:
        parameters = ", ".join(f"{self.c_type(type)} {self.c_name(parameter.name)}"
                               for parameter, type in zip(fit.declaration.parameters, fit.types))
        return f"{self.c_type(fit.result)} {mangle(fit.module, fit.declaration.name)}({parameters or 'void'})"

    def c_type(self, type: Type) -> str:
        """A type's C spelling, noting the header that declares it."""
        if type.include:
            self.includes.add(type.include)
        return type.c

    def c_name(self, name: str) -> str:
        return name + "_" if name in self.language.target.reserved else name

    def text(self, token: int) -> str:
        return self.tokens.text(token)
