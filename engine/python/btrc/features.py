"""Checks a language's features and parses each feature's pattern.

loader.py reads the files into declarations and features, and calls `resolve` on each feature
once every kind and type is known. Splitting this out keeps both files small.
"""

import re
import tomllib
from collections import Counter
from functools import cache

from .meta import META, parse_derives
from .reader import (GROUP, LENGTH, LITERAL, ONE, PATTERN, REPEAT, SEVERAL, Bare, Feature, LanguageError, parse_pattern,
                     part_literals, part_parameters, qualify_type)

ACCESS = ("public", "private")  # the annotations of a feature that says who can use what its code declares
VALUE = "Expression"  # the kind of all code that has a type
TYPE = "Type"  # the kind of the code that writes a type


@cache
def rules() -> dict[str, list[tuple[int, str, str, str]]]:
    """What spec/schema/features.toml says, by the annotations that a rule is for: its place in the file, for which
    features it is, what they have to be, and the error if they aren't."""
    found: dict[str, list[tuple]] = {}
    for at, rule in enumerate(tomllib.loads((META.with_suffix("") / "features.toml").read_text())["rules"]):
        for each in rule[0].split(" or "):
            found.setdefault(re.match(r"@?(\w+)", each)[1], []).append((at, *rule))
    return found


def facts(feature: Feature) -> Counter[str]:
    """What that file can ask about a feature, each with the number of parameters for which it is so."""
    found = Counter({f"({', '.join(each.takes for each in feature.parameters)})": 1, feature.kind: 1})
    found["variadic"] += feature.variadic is not None
    found["generic"] += "<" in feature.result
    found["all value"] += all(each.takes == "value" for each in feature.parameters)
    for each in feature.annotations:
        found.update([f"@{each.name}", *(f"@{each.name}({word})" for word in each.words()),
                      *(f"@{each.name}.{key}" for key in each.named)])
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


def check_needs(feature: Feature, where: str) -> None:
    """Refuses an annotation on a feature that isn't what spec/schema/features.toml says it has to be."""
    names = {each.name for owner in (feature, *feature.parameters) for each in owner.annotations}
    asked = sorted({rule for name in names for rule in rules().get(name, ())})
    found = facts(feature) if asked else {}

    def holds(what: str) -> bool:
        return any(all(found[part] == count if count is not None else found[part] for part, count in one)
                   for one in parts(what))

    for _, on, needs, says in asked:
        if holds(on) and not holds(needs):
            said = feature.annotation(on.lstrip("@").partition(" ")[0])
            raise LanguageError(f"{where}: {says.replace('{word}', next(iter(said.words()), '') if said else '')}")


def resolve(language, feature: Feature, split, a) -> None:
    """Checks a feature's declaration and works out its kind and the parts of its pattern."""
    where, ann = f"{feature.where}: '{feature.name}'", feature.annotation
    shorthand, implicit, setter, error = (ann(n) for n in ("reducible", "coercion", "assignTarget", "compileError"))
    syntax, overload, gen = ann("irreducible") or shorthand, ann("overload"), ann("synthesized")
    for each in (implicit, gen, ann("accessor"), ann("logic"), ann("exits"), ann("exhaustive"),
                 ann("effect"), ann("forbids"), ann("contract"), ann("callable"), ann("bounds"), ann("proven")):
        if each is not None and len(each.words()) != len(each.values):
            raise LanguageError(f"{where}: @{each.name} takes a word")
    generated = feature.generated = next(iter(gen.words())) if gen is not None else ""
    added = bool(implicit) + bool(setter) + bool(generated)
    if (syntax is None) == (added == 0) or added > 1 or (feature.body is None) != (shorthand is None or bool(error)):
        raise LanguageError(f"{where} is a @reducible with a body, or an @irreducible, a @coercion, an "
                            f"@assignTarget or a @synthesized feature without one")
    feature.precedence = syntax.number("precedence") if syntax else None
    feature.right = syntax is not None and "right" in syntax.words()
    feature.language = language
    generics = {**language.generic, **language.prelude_generic}
    if feature.result in generics and feature.of:  # an expression of a generic type: `Optional<T>`
        feature.result, feature.of = f"{feature.result}<{feature.of}>", None
    if feature.result == "Function":
        if overload is None or syntax is shorthand or feature.parameters:
            raise LanguageError(f"{where}: a feature returning `Function` is an @irreducible @overload feature "
                                f"with no parameters")
        if feature.of is not None and not language.typed(feature.of, feature.generics):
            raise LanguageError(f"{where}: its result, {feature.of}, is no type or type parameter")
        feature.kind = "Function"
    elif feature.result == "Arguments":
        if feature.annotation("namedArgument") is None or syntax is shorthand:
            raise LanguageError(f"{where}: a feature returning `Arguments` is an @irreducible @namedArgument feature")
        feature.kind, feature.named_argument = "Arguments", True
    elif (feature.result == TYPE) != (feature.of is not None) or (feature.of and syntax is shorthand):
        raise LanguageError(f"{where}: a feature that writes a type is an @irreducible feature with result `Type<T>`")
    else:
        feature.kind = VALUE
        if feature.result in language.kinds or feature.result == TYPE:
            feature.kind = feature.result
        elif not language.typed(feature.result, feature.generics):
            raise LanguageError(f"{where}: its result, {feature.result}, is no node, type or type parameter")
    if overload is not None:
        texts, category = overload.texts(), overload.named.get("category")
        if feature.kind == "Function":
            if not texts or len(texts) != len(overload.values) or (
                    category is not None and not isinstance(category, str)):
                raise LanguageError(f"{where}: @overload on a `Function` feature names one or more pattern strings")
            feature.overloads = tuple(texts)
            feature.overload_category = str(category) if category is not None else None
        elif (shorthand is not None or feature.kind != VALUE) and not overload.named and (
                overload.words() == {*overload.values} <= {"last"}):
            feature.derived, feature.last = True, bool(overload.values)
        else:
            raise LanguageError(f"{where}: @overload on a feature goes on a `Function` feature with pattern strings, "
                                f"or on a @reducible expression with no value but `last`")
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
        if parameter.kind in generics and parameter.of:
            parameter.kind, parameter.of = f"{parameter.kind}<{parameter.of}>", None
        typed = language.typed(parameter.kind, feature.generics)
        parameter.takes = "code" if parameter.kind in language.kinds else "value" if typed else parameter.kind
        known = parameter.of is None or language.typed(parameter.of, feature.generics)
        if not (typed or parameter.kind in language.kinds or parameter.kind in language.meta.kinds) or not known:
            raise LanguageError(f"{where}: the node of '{parameter.name}' is no node, type or type parameter")
        language.meta.check(parameter.annotations, parameter.takes)
        modules = [each.name for each in feature.parameters if each.kind == "Module" and each is not parameter]
        for n, ok, m in (("memberOf", [*names, *feature.generics], " or a type parameter"), ("whenTrue", names, ""),
                         ("whenFalse", names, ""), ("inside", modules, ", a `Module`")):
            if parameter.has(n) and str(parameter.annotation(n).values[0]) not in ok:
                raise LanguageError(f"{where}: @{n} names another of its parameters{m}")
        if (binds := parameter.annotation("binds")) is not None:
            if parameter.takes == "Number":
                if binds.values:
                    raise LanguageError(f"{where}: @binds on a `Number` parameter takes no values")
            else:
                fn_names = [p.name for p in feature.parameters if p.kind == "Function"]
                if (len(binds.values) != 1 or len(binds.words()) != 1
                        or str(binds.values[0]) not in [*feature.generics, *fn_names]):
                    raise LanguageError(f"{where}: @binds names a type parameter or a `Function` parameter")
        if (sub := parameter.annotation("subtype")) is not None:
            if len(sub.words()) != 1 or not language.typed(str(sub.values[0]), {}):
                raise LanguageError(f"{where}: @subtype names a declared type")
            parameter.subtype = language.qualify(str(sub.values[0]))
        for ename in ("effect", "forbids"):
            if (eann := parameter.annotation(ename)) is not None and len(eann.words()) != len(eann.values):
                raise LanguageError(f"{where}: @{ename} takes a word")
        if parameter.has("extends") and parameter.annotation("extends").values:
            raise LanguageError(f"{where}: @extends on a `Type` parameter takes no values")
    declares = feature.declares = [each.takes for each in feature.parameters if each.has("declares")]
    takes = [each.takes for each in feature.parameters]
    if generated:
        k, r = [(e.takes, e.kind, e.of) for e in feature.parameters], feature.result
        ok, desc = {
            "temporary": (len(k) == 3 and k[0][::2] == ("Variable", k[1][1]) and k[2][:2] == ("value", r),
                          "`T name<T, V>(Variable<V> name, V value, T result)`"),
            "sequence": (feature.kind == VALUE and len(k) == 2 and k[0][0] == "value" and k[1][:2] == ("value", r),
                         "`T name<A, T>(A first, T result)`"),
            "defaultArgument": (feature.kind == VALUE and takes == ["Function", "Number"] and k[0][2] == r,
                                "`T name<T>(Function<T> owner, Number index)`"),
            "virtualTable": (takes in ([TYPE, "Number"], ["Function"]),
                             "`Node name<T>(Type<T> type, Number first)` or `Node name<R>(Function<R> function)`"),
            "unreachable": (not takes and feature.kind in language.kinds, "`Node name()`"),
            "cell": (feature.kind == VALUE and len(k) == 1 and k[0][:2] == ("value", r), "`T name<T>(T value)`"),
        }[generated]
        if not ok:
            raise LanguageError(f"{where}: a @synthesized({generated}) feature is {desc}")
    feature.error = error.texts() if error and shorthand else None  # an overload that is an error to use
    parse_pattern(feature, syntax, names, where)
    check_needs(feature, where)
    if (contextual := feature.annotation("contextual")) is not None:
        texts, literals = contextual.texts(), set(part_literals(feature.parts))
        if len(texts) != len(contextual.values) or any(not t.isidentifier() or t not in literals for t in texts):
            raise LanguageError(f"{where}: @contextual names identifier literals from the feature's pattern")
        feature.contextual = frozenset(texts)
    feature.default_argument, feature.default_value = generated == "defaultArgument", ann("defaultValue") is not None
    feature.loops = any(p.has("loop") for p in feature.parameters)
    feature.endless = next((str(each) for p in feature.parameters if p.has("loop")
                            for each in p.annotation("loop").values), "")
    if setter:
        feature.setter_for = str(setter.values[0])
        feature.part, feature.part_call = setter.named.get("part"), setter.named.get("around")
    feature.unwritten = [index for index, p in enumerate(feature.parameters)
                         if any(p.has(a) for a in ("self", "virtual", "count", "context", "overload", "defaultValue",
                                                   "components", "place", "typeName", "parts", "tests"))
                         or (p.has("binds") and p.takes == "Number")
                         or (p.has("variant") and p.takes == "Number")
                         or (p.has("result") and p.takes == "Variable")
                         or (p.has("super") and not p.has("memberOf"))]
    feature.repeats |= {index for index, p in enumerate(feature.parameters) if p.has("parts") or p.has("tests")}
    if (var_ann := ann("variant")) is not None and var_ann.named:
        raise LanguageError(f"{where}: @variant on a feature takes no named values")
    if feature.variadic is not None:
        for index, p in enumerate(feature.parameters):
            is_var_bind = (p.has("binds") and p.takes == "code"
                           and str(p.annotation("binds").values[0]) == feature.variadic)
            if ((p.kind == feature.variadic and p.takes == "value") or is_var_bind) and index not in feature.repeats:
                raise LanguageError(f"{where}: variadic parameter '{p.name}' must repeat in the pattern")
    feature.callee = next((i for i, p in enumerate(feature.parameters) if p.takes == "Function"
                           and i not in feature.unwritten and not (p.has("declares") or p.has("memberOf"))), None)
    feature.cast, feature.table = bool(implicit and "subtype" in implicit.words()), generated == "virtualTable"
    ends = ann("terminates")
    feature.exits = (ends is not None and not ends.values and not ends.named) or ann("exits") is not None
    feature.inherits = any(p.has("super") and not p.has("memberOf") for p in feature.parameters)
    for index, parameter in enumerate(feature.parameters):
        if parameter.has("count"):
            target = str(parameter.annotation("count").values[0])
            other = names.index(target) if target in names else -1
            if other in (-1, index) or not (other in feature.repeats or feature.parameters[other].takes == "String"
                                            or parameter.of in split(feature.parameters[other].kind)[1]):
                raise LanguageError(f"{where}: @count names another parameter that repeats or is a `String`")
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
    if (rc := feature.annotation("referenceCounted")) is not None:
        code_names = {p.name for p in feature.parameters if p.takes == "code"}
        if len(rc.words()) != len(rc.values) or any(str(v) not in code_names for v in rc.values):
            raise LanguageError(f"{where}: @referenceCounted on a feature names its code parameters")
    said = feature.annotation("default")
    if said and (said.named or shorthand or not set(feature.order) <= feature.repeats):
        raise LanguageError(f"{where}: a @default feature is an @irreducible feature that a program can write with "
                            f"nothing in it: each parameter in its pattern repeats")
    for name in ("terminates", "narrows"):
        if (ann_obj := feature.annotation(name)) is None:
            continue
        for value in ann_obj.values:
            if value not in names:
                raise LanguageError(f"{where}: @{name} names its parameters, and '{value}' isn't one")
        if name == "terminates" and "all" in ann_obj.named:
            raw_target = ann_obj.named["all"]
            target = str(raw_target)
            if (ann_obj.values or not isinstance(raw_target, Bare) or target not in names
                    or names.index(target) not in feature.repeats
                    or feature.parameters[names.index(target)].takes != "code"):
                raise LanguageError(f"{where}: @terminates(all = ...) names a repeating code parameter")
    if (each := ann("exhaustive")) is not None and "wildcard" not in each.words():
        feature.scrutinee = next(i for i, p in enumerate(feature.parameters) if p.has("matches") and p.takes == "value")
    feature.effects = tuple(str(v) for v in ann("effect").values) if ann("effect") else ()
    feature.forbids = tuple(str(v) for v in ann("forbids").values) if ann("forbids") else ()
    feature.scoped = ann("scope") is not None
    feature.owns_result = ann("retains") is not None
    feature.counted = next((index for index, each in enumerate(feature.parameters) if each.has("counted")), None)
    if (handles := ann("handles")) is not None:
        slots = [handles.named.get(k) for k in ("guarded", "handlers", "cleanup")]
        if (len(handles.words()) != 1 or any(not isinstance(s, Bare) or str(s) not in names for s in slots)
                or len({str(s) for s in slots}) != 3):
            raise LanguageError(f"{where}: @handles names an effect and distinct `guarded`, `handlers`, `cleanup`")
        g_idx, h_idx, c_idx = (names.index(str(s)) for s in slots)
        if (any(feature.parameters[i].takes != "code" for i in (g_idx, h_idx, c_idx))
                or h_idx not in feature.repeats or c_idx not in feature.repeats):
            raise LanguageError(f"{where}: @handles `guarded`, `handlers`, `cleanup` are code parameters "
                                f"(with `handlers` and `cleanup` repeating)")
        feature.handles = (str(handles.values[0]), g_idx, h_idx, c_idx)
    if (weak := ann("weak")) is not None:
        if weak.values and (len(weak.words()) != 1 or str(weak.values[0]) not in language.categories):
            raise LanguageError(f"{where}: @weak names a declared category")
        feature.weak, feature.weak_category = True, str(weak.values[0]) if weak.values else None
    if (prv := ann("proven")) is not None:
        feature.otherwise = prv.named.get("otherwise")
    if (ar := ann("arity")) is not None:
        pname, count = ar.values
        if (feature.body is not None or not isinstance(pname, Bare) or type(count) is not int or count < 0
                or str(pname) not in names or names.index(str(pname)) not in feature.repeats):
            raise LanguageError(f"{where}: @arity names a repeating parameter and a positive count on @irreducible")
        feature.exact[names.index(str(pname))] = count
    comp_params = [p for p in feature.parameters if p.has("components")]
    if (comp := ann("components")) is not None:
        texts = comp.texts()
        has_field = any(p.takes == "Field" and p.has("memberOf") for p in feature.parameters)
        if (feature.body is not None or not texts or len(texts) != len(comp.values) or not texts[0]
                or any(len(t) != len(texts[0]) or len(set(t)) != len(t) for t in texts)
                or not comp_params or not has_field):
            raise LanguageError(f"{where}: @components takes equal-length component alphabets, a `@memberOf` `Field`, "
                                f"and `@components` `Number` parameters on @irreducible")
        feature.components = tuple(texts)
    feature.derives = parse_derives([each for each in feature.annotations if each.name == "derives"], where)
    # Qualify @prelude type names in the signature so they always refer to the prelude's own types.
    if feature.kind == VALUE:
        feature.result = language.qualify(feature.result)
    for parameter in feature.parameters:
        if parameter.has("trace") and (parameter.has("declares") or not parameter.has("memberOf")):
            raise LanguageError(f"{where}: @trace goes on a `@memberOf` `Field` parameter")
        if parameter.takes == "value":
            parameter.kind = language.qualify(parameter.kind)
            if (pf := parameter.annotation("forbids")) is not None:
                parameter.kind = qualify_type(frozenset(str(v) for v in pf.values), parameter.kind)
        if parameter.of is not None:
            parameter.of = language.qualify(parameter.of)


def collect_variant_categories(features: list[Feature]) -> set[str]:
    """Validates and returns category names referenced by `@variant(category=..., zeroCategory=...)`."""
    found: set[str] = set()
    for f in features:
        for p in f.parameters:
            if p.has("variant"):
                for key in ("category", "zeroCategory"):
                    if key in p.annotation("variant").named:
                        cat = p.annotation("variant").named[key]
                        if not isinstance(cat, Bare):
                            raise LanguageError(f"{f.where}: '{f.name}': @variant `{key}` is a category name")
                        found.add(str(cat))
    return found
