"""Type checks one function and writes its C.

Types flow both ways in one pass. Arguments that have a type of their own bind a declaration's type
parameters, the type the context expects binds the rest, and number literals take the type of the
parameter they land in, so `i64 big = 3000000000;` needs no suffix. A function sees other code only
through the declarations the build hands it, never through their bodies, which is what lets every
function be checked at once and cached on its own.

The checker notes every name it looks up outside the function, found or not. Its result depends
on the function's tokens and on what those names mean, and on nothing else, so the build keys the
result on exactly that.

A generic function is checked once with its type parameters as types of their own, which allow
only what every type they can be allows, so its errors are reported once, where it's written. Then
each set of types it's called with is checked again as an instance, which writes the C. A call to
a generic function asks for that instance, and the build gathers the requests.
"""

from __future__ import annotations

from dataclasses import dataclass

from .c import Printer, TemplateError, fill
from .language import CODE_PIECES, Language, Type, template_holes
from .lexer import Tokens
from .parser import Declaration
from .store import key
from .tree import NodeKind, Tree

BARE_NUMBER = "this number has nothing to give it a type; write the type, as in `i64 count = 42;`"


class CheckError(Exception):
    def __init__(self, token: int, code: str, message: str):
        super().__init__(message)
        self.token = token
        self.code = code


@dataclass
class Value:
    type: Type | None  # None for a number literal, which takes its type from where it lands
    c: tuple  # its C, as a tree


@dataclass
class Fit:
    """A declaration the arguments fit, with its type parameters bound and each argument's C."""
    module: str | None  # None for core features
    declaration: Declaration
    bindings: dict[str, Type]
    types: list[Type | None]  # each parameter's type; None for a block
    result: Type
    pieces: dict[str, tuple]  # each parameter's C tree, by name


def mangle(module: str, name: str, types: list[str] | tuple[str, ...] = ()) -> str:
    """A function's C name. An instance of a generic function adds the types it's for."""
    base = module.replace(".", "_") + "_" + name
    return f"{base}__{'_'.join(types)}" if types else base


class FunctionChecker:
    def __init__(self, language: Language, tokens: Tokens, tree: Tree, function: Declaration, module: str,
                 names: dict[str, list[tuple[str, Declaration]]], bindings: dict[str, str] | None = None):
        self.language = language
        self.tokens = tokens
        self.tree = tree
        self.function = function
        self.module = module
        self.printer = Printer(language.target.grammar)
        self.names = names  # what each name it may look up resolves to, by module
        # Its type parameters: the types of the instance being checked, or types of their own.
        self.bindings = bindings
        self.generic = {name: language.types[bindings[name]] if bindings else language.parameter(name, constraint)
                        for name, constraint in function.type_parameters}
        self.reads: set[str] = set()  # the names it looked up, which its result depends on
        self.scopes: list[dict[str, Type]] = []
        self.needs: set[str] = set()  # prototypes of functions defined in other C files that this one calls
        self.includes: set[str] = set()  # C headers the C uses
        self.requests: set[tuple] = set()  # instances of generic functions it calls

    def check(self) -> tuple[str, str]:
        """Returns the function's C prototype and definition."""
        types = [self.generic[name].name for name, _ in self.function.type_parameters] if self.bindings else []
        result = self.type_named(self.function.result, self.function.result_token)
        scope, parameters = {}, []
        for parameter in self.function.parameters:
            type = self.type_named(parameter.type, parameter.token)
            if type.name == "void":
                raise CheckError(parameter.token, "E0103", "a parameter can't be void")
            scope[parameter.name] = type
            parameters.append((self.c_type(type), self.c_name(parameter.name)))
        self.result, self.scopes = result, [scope]
        prototype = self.printer.prototype(self.c_type(result), mangle(self.module, self.function.name, types),
                                           parameters)
        root = len(self.tree) - 1
        body = self.block(root)
        statements = self.tree.children(root)
        if result.name != "void" and (not statements or self.tree.kind(statements[-1]) != NodeKind.Return):
            raise CheckError(self.function.body[1], "E0109",
                             f"'{self.function.name}' returns {result.name}, so it must end with `return`")
        return prototype, f"{prototype} {self.printer.statement(body)}"

    # Statements

    def block(self, node: int) -> tuple:
        self.scopes.append({})
        statements = [self.statement(child) for child in self.tree.children(node)]
        self.scopes.pop()
        return ("block", statements)

    def statement(self, node: int) -> tuple:
        kind, token, children = self.tree.kind(node), self.tree.tokens[node], self.tree.children(node)
        if kind == NodeKind.Block:
            return self.block(node)
        if kind == NodeKind.Variable:
            return self.variable(token, children)
        if kind == NodeKind.Return:
            if not children:
                if self.result.name != "void":
                    raise CheckError(token, "E0103", f"expected a {self.result.name} after `return`")
                return ("return", None)
            if self.result.name == "void":
                raise CheckError(token, "E0103", f"'{self.function.name}' returns nothing, so `return` takes no value")
            return ("return", self.expect(children[0], self.result))
        if kind == NodeKind.Evaluate:
            value = self.expression(children[0])
            if value.type is None:
                raise CheckError(token, "E0104", BARE_NUMBER)
            return ("expression", value.c)
        return self.feature(node, None).c

    def variable(self, token: int, children: list[int]) -> tuple:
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
        return ("declare", self.c_type(type), self.c_name(name), c)

    # Expressions

    def expression(self, node: int, expected: Type | None = None) -> Value:
        kind, token = self.tree.kind(node), self.tree.tokens[node]
        if kind == NodeKind.Number:
            return Value(None, ("name", self.text(token).replace("_", "")))
        if kind == NodeKind.Name:
            return Value(self.local(self.text(token), token), ("name", self.c_name(self.text(token))))
        if kind == NodeKind.Call:
            return self.call(node, expected)
        return self.feature(node, expected)

    def expect(self, node: int, type: Type) -> tuple:
        return self.convert(self.expression(node, type), type, node)

    def convert(self, value: Value, type: Type, node: int) -> tuple:
        """The C for a value in a place that needs `type`. A number literal takes the type here."""
        token = self.tree.tokens[node]
        if value.type is None:
            digits = value.c[1]
            if "integer" not in type.categories:
                raise CheckError(token, "E0103", f"expected {type.name}, found a number")
            if not type.holds(int(digits)):
                place = f"every type {type.name} can be" if type.members else type.name
                raise CheckError(token, "E0105", f"{digits} doesn't fit in {place}")
            self.c_type(type)
            return fill(type.literal_tree, {"value": value.c})
        if value.type is not type:
            raise CheckError(token, "E0103", f"expected {type.name}, found {value.type.name}")
        return value.c

    def feature(self, node: int, expected: Type | None) -> Value:
        """A core pattern: picks the overload its holes fit and fills that one's @emit."""
        syntax = self.language.syntaxes[self.tree.data[node]]
        fit = self.resolve([(None, feature) for feature in syntax.features], self.tree.children(node), expected,
                           self.tree.tokens[node], f"'{syntax.symbol}'")
        return self.emit(fit, syntax.position == "statement", self.tree.tokens[node])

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
            return self.emit(fit, False, token)
        types = [fit.bindings[parameter].name for parameter, _ in fit.declaration.type_parameters]
        c_name = mangle(fit.module, fit.declaration.name, types)
        if types and not any(fit.bindings[parameter].members for parameter, _ in fit.declaration.type_parameters):
            self.requests.add((fit.module, fit.declaration.name, key("declaration", fit.declaration.data()), tuple(types)))
        if fit.module != self.module or types or self.bindings:  # defined in another C file
            self.needs.add(self.prototype(fit, c_name) + ";")
        arguments_c = [fit.pieces[parameter.name] for parameter in fit.declaration.parameters]
        return Value(fit.result, ("call", c_name, arguments_c))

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
            saved = set(self.includes), set(self.needs), set(self.requests)
            try:
                fits.append(self.fit(module, declaration, holes, found, expected, token, label))
            except CheckError as error:
                self.includes, self.needs, self.requests = saved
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
        if name in self.generic:
            return self.generic[name]
        if name in self.language.types:
            return self.language.types[name]
        self.reads.add(name)
        if self.names.get(name):
            raise CheckError(token, "E0102", f"'{name}' isn't a type a value can have yet")
        raise CheckError(token, "E0102", f"unknown type '{name}'")

    # C

    def emit(self, fit: Fit, statement: bool, token: int) -> Value:
        """Fills a declaration's @emit template with its arguments' trees and its types' C."""
        text = fit.declaration.annotation("emit").arguments[0]
        try:
            template = self.language.target.grammar.template(text, template_holes(fit.declaration), statement)
        except TemplateError as error:
            raise CheckError(token, "E0114", f"the @emit of '{fit.declaration.name}' isn't C this engine reads: "
                                             f"{error}") from error
        include = fit.declaration.annotation("include")
        if include is not None:
            self.includes.update(include.arguments)
        values = dict(fit.pieces)
        for name, type in fit.bindings.items():
            if "{" + name in text:
                values[name] = self.c_type(type)
                values[f"{name}.math"] = type.math or type.c
        return Value(fit.result, fill(template, values))

    def prototype(self, fit: Fit, c_name: str) -> str:
        parameters = [(self.c_type(type), self.c_name(parameter.name))
                      for parameter, type in zip(fit.declaration.parameters, fit.types)]
        return self.printer.prototype(self.c_type(fit.result), c_name, parameters)

    def c_type(self, type: Type) -> str:
        """A type's C spelling, noting the header that declares it."""
        if type.include:
            self.includes.add(type.include)
        return type.c

    def c_name(self, name: str) -> str:
        return name + "_" if name in self.language.target.reserved else name

    def text(self, token: int) -> str:
        return self.tokens.text(token)
