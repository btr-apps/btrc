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

A shorthand is lowered as it's checked: its body is checked in place of its pattern, with your code
where the body uses each hole. Holes are checked in order up to the first piece of code, which picks
the declaration as for a core feature; the rest are checked where the body puts them, so a variable
the first part of a `for` declares is visible to the parts that run after it. The body's own
variables live in a frame of their own, so its names and yours never meet, and in C they're named
`name__shorthand`, which no btrc name can be. A shorthand that takes only values, like `+=`, is
lowered once per set of types into C with holes, which each later use fills like an @emit.

An object is counted. A reference is owned when this code made it, as a call's result is, and
borrowed otherwise: a variable, a parameter, `self` or a field. Code that only looks at an object
borrows it, so an owned one it looks at waits in a temporary until the statement ends. A variable
owns its object, so declaring one with a borrowed object counts a reference, and it lets go when its
block ends, last declared first, or when the function returns. A parameter marked @take owns what
it's given, which is how assignment keeps its object (see core.btrd). A parameter holding an object
borrows it from the caller, so it can't be assigned.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field

from . import objects
from .c import Printer, TemplateError, fill
from .language import CODE_PIECES, Language, Type, template_holes
from .lexer import Tokens
from .parser import Declaration, Parameter
from ..store import key
from .tree import NodeKind, Tree

BARE_NUMBER = "this number has nothing to give it a type; write the type, as in `i64 count = 42;`"


class CheckError(Exception):
    def __init__(self, token: int, code: str, message: str):
        super().__init__(message)
        self.token = token
        self.code = code
        self.frame: int | None = None  # the frame whose tokens `token` counts, once it leaves one


LATER = object()  # a shorthand's hole that's checked where its body uses it


class Notes:
    """What a check adds to the C around its function, like headers and prototypes. Each addition
    goes in the check's journal too, so trying an overload that doesn't fit takes back exactly what
    that try added, last first."""
    __slots__ = ("items", "journal")

    def __init__(self, journal: list):
        self.items: dict = {}
        self.journal = journal

    def add(self, item) -> None:
        if item not in self.items:
            self.items[item] = None
            self.journal.append(self.items)

    def update(self, items) -> None:
        for item in items:
            self.add(item)

    def __iter__(self):
        return iter(self.items)


@dataclass
class Value:
    type: Type | None  # None for a number literal, which takes its type from where it lands
    c: tuple  # its C, as a tree
    owned: bool = False  # an object reference this code made, which it must hand on or let go


@dataclass
class Fit:
    """A declaration the arguments fit, with its type parameters bound and each argument's C."""
    module: str | None  # None for core features
    declaration: Declaration
    bindings: dict[str, Type]
    types: list[Type | None]  # each parameter's type; None for a block
    result: Type | None  # None while only a shorthand's body can bind it
    pieces: dict[str, tuple]  # each parameter's C tree, by name; a shorthand's later holes have none
    owned: set[str] = field(default_factory=set)  # a shorthand's holes whose object its body must hand on


@dataclass
class Frame:
    """Code being checked: the function itself (frame 0) or one use of a shorthand's body."""
    id: int
    name: str  # the shorthand's, which its variables' C names end with; "" for the function itself
    tokens: Tokens
    tree: Tree
    generic: dict[str, Type]  # its type parameters, as they're bound
    constraints: dict[str, str | None] = field(default_factory=dict)  # a shorthand's type parameters
    arguments: dict[str, Argument] = field(default_factory=dict)  # a shorthand's holes, by parameter


@dataclass
class Argument:
    """Your code in one hole of a shorthand."""
    frame: Frame  # the frame it's written in
    node: int
    parameter: Parameter
    value: Value | None = None  # once checked


def mangle(module: str, name: str, types: list[str] | tuple[str, ...] = ()) -> str:
    """A function's C name, or a method's, named `Class.name`. An instance of a generic function adds
    the types it's for."""
    base = f"{module}.{name}".replace(".", "_")
    return f"{base}__{'_'.join(types)}" if types else base


class FunctionChecker:
    def __init__(self, language: Language, tokens: Tokens, tree: Tree, function: Declaration, module: str,
                 names: dict[str, list[tuple[str, Declaration]]], bindings: dict[str, str] | None = None,
                 classes: dict[str, tuple[str, Declaration]] | None = None, owner: str | None = None,
                 package: str | None = None):
        self.language = language
        self.tokens = tokens
        self.tree = tree
        self.function = function
        self.module = module
        self.printer = Printer(language.target.grammar)
        self.names = names  # what each name it may look up resolves to, by module
        self.classes = classes or {}  # the classes signatures name, by their names with their modules
        self.owner = owner  # for a method, its class's name
        self.package = package
        # Its type parameters: the types of the instance being checked, or types of their own.
        self.bindings = bindings
        self.generic = {name: language.types[bindings[name]] if bindings else language.parameter(name, constraint)
                        for name, constraint in function.type_parameters}
        self.reads: set[str] = set()  # the names it looked up, which its result depends on
        self.frame = Frame(0, "", tokens, tree, self.generic)
        self.expansions = 0  # shorthands lowered so far, which numbers their frames
        # One level per open block, shared by every frame, so a block a shorthand opens also scopes
        # the variables your code declares inside it. Each level holds each frame's variables, and
        # `held` the variables holding objects, as their C names, which the level lets go of.
        self.levels: list[dict[int, dict[str, Type]]] = []
        self.held: list[list[tuple[str, Type]]] = []
        self.parameters: set[str] = set()
        self.class_types: dict[str, Type] = {}
        self._writer: objects.Writer | None = None
        self.slots: list[tuple[str, Type]] = []  # temporaries holding owned objects, declared first
        self.pending: list[tuple[str, Type]] = []  # those the statements being checked hold, inner last
        self.unset: set[str] = set()  # in a constructor, object fields it hasn't set yet
        self.permit: int | None = None  # the `self` that sets one of them, in `self.field = value`
        self.journal: list = []  # where each note and temporary went, last first, to take them back
        self.needs = Notes(self.journal)  # prototypes of functions defined in other C files that this one calls
        self.includes = Notes(self.journal)  # C headers the C uses
        self.typedefs = Notes(self.journal)  # the classes the C names
        self.structures = Notes(self.journal)  # the structs of the classes whose fields it reads
        self.requests = Notes(self.journal)  # instances of generic functions it calls

    def check(self) -> tuple[str, str]:
        """Returns the function's C prototype and definition."""
        function = self.function
        types = [self.generic[name].name for name, _ in function.type_parameters] if self.bindings else []
        owner = self.class_named(self.owner, function.result_token) if self.owner else None
        special = function.kind in ("constructor", "destructor")
        result = self.type_named("void" if special else function.result, function.result_token)
        scope, parameters = {}, []
        if owner is not None and not function.static:
            scope["self"] = owner
            parameters.append((self.c_type(owner), "self"))
        for parameter in function.parameters:
            type = self.type_named(parameter.type, parameter.token)
            if type.name == "void":
                raise CheckError(parameter.token, "E0103", "a parameter can't be void")
            scope[parameter.name] = type
            parameters.append((self.c_type(type), self.c_name(parameter.name)))
        self.result, self.levels, self.held, self.parameters = result, [{0: scope}], [[]], set(scope)
        if function.kind == "constructor":
            self.unset = {member.name for member in owner.declaration.members
                          if member.kind == "field" and self.type_named(member.result, function.result_token).is_object}
        if owner is None:
            name = mangle(self.module, function.name, types)
        elif special:
            name = objects.function(owner, "init" if function.kind == "constructor" else "destroy")
        else:
            name = f"{owner.structure}_{function.name}"
        prototype = self.printer.prototype(self.c_type(result), name, parameters)
        root = len(self.tree) - 1
        body = self.block(root, top=True)
        statements = self.tree.children(root)
        if result.name != "void" and (not statements or self.tree.kind(statements[-1]) != NodeKind.Return):
            raise CheckError(function.body[1], "E0109",
                             f"'{function.name}' returns {result.name}, so it must end with `return`")
        if self.unset:
            raise CheckError(function.body[1], "E0116", f"the constructor must set {self.listed(self.unset)}")
        if self.slots:
            self.includes.add(self.language.target.objects.include)
            none = ("name", self.language.target.objects.none)
            body = ("block", [*(("declare", type.c, slot, none) for slot, type in self.slots), *body[1]])
        return prototype, f"{prototype} {self.printer.statement(body)}"

    # Statements

    def block(self, node: int, top: bool = False) -> tuple:
        """A block's C. Each statement lets go of its temporaries once it's done, and the block lets
        go of its variables' objects at its end. In a constructor, `self.field = value` at the top
        sets a field that holds an object, and until each such field is set, `self` is used for
        nothing else."""
        self.levels.append({})
        self.held.append([])
        try:
            statements, pending = [], self.pending
            for child in self.tree.children(node):
                setting = self.setting(child) if top and self.unset else None
                if setting:
                    self.permit = setting[1]
                mark = len(pending)
                statement = self.statement(child)
                if setting:
                    self.unset.discard(setting[0])
                    self.permit = None
                statements.append(statement)
                if len(pending) > mark:
                    if not returns(statement):
                        statements += [self.clear(slot, type) for slot, type in pending[mark:]]
                    del pending[mark:]
            if self.held[-1] and (not statements or not returns(statements[-1])):
                statements += self.releases(self.held[-1])
            return ("block", statements)
        finally:
            self.levels.pop()
            self.held.pop()

    def setting(self, node: int) -> tuple[str, int] | None:
        """For `self.field = value` that sets an object field a constructor hasn't set yet, the
        field's name and the node of that `self`."""
        if self.tree.kind(node) != NodeKind.Evaluate or self.frame.id != 0:
            return None
        [feature] = self.tree.children(node)
        if self.tree.kind(feature) != NodeKind.Feature:
            return None
        syntax = self.language.syntaxes[self.tree.data[feature]]
        if not all(declaration.parameters and declaration.parameters[0].annotation("place") is not None
                   for declaration in syntax.features):
            return None
        target = self.tree.children(feature)[0]
        if self.tree.kind(target) != NodeKind.Field:
            return None
        [owner] = self.tree.children(target)
        name = self.text(self.tree.tokens[target])
        if self.tree.kind(owner) != NodeKind.Name or self.text(self.tree.tokens[owner]) != "self" or name not in self.unset:
            return None
        return name, owner

    def statement(self, node: int) -> tuple:
        kind, token, children = self.tree.kind(node), self.tree.tokens[node], self.tree.children(node)
        if kind == NodeKind.Evaluate and self.tree.kind(children[0]) == NodeKind.Name:
            argument = self.frame.arguments.get(self.text(self.tree.tokens[children[0]]))
            if argument is not None and argument.parameter.type in CODE_PIECES:  # `body;` in a shorthand
                with self.inside(argument.frame):
                    if argument.parameter.type == "Block":
                        return self.block(argument.node)
                    return self.statement(argument.node)
        if kind == NodeKind.Block:
            return self.block(node)
        if kind == NodeKind.Variable:
            return self.variable(token, children)
        if kind == NodeKind.Return:
            return self.return_(token, children)
        if kind == NodeKind.Evaluate:
            value = self.expression(children[0])
            if value.type is None:
                raise CheckError(token, "E0104", BARE_NUMBER)
            if value.owned:  # an object nothing keeps
                return ("expression", ("call", self.machinery(value.type, "release"), [value.c]))
            return value.c if value.c[0] == "block" else ("expression", value.c)
        return self.feature(node, None).c

    def return_(self, token: int, children: list[int]) -> tuple:
        """`return`, which lets go of every temporary and variable that holds an object first. The
        value is worked out before that, since it may read them."""
        if self.unset:
            raise CheckError(token, "E0116", f"the constructor returns before it sets {self.listed(self.unset)}")
        if not children:
            if self.result.name != "void":
                raise CheckError(token, "E0103", f"expected a {self.result.name} after `return`")
            value = None
        elif self.result.name == "void":
            raise CheckError(token, "E0103", f"'{self.function.name}' returns nothing, so `return` takes no value")
        elif self.result.is_object:
            value = self.own(self.typed(children[0], self.result))
        else:
            value = self.expect(children[0], self.result)
        if not self.pending and not any(self.held):
            return ("return", value)
        cleanup = [self.clear(slot, type) for slot, type in self.pending]
        cleanup += [release for held in reversed(self.held) for release in self.releases(held)]
        if value is None:
            return ("block", [*cleanup, ("return", None)])
        returned = "value__return"
        return ("block", [("declare", self.c_type(self.result), returned, value), *cleanup,
                          ("return", ("name", returned))])

    def variable(self, token: int, children: list[int]) -> tuple:
        name = self.text(token)
        if self.declares(name):
            raise CheckError(token, "E0111", f"'{name}' is already declared in this function")
        if self.tree.kind(children[0]) == NodeKind.TypeName:
            type_token = self.tree.tokens[children[0]]
            type = self.type_named(self.text(type_token), type_token)
            if not type.is_object:
                self.levels[-1].setdefault(self.frame.id, {})[name] = type
                return ("declare", self.c_type(type), self.c_local(name), self.expect(children[1], type))
            value = self.typed(children[1], type)
        else:
            value = self.expression(children[0])
            if value.type is None:
                raise CheckError(self.tree.tokens[children[0]], "E0104", BARE_NUMBER)
            type = value.type
        if type.name == "void":
            raise CheckError(token, "E0103", f"'{name}' can't be void")
        self.levels[-1].setdefault(self.frame.id, {})[name] = type
        if type.is_object:
            self.held[-1].append((self.c_local(name), type))
            return ("declare", self.c_type(type), self.c_local(name), self.own(value))
        return ("declare", self.c_type(type), self.c_local(name), value.c)

    # Expressions

    def expression(self, node: int, expected: Type | None = None) -> Value:
        kind, token = self.tree.kind(node), self.tree.tokens[node]
        if kind == NodeKind.Number:
            return Value(None, ("name", self.text(token).replace("_", "")))
        if kind == NodeKind.Name:
            name = self.text(token)
            if name in self.frame.arguments:
                return self.argument(self.frame.arguments[name], token)
            if name == "self" and self.unset and self.frame.id == 0 and node != self.permit:
                raise CheckError(token, "E0116", f"'self' can't be used until the constructor sets "
                                                 f"{self.listed(self.unset)}")
            return Value(self.local(name, token), ("name", self.c_local(name)))
        if kind == NodeKind.Call:
            return self.call(node, expected)
        if kind == NodeKind.Field:
            return self.field(node)
        return self.feature(node, expected)

    def typed(self, node: int, type: Type) -> Value:
        """A value in a place that needs `type`, still owned if it was."""
        value = self.expression(node, type)
        return Value(type, self.convert(value, type, node), value.owned)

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
        """A pattern: picks the overload its holes fit, then fills a core feature's @emit or lowers a
        shorthand."""
        syntax, token, holes = self.language.syntaxes[self.tree.data[node]], self.tree.tokens[node], self.tree.children(node)
        fit = self.resolve([(None, feature) for feature in syntax.features], holes, expected, token, f"'{syntax.symbol}'")
        if fit.declaration.lowering is not None:
            return self.lower(fit, holes, expected, token)
        return self.emit(fit, syntax.position == "statement", token)

    def lower(self, fit: Fit, holes: list[int], expected: Type | None, token: int) -> Value:
        """Checks a shorthand's body in place of its pattern. When every hole is a value already
        checked, the body's C depends only on the types, so it's made once with a hole for each
        value and kept with the language, and each use fills it."""
        declaration = fit.declaration
        if len(fit.pieces) < len(declaration.parameters) or any(type.members or type.is_object
                                                                 for type in fit.bindings.values()) \
                or any(type is not None and type.is_object for type in fit.types):
            return self.expand(fit, holes, expected, token, fit.pieces)
        cache_key = (id(declaration), tuple(sorted((name, type.name) for name, type in fit.bindings.items())))
        lowered = self.language.lowered.get(cache_key)
        if lowered is None:
            includes, self.includes = self.includes, Notes(self.journal)
            try:
                value = self.expand(fit, holes, expected, token,
                                    {parameter.name: ("hole", parameter.name) for parameter in declaration.parameters})
                lowered = self.language.lowered[cache_key] = (value.type, value.c, tuple(self.includes))
            finally:
                includes.update(self.includes)
                self.includes = includes
        result, template, includes = lowered
        self.includes.update(includes)
        return Value(result, fill(template, fit.pieces))

    def expand(self, fit: Fit, holes: list[int], expected: Type | None, token: int, pieces: dict) -> Value:
        """Checks a shorthand's body with each checked value's C as given. An error in the body
        itself is reported here, at the pattern, since that's the code you wrote."""
        declaration = fit.declaration
        self.expansions += 1
        frame = Frame(self.expansions, declaration.name, *declaration.lowering, fit.bindings,
                      dict(declaration.type_parameters))
        for parameter, hole, type in zip(declaration.parameters, holes, fit.types):
            value = Value(type, pieces[parameter.name], parameter.name in fit.owned) if parameter.name in pieces else None
            frame.arguments[parameter.name] = Argument(self.frame, hole, parameter, value)
        root = len(frame.tree) - 1
        try:
            with self.inside(frame):
                if declaration.result == "void":
                    return Value(self.language.types["void"], self.block(root))
                returned = self.tree.children(self.tree.children(root)[0])[0]
                result = fit.result
                if result is None:
                    value = self.expression(returned)
                    if value.type is None:
                        raise CheckError(token, "E0104", BARE_NUMBER)
                    fit.bindings.setdefault(declaration.result, value.type)
                    return value
                return self.typed(returned, result)
        except CheckError as error:
            if error.frame != frame.id:
                raise
            raise CheckError(token, error.code, f"{error}, in the body of '{declaration.name}'") from None

    def argument(self, argument: Argument, token: int) -> Value:
        """Your code in one of a shorthand's holes, checked where the body first uses it. A type
        parameter that only this hole can bind is bound now."""
        if argument.value is None:
            frame, name = self.frame, argument.parameter.type
            type = None if name in frame.constraints and name not in frame.generic else self.type_named(name, token)
            with self.inside(argument.frame):
                if type is not None:
                    argument.value = self.typed(argument.node, type)
                else:
                    value, where = self.expression(argument.node), self.tree.tokens[argument.node]
                    if value.type is None:
                        raise CheckError(where, "E0104", BARE_NUMBER)
                    constraint = frame.constraints[name]
                    if constraint is not None and constraint not in value.type.categories:
                        raise CheckError(where, "E0103", f"expected {constraint}, found {value.type.name}")
                    frame.generic[name] = value.type
                    argument.value = value
        return argument.value

    @contextmanager
    def inside(self, frame: Frame):
        """Checks code from another frame: a shorthand's body, or your code in one of its holes."""
        saved = self.frame
        self.frame, self.tokens, self.tree, self.generic = frame, frame.tokens, frame.tree, frame.generic
        try:
            yield
        except CheckError as error:
            if error.frame is None:
                error.frame = frame.id
            raise
        finally:
            self.frame, self.tokens, self.tree, self.generic = saved, saved.tokens, saved.tree, saved.generic

    def call(self, node: int, expected: Type | None) -> Value:
        token, children = self.tree.tokens[node], self.tree.children(node)
        name = self.text(token)
        if self.tree.data[node]:  # receiver.method(arguments)
            receiver, arguments = children[0], children[1:]
            named = self.class_of(receiver)
            if named is not None:  # Class.method(arguments)
                owner = named
                methods = self.members(owner, name, self.tree.tokens[receiver], "function")
                if not all(method.static for method in methods):
                    raise CheckError(token, "E0101", f"'{name}' isn't static, so it's called on an object")
                fit = self.resolve([(owner.module, method) for method in methods], arguments, expected, token,
                                   f"'{name}'")
                if fit.declaration.annotation("emit") is not None:
                    return self.emit(fit, False, token)
                return self.called(fit, owner, None)
            base = self.expression(receiver)
            if base.type is None or not base.type.is_object:
                raise CheckError(token, "E0101", f"{'a number' if base.type is None else base.type.name} has no methods")
            methods = self.members(base.type, name, token, "function")
            if any(method.static for method in methods):
                raise CheckError(token, "E0101", f"'{name}' is static, so it's called on its class: "
                                                 f"{base.type.declaration.name}.{name}(...)")
            fit = self.resolve([(base.type.module, method) for method in methods], arguments, expected, token,
                               f"'{name}'")
            return self.called(fit, base.type, self.borrow(base))
        if self.declares(name):
            raise CheckError(token, "E0101", f"'{name}' is a value, not a function")
        found = self.declared(name, token)
        classes = [(module, declaration) for module, declaration in found if declaration.kind == "class"]
        if classes:
            return self.construct(self.class_type(*classes[0]), children, expected, token)
        candidates = [(module, declaration) for module, declaration in found if declaration.kind == "function"]
        if not candidates:
            raise CheckError(token, "E0101", f"'{name}' isn't a function")
        fit = self.resolve(candidates, children, expected, token, f"'{name}'")
        if fit.declaration.annotation("emit") is not None:
            return self.emit(fit, False, token)
        types = [fit.bindings[parameter].name for parameter, _ in fit.declaration.type_parameters]
        if any(fit.bindings[parameter].is_object for parameter, _ in fit.declaration.type_parameters):
            raise CheckError(token, "E0103", "a class can't be a type argument yet")
        c_name = mangle(fit.module, fit.declaration.name, types)
        if types and not any(fit.bindings[parameter].members for parameter, _ in fit.declaration.type_parameters):
            self.requests.add((fit.module, fit.declaration.name, key("declaration", fit.declaration.data()), tuple(types)))
        if fit.module != self.module or types or self.bindings:  # defined in another C file
            self.needs.add(self.prototype(fit, c_name) + ";")
        arguments_c = [fit.pieces[parameter.name] for parameter in fit.declaration.parameters]
        return Value(fit.result, ("call", c_name, arguments_c), bool(fit.result and fit.result.is_object))

    def called(self, fit: Fit, owner: Type, receiver: tuple | None) -> Value:
        """A call to a method: static when there's no receiver, which it's given first otherwise."""
        c_name = f"{owner.structure}_{fit.declaration.name}"
        if owner.module != self.module or self.bindings:
            parameters = [] if receiver is None else [(self.c_type(owner), "self")]
            parameters += [(self.c_type(type), self.c_name(parameter.name))
                           for parameter, type in zip(fit.declaration.parameters, fit.types)]
            self.needs.add(self.printer.prototype(self.c_type(fit.result), c_name, parameters) + ";")
        arguments = [fit.pieces[parameter.name] for parameter in fit.declaration.parameters]
        c = ("call", c_name, arguments if receiver is None else [receiver, *arguments])
        return Value(fit.result, c, fit.result.is_object)

    def construct(self, type: Type, arguments: list[int], expected: Type | None, token: int) -> Value:
        """`Class(arguments)`: a new object, owned by this code. A class with no constructor takes
        no arguments."""
        constructors = [member for member in type.declaration.members if member.kind == "constructor"]
        for constructor in constructors:
            self.visible(type, constructor, token, "constructor")
        declarations = constructors or [Declaration("constructor", type.declaration.name, result=type.name)]
        fit = self.resolve([(type.module, declaration) for declaration in declarations], arguments, None, token,
                           f"'{type.declaration.name}'")
        parameters = [(self.c_type(parameter_type), self.c_name(parameter.name))
                      for parameter, parameter_type in zip(fit.declaration.parameters, fit.types)]
        if type.module != self.module or self.bindings:
            self.needs.add(self.writer.prototype(type, "new", parameters) + ";")
        self.c_type(type)
        arguments_c = [fit.pieces[parameter.name] for parameter in fit.declaration.parameters]
        return Value(type, ("call", objects.function(type, "new"), arguments_c), True)

    def field(self, node: int) -> Value:
        """`object.field`, which borrows the object the field holds."""
        token, [child] = self.tree.tokens[node], self.tree.children(node)
        name = self.text(token)
        owner = self.class_of(child)
        if owner is not None:
            raise CheckError(token, "E0101", f"'{name}' is reached through an object, not through "
                                             f"'{owner.declaration.name}'")
        base = self.expression(child)
        if base.type is None or not base.type.is_object:
            raise CheckError(token, "E0101", f"{'a number' if base.type is None else base.type.name} has no fields")
        member = self.members(base.type, name, token, "field")[0]
        type = self.type_named(member.result, token)
        self.structure(base.type)
        return Value(type, ("arrow", self.borrow(base), self.c_name(name)))

    def class_of(self, node: int) -> Type | None:
        """The class a name means where it isn't a variable, as in `Console.print(...)`."""
        if self.tree.kind(node) != NodeKind.Name:
            return None
        name = self.text(self.tree.tokens[node])
        if name in self.frame.arguments or self.declares(name):
            return None
        found = self.declared(name, self.tree.tokens[node])
        classes = [(module, declaration) for module, declaration in found if declaration.kind == "class"]
        if not classes:
            return None
        return self.class_type(*classes[0])

    def members(self, type: Type, name: str, token: int, kind: str) -> list[Declaration]:
        """A class's members of one kind with a name, which this code can reach."""
        found = [member for member in type.declaration.members if member.name == name]
        if not found:
            raise CheckError(token, "E0101", f"'{type.declaration.name}' has no member '{name}'")
        if found[0].kind != kind:
            if found[0].kind == "function":
                raise CheckError(token, "E0101", f"'{name}' is a method, so it's called: {name}(...)")
            raise CheckError(token, "E0101", f"'{name}' is a {found[0].kind}, not a method")
        for member in found:
            self.visible(type, member, token, name)
        return found

    def visible(self, type: Type, member: Declaration, token: int, label: str) -> None:
        """Private members are reached only inside their class, and package ones inside its package."""
        own = self.owner is not None and type.name == f"{self.module}.{self.owner}"
        if member.visibility == "private" and not own:
            raise CheckError(token, "E0115", f"'{label}' is private to '{type.declaration.name}'")
        if member.visibility == "package" and self.package is not None \
                and type.module != self.package and not type.module.startswith(self.package + "."):
            raise CheckError(token, "E0115", f"'{label}' is reached only inside the package of "
                                             f"'{type.declaration.name}'")

    # Overloads

    def resolve(self, candidates: list[tuple[str | None, Declaration]], holes: list[int], expected: Type | None,
                token: int, label: str) -> Fit:
        """Picks the one declaration the arguments fit. Each argument is checked once on its own; an
        argument that can't get a type that way, like a number literal, is checked again against each
        candidate's parameter, so its type comes from where it lands."""
        sample = next((declaration for _, declaration in candidates if len(declaration.parameters) == len(holes)), None)
        later = len(holes)
        if sample is not None and sample.lowering is not None:
            later = next((index for index, parameter in enumerate(sample.parameters) if parameter.type in CODE_PIECES),
                         later)
        found = [LATER if index >= later else ... if sample is not None and sample.parameters[index].type in CODE_PIECES
                 else self.synthesize(hole) for index, hole in enumerate(holes)]
        fits, failures = [], []
        if len(candidates) > 1:
            candidates = [(module, declaration) for module, declaration in candidates
                          if len(declaration.parameters) == len(holes) and not self.excluded(declaration, found)]
        for module, declaration in candidates:
            if len(declaration.parameters) != len(holes):
                continue
            journal, pending = len(self.journal), len(self.pending)
            try:
                fits.append(self.fit(module, declaration, holes, found, expected, token, label))
            except CheckError as error:
                self.restore(journal, pending)
                failures.append(error)
        if len(fits) == 1:
            return fits[0]
        if len(fits) > 1:
            if any(value is None for value in found):
                raise CheckError(token, "E0104", BARE_NUMBER)
            raise CheckError(token, "E0107", f"{label} could mean more than one declaration here")
        if len({(failure.token, failure.code, str(failure)) for failure in failures}) == 1:
            raise failures[0]  # every candidate tried failed the same way
        raise self.no_fit(label, found, token)

    def restore(self, mark: int, pending: int) -> None:
        """Takes back what a candidate that doesn't fit added since the journal held `mark` entries
        and `pending` temporaries were held."""
        del self.pending[pending:]
        journal = self.journal
        while len(journal) > mark:
            container = journal.pop()
            if isinstance(container, dict):
                container.popitem()
            else:
                container.pop()

    @staticmethod
    def excluded(declaration: Declaration, found: list) -> bool:
        """Whether an argument's type lacks a category its parameter requires, so the declaration
        can't fit. It's ruled out without trying it, and its error never hides a closer one."""
        for index, constraint in declaration.constrained:
            value = found[index]
            if isinstance(value, Value) and value.type is not None and constraint not in value.type.categories:
                return True
        return False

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
        for parameter, hole, value in zip(declaration.parameters, holes, found):
            if parameter.annotation("place") is not None and value is not LATER:
                self.place(hole)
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
                if declaration.lowering is not None:  # its body may bind it
                    continue
                raise CheckError(token, "E0104", BARE_NUMBER)
            if constraint is not None and constraint not in bindings[name].categories:
                raise self.no_fit(label, found, token)
        types, pieces, owned = [], {}, set()
        for parameter, hole, value in zip(declaration.parameters, holes, found):
            if value is ... or value is LATER:
                types.append(None)
                continue
            if parameter.type in generic and parameter.type not in bindings:
                raise CheckError(token, "E0104", BARE_NUMBER)
            type = bindings.get(parameter.type) or self.type_named(parameter.type, token)
            types.append(type)
            if value is None:
                pieces[parameter.name] = self.expect(hole, type)
                continue
            piece = self.convert(value, type, hole)
            if not type.is_object or parameter.annotation("place") is not None:
                pieces[parameter.name] = piece
            elif declaration.lowering is not None:  # the body hands the object on where it uses it
                pieces[parameter.name] = piece
                if value.owned:
                    owned.add(parameter.name)
            elif parameter.annotation("take") is not None:
                pieces[parameter.name] = self.own(Value(type, piece, value.owned))
            else:
                pieces[parameter.name] = self.borrow(Value(type, piece, value.owned))
        for parameter, hole, value in zip(declaration.parameters, holes, found):
            if value is ...:
                pieces[parameter.name] = self.block(hole)
        result = bindings.get(declaration.result)
        if result is None and (declaration.lowering is None or declaration.result not in generic):
            result = self.type_named(declaration.result, token)
        return Fit(module, declaration, bindings, types, result, pieces, owned)

    def no_fit(self, label: str, found: list, token: int) -> CheckError:
        described = ", ".join("a block" if value is ... else "a number" if value is None else "code"
                              if value is LATER else value.type.name for value in found)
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

    def declares(self, name: str) -> Type | None:
        """The type of a variable this frame can see, or None."""
        for level in reversed(self.levels):
            variables = level.get(self.frame.id)
            if variables and name in variables:
                return variables[name]
        return None

    def local(self, name: str, token: int) -> Type:
        type = self.declares(name)
        if type is not None:
            return type
        self.reads.add(name)
        if self.names.get(name):
            raise CheckError(token, "E0101", f"'{name}' isn't a value")
        raise CheckError(token, "E0101", f"unknown name '{name}'")

    def type_named(self, name: str, token: int) -> Type:
        """A type by name: a type parameter, a built-in type or a class. A class a signature names is
        spelled with its module."""
        if name in self.generic:
            return self.generic[name]
        if name in self.language.types:
            return self.language.types[name]
        self.reads.add(name)
        if "." in name:
            if name not in self.classes:
                raise CheckError(token, "E0102", f"unknown type '{name}'")
            return self.class_type(*self.classes[name])
        found = self.names.get(name) or []
        classes = [(module, declaration) for module, declaration in found if declaration.kind == "class"]
        if len(classes) > 1:
            raise CheckError(token, "E0110", f"'{name}' is declared in both {' and '.join(sorted(m for m, _ in classes))}")
        if classes:
            return self.class_type(*classes[0])
        if found:
            raise CheckError(token, "E0102", f"'{name}' isn't a type")
        raise CheckError(token, "E0102", f"unknown type '{name}'")

    def class_named(self, name: str, token: int) -> Type:
        type = self.type_named(name, token)
        if not type.is_object:
            raise CheckError(token, "E0102", f"'{name}' isn't a class")
        return type

    def class_type(self, module: str, declaration: Declaration) -> Type:
        """A class's type, made once per check, so two uses of a class are the same type."""
        qualified = f"{module}.{declaration.name}"
        if qualified not in self.class_types:
            self.class_types[qualified] = objects.object_type(qualified, declaration)
        return self.class_types[qualified]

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
                if f"{{{name}.store}}" in text:
                    values[f"{name}.store"] = self.machinery(type, "store")
        return Value(fit.result, fill(template, values))

    def prototype(self, fit: Fit, c_name: str) -> str:
        parameters = [(self.c_type(type), self.c_name(parameter.name))
                      for parameter, type in zip(fit.declaration.parameters, fit.types)]
        return self.printer.prototype(self.c_type(fit.result), c_name, parameters)

    def c_type(self, type: Type) -> str:
        """A type's C spelling, noting the header or typedef that declares it."""
        if type.include and type.include not in self.includes.items:
            self.includes.add(type.include)
        if type.is_object:
            self.typedefs.add(objects.typedef(type))
        return type.c

    @property
    def writer(self) -> objects.Writer:
        """What writes the C a class needs, made when a check first meets one."""
        if self._writer is None:
            self._writer = objects.Writer(self.language)
        return self._writer

    def structure(self, type: Type) -> None:
        """Notes a class's struct, which reading its fields needs."""
        definition, typedefs, includes = self.writer.structure(type)
        self.structures.add(definition)
        self.typedefs.update(typedefs)
        self.includes.update(includes)

    def machinery(self, type: Type, name: str) -> str:
        """The C name of one of a class's own functions, noting its prototype if it's in another C
        file."""
        self.c_type(type)
        if type.module != self.module or self.bindings:
            self.needs.add(self.writer.prototype(type, name) + ";")
        return objects.function(type, name)

    # Ownership

    def borrow(self, value: Value) -> tuple:
        """An object for code that only looks at it. One this code made waits in a temporary of its
        own until the statement ends."""
        if not value.owned:
            return value.c
        slot = f"temporary__{len(self.slots) + 1}"
        self.slots.append((slot, value.type))
        self.pending.append((slot, value.type))
        self.journal.append(self.slots)
        return ("call", self.machinery(value.type, "store"), [("unary", "&", ("name", slot)), value.c])

    def own(self, value: Value) -> tuple:
        """An object for code that keeps it, which counts a reference if it was borrowed."""
        return value.c if value.owned else ("call", self.machinery(value.type, "retain"), [value.c])

    def clear(self, slot: str, type: Type) -> tuple:
        """Lets go of a temporary's object, leaving the temporary empty for its next use."""
        none = ("name", self.language.target.objects.none)
        return ("expression", ("call", self.machinery(type, "store"), [("unary", "&", ("name", slot)), none]))

    def releases(self, held: list[tuple[str, Type]]) -> list[tuple]:
        """Lets go of a level's variables' objects, last declared first."""
        return [("expression", ("call", self.machinery(type, "release"), [("name", name)]))
                for name, type in reversed(held)]

    @staticmethod
    def listed(names: set[str]) -> str:
        return ", ".join(f"'{name}'" for name in sorted(names))

    def c_name(self, name: str) -> str:
        return name + "_" if name in self.language.target.reserved else name

    def c_local(self, name: str) -> str:
        """A variable's C name. A shorthand's own variables add its name. Uses of one shorthand nest
        only through your code in its holes, so an inner one's variables shadow the outer's in C
        exactly where they do in btrc."""
        return self.c_name(name) if self.frame.id == 0 else f"{name}__{self.frame.name}"

    def place(self, node: int) -> None:
        """Checks that a hole can be assigned to: a variable, a field, or a shorthand's hole that
        takes one. A parameter holding an object borrows it, so it can't be."""
        kind = self.tree.kind(node)
        if kind == NodeKind.Field:
            return
        token = self.tree.tokens[node]
        if kind != NodeKind.Name:
            raise CheckError(token, "E0108", "only a variable or a field can be assigned to")
        name = self.text(token)
        argument = self.frame.arguments.get(name) if self.frame.arguments else None
        if argument is not None and argument.parameter.annotation("place") is None:
            raise CheckError(token, "E0108", "only a variable or a field can be assigned to")
        # No variable shares a parameter's name, so this name is the parameter.
        if argument is None and self.frame.id == 0 and name in self.parameters and self.declares(name).is_object:
            raise CheckError(token, "E0108", f"'{name}' borrows its object from the caller, so it can't be "
                                             f"assigned; copy it into a variable first")

    def text(self, token: int) -> str:
        return self.tokens.text(token)


def returns(statement: tuple) -> bool:
    """Whether a statement's C ends with `return`, so nothing after it runs."""
    if statement[0] == "return":
        return True
    return statement[0] == "block" and bool(statement[1]) and returns(statement[1][-1])
