"""Type inference: the type of each type parameter of a node, and of each expression.

A parameter expects a type, a type parameter, or a generic type with type parameters in it, like
`Optional<T>`. Checking a type against that gives each type parameter in it the type that stands
in its place.

An expression whose type can't be inferred from the expression itself, like a number, is deferred.
Its type is inferred from the overload it is an argument of, or from that overload's own context.

Where an expression has one type and its parameter expects another, the checker looks for an
@implicit feature that makes the one from the other, as widening makes an `i64` from an `i32`, and
puts the expression inside it. It tries two, one inside the other, where one isn't enough: an
`i32` becomes an `i64?` by widening and then by the feature that makes an optional. Where two
expressions give one type parameter different types, the parameter takes the type that the other
converts to.
"""

from __future__ import annotations

from .lexer import number, unescape
from .loader import TYPE_NAME, Language, a, split
from .parser import MANY, PARAMETER
from .reader import Feature, Parameter
from .symbol_table import CheckError, Expansion, SymbolTable, Types, UserType, Word, written


class Core:
    """A node of the typed tree: one use of a feature, which is a core feature once the declaration
    is checked. `values` has one entry per parameter: a Core, a list of them, or what a name
    refers to: a variable, a function, or the Word itself. A member that is checked by itself has
    no values where its type is declared, and `use` says which declaration it is."""
    __slots__ = ("feature", "values", "word", "generics", "types", "type", "pending", "category", "deferred",
                 "loose", "converted", "use", "narrowed")

    def __init__(self, feature: Feature, values: list, word: Word):
        self.feature, self.values, self.word = feature, values, word
        self.generics = feature.generics  # its type parameters and those of the function it calls: each one's category
        self.types: dict[str, str] = {}  # the type of each type parameter, once inferred
        self.type: str | None = None  # an expression's type, once it has one
        self.pending: str | None = None  # what is known of its type, while a type parameter in it isn't inferred yet
        self.category: str | None = None  # the category that type must be in
        self.deferred: list[tuple] = []  # (what its parameter expects, an expression or a number with no type yet)
        # While an overload is tried: its type parameters that an expression gave a type, which a later
        # expression of a wider type can still change. None once the overload is chosen.
        self.loose: tuple | None = ()
        self.converted: tuple = ()  # (expression, the @implicit features it goes inside, each with its types)
        self.narrowed: frozenset | None = None

    def become(self, other: Core) -> None:
        """Replaces this node in place with a lowered node once deferred inference finishes."""
        self.feature, self.values, self.word = other.feature, other.values, other.word
        self.generics, self.types, self.type = other.generics, other.types, other.type
        self.pending, self.category = other.pending, other.category
        self.deferred, self.converted = other.deferred, other.converted

    def slot(self, wanted: str | None) -> str | None:
        """The type parameter whose type a parameter expects, if it expects one: the feature's own,
        or the one of the function it calls that the feature's own stands for."""
        inner = self.types.get(wanted) if wanted in self.feature.generics else wanted
        return inner if inner in self.generics and inner not in self.feature.generics else (
            wanted if wanted in self.generics else None)

    def described(self, spell) -> str:
        """Its type for an error message. While that isn't inferred: its category, or else what
        is known of the type."""
        if self.type or ("<" in (self.pending or "") and self.category not in self.feature.language.wraps):
            return spell(self.type or self.pending)
        return a(self.category or "value")

    def resolve(self, wanted: str | None) -> tuple[bool, str | None]:
        """What a parameter expects here: (True, a type), or (False, what is known of it) while a
        type parameter in it has no type yet. A feature's type parameter can be a type parameter
        of the function it calls, which has a type in its turn."""
        if wanted in self.feature.generics:
            if wanted not in self.types:
                return False, wanted
            wanted = self.types[wanted]
        if wanted in self.generics:
            if wanted not in self.types:
                return False, wanted
            wanted = self.types[wanted]
        elif wanted is not None and "<" in wanted:  # a generic type: each type parameter in it, the same way
            for _ in range(2):
                wanted = TYPE_NAME.sub(lambda name: self.types.get(name.group(), name.group()), wanted)
            return not self.unbound(wanted), self.feature.language.flat(wanted)
        return True, wanted

    def unbound(self, type: str) -> list[str]:
        """The type parameters in a type that have no type yet."""
        return [name for name in TYPE_NAME.findall(type) if name in self.generics and name not in self.types]


class Wider(Exception):
    """While an overload is tried: a type parameter needs a wider type than the first expression
    gave it."""

    def __init__(self, name: str, type: str):
        super().__init__(name)
        self.name, self.type = name, type


class Inference:
    """The part of the type checker that infers types. types.py has the rest: overload resolution."""
    language: Language
    types: Types
    table: SymbolTable

    def mismatch(self, word: Word, expected: str, found: str) -> CheckError:
        """The error for a type where another is expected. Each is written as a program writes it,
        with its module if the two would read the same without."""
        full = self.language.spell(expected) == self.language.spell(found)
        return CheckError(word, "E0103", f"expected {self.language.spell(expected, full)}, found "
                                         f"{self.language.spell(found, full)}")

    def category(self, core: Core, type: str) -> str | None:
        """The category of a type that isn't inferred yet: its type parameter's, or the one that
        the generic type is in."""
        generic = self.types.generic.get(split(type)[0])
        return core.generics[type] if type in core.generics else generic.category if generic else None

    def known(self, core: Core, type: str, word: Word) -> str:
        """A type that another declaration's interface names, which can have that declaration's
        type parameters in it. If there is no such type, that declaration reports it, so the
        error here has no code and isn't printed."""
        # With a type parameter in it, each of its names is checked by itself.
        inside = any(name in core.generics for name in TYPE_NAME.findall(type))
        for name in TYPE_NAME.findall(type) if inside else [type]:
            if name not in core.generics and not (inside and name in self.types.generic) and name not in self.types:
                raise CheckError(word, "", f"unknown type '{type}'")
        return type

    def member(self, core: Core, parameter: Parameter, word: Word):
        """Member lookup: what a name refers to in the type that @memberOf names, which is the type
        of another parameter or a type parameter: a field's type, or a function. An object is read
        as the type that declares the field, which can be one that its own type extends."""
        named = str(parameter.annotation("memberOf").values[0])
        other = next((each for each in core.feature.parameters if each.name == named), None)
        generic = named if other is None else other.kind if other.takes == "value" else other.of
        bound = core.types.get(generic)
        if bound is None:
            raise CheckError(word, "E0104", "can't infer the type that this is a member of")
        # A generic class by its name has the functions that every instance of it has.
        type, field = self.types.get(bound) or self.types.generic.get(split(bound)[0]), parameter.takes == "Field"
        if type is None:
            raise CheckError(word, "E0102", self.types.instance(bound))
        declaring, member = self.table.member(type, word, field, parameter.has("extended"))
        conversion = self.conversion(type.name, declaring.name, word) if field and declaring is not type else None
        if conversion and other is not None and other.takes == "value":
            core.converted += ((core.values[core.feature.parameters.index(other)], conversion),)
            core.types[generic] = declaring.name
        if not field:  # a function of a generic class has the class's type parameters, which the object's type gives
            core.types.update(declaring.arguments)
        if not field and member["object"] != (other is None or other.takes != "TypeName"):
            raise CheckError(word, "E0101", f"'{word.text}' is called on an object, not on '{type.word}' itself"
                             if member["object"] else f"'{word.text}' is called on '{type.word}' itself, not on an "
                                                      f"object")
        return member

    def compatible(self, core: Core, deferred: list) -> None:
        """An expression with no type yet must be in the category of the type its parameter
        expects, or in the category of a type that an @implicit feature makes that type from.
        Otherwise the type parameter takes a type of the expression's category, if an expression
        gave it the type it has and that type converts to this one: in `flag ? count : null` the
        `null` makes an `i64?` of the two."""
        for wanted, value in deferred:
            (known, type), fine = core.resolve(wanted), True
            found = value.category if isinstance(value, Core) else None
            if known:
                fine = (found is None or found in self.types[type].categories
                        or self.through(type, found, value.word) is not None)
                name = core.slot(wanted)
                for generic in self.types.generic.values() if not fine and name in (core.loose or ()) else []:
                    wider = f"{generic.name}<{type}>"
                    if found in generic.categories and self.conversion(type, wider, value.word) is not None:
                        raise Wider(name, wider)
            elif type == core.pending:  # a type that an @implicit feature makes from another can hold both
                wraps = [each for each in (core.category, found) if each in self.language.wraps]
                narrower = self.narrower(core.category, found) or (wraps[0] if wraps else None)
                fine, core.category = narrower is not None or found is None, narrower or core.category
            if not fine:
                expected = self.language.spell(type) if known else a(core.category)
                raise CheckError(value.word, "E0103", f"expected {expected}, found "
                                                      f"{value.described(self.language.spell)}")

    def narrower(self, one: str | None, other: str | None) -> str | None:
        """Of two categories, the one whose types are all in the other as well. None if neither is."""
        if None in (one, other) or one == other:
            return one or other
        types = [*self.types.values(), *self.types.generic.values()]
        for inner, outer in ((one, other), (other, one)):
            if inner in self.language.counted and outer not in self.language.counted:
                continue
            if all(outer in type.categories for type in types if inner in type.categories):
                return inner
        return None

    def operator_member(self, recv_type: UserType, name: str, arity: int, word: Word) -> tuple | None:
        """Looks up a program-declared operator member by name and arity, returning None if absent."""
        try:
            return self.table.member(recv_type, Word(name, word.token, word.expansion), False, False, arity)
        except CheckError as error:
            if error.code == "E0101":
                return None
            raise

    def operator_call(self, pattern: int, first: Feature, given: list, word: Word) -> Core | None:
        """Resolves a program-declared operator overload on the receiver's type (or an abstract
        type parameter carrying the operator's protocol category)."""
        op_name, arity, category, fixed = self.language.pattern_operators[pattern]
        if not given or not isinstance(given[0], Core) or not given[0].type or len(given) - 1 != arity:
            return None
        recv = self.types[given[0].type]
        if recv.abstract and category and category in recv.categories:
            if arity == 1 and (not isinstance(given[1], Core) or given[1].type != recv.name):
                return None
            made = Core(first, list(given), word)
            made.type = fixed or recv.name
            return made
        found = self.operator_member(recv, op_name, arity, word) if isinstance(recv, UserType) else None
        if not found:
            return None
        if first.annotation("assignable") is not None:
            return self.finish_operator(first, [given[0], *given[1:], found[1]], found[0], found[1], given[1:], word)
        return self.finish_operator(self.language.method_call, [given[0], found[1], [], list(given[1:])],
                                    found[0], found[1], given[1:], word)

    def setter_call(self, first: Feature, given: list, word: Word) -> Core:
        """Redirects assignment to an @assignable node whose feature has a @setter."""
        left = given[0]
        setter = self.language.setters[left.feature.name]
        op_name, arity, _ = self.language.setter_operators[setter.name]
        recv, recv_type = left.values[0], self.types[left.values[0].type]
        found = self.operator_member(recv_type, op_name, arity, word) if isinstance(recv_type, UserType) else None
        if not found:
            raise CheckError(word, "E0108", f"'{left.feature.label}' can't be assigned")
        extra = [left.values[index] for index in left.feature.order[1:]] + [given[1]]
        return self.finish_operator(setter, [recv, *extra, found[1]], found[0], found[1], extra, word)

    def finish_operator(self, feature: Feature, values: list, declaring: UserType, fn: dict, args: list,
                        word: Word) -> Core:
        """Type-checks arguments and receiver upcast for a resolved operator or setter call."""
        core, deferred = Core(feature, values, word), []
        core.generics = {**feature.generics, **fn.get("generics", {})}
        core.types.update(declaring.arguments)
        if feature.parameters[0].kind in feature.generics:
            core.types[feature.parameters[0].kind] = declaring.name
        if values[0].type != declaring.name:
            conversion = self.conversion(values[0].type, declaring.name, values[0].word)
            if conversion is not None:
                core.converted += ((values[0], conversion),)
        for each in [*fn["parameters"], fn["result"]]:
            self.known(core, each, word)
        self.bind(core, feature.result, fn["result"], word)
        for wanted, each in zip(fn["parameters"], args):
            self.expect(core, wanted, each, deferred)
        known, result = core.resolve(feature.result)
        core.type, core.pending = (result, None) if known else (None, result)
        core.category = None if known else self.category(core, result)
        self.compatible(core, deferred)
        core.deferred = deferred
        return self.commit(core)

    def expect(self, core: Core, wanted: str, value: Core, deferred: list, assigned: bool = False) -> None:
        """Checks an expression against the type its parameter expects: now if the expression has
        a type, and later if it is deferred. An expression of another type fits if @implicit
        features convert it, which nothing does to one that is `assigned` to. Otherwise the type
        parameter takes this expression's type, if an expression gave it the type it has and that
        type converts to this one."""
        if value.pending is not None:
            deferred.append((wanted, value))
            return
        known, type = core.resolve(wanted)
        if not known and wanted not in core.feature.generics and self.types[value.type].void:
            # What has no value goes only where any expression does: where a feature's own type parameter is expected.
            raise CheckError(value.word, "E0103", f"expected a value, found {self.language.spell(value.type)}")
        if not known:
            given = (type,) if type in core.generics else tuple(core.unbound(type))  # the type parameters in it
            try:
                self.bind(core, wanted, value.type, value.word)
            except CheckError:
                if self.own(core, wanted, value):
                    return
                # A feature's own type parameter takes an expression's type as it is, except subtype inheritance.
                if assigned or not self.converts(core, wanted, type, value,
                                                 not set(given).isdisjoint(core.feature.generics)):
                    raise
            if not assigned and core.loose is not None:
                core.loose += given
        elif type is not None and type != value.type and not self.own(core, wanted, value):
            conversion = None if assigned else self.conversion(value.type, type, value.word)
            if conversion is not None:
                core.converted += ((value, conversion),)
                return
            name = core.slot(wanted)
            category = core.generics.get(name)
            if (name not in (core.loose or ()) or (category and category not in self.types[value.type].categories)
                    or self.conversion(type, value.type, value.word) is None):
                raise self.mismatch(value.word, type, value.type)
            raise Wider(name, value.type)

    def converts(self, core: Core, wanted: str, type: str, value: Core, subtype_only: bool = False) -> bool:
        """Whether an @implicit feature makes the type that a function's parameter expects from
        this expression's, where a type parameter in the expected type has no type yet: a `T?`
        takes an `i64`, and a `Box<T>` takes an object of a type that inherits from a `Box<i64>`.
        The type parameter then takes its type from the expression."""
        saved = dict(core.types)
        sources = [] if subtype_only else [
            made.resolve(feature.parameters[0].kind)[1] for feature in self.language.implicit
            for made in [Core(feature, [None], value.word)]
            if self.binds(made, feature.result, type, value.word)]
        for source, found in [*((each, value.type) for each in sources),
                              *((wanted, each.name) for each in self.types.inherited(value.type))]:
            if self.binds(core, source, found, value.word):
                conversion = self.conversion(value.type, core.resolve(wanted)[1], value.word)
                if conversion is not None:
                    core.converted += ((value, conversion),)
                    return True
            core.types = dict(saved)
        return False

    def binds(self, core: Core, wanted: str | None, type: str, word: Word) -> bool:
        try:
            self.bind(core, wanted, type, word)
        except CheckError:
            return False
        return True

    def own(self, core: Core, wanted: str, value: Core) -> bool:
        """Whether a parameter expects the type that a narrowed variable has itself, as a test of
        it does. The variable is then read as it is."""
        if value.feature not in self.language.narrowed:
            return False
        try:
            self.bind(core, wanted, value.values[0].type, value.word)
        except CheckError:
            return False
        core.converted += ((value, None),)
        return True

    def narrowing(self, value: Core) -> Core | None:
        """An expression inside the @implicit(narrowed) feature that takes its type, if one does."""
        for feature in self.language.narrowed:
            made = Core(feature, [value], value.word)
            try:
                self.bind(made, feature.parameters[0].kind, value.type, value.word)
            except CheckError:
                continue
            made.type = made.resolve(feature.result)[1]
            return made
        return None

    def conversion(self, found: str, wanted: str, word: Word, inner: bool = True) -> list[tuple] | None:
        """The @implicit features that make an expression of one type from an expression of
        another, innermost first, each with the types of its type parameters. None if there are
        none. A feature that makes the type from a third type has one more inside it, which makes
        that third type."""
        for feature in self.language.implicit if found in self.types and wanted in self.types else []:
            made, first = Core(feature, [None], word), []
            try:
                self.bind(made, feature.result, wanted, word)
                known, source = made.resolve(feature.parameters[0].kind)
                if known and source != found:
                    first = self.conversion(found, source, word, False) if inner else None
                else:
                    self.bind(made, feature.parameters[0].kind, found, word)
            except CheckError:
                continue
            words = feature.annotation("implicit").words()
            if first is not None and ("lossless" not in words or self.types[wanted].holds(self.types[found])) and (
                    "subtype" not in words or self.types.subtype(found, wanted)):
                return [*first, (feature, made.types)]
        return None

    def through(self, type: str, category: str, word: Word) -> tuple | None:
        """For an expression that has no type yet, where a type outside its category is expected:
        the @implicit feature that makes that type from one in its category, with the types of
        the feature's type parameters, and that type. None if there is none."""
        for feature in self.language.implicit:
            made = Core(feature, [None], word)
            try:
                self.bind(made, feature.result, type, word)
            except CheckError:
                continue
            known, source = made.resolve(feature.parameters[0].kind)
            if known and category in self.types[source].categories:
                return feature, made.types, source
        return None

    def convert(self, core: Core) -> None:
        """Puts each expression that the overload converts inside its @implicit features. One with
        none is a narrowed variable that is read as it is."""
        for value, conversion in core.converted:
            made = value if conversion is not None else value.values[0]
            for feature, types in conversion or []:
                made = Core(feature, [made], value.word)
                made.types = types
                made.type = made.resolve(feature.result)[1]
            core.values = [made if each is value else [made if one is value else one for one in each]
                           if isinstance(each, list) else each for each in core.values]
        core.converted = ()

    def bind(self, core: Core, wanted: str | None, type: str, word: Word) -> None:
        """Checks a type against what a parameter expects. A type parameter in that with no type
        yet takes the type that stands in its place."""
        known, expected = core.resolve(wanted)
        if known and expected is not None and expected != type:
            raise self.mismatch(word, expected, type)
        if known:
            return
        if expected in core.generics:
            category = core.generics[expected]
            bound = self.types.get(type) if category is not None else None
            if bound is not None and category not in bound.categories:
                raise CheckError(word, "E0103", f"expected {a(category)}, found {self.language.spell(type)}")
            core.types[expected] = type
            return
        (head, arguments), (found, types) = split(expected), split(type)
        if head != found or len(arguments) != len(types):
            category = self.category(core, expected)
            raise CheckError(word, "E0103", f"expected {a(category)}, found {self.language.spell(type)}") if (
                category) else self.mismatch(word, expected, type)
        for each, given in zip(arguments, types):
            self.bind(core, each, given, word)

    def propagate(self, core: Core) -> None:
        """Infers the deferred types that depend on this overload's type parameters, now that those
        have types. What depends on the overload's own result type stays deferred until the
        overload's context gives that type."""
        deferred, core.deferred = core.deferred, []
        for wanted, value in deferred:
            known, type = core.resolve(wanted)
            if known and isinstance(value, Word):
                self.literal(core, value, self.types[type])
            elif known and (value.category is None or value.category in self.types[type].categories):
                self.infer(value, type)
            elif known:  # the expression gets a type that an @implicit feature makes this one from
                found = self.through(type, value.category, value.word)
                if found is None:
                    raise self.unexpected(value, type)
                feature, types, source = found
                self.infer(value, source)
                core.converted += ((value, [(feature, types)]),)
                self.convert(core)
            elif core.pending is not None and set(core.unbound(type)) <= set(core.unbound(core.pending)):
                core.deferred.append((wanted, value))
            else:
                category = core.generics[core.unbound(type)[0]]
                where = value if isinstance(value, Word) else value.word
                raise CheckError(where, "E0104", f"can't infer which {category + ' ' if category else ''}type this is")
        if core.pending is None and len(core.generics) > len(core.feature.generics):
            for name in core.generics:  # a type parameter of the function it calls that nothing gives a type
                if name not in core.types and name not in core.feature.generics:
                    raise CheckError(core.word, "E0104", f"can't infer which type '{name.lstrip('$')}' is: write "
                                                         f"it out in the call")

    def infer(self, value: Core, type: str) -> None:
        """Gives a deferred expression the type its context expects."""
        try:
            self.bind(value, value.feature.result, type, value.word)
        except CheckError:
            raise self.unexpected(value, type) from None
        value.type, value.pending = type, None
        self.propagate(value)
        if value.feature.body is not None:
            self.expand_deferred(value)

    def unexpected(self, value: Core, type: str) -> CheckError:
        """The error for a deferred expression that can't have the type its context expects."""
        return CheckError(value.word, "E0103", f"expected {self.language.spell(type)}, found "
                                               f"{value.described(self.language.spell)}")

    def literal(self, core: Core, word: Word, type) -> None:
        """Gives a number the type its context expects. The number must be in the type's range.
        One with a fraction or an exponent needs a floating-point type, which rounds it to the
        nearest value it has; a whole number must be one of those values exactly. The word then
        has the number as every target can write it: in decimal, with a fraction if the type has
        them."""
        value = number(word.text)
        negative = core.feature.parameters[core.values.index(word)].has("negative")
        fits = type.lowest is not None and type.lowest <= (-value if negative else value) <= type.highest
        if isinstance(value, float):
            fits = fits and type.mantissa is not None
        elif value and type.mantissa is not None:  # exact if its bits, without the zeros at its end, fit the mantissa
            fits = fits and (value >> ((value & -value).bit_length() - 1)).bit_length() <= type.mantissa
        if not fits:
            raise CheckError(word, "E0105", f"{'-' if negative else ''}{word.text} doesn't fit in {type.described}")
        if isinstance(value, int):
            word.text = f"{value}.0" if type.mantissa is not None else str(value)

    def written(self, node: list, expansion: Expansion) -> Word:
        """The type that type code writes, as a word at its first token."""
        return self.named(Word(written(self.language, node, self.leaf, expansion), node[2], expansion))

    def leaf(self, child: list, expansion: Expansion) -> str:
        """A name in type code: a type, or a generic type. In a shorthand's body it can be the
        type that the program wrote for one of the shorthand's parameters, one of the shorthand's
        type parameters, or a @prelude type."""
        if child[0] == PARAMETER:
            return expansion.arguments[child[1]].text
        qualified = self.qualified_type(child[2], expansion)
        found = self.types.generic.get(qualified) or dict.get(self.types, qualified)
        if found is not None and found.native and not self.table.native and expansion.feature is None:
            raise CheckError(Word(qualified, child[1], expansion), "E0123",
                             f"only a package that says @native can name '{qualified}'")
        if qualified not in self.types.generic:
            self.named(Word(qualified, child[1], expansion))
        return qualified

    def qualified_type(self, name: str, expansion: Expansion) -> str:
        """A type name as resolved here: a shorthand's type parameter, a @prelude type inside a
        shorthand's body, or the module's own visible types."""
        if name in expansion.types:
            return expansion.types[name]
        if expansion.feature is not None and name in self.language.prelude:
            return self.language.prelude[name]
        return self.table.type_names.get(name, name)

    def named(self, word: Word) -> Word:
        """Checks that a word is a type that a program can write, and gives the word back."""
        found = self.types.get(word.text)
        if found is None or (found.void and found.instance_of is not None):
            raise CheckError(word, "E0102", self.types.instance(word.text, True), False)
        return word

    def count_of(self, core: Core, parameter: Parameter) -> Word:
        """The number for a @count parameter: how many items repeated, or how many UTF-8 bytes a
        `String` parameter has."""
        other = next(i for i, each in enumerate(core.feature.parameters)
                     if each.name == str(parameter.annotation("count").values[0]))
        value = core.values[other]
        counted = (len(unescape(value.text).encode("utf-8")) if core.feature.parameters[other].takes == "String"
                   else (len(value[0][1]) if value[0][0] == MANY else 1) if isinstance(value, tuple) else len(value))
        return Word(str(counted), core.word.token, core.word.expansion)

    def missing_prelude(self, feature: Feature) -> str | None:
        """The first @prelude type that `feature` needs and that this package has no prelude for."""
        return next((each for each in feature.prelude if each not in self.types and each not in self.types.generic),
                    None)

    def provided_for(self, core: Core, parameter: Parameter):
        """The most recent variable declared in an enclosing shorthand body that fits a @given parameter."""
        for local in reversed(self.provided):
            saved = dict(core.types)
            if self.binds(core, parameter.kind, local.type, core.word):
                return local
            core.types = saved
        raise CheckError(core.word, "E0101", f"no value for '{parameter.name}' here")
