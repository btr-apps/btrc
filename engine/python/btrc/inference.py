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

from . import read_only
from .derived import lacks
from .lexer import number
from .loader import TYPE_NAME, VALUE, Language, a, renamed, split
from .parser import MANY
from .reader import Feature, Parameter, qualifiers, qualify_type
from .symbol_table import CheckError, SymbolTable, Types, UserType, Word
from .type_names import TypeCode, both_ways, unknown
from .type_text import given


class Core:
    """A node of the typed tree: one use of a feature, which is a core feature once the declaration
    is checked. `values` has one entry per parameter: a Core, a list of them, or what a name
    refers to: a variable, a function, or the Word itself. A member that is checked by itself has
    no values where its type is declared, and `use` says which declaration it is."""
    __slots__ = (
        "feature", "values", "word", "generics", "types", "packs", "type", "pending", "category", "deferred",
        "loose", "converted", "widened", "use", "narrowed", "others", "miss", "closure", "checked", "raw", "named",
        "emit")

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
        self.widened = False  # whether a type parameter had to be a wider type than its first expression gave it
        self.narrowed: frozenset | None = None
        self.others, self.miss = (), None  # overloads to retry with an expected type, and any error without it
        self.closure: dict | None = None
        self.checked = False  # whether its index is proven to be in range, or checked: see bounds.py
        self.raw: tuple | None = None  # an argument as it is written, for a @lazy parameter
        self.emit = None  # the target's template for it, once templates.py has chosen that
        self.named = word  # what names the function that it calls: `word` can be the start of its receiver

    def become(self, other: Core) -> None:
        """Replaces this node in place with a lowered node once deferred inference finishes."""
        self.feature, self.values, self.word, self.named = other.feature, other.values, other.word, other.named
        self.generics, self.types, self.packs, self.type = other.generics, other.types, other.packs, other.type
        self.pending, self.category, self.miss, self.emit = other.pending, other.category, other.miss, None
        self.deferred, self.converted, self.others, self.closure, self.checked = (
            other.deferred, other.converted, other.others, other.closure, other.checked)

    def slot(self, wanted: str | None) -> str | None:
        """The type parameter whose type a parameter expects, if it expects one: the feature's own,
        or the one of the function it calls that the feature's own stands for."""
        inner = self.types.get(wanted) if wanted in self.feature.generics else wanted
        return inner if inner in self.generics and inner not in self.feature.generics else (
            wanted if wanted in self.generics else None)

    def described(self, spell) -> str:
        """Its type for an error message. While that isn't inferred: its category, or else what
        is known of the type."""
        known = self.type or "<" in (self.pending or "") and not self.packs and (
            self.category not in self.feature.language.wraps)
        return spell(self.type or self.pending) if known else a(self.category or "value")

    def expand(self, feature: Feature, count: int) -> tuple[str, ...]:
        """Gives the pack of a variadic feature `count` type parameters, and returns their names."""
        names = tuple(f"{feature.variadic}${i}" for i in range(count))
        self.packs = {feature.variadic: names}
        self.generics = {**self.generics, **dict.fromkeys(names, feature.generics[feature.variadic])}
        return names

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
                wanted = renamed(renamed(wanted, self.types), self.types)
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


def wrap_implicit(core: Core, conversion: list[tuple]) -> Core:
    """Wraps `core` in an ordered list of `@coercion` conversion features."""
    made = core
    for feat, types in conversion:
        made = Core(feat, [made], core.word)
        made.types = types
        made.type = made.resolve(feat.result)[1]
        if core.closure is not None and qualifiers(made.type)[1] == qualifiers(core.type)[1]:
            core.closure["given"] = made.type  # the type with fewer restrictions that a function value is given to
    return made


class Inference(TypeCode):
    """The part of the type checker that infers types. types.py has the rest: overload resolution."""
    language: Language
    types: Types
    table: SymbolTable

    def mismatch(self, word: Word, expected: str, found: str) -> CheckError:
        """The error for a type where another is expected. Each is written as a program writes it,
        with its module if the two would read the same without. If a method of the one that was found
        hands over what is expected, the error names it."""
        full, type = self.language.spell(expected) == self.language.spell(found), self.types.get(found)
        ways = [each["name"].rpartition(".")[2] for all in type.functions.values() for each in all
                if each.get("exclusive") == "result" and each["access"] == "public" and not each["parameters"]
                and (type.signature(each)[-1] == expected or self.types.subtype(type.signature(each)[-1], expected))
                ] if isinstance(type, UserType) else []
        return CheckError(word, "E0103", f"expected {self.language.spell(expected, full)}, found {self.language.spell(
            found, full)}{f": its '{ways[0]}()' gives one" if ways else ""}")

    def category(self, core: Core, type: str) -> str | None:
        """The category of a type that isn't inferred yet: its type parameter's, or the one that
        the generic type is in."""
        generic = self.types.generic.get(split(type)[0])
        return core.generics[type] if type in core.generics else generic.category if generic else None

    def wants(self, core: Core, type: str, found=None) -> str:
        """What an error says is expected where a type isn't inferred yet: the category of its type parameter or of a
        type of the language, unless what was `found` is in it too, or else the type itself. It asks nothing of the
        program's own types, since which of them are loaded here isn't the same in every build."""
        own = self.language.generic.get(split(type)[0])
        category = core.generics.get(type) or (own.category if own else "<" not in type and core.category)
        return a(category) if category and not (found and category in found.categories) else self.language.spell(type)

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
                fine = (found is None or found in self.types[type].categories or self.can_be(value, type)
                        or self.through(type, found, value.word) is not None)
                name = core.slot(wanted)
                if not fine and name in (core.loose or ()) and (wider := self.wider(type, found, value.word)):
                    raise Wider(name, wider)
            elif type == core.pending:  # a type that a @coercion feature makes from another can hold both
                wraps = [each for each in (core.category, found) if each in self.language.wraps]
                narrower = self.narrower(core.category, found) or (wraps[0] if wraps else None)
                fine, core.category = narrower is not None or found is None, narrower or core.category
            elif found is not None and (cat := self.category(core, type)) is not None:
                fine = self.narrower(cat, found) is not None or {cat, found} <= self.language.wraps or any(
                    split(each.result)[0] == split(type)[0] for each, *_ in value.others)
            if not fine:
                expected = self.language.spell(type) if known else self.wants(core, type)
                raise CheckError(value.word, "E0103", f"expected {expected}, found "
                                                      f"{value.described(self.language.spell)}")

    def wider(self, type: str, category: str | None, word: Word) -> str | None:
        """The generic type of a category that a type converts to: `i64?` for `i64` and the category of `null`."""
        made = [f"{each.name}<{type}>" for each in self.types.generic.values() if category in each.categories]
        return next((each for each in made if self.conversion(type, each, word) is not None), None)

    def narrower(self, one: str | None, other: str | None) -> str | None:
        """Of two categories, the one whose types are all in the other as well. None if neither is."""
        if None in (one, other) or one == other:
            return one or other
        types = [*self.types.values(), *self.types.generic.values()]
        for inner, outer in ((one, other), (other, one)):
            if (inner not in self.language.counted or outer in self.language.counted) and all(
                    outer in type.categories for type in types if inner in type.categories):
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
        if core.feature.callable == "apply":  # the parameters that a closure writes say what it takes
            self.closures.resolve_eager(self, value)
        # A literal whose items didn't agree needs a fresh fit with the expected type.
        if value.pending is not None and not (known and type and value.miss):
            deferred.append((wanted, value))
            return
        if value.closure and "fn" in value.closure and type:
            add, (vf, vb) = self.closures.judged(self.language, value, qualifiers(type)[0]), qualifiers(value.type)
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
            name = core.slot(wanted) if value.type else None  # only a typed value can widen a parameter
            category = core.generics.get(name)
            if (name not in (core.loose or ()) or (category and category not in self.types[value.type].categories)
                    or self.conversion(type, value.type, value.word) is None):
                raise value.miss or self.mismatch(value.word, type, value.type)
            raise Wider(name, value.type)

    def unresolved(self, called, over, given, error):
        """Items that don't convert to one another may all convert to the expected element type, unless it's a call of
        a name, which says the type by itself. Keep the original diagnostic if no context supplies one."""
        choices = [(f, o, given) for f, o in over if f.repeats and split(f.result)[0] in self.types.generic]
        if called or not choices:
            raise error
        value = Core(choices[0][0], given, error.word)
        value.pending, value.others, value.narrowed, value.miss = value.feature.result, choices, self.narrowed, error
        return value

    def other(self, value: Core, type: str) -> list | None:
        """How to make an expression of the type its context expects from an overload that wasn't chosen for
        it: that overload, and then @coercion features. A list literal is a `Vector`, and a fixed array where
        one is expected. The chosen one fits again if each expression in it converts: `[square]` as `Vector<IShape>`,
        and `(1, "a")` as `(i64, string?)`."""
        for feature, order, given in value.others:
            for result in self.result_types(feature.result):
                made = Core(feature, [], value.word)
                if feature.variadic is not None:  # a tuple as it is written, with as many values as it has
                    made.generics, made.packs = value.generics, value.packs
                if not self.binds(made, result, type, value.word):
                    continue
                [found] = self.fit(feature, order, given, value.word, [], made.types)
                if isinstance(found, Core):
                    if (ways := result != feature.result and self.conversion(found.type, type, value.word)) is not None:
                        return [found, *(ways or ())]
                elif split(feature.result)[0] != split(value.type or value.pending)[0]:
                    raise found
        for made, known, source in self.makers(type, value.word) if value.others else ():
            if known and (steps := self.other(value, source)) is not None:
                return [*steps, (made.feature, made.types)]
        return None

    def rank(self, core: Core) -> tuple:
        """How well an overload fits, where less is better: how many expressions it converts, and how specific it is.
        A member or a declaration for each type yields to one for a category.
        A number with no type yet is converted where a type is expected that no number has."""
        converts = len(core.converted) + sum(
            item.category not in type.categories for name, item in core.deferred
            if isinstance(item, Core) and item.category is not None and (type := self.types.get(core.resolve(name)[1])))
        generics = core.feature.generics.values()
        return core.feature.last, converts or core.widened, core.feature.derived, len(generics), (
            core.feature.kind != VALUE and sum(category is None for category in generics))

    def makers(self, type: str, word: Word):
        """A node of each @coercion feature that makes a type, with the types of its type parameters, and what is
        known of the type that it makes it from: see `Core.resolve`."""
        for feature in self.language.implicit:
            made = Core(feature, [None], word)
            if self.binds(made, feature.result, type, word):
                yield made, *made.resolve(feature.parameters[0].kind)

    def converts(self, core: Core, wanted: str, type: str, value: Core, subtype_only: bool = False) -> bool:
        """Whether a @coercion feature makes the type that a function's parameter expects from
        this expression's, where a type parameter in the expected type has no type yet: a `T?`
        takes an `i64`, and a `Box<T>` takes an object of a type that inherits from a `Box<i64>`.
        The type parameter then takes its type from the expression."""
        saved = dict(core.types)
        pairs = [] if subtype_only else [(source, value.type) for *_, source in self.makers(type, value.word)]
        pairs.extend((wanted, each.name) for each in self.types.inherited(value.type))
        for source, found in pairs:
            if self.binds(core, source, found, value.word) and (
                    steps := self.conversion(value.type, core.resolve(wanted)[1], value.word)) is not None:
                core.converted += ((value, steps),)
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
            if self.binds(made, feature.parameters[0].kind, value.type, value.word):
                made.type = made.resolve(feature.result)[1]
                return made
        return None

    def conversion(self, found: str, wanted: str, word: Word, inner: bool = True) -> list[tuple] | None:
        """The @coercion features that make an expression of one type from an expression of
        another, innermost first, each with the types of its type parameters. None if there are
        none. A feature that makes the type from a third type has one more inside it, which makes
        that third type."""
        for made, known, source in self.makers(wanted, word) if found in self.types and wanted in self.types else ():
            first = []
            if known and source != found:
                first = self.conversion(found, source, word, False) if inner else None
            elif not self.binds(made, made.feature.parameters[0].kind, found, word):
                continue
            words = made.feature.annotation("coercion").words()
            if first is not None and ("lossless" not in words or self.types[wanted].holds(self.types[found])) and (
                    "subtype" not in words or self.types.subtype(found, wanted)):
                return [*first, (made.feature, made.types)]
        return None

    def through(self, type: str, category: str, word: Word) -> tuple | None:
        """For an expression that has no type yet, where a type outside its category is expected:
        the @coercion feature that makes that type from one in its category, with the types of
        the feature's type parameters, and that type. None if there is none."""
        return next(((made.feature, made.types, source) for made, known, source in self.makers(type, word)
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
        if not isinstance(conversion[0], Core):
            return wrap_implicit(value, conversion)
        saved, self.narrowed = self.narrowed, value.narrowed  # it runs where it is written
        try:
            return wrap_implicit(self.commit(conversion[0]), conversion[1:])
        finally:
            self.narrowed = saved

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
                raise CheckError(word, "E0103", f"expected {a(category)}, found {self.language.spell(type)}"
                                 + lacks(self.types, type, category))
            core.types[expected] = type
            return
        exp_q, exp_base = qualifiers(expected)
        got_q, got_base = qualifiers(type)
        if exp_q != got_q and not (top and read_only.allows(self.language, got_q, exp_q)):
            raise self.mismatch(word, expected, type)
        (head, arguments), (found, types) = split(exp_base), split(got_base)
        if head != found or len(arguments) != len(types):
            if head == found:
                raise CheckError(word, "E0103",
                                 f"expected {len(arguments)} elements, found {self.language.spell(type)}")
            wants, found = self.wants(core, expected, self.types.get(type)), self.language.spell(type)
            raise self.mismatch(word, expected, type) if wants == self.language.spell(expected) else CheckError(
                word, "E0103", f"expected {wants}, found {found}")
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
            elif known:
                if through := self.closures.settle(self, value, type):
                    core.converted += ((value, [through]),)
                    self.convert(core)
            elif core.pending is not None and set(core.unbound(type)) <= set(core.unbound(core.pending)):
                core.deferred.append((wanted, value))
            else:
                category = core.generics[core.unbound(type)[0]]
                where, others, miss = (value, (), None) if isinstance(value, Word) else (
                    value.word, value.others, value.miss)
                missing = [self.missing_prelude(feature.sig_prelude, where) for feature, *_ in others]
                raise miss or next(filter(None, missing), None) or CheckError(where, "E0104", f"can't infer which {
                    category + ' ' if category else ''}type this is{both_ways(self.language, value)}")
        if core.pending is None and core.generics.keys() - core.types.keys() - core.feature.generics.keys():
            raise unknown(core)

    def supercategory(self, categories: list[str]) -> str | None:
        """The narrowest category containing all of `categories`, if those categories are pairwise disjoint."""
        types = [*self.types.values(), *self.types.generic.values()]
        if any(sum(c in t.categories for c in categories) > 1 for t in types):
            return None
        best = None
        for cand in sorted(self.language.categories):
            if all(self.narrower(c, cand) == c for c in categories):
                best = self.narrower(cand, best) or best
        return best

    def infer(self, value: Core, type: str) -> None:
        """Gives a deferred expression the type its context expects."""
        if value.closure is not None:
            return self.closures.infer(self, value, type)
        if (steps := self.other(value, type)) is not None:
            return value.become(self.steps(value, steps))
        if value.miss or not self.binds(value, value.feature.result, type, value.word):
            raise value.miss or self.unexpected(value, type)
        value.type, value.pending = type, None
        self.propagate(value)
        if value.feature.body is not None:
            self.lowering.expand_deferred(self, value)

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
        negative = next(parameter for parameter, given in zip(core.feature.parameters, core.values)
                        if given is word or isinstance(given, list) and word in given).has("negative")
        fits = type.lowest is not None and type.lowest <= (-value if negative else value) <= type.highest
        if isinstance(value, float):
            fits = fits and type.mantissa is not None
        elif value and type.mantissa is not None:  # exact if its bits, without the zeros at its end, fit the mantissa
            fits = fits and (value >> ((value & -value).bit_length() - 1)).bit_length() <= type.mantissa
        if not fits:
            raise CheckError(word, "E0105", f"{'-' if negative else ''}{word.text} doesn't fit in {type.described}")
        word.text = word.text.replace("_", "") if isinstance(value, float) else (
            f"{value}.0" if type.mantissa is not None else str(value))

    def setup_variadic(self, core: Core) -> None:
        """Expands a variadic feature's trailing pack into concrete per-slot type parameters."""
        pack = core.feature.variadic
        n = next((len(v[0][1]) if isinstance(v, tuple) and v[0][0] == MANY else len(v)
                  for p, v in zip(core.feature.parameters, core.values) if isinstance(v, (list, tuple))
                  and (pack in (p.kind, p.of) or p.has("binds") and str(p.annotation("binds").values[0]) == pack)), 0)
        core.expand(core.feature, n)

    def provided_for(self, core: Core, parameter: Parameter):
        """The most recent variable declared in an enclosing shorthand body that fits a @context parameter."""
        for local in reversed(self.provided):
            saved = dict(core.types)
            if self.binds(core, parameter.kind, local.type, core.word):
                return local
            core.types = saved
        raise CheckError(core.word, "E0101", f"no value for '{parameter.name}' here")
