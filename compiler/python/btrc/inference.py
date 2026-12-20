"""Type inference: the type of each type parameter of a node, and of each expression.

An expression whose type can't be inferred from the expression itself, like a number, is deferred.
Its type is inferred from the overload it is an argument of, or from that overload's own context.

Where an expression has one type and its parameter expects another, the checker looks for an
@implicit feature that makes the one from the other, as widening makes an `i64` from an `i32`, and
puts the expression inside it. Where two expressions give one type parameter different types, the
parameter takes the type that the other converts to.
"""

from __future__ import annotations

from .lexer import number
from .loader import Language, a
from .reader import Feature
from .symbol_table import CheckError, Word


class Core:
    """A node of the typed tree: one use of a feature, which is a core feature once the declaration
    is checked. `values` has one entry per parameter: a Core, a list of them, or what a name
    refers to: a variable, a function, or the Word itself."""
    __slots__ = ("feature", "values", "word", "generics", "types", "type", "pending", "category", "deferred",
                 "loose", "converted")

    def __init__(self, feature: Feature, values: list, word: Word):
        self.feature, self.values, self.word = feature, values, word
        self.generics = feature.generics  # its type parameters and those of the function it calls: each one's category
        self.types: dict[str, str] = {}  # the type of each type parameter, once inferred
        self.type: str | None = None  # an expression's type, once it has one
        self.pending: str | None = None  # the type parameter that its type is, while that isn't inferred yet
        self.category: str | None = None  # the category that type must be in
        self.deferred: list[tuple] = []  # (type parameter, an expression or a number whose type it will be)
        # While an overload is tried: its type parameters that an expression gave a type, which a later
        # expression of a wider type can still change. None once the overload is chosen.
        self.loose: tuple | None = ()
        self.converted: tuple = ()  # (expression, the @implicit feature it goes inside, that feature's types)

    def slot(self, wanted: str | None) -> str | None:
        """The type parameter whose type a parameter expects, if it expects one: the feature's own,
        or the one of the function it calls that the feature's own stands for."""
        inner = self.types.get(wanted) if wanted in self.feature.generics else wanted
        return inner if inner in self.generics and inner not in self.feature.generics else (
            wanted if wanted in self.generics else None)

    def described(self) -> str:
        """Its type for an error message, or its category while the type isn't inferred."""
        return self.type or a(self.category or "value")

    def resolve(self, wanted: str | None) -> tuple[bool, str | None]:
        """What a parameter expects here: (True, a type), or (False, a type parameter that has no
        type yet). A feature's type parameter can be a type parameter of the function it calls,
        which has a type in its turn."""
        if wanted in self.feature.generics:
            if wanted not in self.types:
                return False, wanted
            wanted = self.types[wanted]
        if wanted in self.generics and wanted not in self.feature.generics:
            if wanted not in self.types:
                return False, wanted
            wanted = self.types[wanted]
        return True, wanted


class Wider(Exception):
    """While an overload is tried: a type parameter needs a wider type than the first expression
    gave it."""

    def __init__(self, name: str, type: str):
        super().__init__(name)
        self.name, self.type = name, type


class Inference:
    """The part of the type checker that infers types. types.py has the rest: overload resolution."""
    language: Language
    types: dict

    def compatible(self, core: Core, deferred: list) -> None:
        """An expression with no type yet must be in the category of the type its parameter expects."""
        for wanted, value in deferred:
            (known, type), fine = core.resolve(wanted), True
            found = value.category if isinstance(value, Core) else None
            if known:
                fine = found is None or found in self.types[type].categories
            elif type == core.pending:
                narrower = self.narrower(core.category, found)
                fine, core.category = narrower is not None or found is None, narrower or core.category
            if not fine:
                expected = type if type in self.types else a(core.category)
                raise CheckError(value.word, "E0103", f"expected {expected}, found {value.described()}")

    def narrower(self, one: str | None, other: str | None) -> str | None:
        """Of two categories, the one whose types are all in the other as well. None if neither is."""
        if None in (one, other) or one == other:
            return one or other
        for inner, outer in ((one, other), (other, one)):
            if all(outer in type.categories for type in self.types.values() if inner in type.categories):
                return inner
        return None

    def late(self, core: Core, index: int) -> None:
        """Checks the type of an expression that followed code, now that the code is checked. If the
        overload's own type depended on it, that is inferred too."""
        value, deferred = core.values[index], []
        for each in value if isinstance(value, list) else [value]:
            self.expect(core, core.feature.parameters[index].kind, each, deferred)
        self.compatible(core, deferred)
        if core.pending in core.types:
            core.type, core.pending = core.resolve(core.pending)[1], None
        core.deferred += deferred
        self.convert(core)
        self.propagate(core)

    def expect(self, core: Core, wanted: str, value: Core, deferred: list, assigned: bool = False) -> None:
        """Checks an expression against the type its parameter expects: now if the expression has
        a type, and later if it is deferred. An expression of another type fits if an @implicit
        feature converts it, which nothing does to one that is `assigned` to. Otherwise the type
        parameter takes this expression's type, if an expression gave it the type it has and that
        type converts to this one."""
        if value.pending is not None:
            deferred.append((wanted, value))
            return
        known, type = core.resolve(wanted)
        if not known:
            self.bind(core, wanted, value.type, value.word)
            if not assigned and core.loose is not None:
                core.loose += (type,)
        elif type is not None and type != value.type:
            conversion = None if assigned else self.conversion(value.type, type, value.word)
            if conversion is not None:
                core.converted += ((value, *conversion),)
                return
            name = core.slot(wanted)
            category = core.generics.get(name)
            if (name not in (core.loose or ()) or (category and category not in self.types[value.type].categories)
                    or self.conversion(type, value.type, value.word) is None):
                raise CheckError(value.word, "E0103", f"expected {type}, found {value.type}")
            raise Wider(name, value.type)

    def conversion(self, found: str, wanted: str, word: Word) -> tuple | None:
        """The @implicit feature that makes an expression of one type from an expression of
        another, with the types of its type parameters. None if there is none."""
        for feature in self.language.implicit if found in self.types and wanted in self.types else []:
            made = Core(feature, [None], word)
            try:
                self.bind(made, feature.result, wanted, word)
                self.bind(made, feature.parameters[0].kind, found, word)
            except CheckError:
                continue
            if "lossless" not in feature.annotation("implicit").words() or self.types[wanted].holds(self.types[found]):
                return feature, made.types
        return None

    def convert(self, core: Core) -> None:
        """Puts each expression that the overload converts inside its @implicit feature."""
        for value, feature, types in core.converted:
            made = Core(feature, [value], value.word)
            made.types = types
            made.type = made.resolve(feature.result)[1]
            core.values = [made if each is value else [made if one is value else one for one in each]
                           if isinstance(each, list) else each for each in core.values]
        core.converted = ()

    def bind(self, core: Core, wanted: str | None, type: str, word: Word) -> None:
        """Checks a type against what a parameter expects. If that is a type parameter with no type
        yet, this type becomes its type."""
        known, wanted = core.resolve(wanted)
        if not known:
            category, bound = core.generics[wanted], self.types.get(type)
            if category is not None and bound is not None and category not in bound.categories:
                raise CheckError(word, "E0103", f"expected {a(category)}, found {type}")
            core.types[wanted] = type
        elif wanted is not None and wanted != type:
            raise CheckError(word, "E0103", f"expected {wanted}, found {type}")

    def propagate(self, core: Core) -> None:
        """Infers the deferred types that depend on this overload's type parameters, now that those
        have types. What depends on the overload's own result type stays deferred until the
        overload's context gives that type."""
        deferred, core.deferred = core.deferred, []
        for wanted, value in deferred:
            known, type = core.resolve(wanted)
            if known and isinstance(value, Word):
                self.literal(core, value, self.types[type])
            elif known:
                self.infer(value, type)
            elif type == core.pending:
                core.deferred.append((wanted, value))
            else:
                category = core.generics[type]
                where = value if isinstance(value, Word) else value.word
                raise CheckError(where, "E0104", f"can't infer which {category + ' ' if category else ''}type this is")

    def infer(self, value: Core, type: str) -> None:
        """Gives a deferred expression the type its context expects."""
        value.types[value.pending], value.type, value.pending = type, type, None
        self.propagate(value)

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
