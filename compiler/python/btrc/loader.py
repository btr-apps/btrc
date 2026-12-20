"""Reads a language's files into tables, and reports an error for anything it doesn't know.

Every file is btrd, the format compiler/meta.btrd describes: annotations, then `keyword name;` for
a declaration or `Result name<T>(Kind parameter, ...)` for a feature. meta.btrd also declares every
annotation and every kind of parameter, so a language can use only what the compiler reads.

    load(directory)       a language: its kinds, types and features, and its target's templates
    package(source, ...)  the name a package.btrd declares
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

from .lexer import ALONE
from .meta import Meta
from .reader import Declaration, Feature, LanguageError, Reader, read

PATTERN = re.compile(r"@?[A-Za-z_]\w*|\.\.\.|\[\[|\]\]|[()\[\]{},;]|[^\s\w()\[\]{},;]+")
# A pattern's parts: (LITERAL, text), (ONE, parameter) and (SEVERAL, parameter, separator).
LITERAL, ONE, SEVERAL = range(3)
GROUP = ("[[", "]]")  # around the parts of a pattern that a program can leave out
ACCESS = ("exported", "private")  # the annotations of a feature that says who can use what its code declares
VALUE = "Expression"  # the kind of all code that has a type
TYPE = "Type"  # the kind of the code that writes a type
HELPER = "helper"  # in a target's file: code of the target's own that its templates share, as {helper.name}
TYPE_NAME = re.compile(r"[\w.$]+")  # one name in a type, as the compiler writes types: `Hello.Geometry.Point`


class Type:
    reference_counted = False
    abstract = False  # whether it stands for every type a type parameter can be: see symbol_table.TypeParameter
    fields: dict = {}  # a type that a program declares has members: see symbol_table.UserType
    functions: dict = {}
    # A generic type, like `Optional<T>`, has type parameters as a feature has, each with its
    # category, and no parameters. It isn't a type itself. `Optional<i64>` is: an instance of it,
    # which has the generic type's name and its type arguments, by type parameter.
    generics: dict = {}
    parameters: tuple = ()
    table = False  # a generic type has templates as a feature has, and is no feature of a virtual table
    instance_of: str | None = None
    arguments: dict = {}
    shape: dict | None = None  # what the build knows of a type that a program declares: see symbol_table.UserType
    counted: str | None = None  # the type parameter that it is reference counted with: see @referenceCounted
    valueless: str | None = None  # the type parameter that it has no values with: see @void
    native = False  # whether only a package with @native can name it
    flattens = False  # whether one of itself is itself: see @flattens
    category: str | None = None  # the first category it is in, which a message names it by

    def __init__(self, name: str, categories: frozenset[str], lowest: int | float | None = None,
                 highest: int | float | None = None, mantissa: int | None = None):
        self.name, self.word, self.described, self.categories = name, name, name, categories
        self.lowest, self.highest = lowest, highest  # its range, if it is a number type
        self.mantissa = mantissa  # a floating-point type's precision in bits; a type without one has whole numbers only
        self.void = False  # whether it has no values

    def holds(self, other: Type) -> bool:
        """Whether every value of another number type is exactly a value of this one."""
        numbers = None not in (self.lowest, other.lowest) and not (self.abstract or other.abstract)
        if not numbers or not self.lowest <= other.lowest <= other.highest <= self.highest:
            return False
        if self.mantissa is None or other.mantissa is not None:
            return other.mantissa is None if self.mantissa is None else other.mantissa <= self.mantissa
        exact = 2 ** self.mantissa  # a floating-point type holds every whole number up to this one
        return -exact <= other.lowest and other.highest <= exact


class TargetFile:
    """What one target's file declares: the target itself, and the templates of each type, of each
    core feature, of each function that the target supplies and of each helper, by the keyword that
    declares them. One with @when is for the types of a category; the one without is for the rest."""

    def __init__(self) -> None:
        self.target: Declaration | None = None
        self.templates: dict[str, dict[str, list[Declaration]]] = {"type": {}, "core": {}, "native": {}, HELPER: {}}


class Language:
    def __init__(self, meta: Meta):
        self.meta = meta
        self.name = ""
        self.top = ""  # the kind a file is a list of
        self.kinds: list[str] = []
        self.types: dict[str, Type] = {}
        self.generic: dict[str, Type] = {}  # the generic types, like `Optional<T>`, by name
        # For each of those, the feature that writes an instance of it. Under "" is the one that writes an
        # instance of any generic type by the type's name, which is how a program's generic class is written.
        self.spelled: dict[str, Feature] = {}
        self.features: list[Feature] = []
        self.targets: dict[str, TargetFile] = {}  # by target
        self.symbols: tuple[str, ...] = ()
        self.keywords: frozenset[str] = frozenset()  # the words in its patterns, which no name can be
        self.grammar = None  # the parser, the lowering and the code generator each store here what they build once
        self.target = None
        self.flattens: frozenset[str] = frozenset()  # the generic types that have @flattens

    def typed(self, type: str | None, generics: dict) -> bool:
        """Whether a feature's signature names a type here: a type, one of the feature's type
        parameters, or a generic type with those as its type arguments."""
        head, arguments = split(type or "")
        if not arguments:
            return head in self.types or head in generics
        return (head in self.generic and len(arguments) == len(self.generic[head].generics)
                and all(self.typed(each, generics) for each in arguments))

    def flat(self, type: str) -> str:
        """A type with each @flattens type of itself replaced by the inner one: a `T??` is a `T?`."""
        head, arguments = split(type)
        if not arguments or not self.flattens:
            return type
        arguments = [self.flat(each) for each in arguments]
        nested = head in self.flattens and split(arguments[0])[0] == head
        return arguments[0] if nested else f"{head}<{','.join(arguments)}>"

    def spell(self, type: str, full: bool = False) -> str:
        """A type as a program writes it, for a message: `i64?` for `Optional<i64>`, and `Box<i64>`
        for a generic class of the program. A name is written without its module, unless `full`."""
        head, arguments = split(type)
        feature = self.spelled.get(head, self.spelled.get(""))
        if feature is None or not arguments:
            return (head if full else head.rpartition(".")[2]).lstrip("$")
        (generic, names), made = split(feature.of), ""
        # What each type parameter of the feature writes: the generic type's name, or its type arguments.
        of = {generic: [head], **dict(zip(names, ([each] for each in arguments)))}
        of[names[-1]] = arguments[len(names) - 1:]  # the last one writes the rest of them
        for part in feature.parts:
            written = [part[1]] if part[0] == LITERAL else of[feature.parameters[part[1]].of]
            texts = written if part[0] == LITERAL else [self.spell(each, full) for each in written]
            text = f"{part[2]} ".join(texts) if part[0] == SEVERAL else texts[0]
            made += f" {text}" if made and made[-1].isalnum() and text[0].isalnum() else text  # a space between words
        return made

    def declare(self, declaration: Declaration, target: str | None) -> None:
        keyword, name, where = declaration.keyword, declaration.name, declaration.where
        if target is not None and keyword in self.targets[target].templates:  # these carry the target's templates
            self.meta.check(declaration.annotations, "template")
            others = self.targets[target].templates[keyword].setdefault(name, [])
            if not declaration.all("when") and not all(each.all("when") for each in others):
                raise LanguageError(f"{where}: {target} already has a template for '{name}'")
            others.append(declaration)
            return
        self.meta.check(declaration.annotations, keyword)
        if keyword == "target":
            self.targets[name].target = declaration
        elif keyword == "language" and not self.name:
            self.name, self.top = name, str(declaration.all("files")[0].values[0]) if declaration.all("files") else ""
        elif keyword == "kind" and name not in self.kinds and name != VALUE:
            self.kinds.append(name)
        elif keyword == "type" and name not in self.types and name not in self.generic:
            categories = [str(value) for each in declaration.all("is") for value in each.values]
            limits = [value for each in declaration.all("range") for value in each.values] or [None, None]
            mantissa = [value for each in declaration.all("mantissa") for value in each.values]
            if any(type(limit) not in (int, float, type(None)) for limit in limits) or any(
                    type(bits) is not int for bits in mantissa):
                raise LanguageError(f"{where}: @range takes two numbers, and @mantissa a whole number")
            made = Type(name, frozenset(categories), *limits, *mantissa)
            made.category = categories[0] if categories else None
            made.generics, made.flattens = declaration.generics, bool(declaration.all("flattens"))
            made.native = bool(declaration.all("native"))
            counted, void = (declaration.all(name) for name in ("referenceCounted", "void"))
            made.counted, made.valueless = (str(found[0].values[0]) if found and found[0].values else None
                                            for found in (counted, void))
            made.void = bool(void) and made.valueless is None
            # Each names the type parameter that an instance has it with. Only a type that isn't generic is void itself.
            for found, named, needed in ((counted, made.counted, True), (void, made.valueless, bool(made.generics))):
                if found and (named in made.generics) != (needed or named is not None):
                    raise LanguageError(f"{where}: @{found[0].name} on a type names one of its type parameters")
            if made.flattens and len(made.generics) != 1:
                raise LanguageError(f"{where}: @flattens goes on a generic type with one type parameter")
            (self.generic if made.generics else self.types)[name] = made
        elif keyword in ("language", "kind", "type"):
            raise LanguageError(f"{where}: '{name}' is already declared")
        else:
            raise LanguageError(f"{where}: a language's files don't declare a `{keyword}`")

    def resolve(self, feature: Feature) -> None:
        """Checks a feature's declaration and works out its kind and the parts of its pattern."""
        where = f"{feature.where}: '{feature.name}'"
        shorthand, implicit = feature.annotation("shorthand"), feature.annotation("implicit")
        syntax, temporary = feature.annotation("core") or shorthand, feature.annotation("temporary")
        error = feature.annotation("error")
        table = feature.annotation("virtualTable")
        added = implicit or temporary or table
        if ((syntax is None) == (added is None) or (implicit and temporary)
                or (feature.body is None) != (shorthand is None or error is not None)):
            raise LanguageError(f"{where} is a @shorthand with a body, or a @core, an @implicit, a @temporary or a "
                                f"@virtualTable feature without one")
        feature.precedence = syntax.number("precedence") if syntax else None
        feature.right = syntax is not None and "right" in syntax.words()
        feature.language = self
        if feature.result in self.generic and feature.of:  # an expression of a generic type: `Optional<T>`
            feature.result, feature.of = f"{feature.result}<{feature.of}>", None
        if (feature.result == TYPE) != (feature.of is not None) or (feature.of and syntax is shorthand):
            raise LanguageError(f"{where}: a feature that writes a type is a @core feature with the result `Type<T>`")
        feature.kind = VALUE
        if feature.result in self.kinds or feature.result == TYPE:
            feature.kind = feature.result
        elif not self.typed(feature.result, feature.generics):
            raise LanguageError(f"{where}: its result, {feature.result}, is no kind, type or type parameter")
        for generic, category in feature.generics.items():
            if generic in self.types or generic in self.generic:
                raise LanguageError(f"{where}: its type parameter '{generic}' has the name of a type")
            if category is not None and category not in self.categories:
                raise LanguageError(f"{where}: no type is {a(category)}")
        if feature.of is not None and feature.of not in feature.generics:
            # It writes an instance of a generic type, `Optional<T>`: each `Type` parameter writes one type argument.
            # The generic type is one of the language's, or the one that the feature's `TypeName` parameter names.
            head, written = split(feature.of)
            named = [parameter.of for parameter in feature.parameters if parameter.kind == "TypeName"] == [head]
            known = self.typed(feature.of, feature.generics) or (named and all(
                self.typed(each, feature.generics) for each in written))
            if not known or sorted(written) != sorted(
                    parameter.of for parameter in feature.parameters if parameter.kind == TYPE):
                raise LanguageError(f"{where}: `Type<{feature.of}>` is a type parameter of the feature, or a generic "
                                    f"type of the types that its `Type` parameters write: one of the language's, or "
                                    f"the one that its `TypeName` parameter names")
            self.spelled.setdefault("" if named else head, feature)
        names = [parameter.name for parameter in feature.parameters]
        for parameter in feature.parameters:
            if parameter.kind in self.generic and parameter.of:
                parameter.kind, parameter.of = f"{parameter.kind}<{parameter.of}>", None
            typed = self.typed(parameter.kind, feature.generics)
            parameter.takes = "code" if parameter.kind in self.kinds else "value" if typed else parameter.kind
            known = parameter.of is None or self.typed(parameter.of, feature.generics)
            if not (typed or parameter.kind in self.kinds or parameter.kind in self.meta.kinds) or not known:
                raise LanguageError(f"{where}: the kind of '{parameter.name}' is no kind, type or type parameter")
            self.meta.check(parameter.annotations, parameter.takes)
            modules = [each.name for each in feature.parameters if each.kind == "Module" and each is not parameter]
            for name, allowed, more in (("memberOf", [*names, *feature.generics], " or a type parameter"),
                                        ("where", names, ""), ("unless", names, ""),
                                        ("inside", modules, ", a `Module`")):
                if parameter.has(name) and str(parameter.annotation(name).values[0]) not in allowed:
                    raise LanguageError(f"{where}: @{name} names another of its parameters{more}")
        if implicit and (feature.kind != VALUE or [each.takes for each in feature.parameters] != ["value"]):
            raise LanguageError(f"{where}: an @implicit feature is an expression made from one expression")
        declares = feature.declares = [each.takes for each in feature.parameters if each.has("declares")]
        if feature.annotation("native") and ("Function" not in declares or any(
                each.has("body") for each in feature.parameters)):
            raise LanguageError(f"{where}: a @native feature declares a function, and has no @body")
        access = [name for name in ACCESS if feature.annotation(name) is not None]
        if len(access) > 1 or (access and "code" not in [each.takes for each in feature.parameters]):
            raise LanguageError(f"{where}: a feature has one of @exported and @private, for what its code declares")
        kinds = [(each.takes, each.kind, each.of) for each in feature.parameters]
        if temporary and (len(kinds) != 3 or kinds[0][::2] != ("Variable", kinds[1][1])
                          or kinds[2][:2] != ("value", feature.result)):
            raise LanguageError(f"{where}: a @temporary feature is `T name<T, V>(Variable<V> name, V value, T result)`")
        if error and not (shorthand or (implicit and "narrowed" in implicit.words())):
            raise LanguageError(f"{where}: @error goes on an @implicit(narrowed) feature, or on a @shorthand in place "
                                f"of its body")
        feature.error = error.texts() if error and shorthand else None  # an overload that is an error to use
        parts, opened = feature.parts, None
        for word in PATTERN.findall(syntax.text() if syntax else ""):
            if word in GROUP:
                if (word == GROUP[0]) != (opened is None) or opened == len(parts):
                    raise LanguageError(f"{where}: `[[` and `]]` go around a part of the pattern that a program "
                                        f"can leave out, and not inside one another")
                feature.groups += [] if opened is None else [(opened, len(parts))]
                opened = len(parts) if opened is None else None
            elif word != "...":
                parts.append((ONE, names.index(word)) if word in names else (LITERAL, word))
            elif parts and parts[-1][0] == ONE:
                parts[-1] = (SEVERAL, parts[-1][1], None)
            elif len(parts) > 1 and parts[-1][0] == LITERAL and parts[-2][0] == ONE:
                parts[-2:] = [(SEVERAL, parts[-2][1], parts[-1][1])]
            else:
                raise LanguageError(f"{where}: `...` follows a parameter, or a parameter and its separator")
        if opened is not None:
            raise LanguageError(f"{where}: `[[` has no `]]`")
        feature.order = [part[1] for part in feature.parts if part[0] != LITERAL]
        # The parameters that a program writes any number of: those with `...`, and those it can leave out.
        feature.repeats = {part[1] for index, part in enumerate(parts) if part[0] == SEVERAL or (
            part[0] == ONE and feature.optional(index))}
        for parameter in (feature.parameters[index] for index in feature.repeats):
            if parameter.has("declares") or parameter.takes in ("Variable", "Function", "Character"):
                raise LanguageError(f"{where}: '{parameter.name}' is one name, so its pattern has it once and not "
                                    f"in a part that a program can leave out")
        for index, parameter in enumerate(feature.parameters):
            before = [each.takes for each in feature.parameters[:index] if not each.has("declares")]
            if parameter.takes in ("Arguments", "TypeArguments") and (
                    index not in feature.repeats or "Function" not in before):
                raise LanguageError(f"{where}: `{parameter.takes}` repeats, as `{parameter.name}, ...` does, and comes "
                                    f"after the `Function` parameter that names the function they are for")
        feature.loops = any(parameter.has("loop") for parameter in feature.parameters)
        feature.unwritten = [index for index, parameter in enumerate(feature.parameters)
                             if parameter.has("self") or parameter.has("virtual")
                             or (parameter.has("extended") and not parameter.has("memberOf"))]
        feature.cast, feature.table = bool(implicit and "subtype" in implicit.words()), table is not None
        feature.inherits = any(parameter.has("extended") and not parameter.has("memberOf")
                               for parameter in feature.parameters)
        positions = {index: position for position, index in enumerate(feature.order)}
        for index, parameter in enumerate(feature.parameters):
            named = [str(parameter.annotation(name).values[0]) for name in ("where", "unless") if parameter.has(name)]
            position = positions.get(names.index(named[0])) if named else None
            if named and (len(named) > 1 or position is None or position >= positions.get(index, 0)
                          or feature.parameters[feature.order[position]].takes != "value"
                          or feature.condition not in (None, position)):
                raise LanguageError(f"{where}: @where and @unless name one expression of the feature, which its "
                                    f"pattern has before the parameters they are on")
            if named:
                feature.condition, parameter.guard = position, parameter.has("where")
        # A core feature assigns to each place it has: a new variable, or an expression that can be assigned to.
        # With one place and one value of the place's type that it keeps, it keeps that value there.
        places = [index for index, parameter in enumerate(feature.parameters) if parameter.has("assignable") or (
            parameter.has("declares") and parameter.takes == "Variable")]
        kept = [index for index, parameter in enumerate(feature.parameters) if parameter.has("retains") and places
                and parameter.kind in (feature.parameters[places[0]].kind, feature.parameters[places[0]].of)]
        feature.assigns = [] if syntax is shorthand else [
            (place, kept[0] if len(places) == len(kept) == 1 else None) for place in places]
        written = [index for index in range(len(feature.parameters)) if index not in feature.unwritten]
        if syntax is not None and sorted(feature.order) != written:
            raise LanguageError(f"{where}: its pattern names each of its parameters once, except the ones that no "
                                f"program writes")
        for name in ("virtual", "extended", "overrides"):
            used = feature.annotation(name) or any(each.has(name) for each in feature.parameters)
            if used and not any(each.has("self") for each in feature.parameters):
                raise LanguageError(f"{where}: @{name} is for a function that is called on an object, so the "
                                    f"feature has a parameter for that object")
            if used and name != "extended" and "Function" not in declares:
                raise LanguageError(f"{where}: @{name} goes on a feature that declares a function")
        if feature.annotation("is") and "TypeName" not in declares:
            raise LanguageError(f"{where}: @is goes on a feature that declares a type")
        if feature.annotation("default") and (shorthand or not set(feature.order) <= feature.repeats):
            raise LanguageError(f"{where}: a @default feature is a @core feature that a program can write with "
                                f"nothing in it: each parameter in its pattern repeats")
        if table and [each.takes for each in feature.parameters] not in ([TYPE, "Number"], ["Function"]):
            raise LanguageError(f"{where}: a @virtualTable feature is `Kind name<T>(Type<T> type, Number first)` or "
                                f"`Kind name<R>(Function<R> function)`")
        literals = [part[1] for index, part in enumerate(parts) if part[0] == LITERAL and not feature.optional(index)]
        leading = []  # the words the pattern starts with, and the dots between them, as in `Console.print`
        for part in feature.parts:
            if part[0] != LITERAL or not (part[1] == "." or part[1][0].isalpha()):
                break
            leading.append(part[1])
        feature.label = "".join(leading) or (literals[0] if literals else feature.name)
        for name in ("ends", "narrows"):
            for value in (feature.annotation(name).values if feature.annotation(name) else []):
                if value not in names:
                    raise LanguageError(f"{where}: @{name} names its parameters, and '{value}' isn't one")
        expressions = [parameter.takes == "value" for parameter in feature.parameters]
        for name in ("conjunction", "disjunction", "negation", "narrows"):
            if feature.annotation(name) and not (all(expressions) and (name != "negation" or len(expressions) == 1)):
                raise LanguageError(f"{where}: @{name} goes on a feature whose parameters are "
                                    f"{'one expression' if name == 'negation' else 'expressions'}")


def load(directory: Path) -> Language:
    """A language folder's files, read and checked: every btrd file under it."""
    language, names = Language(Meta()), set()
    for path in sorted(directory.rglob("*.btrd")):
        declarations = read(path, str(path.relative_to(directory)))
        targets = [each.name for each in declarations if isinstance(each, Declaration) and each.keyword == "target"]
        if len(targets) > 1 or (targets and language.targets.setdefault(targets[0], TargetFile()).target is not None):
            raise LanguageError(f"{path.name}: a target is declared once, in a file of its own")
        for declaration in declarations:
            if isinstance(declaration, Declaration):
                language.declare(declaration, targets[0] if targets else None)
            elif targets:
                raise LanguageError(f"{declaration.where}: a target's file declares no features")
            elif declaration.name in names:
                raise LanguageError(f"{declaration.where}: '{declaration.name}' is already declared")
            else:
                language.meta.check(declaration.annotations, "feature")
                language.features.append(declaration)
                names.add(declaration.name)
    if not language.name or language.top not in language.kinds:
        raise LanguageError(f"{directory.name}: a language declares `@files(Kind) language name;` and that kind")
    # Every category: those the language's types are in, and those of the types that programs declare.
    language.categories = {category for type in [*language.types.values(), *language.generic.values()]
                           for category in type.categories}
    language.flattens = frozenset(name for name, type in language.generic.items() if type.flattens)
    for feature in language.features:
        feature.categories = [str(each) for each in feature.annotation("is").values] if feature.annotation("is") else []
    declared = [(feature, category) for feature in language.features for parameter in feature.parameters
                if parameter.kind == "TypeName" and parameter.has("declares") for category in (
                    feature.generics.get(parameter.of), *feature.categories)]
    language.categories |= {category for _, category in declared}
    # The categories that a reference-counted type can be in.
    language.counted = {category for feature, category in declared if feature.annotation("referenceCounted")} | {
        category for type in language.generic.values() if type.counted for category in type.categories}
    symbols, keywords = set(ALONE) | {"."}, set()
    for feature in language.features:
        language.resolve(feature)
        literals = [part[-1] for part in feature.parts if part[0] != ONE and part[-1] is not None]
        keywords.update(literal for literal in literals if literal[0].isalpha() or literal[0] == "_")
        symbols.update(literal for literal in literals if literal not in keywords)
    language.symbols, language.keywords = tuple(sorted(symbols)), frozenset(keywords)
    # The @virtualTable features: the one for a type that a type inherits from, and the one for a function.
    language.tables = once([feature for feature in language.features if feature.table],
                           lambda feature: feature.parameters[0].takes, "a language has one @virtualTable feature of "
                                                                        "each form")
    once([feature for feature in language.features if feature.annotation("default")], lambda feature: feature.kind,
         "a kind of code has one @default feature")
    # What a type inherits from is written where the type is declared.
    typed = {parameter.kind for feature in language.features if "TypeName" in feature.declares
             for parameter in feature.parameters}
    for feature, name in ((feature, name) for feature in language.features for name in ("extends", "implements")):
        if "TypeName" not in feature.declares and feature.kind not in typed and any(
                each.has(name) for each in feature.parameters):
            raise LanguageError(f"{feature.where}: '{feature.name}': @{name} goes on a feature that declares a type, "
                                f"or on one of a kind that such a feature takes")
    # The @implicit features: those for a narrowed variable, and those that convert any expression of a type.
    implicit = [feature for feature in language.features if feature.annotation("implicit") is not None]
    language.narrowed = [feature for feature in implicit if "narrowed" in feature.annotation("implicit").words()]
    language.implicit = [feature for feature in implicit if feature not in language.narrowed]
    # The feature that gives a variable a value inside an expression, and the one that reads a variable.
    temporary = [feature for feature in language.features if feature.annotation("temporary") is not None]
    reads = [feature for feature in language.features if feature.annotation("assignable") is not None
             and [parameter.takes for parameter in feature.parameters] == ["Variable"]]
    if len(temporary) > 1 or (temporary and not reads):
        raise LanguageError(f"{temporary[-1].where}: '{temporary[-1].name}': a language has one @temporary feature, "
                            f"and an @assignable feature that reads a variable")
    language.temporary, language.reads = (temporary[0], reads[0]) if temporary else (None, None)
    # The categories of the generic types that an @implicit feature makes from a value, as an optional is.
    made = [language.generic.get(split(feature.result)[0]) for feature in language.implicit]
    language.wraps = {generic.category for generic in made if generic is not None}
    return language


def once(features: list[Feature], key: Callable[[Feature], str], rule: str) -> dict[str, Feature]:
    """Some features by a key that only one of them may have."""
    found: dict[str, Feature] = {}
    for feature in features:
        if found.setdefault(key(feature), feature) is not feature:
            raise LanguageError(f"{feature.where}: '{feature.name}': {rule}, and '{found[key(feature)].name}' is one")
    return found


def package(source: str, file: str, meta: Meta) -> dict:
    """What a package's package.btrd declares: the package's name, whether it is a prelude,
    whether it can declare what the target supplies, and each package it depends on as its name,
    its folder and where the file says so."""
    declared = Reader(source, file).declarations()
    keywords = [each.keyword if isinstance(each, Declaration) else None for each in declared]
    if keywords != ["package", *["dependency"] * (len(declared) - 1)]:
        raise LanguageError(f"{file}: a package file is `package Name;`, and then a `dependency Name;` for each "
                            f"package it uses")
    for each in declared:
        meta.check(each.annotations, each.keyword)
    return {"name": declared[0].name, "where": declared[0].where, "prelude": bool(declared[0].all("prelude")),
            "native": bool(declared[0].all("native")),
            "uses": [[each.name, each.only("path").text(), each.where] for each in declared[1:]]}


def a(word: str) -> str:
    """A word with its article, for an error message: a statement, an expression."""
    return f"an {word.lower()}" if word[0] in "AEIOUaeiou" else f"a {word.lower()}"


def split(type: str) -> tuple[str, list[str]]:
    """A type's name and its type arguments: `Map<K,Vector<V>>` is `Map`, with `K` and `Vector<V>`."""
    if not type.endswith(">"):
        return type, []
    head, _, inside = type[:-1].partition("<")
    found, depth, start = [], 0, 0
    for index, character in enumerate(inside):
        depth += (character == "<") - (character == ">")
        if character == "," and not depth:
            found.append(inside[start:index])
            start = index + 1
    return head, [*found, inside[start:]] if inside else []
