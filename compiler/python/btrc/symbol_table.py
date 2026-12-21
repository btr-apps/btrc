"""The symbol table: what each name refers to.

A declaration sees the variables its own code declares, in nested scopes that open and close where
the features say, and the functions and types its module can see, which the build passes in by
name.

Shorthands are hygienic. Every name carries the expansion it came from: number 0 if the program
wrote it, and a new number for each use of a shorthand, which the names in that shorthand's body
get. A variable is found only by a name from the same expansion, so a variable declared in a
shorthand's body and a variable of the program never collide, whatever they are called.

Three passes over a file's trees need no type check and no other file, so the parse job runs them:
which members of a type are checked by themselves, each declaration's interface, and the names it
uses from other declarations.
"""

from __future__ import annotations

from collections.abc import Callable

from .loader import ACCESS, TYPE, TYPE_NAME, Language, Type, a, split
from .reader import Feature
from .parser import LEAF, MANY, MEMBER, NODE


class Expansion:
    """Where names come from: the program, or one use of a shorthand. `arguments` are what the
    program wrote for each of that shorthand's parameters, `types` are the types of its type
    parameters in that use, and `word` is where the program used the shorthand."""
    __slots__ = ("number", "feature", "arguments", "word", "types")

    def __init__(self, number: int, feature: Feature | None, arguments: list, word: Word | None, types: dict):
        self.number, self.feature, self.arguments, self.word, self.types = number, feature, arguments, word, types


class Word:
    """A name or a number in the source: its text, its token in the declaration, and its expansion."""
    __slots__ = ("text", "token", "expansion")

    def __init__(self, text: str, token: int, expansion: Expansion):
        self.text, self.token, self.expansion = text, token, expansion


class CheckError(Exception):
    """An error in a declaration, at one of its names. When every overload of a node fails, the one
    to report is chosen by `named`, whether each of its names refers to what its parameter
    expects (a variable, a function, a field or a type), by `reached`, how many of its parameters
    it got through, and by `called`, whether those include the function it calls, so that the
    error is about that function's arguments. An error with no code is one that another
    declaration already reports, so the build prints nothing for it."""

    def __init__(self, word: Word, code: str, message: str, named: bool = True):
        super().__init__(message)
        self.word, self.code, self.named, self.reached, self.called = word, code, named, 0, False


class Local:
    """A variable. `borrowed` is whether it is a parameter: a parameter's object belongs to the
    caller. `emitted` is its name in the target, once the code generator picks one. `constant` is
    whether no code can assign to it, and `module` the module of a variable that a module declares."""
    __slots__ = ("text", "type", "borrowed", "emitted", "constant", "module")

    def __init__(self, text: str, type: str, borrowed: bool, constant: bool = False, module: str | None = None):
        self.text, self.type, self.borrowed, self.emitted = text, type, borrowed, ""
        self.constant, self.module = constant, module


class UserType(Type):
    """A type that a program declares: its module, the feature that declares it, its fields by
    name, each as [type, who can use it, uninitialized], its member functions by name, the type it
    extends and the types it implements. A generic class isn't a type itself. An instance of it
    is: it has the class's fields and the types it inherits from, with its type arguments where the
    class's type parameters were, and the class's member functions as they are, which are generic
    functions of those type parameters."""

    def __init__(self, name: str, shape: dict, arguments: dict | None = None, flat: Callable = str):
        super().__init__(name, frozenset(shape["categories"]))
        self.module, self.word, self.feature = shape["module"], shape["word"], shape["feature"]
        self.reference_counted, self.shape, self.category = shape["reference_counted"], shape, shape["categories"][0]
        self.fields, self.functions, self.flat = shape["fields"], shape["functions"], flat
        self.extends, self.implements = shape["extends"], shape["implements"]
        if arguments is None:
            self.generics = shape["generics"]
            return
        self.arguments = arguments
        self.fields = {field: [self.of(type), *rest] for field, (type, *rest) in shape["fields"].items()}
        self.extends = self.extends and self.of(self.extends)
        self.implements = [self.of(each) for each in self.implements]

    def of(self, written: str) -> str:
        """A type that a member of this type names, with this type's type arguments where its type
        parameters are."""
        return self.flat(TYPE_NAME.sub(lambda found: self.arguments.get(found.group(), found.group()), written))

    def signature(self, function: dict) -> list[str]:
        """The types of a member function's parameters and of its result, for this type."""
        return [self.of(each) for each in [*function["parameters"], function["result"] or ""]]


class TypeParameter(Type):
    """A type parameter, while its generic function is checked once for every type it can be. It
    is in the categories that all of them are in, its range is the range that all of them share,
    and it is reference counted if any of them can be."""
    abstract = True

    def __init__(self, name: str, category: str | None, types: list[Type], reference_counted: bool):
        numbers = bool(types) and all(type.lowest is not None for type in types)
        floating = numbers and all(type.mantissa is not None for type in types)
        shared = frozenset.intersection(*(type.categories for type in types)) if types else frozenset()
        super().__init__(name, shared | ({category} - {None}), max(type.lowest for type in types) if numbers else None,
                         min(type.highest for type in types) if numbers else None,
                         min(type.mantissa for type in types) if floating else None)
        self.word, self.reference_counted = name.rpartition(".")[2], reference_counted
        self.described = f"every type {self.word} can be"


class Types(dict):
    """The types a declaration can name, by name: the language's, and those of the program that
    the declaration can reach. An instance of a generic type, as `Optional<i64>` is of
    `Optional<T>`, is made when it is first asked for. LookupError says why a name is no type."""

    def __init__(self, language: Language, shapes: dict):
        super().__init__(language.types)
        self.language, self.generic = language, dict(language.generic)
        self.has_native = any(type.native for type in language.types.values())
        for name, shape in shapes.items():
            (self.generic if shape["generics"] else self)[name] = UserType(name, shape)
        if language.operator_categories:
            for found in list(self.values()):
                if isinstance(found, UserType):
                    self.add_protocols(found)

    def __missing__(self, name: str | None) -> Type:
        found = self.instance(name)
        if isinstance(found, str):
            raise LookupError(found)
        return found

    def instance(self, name: str | None, written: bool = False) -> Type | str:
        """The instance of a generic type that a name is, or else why the name is no type. One with
        no values is the type of an expression only, so it is no type that a program has `written`."""
        head, arguments = split(name or "")
        generic, word = self.generic.get(head), head.rpartition(".")[2]
        if generic is None:
            return f"'{word}' isn't a generic type" if dict.__contains__(self, head) else f"unknown type '{word}'"
        if len(arguments) != len(generic.generics):
            return (f"'{word}' takes {len(generic.generics)} type argument{'s' * (len(generic.generics) != 1)}, "
                    f"not {len(arguments)}")
        for (parameter, category), each in zip(generic.generics.items(), arguments):
            argument, spelled, inner = self.get(each), self.language.spell(name), self.language.spell(each)
            if argument is None:
                return self.instance(each)
            if argument.void and (written or parameter != generic.valueless):
                return f"'{spelled}' is no type: {inner} has no values"
            if category is not None and category not in argument.categories:
                return f"'{spelled}' is no type: it takes {a(category)}, not {inner}"
        given = dict(zip(generic.generics, arguments))
        if generic.shape is not None:  # an instance of a generic class of the program
            made = self[name] = UserType(name, generic.shape, given, self.language.flat)
            made.described = self.language.spell(name)
            if self.language.operator_categories:
                self.add_protocols(made)
            return made
        made = self[name] = Type(name, generic.categories)
        made.category, made.instance_of, made.native = generic.category, head, generic.native
        if generic.native:
            self.has_native = True
        made.arguments, made.void = given, any(self[each].void for each in arguments)
        made.word = made.described = self.language.spell(name)
        made.reference_counted = generic.counted is not None and self[given[generic.counted]].reference_counted
        return made

    def chain(self, name: str | None) -> list[UserType]:
        """A type, the type it extends, the one that extends, and so on. A type that the chain
        already has ends it, as one that extends itself does."""
        found: list[UserType] = []
        while isinstance(self.get(name), UserType) and self[name] not in found:
            found.append(self[name])
            name = found[-1].extends
        return found

    def inherited(self, name: str) -> list[UserType]:
        """Every type that a type inherits from: the ones it extends, nearest first, and then the
        ones that it or any of those implements."""
        chain = self.chain(name)
        found, wanted = chain[1:], [each for type in chain for each in type.implements]
        for each in wanted:  # which grows: a type that is implemented can implement others
            type = self.get(each)
            if isinstance(type, UserType) and type not in [*chain, *found]:
                found.append(type)
                wanted += type.implements
        return found

    def subtype(self, found: str, wanted: str) -> bool:
        """Whether every value of one type is a value of another: the type inherits from the
        other, or they are instances of one generic type whose type arguments are subtypes."""
        one, other = self.get(found), self.get(wanted)
        if one is not None and other is not None and one.instance_of is not None and (
                one.instance_of == other.instance_of):
            return all(given == expected or self.subtype(given, expected)
                       for given, expected in zip(one.arguments.values(), other.arguments.values()))
        return other in self.inherited(found)

    def add_protocols(self, user: UserType) -> None:
        """Adds categories declared via `@overload(..., category = ...)` to a user type when it
        or a type it inherits from defines a non-private operator taking that type."""
        extra = set()
        for owner in [user, *self.inherited(user.name)]:
            for op_name, category in self.language.operator_categories.items():
                if any(fn["access"] != "private" and [owner.of(p) for p in fn["parameters"]] == [owner.name]
                       for fn in owner.functions.get(op_name, [])):
                    extra.add(category)
        if extra:
            user.categories |= extra

    def virtual(self, name: str) -> list[tuple]:
        """The virtual functions of a type, as its table has them: for each type that the type is,
        the ones it extends first and the ones it implements last, that type with its own virtual
        functions by name."""
        chain = self.chain(name)
        return [(type, [(word, fn) for word in sorted(type.functions)
                        for fn in type.functions[word] if fn.get("virtual")])
                for type in [*reversed(chain), *self.inherited(name)[len(chain) - 1:]]]

    def used(self, name: str, word: str, arity: int | None = None) -> tuple | None:
        """The function that an object of a type runs where a function of this name is called on
        it: the type's own, or that of the nearest type it extends that has one. With its type."""
        return next(((type, fn) for type in self.chain(name) for fn in type.functions.get(word, [])
                     if arity is None or len(fn["parameters"]) == arity), None)

    def get(self, name: str | None, default: Type | None = None) -> Type | None:
        found = dict.get(self, name, default)
        if found is None and name is not None and "<" in name:
            try:
                return self[name]
            except LookupError:
                return default
        return found

    def __contains__(self, name: str | None) -> bool:
        return self.get(name) is not None


class SymbolTable:
    def __init__(self, language: Language, job: dict):
        self.functions: dict[str, list[dict]] = job["functions"]  # each function name used here: its overloads
        self.own: dict | None = job["own"]  # the function this declaration declares, if it declares one
        self.module: str = job["module"]
        self.native: bool = job["native"]  # whether its package can declare what the target supplies
        self.type_names: dict[str, str] = job["type_names"]  # each type name used here: its qualified name
        # Each variable of a module that is named here: its Local, made from its module and its type.
        self.variables = {name: Local(name, found["type"], True, True, found["module"])
                          for name, found in job["variables"].items()}
        self.types = Types(language, job["types"])
        self.scopes: list[dict[tuple[str, int], Local]] = [{}]
        # A type parameter's name is a type: the one this instance is for, or a TypeParameter for all
        # of them, which has the function's name before its own, as a module's type has its module's.
        own = job["own"]
        for (name, category), type in zip(own["generics"], own["types"] or [None] * len(own["generics"])):
            self.type_names[name] = type or f"{own['module']}.{own['name']}.{name}"
            if type is None:
                counted = category is None or category in language.counted
                types = [] if counted else [each for each in language.types.values() if category in each.categories]
                self.types[self.type_names[name]] = TypeParameter(self.type_names[name], category, types, counted)
        # The type this declaration is a member of, if it is one: a generic class with these type parameters.
        self.owner: str | None = job["owner"] and TYPE_NAME.sub(
            lambda found: self.type_names.get(found.group(), found.group()), job["owner"])

    def hidden(self, word: Word, name: str, access: str, package: str, type: str) -> CheckError | None:
        """The error for a use of something that this declaration can't use: what is private is for
        the members of its type, and what isn't exported is for its package."""
        if access == "private" and split(type)[0] != split(self.owner or "")[0]:
            return CheckError(word, "E0115", f"'{name}' is private to '{split(type)[0].rpartition('.')[2]}'")
        if not access and package != self.own["package"]:
            return CheckError(word, "E0115", f"'{name}' isn't exported, so only its package can use it")
        return None

    def member(self, type: Type, word: Word, field: bool, extended: bool, arity: int | None = None) -> tuple:
        """What a name refers to in a type, with the type that declares it: a field, as [type, who
        can use it, uninitialized], or a function. The type itself is searched, then the types it
        extends, nearest first, then the ones that those implement. A function that overrides one
        is that one, which a call finds the object's own function through. With `extended`, the
        search is of the types that the type extends, for the function that has the code. A type's
        own members can use its private ones, and its package the ones that aren't exported."""
        chain = self.types.chain(type.name) or [type]
        searched = chain[1:] if extended else [chain[0], *self.types.inherited(type.name)]
        for each in searched:
            found = (each.fields if field else each.functions).get(word.text)
            if not field and found is not None and arity is not None:
                found = [fn for fn in found if len(fn["parameters"]) == arity] or None
            if found is not None and (field or extended or not found[0].get("overrides")):
                access = found[1] if field else found[0]["access"]
                hidden = self.hidden(word, word.text, access, each.shape["package"], each.name)
                if hidden is not None or (extended and found[0].get("abstract")):
                    raise hidden or CheckError(word, "E0101", f"'{word.text}' has no code in '{each.word}'")
                return each, found[0]
        if not searched:
            raise CheckError(word, "E0101", f"'{type.word}' extends no type that '{word.text}' could be in")
        if not any(word.text in (each.functions if field else each.fields) for each in searched):
            raise CheckError(word, "E0101", f"'{searched[0].word}' has no member '{word.text}'")
        raise CheckError(word, "E0101", f"'{word.text}' is a function of '{type.word}', not a field" if field else
                         f"'{word.text}' is a field of '{type.word}', not a function")

    def open(self) -> None:
        self.scopes.append({})

    def close(self) -> None:
        self.scopes.pop()

    def declare(self, word: Word, type: str, borrowed: bool) -> Local:
        """Declares a variable in the innermost scope, which can't have one of that name already."""
        named = word.text, word.expansion.number
        if named in self.scopes[-1]:
            raise CheckError(word, "E0111", f"'{word.text}' is already declared in this scope")
        self.scopes[-1][named] = Local(word.text, type, borrowed)
        return self.scopes[-1][named]

    def variable(self, word: Word) -> Local:
        for scope in reversed(self.scopes):
            if (word.text, word.expansion.number) in scope:
                return scope[word.text, word.expansion.number]
        if word.text in self.variables:
            return self.variables[word.text]
        a_type = word.text in self.type_names or word.text in self.types
        raise CheckError(word, "E0101", f"'{word.text}' is a type, not a variable" if a_type
                         else f"unknown name '{word.text}'", False)


def children(language: Language, node: list) -> list[tuple]:
    """A node's children, each with the parameter it was written for. Overloads differ only in the
    types of their parameters and in the parts they leave out, and the first overload of the node's
    pattern is the one that the children are for."""
    feature = language.grammar.patterns[node[1]][0]
    return [(feature.parameters[index], child) for index, child in zip(feature.order, node[4])]


def nodes(child: list) -> list:
    return child[1] if child[0] == MANY else [child]


def written(language: Language, node: list, leaf: Callable = lambda child, context: child[2], context=None) -> str:
    """The type that type code writes. The result of each feature of that kind says which type it
    writes, from the types that its own parameters write. `leaf` gives the type of a name: the
    name itself, unless the caller knows better."""
    if node[0] == MANY:  # each of several, as the arguments of a generic type are written
        return ",".join(written(language, each, leaf, context) for each in node[1])
    if node[0] != NODE:
        return leaf(node, context)
    feature = language.grammar.patterns[node[1]][0]
    found = {feature.parameters[index].of: written(language, child, leaf, context)
             for index, child in zip(feature.order, node[4])}
    return found.get(feature.of) or language.flat(
        TYPE_NAME.sub(lambda name: found.get(name.group(), name.group()), feature.of))


def by_itself(language: Language, node: list) -> list | None:
    """The node with a @body, or with a new function, that this node is or wraps: a member of a
    type that is checked by itself."""
    for parameter, child in children(language, node):
        if parameter.has("body") or (parameter.has("declares") and parameter.kind == "Function"):
            return node
    for parameter, child in children(language, node):
        for each in nodes(child):
            found = each[0] == NODE and by_itself(language, each)
            if found:
                return found
    return None


def members(language: Language, node: list, owner: str | None, found: list) -> None:
    """Moves the members that have a @body or declare a function out of a type's declaration, so
    each is checked by itself, and leaves a MEMBER node where each was. `found` gets each one with
    that node, which the parse completes with the member's label and number."""
    parameters = children(language, node)
    declared = (child[2] for parameter, child in parameters
                if parameter.has("declares") and parameter.kind == "TypeName")
    owner = next(declared, owner)
    for position, (parameter, child) in enumerate(parameters):
        if parameter.has("body"):
            continue
        inside = child[1] if child[0] == MANY else node[4]
        for index in range(len(inside)) if child[0] == MANY else [position]:
            each = inside[index]
            member = owner is not None and each[0] == NODE and by_itself(language, each)
            if member:
                inside[index] = [MEMBER, member[1], each[2]]
                found.append((each, inside[index]))
            elif each[0] == NODE:
                members(language, each, owner, found)


def blank(language: Language, annotation: str, names: int = 0) -> dict[str, list]:
    """By kind of code: the tree of a feature that has this annotation, written with nothing in
    the parts of its pattern that repeat, and None for each of the `names` that it declares. Only
    a feature whose pattern has nothing else can be written so."""
    found: dict[str, list] = {}
    for pattern, overloads in enumerate(language.grammar.patterns):
        feature = overloads[0]
        named = [index for index in feature.order if index not in feature.repeats]
        if feature.annotation(annotation) is not None and len(named) == names and all(
                feature.parameters[index].has("declares") for index in named):
            found.setdefault(feature.kind, [NODE, pattern, 0, 0, [
                [MANY, []] if index in feature.repeats else None for index in feature.order]])
    return found


def renumber(node: list, number: Callable[[int], int]) -> list:
    """Maps every token number in a tree through `number`, and gives the tree back."""
    if node[0] == NODE:
        node[2], node[3] = number(node[2]), number(node[3])
    position = 1 if node[0] == LEAF else 2
    for each in node[4] if node[0] == NODE else node[1] if node[0] == MANY else []:
        renumber(each, number)
    if node[0] not in (NODE, MANY):
        node[position] = number(node[position])
    return node


def interface(language: Language, node: list, found: dict, access: str = "") -> dict:
    """A declaration's interface, which is all that other declarations see of it: the function or
    type it declares, the types of its parameters, its result and its fields as written, and the
    token of its name. Nothing in a @body is read. `access` is who can use what the node
    declares: the annotation of the feature around it that says so, or "" for its package."""
    feature = language.grammar.patterns[node[1]][0]
    said = next((name for name in ACCESS if feature.annotation(name) is not None), "")
    if said and access:
        found["errors"].append([node[2], f"a declaration says once who can use it, and '{feature.label}' says it "
                                         f"again"])
    access = said or access
    parameters = children(language, node)
    types = {parameter.of: written(language, child) for parameter, child in parameters if parameter.kind == TYPE}
    if any(parameter.has("body") or parameter.has("declares") for parameter in feature.parameters):
        found.update(label=found["label"] or feature.label,
                     entry=found["entry"] or feature.annotation("entry") is not None)
    found["object"] = found["object"] or any(parameter.has("self") for parameter in feature.parameters)
    # What few declarations are is left out of the others, so that what a build saves of each stays small.
    found.update({name: True for name in ("constructor", "abstract", "overrides") if feature.annotation(name)})
    found.update({name: True for name in ("virtual", "body") if any(each.has(name) for each in feature.parameters)})
    if feature.annotation("native") is not None:  # the target's template names the function's parameters
        found["names"] = []
    for parameter, child in parameters:
        if parameter.has("body"):
            continue
        category = [nodes(each) for other, each in parameters if other.kind == "OfType" and other.of == parameter.of]
        if parameter.has("declares") and parameter.kind == "TypeName" and category:
            found["generics"].append([child[2], category[0][0][2] if category[0] else None, child[1]])
        elif parameter.has("declares") and (parameter.kind in ("Function", "TypeName") or feature.kind == language.top):
            found.update(name=child[2], token=child[1], kind=parameter.kind, access=access, feature=feature.name,
                         result=types.get(parameter.of, parameter.of),
                         categories=[feature.generics.get(parameter.of), *feature.categories],
                         reference_counted=feature.annotation("referenceCounted") is not None,
                         constructed=language.constructed in [each.kind for each in feature.parameters])
            access = "" if parameter.kind == "TypeName" else access  # each member of a type says who can use it
        elif parameter.has("declares") and parameter.kind == "Field":
            uninitialized = not any(each.takes == "value" for each in feature.parameters)
            found["fields"].append([child[2], types.get(parameter.of, parameter.of), access, uninitialized, child[1]])
        elif parameter.has("declares"):
            found["parameters"].append(types.get(parameter.of, parameter.of))
            found.get("names", []).append(child[2])
        elif parameter.has("extends") and types[parameter.of]:
            found["extends"] = types[parameter.of]
        elif parameter.has("implements") and types[parameter.of]:
            found.setdefault("implements", []).append(types[parameter.of])
        for each in nodes(child):
            if each[0] == NODE:
                interface(language, each, found, access)
    if said and feature.kind == language.top and found["name"] is None:
        found["errors"].append([node[2], f"'{feature.label}' is for a declaration with a name, which other code "
                                         f"can use"])
    if feature.annotation("abstract") is not None and found.get("kind") != "TypeName":
        found["errors"].append([node[2], f"'{feature.label}' is for the declaration of a type"])
    return found


def mentioned(language: Language) -> list[list[tuple]]:
    """For each pattern: the children that are the name of a function, a type or a module that the
    pattern uses without declaring it, each as its position, which of those it names, and for a
    module that is @inside another the position of that one. A name that any overload reads as a
    type is looked up as a type. So is a name read as a variable, so that a type's name used as a
    variable gets its own error message."""
    found = []
    for overloads, orders in zip(language.grammar.patterns, language.grammar.orders):
        names = set()
        for feature, (order, _) in zip(overloads, orders):
            inside = {parameter.name: str(parameter.annotation("inside").values[0])
                      for parameter in feature.parameters if parameter.has("inside")}
            places = {feature.parameters[index].name: position for position, index in enumerate(order)
                      if index is not None}
            for name, position in places.items():
                parameter = feature.parameters[order[position]]
                used = not parameter.has("declares") and not parameter.has("memberOf")
                if parameter.kind == "Module" and name not in inside.values():
                    names.add((position, parameter.kind, places.get(inside.get(name), -1)))
                elif used and parameter.kind in ("Function", "TypeName", "Variable"):
                    names.add((position, "TypeName" if parameter.kind == "Variable" else parameter.kind, -1))
        found.append(sorted(names))
    return found


def body_prelude(language: Language, node, names: set[str], patterns: set[int]) -> None:
    """Collects @prelude type names and pattern numbers referenced inside a shorthand's body."""
    if node is None:
        return
    if node[0] == LEAF and node[2] in language.prelude:
        names.add(language.prelude[node[2]])
    elif node[0] == MANY:
        for each in node[1]:
            body_prelude(language, each, names, patterns)
    elif node[0] == NODE:
        patterns.add(node[1])
        for child in node[4]:
            body_prelude(language, child, names, patterns)


def prelude_uses(language: Language) -> list[tuple[str, ...]]:
    """For each feature: the @prelude types it requires. For each pattern: the @prelude types any
    of its overloads or their shorthand bodies may use."""
    known = set(language.prelude.values())
    required, possible, refs = {}, {}, {}
    for feature in language.features:
        direct = {name for each in [feature.result, *(p.kind for p in feature.parameters),
                                    *(p.of for p in feature.parameters if p.of)]
                  if each for name in TYPE_NAME.findall(each) if name in known}
        patterns: set[int] = set()
        if feature.tree is not None:
            body_prelude(language, feature.tree, direct, patterns)
        for step in feature.steps or []:
            for each in step[1:]:
                if isinstance(each, list):
                    body_prelude(language, each, direct, patterns)
        required[feature.name], possible[feature.name], refs[feature.name] = set(direct), set(direct), patterns
    changed = True
    while changed:
        changed = False
        for feature in language.features:
            for pattern in refs[feature.name]:
                overloads = language.grammar.patterns[pattern]
                must = set.intersection(*(required[each.name] for each in overloads))
                may = set().union(*(possible[each.name] for each in overloads))
                if not must <= required[feature.name] or not may <= possible[feature.name]:
                    required[feature.name] |= must
                    possible[feature.name] |= may
                    changed = True
    for feature in language.features:
        feature.prelude = tuple(sorted(required[feature.name]))
    return [tuple(sorted({name for feature in overloads for name in possible[feature.name]}))
            for overloads in language.grammar.patterns]


def mentions(language: Language, node: list, found: dict[str, set], modules: list[list]) -> None:
    """The functions and types a declaration uses without declaring them, and the modules it names,
    with their tokens."""
    if language.pattern_prelude[node[1]]:
        found.setdefault("Prelude", set()).update(language.pattern_prelude[node[1]])
    for position, kind, outer in language.mentioned[node[1]]:
        prefix = "" if outer < 0 else f"{node[4][outer][2]}."
        for each in nodes(node[4][position]):
            if each[0] == LEAF and kind != "Module":
                found[kind].add(each[2])
            elif each[0] == LEAF and [prefix + each[2], each[1]] not in modules:
                modules.append([prefix + each[2], each[1]])
    for child in node[4]:
        for each in nodes(child):
            if each[0] == NODE:
                mentions(language, each, found, modules)
