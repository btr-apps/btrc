"""The symbol table: what each name refers to.

A declaration sees the variables its own code declares, in nested scopes that open and close where
the features say, and the functions and types its module can see, which the build passes in by
name.

Shorthands are hygienic. Every name carries the expansion it came from: number 0 if the program
wrote it, and a new number for each use of a shorthand, which the names in that shorthand's body
get. A variable is found only by a name from the same expansion, so a variable declared in a
shorthand's body and a variable of the program never collide, whatever they are called.
"""

from collections.abc import Callable
from copy import copy

from .type_text import no_length, worked_out
from .loader import TYPE_NAME, Language, Type, a, renamed, split
from .derived import lacks, resolve_derived
from .reader import LENGTH, Feature, covers, qualifiers, qualify_type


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
    caller. `emitted` is its name in the target, once the code generator picks one. `immutable` is
    whether no code can assign to it, and `module` the module of a variable that a module declares.
    `asked` is whether a proof has read `const_value`, and `source` the variable whose object a lambda takes in this one
    without keeping it alive."""
    __slots__ = ("text", "type", "borrowed", "emitted", "immutable", "module", "const_value", "boxed", "token",
                 "weak", "by_ref", "static_ok", "asked", "source")

    def __init__(self, text: str, type: str, borrowed: bool, constant: bool = False, module: str | None = None,
                 const_value: int | None = None, token: int = -1, static_ok: bool = True, source: Local | None = None):
        self.text = text
        self.type = type
        self.borrowed = borrowed
        self.emitted = ""
        self.immutable = constant
        self.module = module
        self.const_value = const_value
        self.boxed = False
        self.token = token
        self.weak, self.source = source is not None, source
        self.by_ref = False
        self.static_ok = static_ok
        self.asked = False


def value_parts(t: Type) -> list[str]:
    """Field and variant payload type names embedded directly by value inside `t`."""
    if t.shape is None:
        return []
    skip = t.shape.get("variants") or ()
    parts = ([ft for _, ft in t.layout_fields] if not t.heap and t.layout_fields
             else [ft for fn, (ft, *_) in t.fields.items() if fn not in skip])
    if t.heap:
        return parts
    return parts + [t.of(p) for fns in t.functions.values() for fn in fns if "tag" in fn for p in fn["parameters"]]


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
        self.heap, self.shape = shape["reference_counted"] is True, shape
        self.reference_counted, self.category = bool(shape["reference_counted"]), shape["categories"][0]
        self.fields, self.functions, self.flat = shape["fields"], shape["functions"], flat
        self.align, self.layout_fields = shape.get("align", 0), list(shape.get("layout_fields", ()))
        self.static_fields = dict(shape.get("static_fields", ()))
        self.private_names = frozenset(shape.get("private", ()))
        self.extends, self.implements = shape["extends"], shape["implements"]
        if arguments is None:
            self.generics = shape["generics"]
            return
        self.arguments = arguments
        self.fields = {field: [self.of(type), *rest] for field, (type, *rest) in shape["fields"].items()}
        self.layout_fields = [[fname, self.of(ft)] for fname, ft in shape.get("layout_fields", ())]
        self.static_fields = {n: [self.of(ft), a, c] for n, (ft, a, c) in shape.get("static_fields", {}).items()}
        self.extends = self.extends and self.of(self.extends)
        self.implements = [self.of(each) for each in self.implements]

    def of(self, written: str) -> str:
        """A type that a member of this type names, with this type's type arguments where its type
        parameters are."""
        return self.flat(renamed(written, self.arguments))

    def signature(self, function: dict) -> list[str]:
        """The types of a member function's parameters and of its result, for this type."""
        return [self.of(each) for each in [*function["parameters"], function["result"] or ""]]


class TypeParameter(Type):
    """A type parameter, while its generic function is checked once for every type it can be. It
    is in the categories that all of them are in, its range is the range that all of them share,
    and it is reference counted if any of them can be."""
    abstract = True

    def __init__(self, name: str, categories: set[str], types: list[Type], reference_counted: bool, heap: bool = False):
        numbers = bool(types) and all(type.lowest is not None for type in types)
        floating = numbers and all(type.mantissa is not None for type in types)
        shared = frozenset.intersection(*(type.categories for type in types)) if types else frozenset()
        super().__init__(name, shared | frozenset(categories), max(type.lowest for type in types) if numbers else None,
                         min(type.highest for type in types) if numbers else None,
                         min(type.mantissa for type in types) if floating else None)
        self.word, self.reference_counted, self.heap = name.rpartition(".")[2], reference_counted, heap
        self.described = f"every type {self.word} can be"


class Types(dict):
    """The types a declaration can name, by name: the language's, and those of the program that
    the declaration can reach. An instance of a generic type, as `Optional<i64>` is of
    `Optional<T>`, is made when it is first asked for. LookupError says why a name is no type."""

    def __init__(self, language: Language, shapes: dict):
        super().__init__(language.types)
        self.language, self.generic, self.starting = language, dict(language.generic), False
        self.has_native = any(type.native for type in language.types.values())
        self.deriving: set[str] = set()  # the types whose categories are being worked out
        for name, shape in shapes.items():
            made = (self.generic if shape["generics"] else self)[name] = UserType(name, shape)
            made.categories |= language.prelude_is.get(name, set())
        users = [found for found in self.values() if isinstance(found, UserType)]
        for found in users:
            if found.shape["reference_counted"] is None:
                found.reference_counted = self.resolve_rc(found.name, set())
        for found in users:
            resolve_derived(self, found, value_parts)

    def resolve_rc(self, name: str, visiting: set[str]) -> bool:
        """Whether `name` is reference counted, resolving field-driven value types transitively."""
        if name in visiting or (found := self.get(name)) is None:
            return False
        visiting.add(name)
        if not isinstance(found, UserType) or found.shape["reference_counted"] is not None:
            return found.reference_counted
        skip = found.shape.get("variants") or ()
        nested = ([ft for _, ft in found.layout_fields] if found.layout_fields
                  else [ft for fname, (ft, *_) in found.fields.items() if fname not in skip])
        nested += [found.of(p) for fns in found.functions.values() for fn in fns
                   if "tag" in fn for p in fn["parameters"]]
        return any(self.resolve_rc(each, visiting) for each in nested)

    def __missing__(self, name: str | None) -> Type:
        found = self.instance(name)
        if isinstance(found, str):
            raise LookupError(found)
        return found

    def instance(self, name: str | None, written: bool = False) -> Type | str:
        """The instance of a generic type that a name is, or else why the name is no type. One with
        no values is the type of an expression only, so it is no type that a program has `written`."""
        if name and name.startswith("@") and "!" in name:
            forbids, base = qualifiers(name)
            if not forbids:
                return f"effect qualifier on '{self.language.spell(base)}' must restrict an effect"
            inner = self.get(base)
            if inner is None:
                return self.instance(base, written)
            cat, limits = self.language.closure_category, self.language.restrictions
            if forbids & limits and not (forbids <= limits and self.writers(base)):
                return (f"'{self.language.spell(name)}' is no type: {inner.described} has no method that "
                        f"{' or '.join(sorted(forbids & limits))}")
            if isinstance(inner, UserType) and forbids <= limits:
                made = self[name] = copy(inner)
                made.name = name
            elif cat and cat not in inner.categories:
                return f"'{self.language.spell(name)}' is no type: effect qualifiers only go on {a(cat)}"
            else:
                made = self[name] = Type(name, inner.categories)
            made.category, made.instance_of, made.native = inner.category, inner.instance_of, inner.native
            made.arguments, made.void = inner.arguments, inner.void
            made.reference_counted, made.heap = inner.reference_counted, inner.heap
            made.forbids, made.base_type = forbids, inner.base_type or inner.name
            made.word = made.described = self.language.spell(name)
            return made
        if name and (name[0].isdecimal() or name[0] in "-@"):  # a length, which is a type argument too
            unknown = next((n for n in TYPE_NAME.findall(name) if not n[0].isdecimal() and n not in self), name)
            return no_length(unknown, self.language.spell(unknown)) or self.setdefault(
                name, Type(name, frozenset({LENGTH})))
        head, arguments = split(name or "")
        generic, word = self.generic.get(head), head.rpartition(".")[2]
        if generic is None:
            return f"'{word}' isn't a generic type" if dict.__contains__(self, head) else f"unknown type '{word}'"
        fixed = max(len(generic.generics) - (1 if generic.variadic is not None else 0), generic.min_args)
        if len(arguments) < fixed or (generic.variadic is None and len(arguments) != fixed):
            need = f"at least {fixed}" if generic.variadic is not None else str(fixed)
            return f"'{word}' takes {need} type argument{'s' * (fixed != 1)}, not {len(arguments)}"
        split_at = len(generic.generics) - (1 if generic.variadic is not None else 0)
        params = list(generic.generics.items())
        for index, each in enumerate(arguments):
            parameter, category = params[min(index, split_at)]
            argument, spelled, inner = self.get(each), self.language.spell(name), self.language.spell(each)
            if category == LENGTH and (argument is None or LENGTH not in argument.categories):
                return no_length(each, inner) or self.instance(each)
            if argument is None:
                return self.instance(each)
            if category is not None and category not in argument.categories:
                resolve_derived(self, argument, value_parts)
            if (argument.void and (argument.instance_of is not None or parameter != generic.allows_void)
                    and (written or parameter != generic.valueless)):
                return f"'{spelled}' is no type: {inner} has no values"
            if (category is not None and category not in argument.categories) or (
                    LENGTH in argument.categories and category != LENGTH):
                category = category or "type"
                return (f"'{spelled}' is no type: it takes {a(category)}, not {inner}"
                        + self.lacks(each, category))
        given = dict(zip(generic.generics, arguments[:split_at]))
        if generic.variadic is not None:
            given[generic.variadic] = tuple(arguments[split_at:])
        if generic.shape is not None:  # an instance of a generic class of the program
            made = self[name] = UserType(name, generic.shape, given, self.language.flat)
            made.described = self.language.spell(name)
            if made.shape["reference_counted"] is None:
                made.reference_counted = self.resolve_rc(name, set())
            resolve_derived(self, made, value_parts)
            return made
        made = self[name] = Type(name, generic.categories)
        made.category, made.instance_of, made.native = generic.category, head, generic.native
        made.components = generic.components
        if generic.native:
            self.has_native = True
        made.arguments = given
        made.void = any(self[each].void for index, each in enumerate(arguments)
                        if params[min(index, split_at)][0] != generic.allows_void)
        made.word = made.described = self.language.spell(name)
        made.heap = generic.heap
        made.reference_counted = generic.heap or any(
            any(self.resolve_rc(e, set()) for e in (given[p] if isinstance(given[p], tuple) else (given[p],)))
            for p in generic.counted)
        if generic.derives:
            resolve_derived(self, made, value_parts)
        return made

    def lacks(self, name: str, category: str | None) -> str:
        return lacks(self, name, category, value_parts)

    def chain(self, name: str | None) -> list[UserType]:
        """A type, the type it extends, the one that extends, and so on. A type that the chain
        already has ends it, as one that extends itself does. A read-only type is the type itself here."""
        found: list[UserType] = []
        name = name and qualifiers(name)[1]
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
        if one is not None and other is not None and (one.base_type or one.name) == (other.base_type or other.name):
            return one.forbids != other.forbids and self.allows(one.forbids, other.forbids)
        if one is not None and other is not None and one.instance_of is not None and (
                one.instance_of == other.instance_of):
            if one.instance_of in self.generic and self.generic[one.instance_of].variadic is not None:
                return False
            return all(given == expected or self.subtype(given, expected)
                       for given, expected in zip(one.arguments.values(), other.arguments.values()))
        return other in self.inherited(found) and not (qualifiers(found)[0] and self.writers(wanted))

    def allows(self, given: frozenset[str], wanted: frozenset[str]) -> bool:
        """Whether a value whose type has some restrictions can go where a type with others is expected. A function
        value promises its own, so it needs all that are wanted. A read-only one refuses something, and keeps to that."""
        limits = self.language.restrictions
        return covers(given, wanted - limits) and given & limits <= wanted

    def writers(self, name: str) -> bool:
        """Whether a type has methods with an effect that a read-only one refuses, as @writes on those that write."""
        found = self.get(name) or self.generic.get(split(name)[0])
        return isinstance(found, UserType) and not found.forbids and any(
            not self.language.restrictions.isdisjoint(each.get("effects", ()))
            for functions in found.functions.values() for each in functions)

    def read_only(self, name: str) -> str:
        """The read-only type of a type that has such methods, also inside an optional. Any other type is as it is."""
        head, arguments = split(name)
        if self.writers(name):
            return qualify_type(self.language.restrictions, name)
        generic = self.generic.get(head)
        return name if generic is None or generic.shape or generic.heap else self.language.flat(
            f"{head}<{','.join(map(self.read_only, arguments))}>")

    def from_fields(self, constructor: dict) -> dict:
        """A constructor that takes a value for each field, which is read-only where the field is `const`. Where a
        private field is hidden, nothing can call it."""
        name = split(constructor["result"])[0]
        shape = (self.generic.get(name) or self[name]).shape
        return {**constructor, "parameters": [
            self.read_only(type) if field in shape.get("consts", ()) else type
            for field, type in zip(shape["fields"], constructor["parameters"], strict=True)]} if len(
                shape["fields"]) == len(constructor["parameters"]) else constructor

    def add_protocols(self, user: UserType) -> None:
        """Adds categories declared via `@overload(..., category = ...)` to a user type when it
        or a type it inherits from defines a non-private instance operator taking that type."""
        extra = set()
        for owner in [user, *self.inherited(user.name)]:
            for op_name, category in self.language.operator_categories.items():
                if any(fn["object"] and fn["access"] != "private" and not fn.get("derived")
                       and len(fn["generics"]) == len(owner.shape["generics"])
                       and [qualifiers(owner.of(p))[1] for p in fn["parameters"]] == [qualifiers(owner.name)[1]]
                       for fn in owner.functions.get(op_name, [])):
                    extra.add(category)
        if extra:
            user.categories |= extra

    def virtual(self, name: str) -> list[tuple]:
        """The virtual functions of a type, as its table has them: for each type that the type is,
        the ones it extends first and the ones it implements last."""
        chain = self.chain(name)
        return [(type, [(word, fn) for word in sorted(type.functions) for fn in type.functions[word]
                        if fn.get("virtual")])
                for type in [*reversed(chain), *self.inherited(name)[len(chain) - 1:]]]

    def used(self, name: str, word: str, arity: int | None = None, accessor: str = "") -> tuple | None:
        """The function that an object of a type runs: the type's own, or that of the nearest type
        it extends that has one. With its type."""
        return next(((type, fn) for type in self.chain(name) for fn in type.functions.get(word, [])
                     if fn.get("accessor", "") == accessor and (arity is None or len(fn["parameters"]) == arity)), None)

    def get(self, name: str | None, default: Type | None = None) -> Type | None:
        found = dict.get(self, name, default)
        if found is None and name is not None and ("<" in name or "!" in name or name.isdecimal() or name[:1] == "@"):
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
        self.generated: bool = bool(job.get("generated"))  # compiler-generated binding module
        self.type_names: dict[str, str] = job["type_names"]  # each type name used here: its qualified name
        # Each annotation of a program that is named here: its qualified name, and what its rule forbids if it is one.
        self.annotations: dict[str, list] = job.get("annotations", {})
        # Each variable of a module that is named here: its Local, made from its module and its type.
        self.variables = {
            name: Local(name, found["type"], True, True, found["module"], found.get("const_value"),
                        static_ok=found.get("static_ok", True))
            for name, found in job["variables"].items()}
        self.types = Types(language, job["types"])
        for each in self.variables.values():
            each.type = self.types.read_only(each.type)
        for name, found in self.functions.items():
            self.functions[name] = [self.types.from_fields(each) if each.get("memberwise") else each for each in found]
        self.scopes: list[dict[tuple[str, int], Local]] = [{}]
        self.has_rc = False
        # A type parameter's name is a type: the one this instance is for, or a TypeParameter for all
        # of them, which has the function's name before its own, as a module's type has its module's.
        own = job["own"]
        cons: dict[str, list[str]] = {}
        for cname, ccat in own.get("constraints", ()):
            cons.setdefault(cname, []).append(ccat)
        for (name, category), type in zip(own["generics"], own["types"] or [None] * len(own["generics"])):
            self.type_names[name] = type or f"{own['module']}.{own['name']}.{name}"
            if type is None:
                cats = ({category} - {None}) | set(cons.get(name, ()))
                cats |= {language.operator_categories[op] for op, (key, *_) in language.keys.items() if key in cats}
                counted = not cats or all(c in language.counted for c in cats)
                concrete = [c for c in cats if c not in language.counted]
                types = ([] if counted else [each for each in language.types.values()
                                             if all(c in each.categories for c in concrete)])
                heap = any(c in language.heap_categories for c in cats)
                self.types[self.type_names[name]] = TypeParameter(self.type_names[name], cats, types, counted, heap)
        # The type this declaration is a member of, if it is one: a generic class with these type parameters.
        self.owner: str | None = job["owner"] and renamed(job["owner"], self.type_names)
        self.types.starting = split(self.owner)[0] if own.get("constructor") else ""  # whose fixed fields it assigns

    def asked(self) -> dict:
        """The values of constants that the proofs of this declaration have read, for the result of its check."""
        found = {name: each.const_value for name, each in self.variables.items() if each.asked}
        return {"values": found} if found else {}

    def check_feature_access(self, feature, word: Word) -> None:
        """Rejects `@native` in non-native packages, but not in the body of a feature that they use, and
        `@extern` in non-generated modules (`E0123`)."""
        if feature.annotation("native") is not None and not self.native and word.expansion.feature is None:
            what = "declare a function with" if "Function" in feature.declares else "use"
            raise CheckError(word, "E0123", f"only a package with `native = true` can {what} '{feature.label}'")
        if feature.annotation("extern") is not None and not self.generated:
            raise CheckError(word, "E0123", f"only compiler-generated bindings can use '{feature.label}'")

    def hidden(self, word: Word, name: str, access: str, package: str, type: str) -> CheckError | None:
        """The error for a use of something that this declaration can't use: what is private is for its type and
        that type's members, and what isn't exported is for its package, and for the bodies of the language."""
        if access == "private" and split(type)[0] != split(self.owner or f"{self.module}.{self.own['name']}")[0]:
            return CheckError(word, "E0115", f"'{name}' is private to '{split(type)[0].rpartition('.')[2]}'")
        if not access and package != self.own["package"] and not (
                word and word.expansion and word.expansion.feature):
            return CheckError(word, "E0115", f"'{name}' isn't exported, so only its package can use it")
        return None

    def member(self, type: Type, word: Word, field: bool, extended: bool, arity: int | None = None,
               accessor: str = "") -> tuple:
        """What a name refers to in a type, with the type that declares it: a field or a function
        (regular method, operator, or @accessor getter/setter). The type itself is searched, then
        the types it extends, nearest first, then the ones that those implement."""
        chain = self.types.chain(type.name) or [type]
        searched = chain[1:] if extended else [chain[0], *self.types.inherited(type.name)]
        for each in searched:
            if accessor and word.text in each.fields:  # it answers for a property, and is read itself
                break
            found = ((each.fields.get(word.text) or each.static_fields.get(word.text)) if field
                     else each.functions.get(word.text))
            if not field and found is not None:
                found = [fn for fn in found if fn.get("accessor", "") == accessor
                         and (arity is None or len(fn["parameters"]) == arity)] or None
            if found is not None and (field or extended or not found[0].get("overrides")):
                access = found[1] if field else found[0]["access"]
                hidden = self.hidden(word, word.text, access, each.shape["package"], each.name)
                if hidden is not None or (extended and found[0].get("abstract")):
                    raise hidden or CheckError(word, "E0101", f"'{word.text}' has no code in '{each.word}'")
                return each, self.allowed(type, each, word, found if field else found[0])
        if not searched:
            raise CheckError(word, "E0101", f"'{type.word}' extends no type that '{word.text}' could be in")
        if not accessor and any(any(fn.get("accessor") for fn in each.functions.get(word.text, []))
                                for each in searched):
            raise CheckError(word, "E0101", f"'{word.text}' is a property of '{type.word}', not a field" if field
                             else f"'{word.text}' is a property of '{type.word}', not a function", not field)
        if priv := next((each for each in searched if word.text in each.private_names), None):
            raise CheckError(word, "E0115", f"'{word.text}' is private to '{priv.word}'")
        if accessor == "set" and any(any(fn.get("accessor") == "get" for fn in each.functions.get(word.text, []))
                                     for each in searched):
            raise CheckError(word, "E0108", f"'{word.text}' has no setter, so it can't be assigned")
        if accessor:
            raise CheckError(word, "E0101", f"'{type.word}' has no member '{word.text}'", False)
        if not any(word.text in (each.functions if field else each.fields) for each in searched):
            raise CheckError(word, "E0101", f"'{searched[0].word}' has no member '{word.text}'", not type.components)
        raise CheckError(word, "E0101", f"'{word.text}' is a function of '{type.word}', not a field" if field else
                         f"'{word.text}' is a field of '{type.word}', not a function")

    def allowed(self, type: Type, declaring: UserType, word: Word, found: list | dict) -> str | dict:
        """A field's type or a function, as code can use it on a value of a type. On a read-only one, a function that
        writes is an error, and what the others and the fields give is read-only too, except what the caller has alone,
        such as a copy. So is a `const` field."""
        limits = self.types.language.restrictions
        if isinstance(found, list):
            kept = type.forbids or word.text in declaring.shape.get("consts", ()) or (
                word.text in declaring.static_fields and found[2])
            return self.types.read_only(found[0]) if kept and limits else found[0]
        if not type.forbids & limits:
            return found
        for effect in limits.intersection(found.get("effects", ())):
            raise CheckError(word, "E0108", f"'{word.text}' {effect}, and a '{type.word}' refuses that")
        given = found.get("exclusive") != "result" and found["result"] and declaring.of(found["result"])
        kept = given and self.types.read_only(given)
        return found if kept == given else {**found, "result": kept}

    def component(self, core, type: Type, word: Word) -> str:
        """Resolves a `@components` swizzle field on a vector type, filling unwritten lane numbers."""
        num_idxs = [i for i, p in enumerate(core.feature.parameters) if p.has("components")]
        if not type.components or len(word.text) != len(num_idxs):
            raise CheckError(word, "E0101", f"'{type.word}' has no component '{word.text}'", False)
        alpha = next((a for a in core.feature.components
                      if all(ch in a and a.index(ch) < type.components for ch in word.text)), None)
        if alpha is None:
            raise CheckError(word, "E0101", f"'{type.word}' has no component '{word.text}'")
        canonical = core.feature.components[0]
        lanes = [alpha.index(ch) for ch in word.text]
        for idx, lane in zip(num_idxs, lanes):
            core.values[idx] = Word(str(lane), word.token, word.expansion)
        field_idx = next(i for i, p in enumerate(core.feature.parameters) if p.takes == "Field")
        core.values[field_idx] = Word("".join(canonical[lane] for lane in lanes), word.token, word.expansion)
        return next(iter(type.arguments.values()))

    def open(self) -> None:
        self.scopes.append({})

    def close(self) -> None:
        self.scopes.pop()

    def declare(self, word: Word, type: str, borrowed: bool) -> Local:
        """Declares a variable in the innermost scope, which can't have one of that name already."""
        named = word.text, word.expansion.number
        if named in self.scopes[-1]:
            raise CheckError(word, "E0111", f"'{word.text}' is already declared in this scope")
        tok = word.token if word.expansion.feature is None else -1
        if not borrowed and self.types[type].reference_counted:
            self.has_rc = True
        self.scopes[-1][named] = Local(word.text, type, borrowed, token=tok)
        return self.scopes[-1][named]

    def variable(self, word: Word) -> Local:
        for scope in reversed(self.scopes):
            if (word.text, word.expansion.number) in scope:
                return scope[word.text, word.expansion.number]
        if word.text in self.variables:
            return self.variables[word.text]
        a_type = word.text in self.type_names or word.text in self.types or word.text in self.types.language.aliases
        raise CheckError(word, "E0101", f"'{word.text}' is a type, not a variable" if a_type
                         else f"unknown name '{word.text}'", False)


def full(visible: dict, written: str, generic: dict | None = None) -> str:
    """A type as a module writes it, with every name in it qualified, and each of `generic` in its
    other spelling."""
    if generic and written in generic:
        return generic[written]
    if written in visible:
        _, module, length = visible[written]
        return f"{module}.{written}" if length is None else str(length)
    if written is None or ("<" not in written and "!" not in written):
        return written
    return worked_out(TYPE_NAME.sub(lambda name: full(visible, name.group(), generic), written))


def qualified(module: str, visible: dict, signature: dict, named: bool = False) -> dict:
    """A function's signature with every type name qualified. Its type parameters are written
    `$T`, which can't be the name of a type in a program."""
    generic = {name: f"${name}" for name, _ in signature["generics"]}
    out = {**signature, "module": module, "result": full(visible, signature["result"], generic),
           "parameters": [full(visible, each, generic) for each in signature["parameters"]],
           "generics": {generic[name]: category for name, category in signature["generics"]}}
    if "constraints" in signature:
        out["constraints"] = [[generic.get(n, f"${n}"), cat] for n, cat in signature["constraints"]]
    if not named:
        out.pop("labels", None)
    return out


def usable(table: dict, path: str, other: str, declared: dict) -> bool:
    """Whether a module can use what another module declares: every package can use it, or the two
    modules are in one package."""
    return declared["access"] == "public" or table["owner"][other] == table["owner"][path]


def named(types: list) -> set[str]:
    """Every type that some types name: each one's own name, and those of its type arguments."""
    return {name for each in types if each for name in TYPE_NAME.findall(each)}


def members(shape: dict) -> set[str]:
    """The types that a type's members name, and the types that it inherits from."""
    found = [shape["extends"], *shape["implements"], *(field[0] for field in shape["fields"].values()),
             *shape.get("private_rc", ()), *(ft for _, ft in shape.get("layout_fields", ())),
             *(ft for ft, *_ in shape.get("static_fields", {}).values())]
    for overloads in [shape["constructors"], *shape["functions"].values()]:
        for each in overloads:
            found += [*each["parameters"], each["result"]]
    return named(found)


def merge_generics(base: dict, function: dict, types: dict) -> dict:
    """Merges function type parameters and `@when` constraints without weakening narrower bounds."""
    out = {**base, **function.get("generics", {})}
    for gk, gc in function.get("constraints", ()):
        cur = out.get(gk)
        if cur is None:
            out[gk] = gc
        elif gc is not None:
            gc_set = {t for t in types.values() if gc in t.categories}
            if gc_set and gc_set <= {t for t in types.values() if cur in t.categories}:
                out[gk] = gc
    return out


def shadows_callee(checker, callee: Word) -> bool:
    """Whether a callable local/parameter in scope shadows a top-level function with the same name."""
    cat = checker.language.closure_category
    if not cat:
        return False
    loc = next((s[(callee.text, callee.expansion.number)]
                for s in reversed(checker.table.scopes) if (callee.text, callee.expansion.number) in s), None)
    if loc is None:
        return False
    lt = checker.types[loc.type]
    return cat in lt.categories or (lt.instance_of in checker.language.flattens
                                    and any(cat in checker.types[a].categories
                                            for a in lt.arguments.values() if isinstance(a, str)))
