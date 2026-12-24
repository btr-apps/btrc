"""Type inference: the type of each type parameter of a node, and of each expression.

A parameter expects a type, a type parameter, or a generic type with type parameters in it, like
`Optional<T>`. Checking a type against that gives each type parameter in it the type that stands
in its place.

An expression whose type can't be inferred from the expression itself, like a number, is deferred.
Its type is inferred from the overload it is an argument of, or from that overload's own context.

Where an expression has one type and its parameter expects another, the checker looks for a
@coercion feature that makes the one from the other, as widening makes an `i64` from an `i32`, and
puts the expression inside it. It tries two, one inside the other, where one isn't enough: an
`i32` becomes an `i64?` by widening and then by the feature that makes an optional. Where two
expressions give one type parameter different types, the parameter takes the type that the other
converts to.
"""

from .constants import given
from .lexer import number
from .loader import TYPE_NAME, Language, Type, a, split
from .parser import MANY, PARAMETER
from .reader import Feature, Parameter, qualifiers, qualify_type
from .symbol_table import CheckError, Expansion, SymbolTable, Types, Word
from .type_names import written


class Core:
    """A node of the typed tree: one use of a feature, which is a core feature once the declaration
    is checked. `values` has one entry per parameter: a Core, a list of them, or what a name
    refers to: a variable, a function, or the Word itself. A member that is checked by itself has
    no values where its type is declared, and `use` says which declaration it is."""
    __slots__ = ("feature", "values", "word", "generics", "types", "packs", "type", "pending", "category", "deferred",
                 "loose", "converted", "use", "narrowed", "others", "closure", "checked")

    def __init__(self, feature: Feature, values: list, word: Word):
        self.feature, self.values, self.word = feature, values, word
        self.generics = feature.generics  # its type parameters and those of the function it calls: each one's category
        self.types: dict[str, str] = {}  # the type of each type parameter, once inferred
        self.packs: dict[str, tuple[str, ...]] = {}  # variadic type parameter -> expanded member type parameters
        self.type: str | None = None  # an expression's type, once it has one
        self.pending: str | None = None  # what is known of its type, while a type parameter in it isn't inferred yet
        self.category: str | None = None  # the category that type must be in
        self.deferred: list[tuple] = []  # (what its parameter expects, an expression or a number with no type yet)
        # While an overload is tried: its type parameters that an expression gave a type, which a later
        # expression of a wider type can still change. None once the overload is chosen.
        self.loose: tuple | None = ()
        self.converted: tuple = ()  # (expression, the @coercion features it goes inside, each with its types)
        self.narrowed: frozenset | None = None
        self.others: list[tuple] = []  # the overloads that fit too, for a context that expects the type of one
        self.closure: dict | None = None
        self.checked = False  # whether its index is proven to be in range, or checked: see bounds.py

    def become(self, other: Core) -> None:
        """Replaces this node in place with a lowered node once deferred inference finishes."""
        self.feature, self.values, self.word = other.feature, other.values, other.word
        self.generics, self.types, self.packs, self.type = other.generics, other.types, other.packs, other.type
        self.pending, self.category = other.pending, other.category
        self.deferred, self.converted, self.others, self.closure = (
            other.deferred, other.converted, other.others, other.closure)

    def slot(self, wanted: str | None) -> str | None:
        """The type parameter whose type a parameter expects, if it expects one: the feature's own,
        or the one of the function it calls that the feature's own stands for."""
        inner = self.types.get(wanted) if wanted in self.feature.generics else wanted
        return inner if inner in self.generics and inner not in self.feature.generics else (
            wanted if wanted in self.generics else None)

    def described(self, spell) -> str:
        """Its type for an error message. While that isn't inferred: its category, or else what
        is known of the type."""
        if self.type or ("<" in (self.pending or "") and not self.packs
                         and self.category not in self.feature.language.wraps):
            return spell(self.type or self.pending)
        return a(self.category or "value")

    def resolve(self, wanted: str | None) -> tuple[bool, str | None]:
        """What a parameter expects here: (True, a type), or (False, what is known of it) while a
        type parameter in it has no type yet. A feature's type parameter can be a type parameter
        of the function it calls, which has a type in its turn."""
        for _ in range(2):
            if wanted in self.generics:
                if wanted not in self.types:
                    return False, wanted
                wanted = self.types[wanted]
        if wanted is not None and ("<" in wanted or "!" in wanted):  # a generic or qualified type
            if self.packs:
                wanted = self.expand_packs(wanted)
            if self.types:
                wanted = TYPE_NAME.sub(lambda n: self.types.get(n.group(), n.group()),
                                       TYPE_NAME.sub(lambda n: self.types.get(n.group(), n.group()), wanted))
            return not (self.generics and self.unbound(wanted)), self.feature.language.flat(wanted)
        return True, wanted

    def expand_packs(self, type: str) -> str:
        """Replaces each variadic type parameter inside a generic type with its expanded pack members."""
        forbids, base = qualifiers(type)
        head, args = split(base)
        if not args:
            return type
        expanded = [item for arg in args for item in (
            self.packs[arg] if arg in self.packs else (self.expand_packs(arg),))]
        return qualify_type(forbids, f"{head}<{','.join(expanded)}>")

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

    def compatible(self, core: Core, deferred: list) -> None:
        """An expression with no type yet must be in the category of the type its parameter
        expects, or in the category of a type that a @coercion feature makes that type from.
        Otherwise the type parameter takes a type of the expression's category, if an expression
        gave it the type it has and that type converts to this one: in `flag ? count : null` the
        `null` makes an `i64?` of the two."""
        for wanted, value in deferred:
            (known, type), fine = core.resolve(wanted), True
            if isinstance(value, Core) and value.closure is not None:
                self.closures.check_compatible(self, core, wanted, value)
                continue
            found = value.category if isinstance(value, Core) else None
            if known:
                fine = (found is None or found in self.types[type].categories or self.other(value, type) is not None
                        or self.through(type, found, value.word) is not None)
                name = core.slot(wanted)
                for generic in self.types.generic.values() if not fine and name in (core.loose or ()) else []:
                    wider = f"{generic.name}<{type}>"
                    if found in generic.categories and self.conversion(type, wider, value.word) is not None:
                        raise Wider(name, wider)
            elif type == core.pending:  # a type that a @coercion feature makes from another can hold both
                wraps = [each for each in (core.category, found) if each in self.language.wraps]
                narrower = self.narrower(core.category, found) or (wraps[0] if wraps else None)
                fine, core.category = narrower is not None or found is None, narrower or core.category
            elif found is not None and (cat := self.category(core, type)) is not None:
                fine = (self.narrower(cat, found) is not None
                        or any(split(each.result)[0] == split(type)[0] for each, *_ in value.others)
                        or (cat in self.language.wraps and found in self.language.wraps))
            if not fine:
                expected = self.language.spell(type) if known else a(self.category(core, type) or core.category or type)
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

    def expect(self, core: Core, wanted: str, value: Core, deferred: list, assigned: bool = False,
               retry: list | None = None) -> None:
        """Checks an expression against the type its parameter expects: now if the expression has
        a type, and later if it is deferred. An expression of another type fits if @coercion
        features convert it, which nothing does to one that is `assigned` to. Otherwise the type
        parameter takes this expression's type, if an expression gave it the type it has and that
        type converts to this one."""
        if value.others:
            self.measure(core, wanted, value)
        known, type = core.resolve(wanted)
        if value.pending is not None:
            deferred.append((wanted, value))
            return
        if value.closure and value.closure.get("no_box") and type:
            add, (vf, vb) = qualifiers(type)[0] & self.language.box_effects, qualifiers(value.type)
            if not add <= vf:
                value.type = qualify_type(vf | add, vb)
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
                    if (retry is not None and not assigned and type in core.feature.generics
                            and core.generics.get(type)
                            and sum(1 for p in core.feature.parameters if p.kind == type) > 1):
                        retry.append((wanted, value))
                        return
                    raise
            if not assigned and core.loose is not None:
                core.loose += given
        elif type is not None and type != value.type and not self.own(core, wanted, value):
            conversion = None if assigned else self.other(value, type) or self.conversion(value.type, type, value.word)
            if conversion is not None:
                core.converted += ((value, conversion),)
                return
            name = core.slot(wanted)
            category = core.generics.get(name)
            if (name not in (core.loose or ()) or (category and category not in self.types[value.type].categories)
                    or self.conversion(type, value.type, value.word) is None):
                raise self.mismatch(value.word, type, value.type)
            raise Wider(name, value.type)

    def other(self, value: Core, type: str) -> list | None:
        """How to make an expression of the type its context expects from an overload that wasn't chosen for
        it: that overload, and then @coercion features. A list literal is a `Vector`, and a fixed array where
        one is expected."""
        for feature, order, given in value.others:
            made = Core(feature, [], value.word)
            if self.binds(made, feature.result, type, value.word):
                [found] = self.fit(feature, order, given, value.word, [], made.types)
                if isinstance(found, CheckError):
                    raise found
                return [found]
        for feature, types, known, source in self.makers(type, value.word) if value.others else ():
            if known and (steps := self.other(value, source)) is not None:
                return [*steps, (feature, types)]
        return None

    def makers(self, type: str, word: Word):
        """Each @coercion feature that makes a type, with the types of its type parameters, and what is known
        of the type that it makes it from: see `Core.resolve`."""
        for feature in self.language.implicit:
            made = Core(feature, [None], word)
            if self.binds(made, feature.result, type, word):
                yield feature, made.types, *made.resolve(feature.parameters[0].kind)

    def converts(self, core: Core, wanted: str, type: str, value: Core, subtype_only: bool = False) -> bool:
        """Whether a @coercion feature makes the type that a function's parameter expects from
        this expression's, where a type parameter in the expected type has no type yet: a `T?`
        takes an `i64`, and a `Box<T>` takes an object of a type that inherits from a `Box<i64>`.
        The type parameter then takes its type from the expression."""
        saved = dict(core.types)
        sources = [] if subtype_only else [source for *_, source in self.makers(type, value.word)]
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
        if value.feature not in self.language.narrowed or not self.binds(
                core, wanted, value.values[0].type, value.word):
            return False
        core.converted += ((value, None),)
        return True

    def narrowing(self, value: Core) -> Core | None:
        """An expression inside the @coercion(narrowed) feature that takes its type, if one does."""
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
        """The @coercion features that make an expression of one type from an expression of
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
            words = feature.annotation("coercion").words()
            if first is not None and ("lossless" not in words or self.types[wanted].holds(self.types[found])) and (
                    "subtype" not in words or self.types.subtype(found, wanted)):
                return [*first, (feature, made.types)]
        return None

    def through(self, type: str, category: str, word: Word) -> tuple | None:
        """For an expression that has no type yet, where a type outside its category is expected:
        the @coercion feature that makes that type from one in its category, with the types of
        the feature's type parameters, and that type. None if there is none."""
        return next(((feature, types, source) for feature, types, known, source in self.makers(type, word)
                     if known and category in self.types[source].categories), None)

    def convert(self, core: Core) -> None:
        """Puts each expression that the overload converts inside its @coercion features. One with
        none is a narrowed variable that is read as it is."""
        for value, conversion in core.converted:
            made = value.values[0] if conversion is None else self.steps(value, conversion)
            core.values = [made if each is value else [made if one is value else one for one in each]
                           if isinstance(each, list) else each for each in core.values]
        core.converted = ()

    def steps(self, value: Core, conversion: list) -> Core:
        """An expression after the steps that convert it: see `conversion` and `other`."""
        made = value
        for step in conversion:
            if isinstance(step, Core):
                made = self.commit(step)
            else:
                made = Core(step[0], [made], value.word)
                made.types = step[1]
                made.type = made.resolve(made.feature.result)[1]
        return made

    def bind(self, core: Core, wanted: str | None, type: str, word: Word, top: bool = True) -> None:
        """Checks a type against what a parameter expects. A type parameter in that with no type
        yet takes the type that stands in its place."""
        known, expected = core.resolve(wanted)
        if known and expected is not None and expected != type:
            raise self.mismatch(word, expected, type)
        if known:
            return
        if expected in core.generics:
            category = core.generics[expected]
            non_feat = expected not in core.feature.generics
            bound = self.types.get(type) if (category is not None or non_feat) else None
            if bound is not None and bound.void and non_feat:
                raise CheckError(word, "E0103", f"expected a value, found {self.language.spell(type)}")
            if bound is not None and category is not None and category not in bound.categories:
                raise CheckError(word, "E0103", f"expected {a(category)}, found {self.language.spell(type)}")
            core.types[expected] = type
            return
        exp_q, exp_base = qualifiers(expected)
        got_q, got_base = qualifiers(type)
        if exp_q != got_q and not (top and exp_q <= got_q):
            raise self.mismatch(word, expected, type)
        (head, arguments), (found, types) = split(exp_base), split(got_base)
        if head != found or len(arguments) != len(types):
            if head == found:
                raise CheckError(word, "E0103",
                                 f"expected {len(arguments)} elements, found {self.language.spell(type)}")
            category = self.category(core, expected)
            raise CheckError(word, "E0103", f"expected {a(category)}, found {self.language.spell(type)}") if (
                category) else self.mismatch(word, expected, type)
        child_top = top and head in self.language.flattens
        for each, given in zip(arguments, types):
            self.bind(core, each, given, word, child_top)

    def propagate(self, core: Core) -> None:
        """Infers the deferred types that depend on this overload's type parameters, now that those
        have types. What depends on the overload's own result type stays deferred until the
        overload's context gives that type."""
        if len(core.generics) > len(core.feature.generics):
            for arg in (v for r in (core.values or ()) if isinstance(r, list) for v in r
                        if isinstance(v, Core) and v.feature.default_argument):
                arg.types.update((n, core.resolve(n)[1]) for n in arg.values[0].get("generics", {}) if n in core.types)
        deferred, core.deferred = self.closures.propagate_partial(self, core, core.deferred), []
        for wanted, value in deferred:
            known, type = core.resolve(wanted)
            if known and isinstance(value, Word):
                self.literal(core, value, self.types[type])
            elif known and (value.category is None or value.category in self.types[type].categories
                            or self.other(value, type)):
                self.infer(value, type)
            elif known:  # the expression gets a type that a @coercion feature makes this one from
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
                where, others = (value, []) if isinstance(value, Word) else (value.word, value.others)
                missing = [self.missing_prelude(feature.sig_prelude, where) for feature, *_ in others]
                raise next(filter(None, missing), None) or CheckError(
                    where, "E0104", f"can't infer which {category + ' ' if category else ''}type this is")
        if core.pending is None and len(core.generics) > len(core.feature.generics):
            for name in core.generics:  # a type parameter of the function it calls that nothing gives a type
                if name not in core.types and name not in core.feature.generics:
                    raise CheckError(core.word, "E0104", f"can't infer which type '{name.lstrip('$')}' is: write "
                                                         f"it out in the call")

    def supercategory(self, categories: list[str]) -> str | None:
        """The narrowest category containing all of `categories`, if those categories are pairwise disjoint."""
        types = [*self.types.values(), *self.types.generic.values()]
        if any(sum(c in t.categories for c in categories) > 1 for t in types):
            return None
        cands = [cand for cand in sorted(self.language.categories)
                 if all(self.narrower(c, cand) == c for c in categories)]
        best = None
        for cand in cands:
            best = cand if best is None or self.narrower(cand, best) == cand else best
        return best

    def infer(self, value: Core, type: str) -> None:
        """Gives a deferred expression the type its context expects."""
        if value.closure is not None:
            self.closures.infer(self, value, type)
            return
        if (steps := self.other(value, type)) is not None:
            value.become(self.steps(value, steps))
            return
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
        (head, wanted), (found, had) = split(type), split(value.pending or "")
        if head == found and had and had[-1].isdecimal() and had[-1] != wanted[-1]:  # arrays of different lengths
            return CheckError(value.word, "E0103", given(had[-1], wanted[-1]))
        return CheckError(value.word, "E0103", f"expected {self.language.spell(type)}, found "
                                               f"{value.described(self.language.spell)}")

    def literal(self, core: Core, word: Word, type) -> None:
        """Gives a number the type its context expects. The number must be in the type's range.
        One with a fraction or an exponent needs a floating-point type, which rounds it to the
        nearest value it has; a whole number must be one of those values exactly. The word then
        has the number as every target can write it: in decimal, with a fraction if the type has
        them."""
        if not word.text[0].isdecimal():
            return  # a length that is a type parameter: each instance of the generic function has its number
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
        return self.named(Word(written(self.language, node, self.leaf, expansion, self.length), node[2], expansion))

    def length(self, child: list, expansion: Expansion) -> str:
        """The number of a constant in type code, or the name of a type parameter that stands for a number."""
        return expansion.arguments[child[1]].text if child[0] == PARAMETER else self.qualified_type(child[2], expansion)

    def leaf(self, child: list, expansion: Expansion) -> str:
        """A name in type code: a type, or a generic type. In a shorthand's body it can be the
        type that the program wrote for one of the shorthand's parameters, one of the shorthand's
        type parameters, or a @prelude type."""
        if child[0] == PARAMETER:
            return expansion.arguments[child[1]].text
        qualified = self.qualified_type(child[2], expansion)
        self.check_native(self.types.generic.get(qualified) or dict.get(self.types, qualified),
                          Word(qualified, child[1], expansion), expansion)
        if qualified not in self.types.generic:
            self.named(Word(qualified, child[1], expansion))
        return qualified

    def check_native(self, found: Type | None, word: Word, expansion: Expansion) -> None:
        """Refuses a type that is @native in code that a package without @native wrote."""
        if found and found.native and not (self.table.native or self.table.generated) and expansion.feature is None:
            raise CheckError(word, "E0123", f"only a package that says @native can name '"
                                            f"{found.instance_of or found.name}'")

    def qualified_type(self, name: str, expansion: Expansion) -> str:
        """A type name as resolved here: a shorthand's type parameter, a @prelude type inside a
        shorthand's body, or the module's own visible types."""
        if name in expansion.types:
            return expansion.types[name]
        if expansion.feature is not None and name in self.language.prelude:
            return self.language.prelude[name]
        return self.table.type_names.get(name, self.language.aliases.get(name, name))

    def named(self, word: Word) -> Word:
        """Checks that a word is a type that a program can write, and gives the word back."""
        if "@!" in word.text:
            raise CheckError(word, "E0139", self.types.instance(word.text, True), False)
        found = self.types.get(word.text)
        if found is None and word.text in self.table.variables:
            raise CheckError(word, "E0102", f"'{word.text}' isn't a constant that is set to a whole number, so it "
                                            f"can't be a length", False)
        if found is None or (found.void and found.instance_of is not None):
            raise CheckError(word, "E0102", self.types.instance(word.text, True), False)
        return word

    def missing_prelude(self, needed: tuple[str, ...], word: Word) -> CheckError | None:
        """The error for the first @prelude type that a feature needs and that this package has no prelude for."""
        name = next((each for each in needed if each not in self.types and each not in self.types.generic), None)
        return None if name is None else CheckError(word, "E0133", f"'{name.rpartition('.')[2]}' is needed here, and "
                                                                   f"no prelude of this package declares it")

    def provided_for(self, core: Core, parameter: Parameter):
        """The most recent variable declared in an enclosing shorthand body that fits a @context parameter."""
        for local in reversed(self.provided):
            saved = dict(core.types)
            if self.binds(core, parameter.kind, local.type, core.word):
                return local
            core.types = saved
        raise CheckError(core.word, "E0101", f"no value for '{parameter.name}' here")
