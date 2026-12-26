"""Checks a language's features and parses each feature's pattern.

loader.py reads the files into declarations and features, and calls `resolve` on each feature
once every kind and type is known. Splitting this out keeps both files small.
"""

import re
import tomllib
from collections import Counter
from collections.abc import Iterable
from functools import cache, partial

from .meta import META, parse_derives
from .reader import (LENGTH, Annotation, Bare, Declaration, Feature, LanguageError, parse_pattern, part_literals,
                     qualify_type)

ACCESS = ("public", "private")  # the annotations of a feature that says who can use what its code declares
VALUE = "Expression"  # the kind of all code that has a type
TYPE = "Type"  # the kind of the code that writes a type
UNWRITTEN = frozenset(("self", "virtual", "count", "context", "overload", "defaultValue", "components", "place",
                       "typeName", "parts", "tests"))  # the annotations of a parameter that no program writes


@cache
def tables() -> dict[str, list[list[str]]]:
    return tomllib.loads((META.with_suffix("") / "features.toml").read_text())


@cache
def rules(table: str) -> dict[str, list[tuple[int, str, str, str]]]:
    """A table of spec/schema/features.toml, by the annotations that a rule is for: its place in the table, what the
    rule is for, what that has to be, and the error if it isn't."""
    found: dict[str, list[tuple]] = {}
    for at, rule in enumerate(tables()[table]):
        for each in rule[0].split(" or "):
            found.setdefault(re.search(r"(?<=@)\w+|\A\w+(?!.*@)", each)[0], []).append((at, *rule))
    return found


def written(annotations: list[Annotation]) -> Counter[str]:
    """What the file can ask about annotations: how often each is there, with a word in it, or with a named value."""
    found: Counter[str] = Counter()
    for each in annotations:
        found.update([f"@{each.name}", *(f"@{each.name}({word})" for word in each.words()),
                      *(f"@{each.name}.{key}{of}" for key, value in each.named.items() for of in ("", f"({value})")),
                      *[f"@{each.name}()"] * (not each.values)])
        found[f"@{each.name} text"] += len(each.texts())
    return found


def facts(feature: Feature) -> Counter[str]:
    """What that file can ask about a feature, each with the number of parameters for which it is so."""
    letters: dict[str, str] = {}  # one for each type in its signature

    def letter(type: str) -> str:
        return letters.setdefault(type, chr(ord("A") + len(letters)))

    result = letter(feature.result) if feature.kind == VALUE else feature.kind
    kinds = [letter(each.kind) if each.takes == "value" else f"{each.takes}<{letter(each.of)}>" if each.of
             else each.takes for each in feature.parameters]
    found = written(feature.annotations) + Counter({f"{result} ({', '.join(kinds)})": 1, feature.kind: 1})
    found[f"({', '.join(each.takes for each in feature.parameters)})"] += 1
    found["top"] += feature.kind == feature.language.top
    found["once"] = len({*feature.order} - feature.repeats)
    found["variadic"] += feature.variadic is not None
    found["generic"] += "<" in feature.result
    found["all value"] += all(each.takes == "value" for each in feature.parameters)
    for index, each in enumerate(feature.parameters):
        found.update(f"{one.name}{key}" for one in each.annotations for key in ("", *(f".{key}" for key in one.named)))
        for name in ("takes", *(one.name for one in each.annotations)):
            found.update([f"{name} {each.takes}", *[f"{name} {each.takes}..."] * (index in feature.repeats)])
        found["wraps"] += each.kind == feature.kind
        found[f"{'variadic' if each.kind == feature.variadic else 'fixed'} {each.takes}"] += 1
    return found


@cache
def parts(what: str) -> list[list[tuple[str, int | None]]]:
    """What the file asks in one place: one of these lists has to hold as a whole. Each part has its number, if any."""
    return [[(part, int(count)) if count.isdecimal() else (each, None) for each in one.split(" and ")
             for count, _, part in [each.partition(" ")]] for one in what.split(" or ")]


def holds(found: dict[str, int], what: str) -> bool:
    """Whether that is so for the facts `found`."""
    return any(all(found.get(part, 0) == count if count is not None else found.get(part) for part, count in one)
               for one in parts(what))


def sorts(value, generics: Iterable[str]) -> set[str]:
    """What that file can ask about any value, on something with these type parameters."""
    whole, word = type(value) is int and value >= 0, isinstance(value, Bare)
    return {what for what, is_so in (
        ("nothing", value is None), ("word", word), ("full name", word and "." in value), (f"`{value}`", word),
        ("text", bool(value) and type(value) is str), ("number", type(value) in (int, float)), ("whole number", whole),
        ("positive number", whole and value), ("power of two", whole and value.bit_count() == 1),
        ("type parameter", word and value in generics),
        (" and ".join(sorted({*re.findall(r"\{\w+\}", str(value))})), type(value) is str)) if is_so}


def names_of(language, feature: Feature, owner, said, split, value) -> set[str]:
    """What it can ask about a value of the annotation `said` besides. `owner` is what that is on: the feature or one of
    its parameters. No two of an annotation's named values can name one parameter."""
    found = {what for what, is_so in (
        ("category", value in language.categories), ("type", isinstance(value, str) and language.typed(value, {})),
        ("word of the pattern", value in part_literals(feature.parts) and value.isidentifier())) if is_so}
    for index, each in enumerate(feature.parameters):
        if each.name == value and each is not owner and [*said.named.values()].count(value) < 2:
            found |= {f"{what}{dots}" for what in ("another parameter", each.takes) for dots in ("", "...")
                      if not dots or index in feature.repeats}
            if owner is not feature and owner.of in (*split(each.kind)[1], each.takes == "TypeName" and each.of):
                found.add("parameter of its length")
    return found


def check_values(said: Annotation, places: set[str], generics: Iterable[str], where: str, more) -> None:
    """Refuses an annotation in one of these places with a value that isn't what spec/schema/features.toml says it has
    to be. `more` gives what can be asked there about a value besides `sorts`."""
    keys = {**{str(at): value for at, value in enumerate(said.values, 1)}, **said.named}
    for _, on, needs, says in rules("values").get(said.name, ()):
        for name, _, key in (each.partition(".") for each in on.split(" or ")):
            for value in () if name not in places else [keys.get(key)] if key else said.values or [None]:
                if (sorts(value, generics) | more(value)).isdisjoint(needs.split(" or ")):
                    raise LanguageError(f"{where}: {says.format(name=said.name, value=value)}")


def check_declaration(declaration: Declaration) -> None:
    """Refuses a declaration that isn't a feature, or an annotation of it, that isn't what that file says it has to
    be."""
    keyword, names = declaration.keyword, Counter(f"@{each.name}" for each in declaration.annotations)
    names.update({keyword: 1, "generics": len(declaration.generics), "annotations": names.total(),
                  "variadic": declaration.variadic is not None})
    for said in declaration.annotations:
        check_values(said, {f"{keyword} @{said.name}"}, declaration.generics, said.where, lambda value: set())
    for name, where, given in ((keyword, declaration.where, []), *(
            (each.name, each.where, [each]) for each in declaration.annotations)):
        found = written(given) | names | Counter({f"@{name}(T)": sum(
            value in declaration.generics for each in given for value in (*each.values, *each.named.values()))})
        for _, on, needs, says in rules("declarations").get(name, ()):
            if holds(found, on) and not holds(found, needs):
                raise LanguageError(f"{where}: {says}")


def check_needs(feature: Feature, where: str) -> None:
    """Refuses an annotation on a feature that isn't what spec/schema/features.toml says it has to be, and keeps what
    that says of the declarations that a program can use the feature on, and of its templates."""
    names = {feature.kind, *(each.name for owner in (feature, *feature.parameters) for each in owner.annotations)}
    asked, uses = (sorted({rule for name in names for rule in rules(table).get(name, ())}) for table in (
        "features", "uses"))
    found = facts(feature)
    for _, on, needs, says in asked:
        if holds(found, on) and not holds(found, needs):
            said = feature.annotation(on.lstrip("@").partition(" ")[0])
            raise LanguageError(f"{where}: {says.replace('{word}', next(iter(said.words()), '') if said else '')}")
    feature.asks = [(needs, says) for _, on, needs, says in uses if holds(found, on)]
    feature.slots, feature.templates = ([name for on, names in tables()[table] if holds(found, on)
                                         for name in names.split()] for table in ("slots", "templates"))


def resolve(language, feature: Feature, split, a) -> None:
    """Checks a feature's declaration and works out its kind and the parts of its pattern."""
    where, ann = f"{feature.where}: '{feature.name}'", feature.annotation
    shorthand, implicit, setter, error = (ann(n) for n in ("reducible", "coercion", "assignTarget", "compileError"))
    syntax, overload, gen = ann("irreducible") or shorthand, ann("overload"), ann("synthesized")
    generated = feature.generated = next(iter(gen.words()), "") if gen is not None else ""
    added = sum(each is not None for each in (implicit, setter, gen))
    if (syntax is None) == (added == 0) or added > 1 or (shorthand is None) != (
            feature.body is None and not (shorthand and error)):
        raise LanguageError(f"{where} is a @reducible with a body, or an @irreducible, a @coercion, an "
                            f"@assignTarget or a @synthesized feature without one")
    feature.precedence = syntax.number("precedence") if syntax else None
    feature.right = syntax is not None and "right" in syntax.words()
    feature.language = language
    if feature.of and (feature.result in language.generic or feature.result in language.prelude_generic):
        # an expression of a generic type: `Optional<T>`
        feature.result, feature.of = f"{feature.result}<{feature.of}>", None
    if feature.result in ("Function", "Arguments"):
        if feature.of is not None and not language.typed(feature.of, feature.generics):
            raise LanguageError(f"{where}: its result, {feature.of}, is no type or type parameter")
        feature.kind = feature.result
        feature.named_argument = ann("namedArgument") is not None
    elif (feature.result == TYPE) != (feature.of is not None) or (feature.of and syntax is shorthand):
        raise LanguageError(f"{where}: a feature that writes a type is an @irreducible feature with result `Type<T>`")
    else:
        feature.kind = VALUE
        if feature.result in language.kinds or feature.result == TYPE:
            feature.kind = feature.result
        elif not language.typed(feature.result, feature.generics):
            raise LanguageError(f"{where}: its result, {feature.result}, is no node, type or type parameter")
    if overload is not None and feature.kind == "Function":
        feature.overloads, category = tuple(overload.texts()), overload.named.get("category")
        feature.overload_category = category and str(category)
    elif overload is not None:
        feature.derived, feature.last = True, bool(overload.values)
    if feature.kind in language.lowers and shorthand is None:
        raise LanguageError(f"{where}: every feature of '{feature.kind}' is a @reducible")
    for generic, category in feature.generics.items():
        if generic in language.types or generic in language.generic or generic in language.prelude:
            raise LanguageError(f"{where}: its type parameter '{generic}' has the name of a type")
        if category is not None and category not in language.categories:
            raise LanguageError(f"{where}: no type is {a(category)}")
    if feature.kind == TYPE and feature.of is not None and feature.of not in feature.generics:
        head, written = split(feature.of)
        named = [parameter.of for parameter in feature.parameters if parameter.kind == "TypeName"] == [head]
        known = language.typed(feature.of, feature.generics) or (named and all(
            language.typed(each, feature.generics) for each in written))
        if not known or sorted(written) != sorted(
                p.of for p in feature.parameters if p.kind == TYPE or (
                    p.kind in (*language.kinds, LENGTH) and p.of is not None)):
            raise LanguageError(f"{where}: `Type<{feature.of}>` is a type parameter of the feature, or a generic "
                                f"type of the types that its `Type` parameters write: one of the language's, or "
                                f"the one that its `TypeName` parameter names")
        language.spelled.setdefault("" if named else head, feature)
        if not named and head in language.generic:
            language.generic[head].min_args = max(language.generic[head].min_args,
                                                  len(written) - (1 if feature.variadic else 0))
    names = [parameter.name for parameter in feature.parameters]
    for parameter in feature.parameters:
        if parameter.of and (parameter.kind in language.generic or parameter.kind in language.prelude_generic):
            parameter.kind, parameter.of = f"{parameter.kind}<{parameter.of}>", None
        typed = language.typed(parameter.kind, feature.generics)
        parameter.takes = "code" if parameter.kind in language.kinds else "value" if typed else parameter.kind
        known = parameter.of is None or language.typed(parameter.of, feature.generics)
        if not (typed or parameter.kind in language.kinds or parameter.kind in language.meta.kinds) or not known:
            raise LanguageError(f"{where}: the node of '{parameter.name}' is no node, type or type parameter")
        language.meta.check(parameter.annotations, parameter.takes)
        if (sub := parameter.annotation("subtype")) is not None:
            parameter.subtype = language.qualify(str(sub.values[0]))
    feature.declares = [each.takes for each in feature.parameters if each.has("declares")]
    feature.error = error.texts() if error and shorthand else None  # an overload that is an error to use
    parse_pattern(feature, syntax, names, where)
    feature.repeats |= {index for index, p in enumerate(feature.parameters) if p.has("parts") or p.has("tests")}
    if not language.meta.checked:
        for owner, said in ((owner, said) for owner in (feature, *feature.parameters) for said in owner.annotations):
            check_values(said, {f"@{said.name}"} if owner is feature else {said.name, f"{said.name} {owner.takes}"},
                         feature.generics, where, partial(names_of, language, feature, owner, said, split))
        check_needs(feature, where)
    if (contextual := feature.annotation("contextual")) is not None:
        feature.contextual = frozenset(contextual.values)
    feature.default_argument, feature.default_value = generated == "defaultArgument", ann("defaultValue") is not None
    feature.loops = any(p.has("loop") for p in feature.parameters)
    feature.endless = next((str(each) for p in feature.parameters if p.has("loop")
                            for each in p.annotation("loop").values), "")
    if setter:
        feature.setter_for = str(setter.values[0])
        feature.part, feature.part_call = setter.named.get("part"), setter.named.get("around")
    feature.unwritten = [index for index, p in enumerate(feature.parameters)
                         if any(each.name in UNWRITTEN for each in p.annotations)
                         or (p.has("binds") and p.takes == "Number")
                         or (p.has("variant") and p.takes == "Number")
                         or (p.has("result") and p.takes == "Variable")
                         or (p.has("super") and not p.has("memberOf"))]
    if feature.variadic is not None:
        for index, p in enumerate(feature.parameters):
            is_var_bind = (p.has("binds") and p.takes == "code"
                           and str(p.annotation("binds").values[0]) == feature.variadic)
            if ((p.kind == feature.variadic and p.takes == "value") or is_var_bind) and index not in feature.repeats:
                raise LanguageError(f"{where}: variadic parameter '{p.name}' must repeat in the pattern")
    feature.callee = next((i for i, p in enumerate(feature.parameters) if p.takes == "Function"
                           and i not in feature.unwritten and not (p.has("declares") or p.has("memberOf"))), None)
    # A parameter with a default value names the function that it is a parameter of.
    feature.calls = tuple(index for index, each in enumerate(feature.parameters) if each.takes == "Function"
                          and not each.has("declares") and not each.has("defaultValue"))
    feature.cast, feature.table = bool(implicit and "subtype" in implicit.words()), generated == "virtualTable"
    ends = ann("terminates")
    feature.exits = (ends is not None and not ends.values and not ends.named) or ann("exits") is not None
    feature.inherits = any(p.has("super") and not p.has("memberOf") for p in feature.parameters)
    positions = {index: position for position, index in enumerate(feature.order)}
    for index, parameter in enumerate(feature.parameters):
        named = [str(parameter.annotation(n).values[0]) for n in ("whenTrue", "whenFalse") if parameter.has(n)]
        position = positions.get(names.index(named[0])) if named else None
        if named and (len(named) > 1 or position is None or position >= positions.get(index, 0)
                      or feature.parameters[feature.order[position]].takes != "value"
                      or feature.condition not in (None, position)):
            raise LanguageError(f"{where}: @whenTrue and @whenFalse name one expression of the feature, which its "
                                f"pattern has before the parameters they are on")
        if named:
            feature.condition, parameter.guard = position, parameter.has("whenTrue")
    places = [index for index, parameter in enumerate(feature.parameters) if parameter.has("lvalue") or (
        parameter.has("declares") and parameter.takes == "Variable")]
    kept = [index for index, parameter in enumerate(feature.parameters) if parameter.has("retains") and places
            and parameter.kind in (feature.parameters[places[0]].kind, feature.parameters[places[0]].of)]
    feature.assigns = [] if syntax is shorthand else [
        (place, kept[0] if len(places) == len(kept) == 1 else None) for place in places]
    written = [index for index in range(len(feature.parameters)) if index not in feature.unwritten]
    if syntax is not None and sorted(feature.order) != written:
        raise LanguageError(f"{where}: its pattern names each of its parameters once, except the ones that no "
                            f"program writes")
    feature.accessor, feature.logic, feature.contract, feature.callable, feature.bounds, feature.proven = (
        next(iter(each.words())) if (each := ann(name)) is not None else ""
        for name in ("accessor", "logic", "contract", "callable", "bounds", "proven"))
    feature.closes, feature.constraint = ann("closes") is not None, ann("constraint") is not None
    feature.align_wrap, feature.mutating_wrap = ann("align") is not None, ann("mutating") is not None
    if (each := ann("exhaustive")) is not None and "wildcard" not in each.words():
        feature.scrutinee = next(i for i, p in enumerate(feature.parameters) if p.has("matches") and p.takes == "value")
    feature.effects = tuple(str(v) for v in ann("effect").values) if ann("effect") else ()
    feature.forbids = tuple(str(v) for v in ann("forbids").values) if ann("forbids") else ()
    feature.scoped = ann("scope") is not None
    feature.owns_result = ann("retains") is not None
    feature.counted = next((index for index, each in enumerate(feature.parameters) if each.has("counted")), None)
    if (handles := ann("handles")) is not None:
        feature.handles = (str(handles.values[0]), *(
            names.index(handles.named[key]) for key in ("guarded", "handlers", "cleanup")))
    if (weak := ann("weak")) is not None:
        feature.weak, feature.weak_category = True, str(weak.values[0]) if weak.values else None
    if (prv := ann("proven")) is not None:
        feature.otherwise = prv.named.get("otherwise")
    if (ar := ann("arity")) is not None:
        feature.exact[names.index(ar.values[0])] = ar.values[1]
    if (comp := ann("components")) is not None:
        feature.components = tuple(comp.texts())
        if any({len({*each}), len(each)} != {len(comp.text())} for each in feature.components):
            raise LanguageError(f"{where}: @components takes alphabets of one length, each letter once")
    feature.derives = parse_derives([each for each in feature.annotations if each.name == "derives"])
    # Qualify @prelude type names in the signature so they always refer to the prelude's own types.
    if feature.kind == VALUE:
        feature.result = language.qualify(feature.result)
    for parameter in feature.parameters:
        if parameter.takes == "value":
            parameter.kind = language.qualify(parameter.kind)
            if (pf := parameter.annotation("forbids")) is not None:
                parameter.kind = qualify_type(frozenset(str(v) for v in pf.values), parameter.kind)
        if parameter.of is not None:
            parameter.of = language.qualify(parameter.of)


def collect_variant_categories(features: list[Feature]) -> set[str]:
    """The categories that `@variant(category = ..., zeroCategory = ...)` names."""
    return {str(category) for feature in features for parameter in feature.parameters if parameter.has("variant")
            for category in parameter.annotation("variant").named.values()}
