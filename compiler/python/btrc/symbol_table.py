"""The symbol table: what each name refers to.

A declaration sees the variables its own code declares, in nested scopes that open and close where
the features say, and the functions and types its module can see, which the build passes in by
name.

Shorthands are hygienic. Every name carries the expansion it came from: number 0 if the program
wrote it, and a new number for each use of a shorthand, which the names in that shorthand's body
get. A variable is found only by a name from the same expansion, so a variable declared in a
shorthand's body and a variable of the program never collide, whatever they are called.
"""

from __future__ import annotations

from collections.abc import Callable

from .loader import TYPE_NAME, Language, Type, a, split
from .reader import Feature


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
        self.properties = shape.get("properties", {})
        self.extends, self.implements = shape["extends"], shape["implements"]
        if arguments is None:
            self.generics = shape["generics"]
            return
        self.arguments = arguments
        self.fields = {field: [self.of(type), *rest] for field, (type, *rest) in shape["fields"].items()}
        self.properties = {name: {**prop, "result": self.of(prop["result"])} for name, prop in self.properties.items()}
        self.extends = self.extends and self.of(self.extends)
        self.implements = [self.of(each) for each in self.implements]

    def accessor(self, prop: dict, setter: bool = False, void_type: str = "") -> dict:
        """A property's getter or setter as a function signature dict."""
        return {"module": prop["module"], "name": prop["name"], "decl": prop["decl"], "n": prop["n"],
                "suffix": "setter" if setter else "", "parameters": [prop["result"]] if setter else [],
                "result": void_type if setter else prop["result"],
                "access": prop["set_access"] if setter else prop["access"], "object": True,
                "generics": prop["generics"], "virtual": prop["set_virtual"] if setter else prop["virtual"],
                "inline": prop.get("inline", False), "overrides": prop["overrides"],
                "abstract": prop["abstract"], "storage": prop["storage"]}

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
        """The virtual functions and property accessors of a type, as its table has them: for each
        type that the type is, the ones it extends first and the ones it implements last."""
        chain = self.chain(name)
        found = []
        for type in [*reversed(chain), *self.inherited(name)[len(chain) - 1:]]:
            items = [(word, fn) for word in sorted(type.functions) for fn in type.functions[word] if fn.get("virtual")]
            for word in sorted(type.properties):
                prop = type.properties[word]
                if prop["virtual"]:
                    items.append((word, type.accessor(prop)))
                if prop["set_virtual"]:
                    items.append((f"{word}.setter", type.accessor(prop, True, self.language.void_type)))
            found.append((type, items))
        return found

    def used(self, name: str, word: str, arity: int | None = None, prop: bool = False) -> tuple | None:
        """The function or property accessor that an object of a type runs: the type's own, or that
        of the nearest type it extends that has one. With its type."""
        if prop or word.endswith(".setter"):
            setter = word.endswith(".setter")
            base = word.removesuffix(".setter") if setter else word
            return next(((type, type.accessor(type.properties[base], setter, self.language.void_type))
                         for type in self.chain(name) if base in type.properties
                         and (not setter or type.properties[base]["setter"])), None)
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

    def member(self, type: Type, word: Word, field: bool, extended: bool, arity: int | None = None,
               prop: bool = False, write: bool = False) -> tuple:
        """What a name refers to in a type, with the type that declares it: a field, a property
        accessor, or a function. The type itself is searched, then the types it extends, nearest
        first, then the ones that those implement."""
        chain = self.types.chain(type.name) or [type]
        searched = chain[1:] if extended else [chain[0], *self.types.inherited(type.name)]
        if prop:
            for each in searched:
                found = each.properties.get(word.text)
                if found is None or (not extended and found["overrides"]):
                    continue
                if write and not found["setter"]:
                    raise CheckError(word, "E0108", f"'{word.text}' has no setter, so it can't be assigned")
                access = found["set_access"] if write else found["access"]
                hidden = self.hidden(word, word.text, access, each.shape["package"], each.name)
                if hidden is not None or (extended and found["abstract"]):
                    raise hidden or CheckError(word, "E0101", f"'{word.text}' has no code in '{each.word}'")
                return each, each.accessor(found, write, self.types.language.void_type)
            raise CheckError(word, "E0101", f"'{type.word}' has no member '{word.text}'", False)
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
        if any(word.text in each.properties for each in searched):
            raise CheckError(word, "E0101", f"'{word.text}' is a property of '{type.word}', not a field" if field
                             else f"'{word.text}' is a property of '{type.word}', not a function", not field)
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
