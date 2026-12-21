"""Checks a language's features and parses each feature's pattern.

loader.py reads the files into declarations and features, and calls `resolve` on each feature
once every kind and type is known. Splitting this out keeps both files small.
"""

from __future__ import annotations

import re

from .reader import Bare, Feature, LanguageError

PATTERN = re.compile(r'[A-Za-z_]\w*"|@?[A-Za-z_]\w*|\.\.\.|\[\[|\]\]|[()\[\]{},;]|[^\s\w()\[\]{},;]+')
# A pattern's parts: (LITERAL, text), (ONE, parameter), (SEVERAL, parameter, separator) and (REPEAT, inner, separator).
LITERAL, ONE, SEVERAL, REPEAT = range(4)
GROUP = ("[[", "]]")  # around the parts of a pattern that a program can leave out
ACCESS = ("exported", "private")  # the annotations of a feature that says who can use what its code declares
VALUE = "Expression"  # the kind of all code that has a type
TYPE = "Type"  # the kind of the code that writes a type


def resolve(language, feature: Feature, split, a) -> None:
    """Checks a feature's declaration and works out its kind and the parts of its pattern."""
    where, ann = f"{feature.where}: '{feature.name}'", feature.annotation
    shorthand, implicit, setter, error = (ann(n) for n in ("shorthand", "implicit", "setter", "error"))
    syntax, overload, gen = ann("core") or shorthand, ann("overload"), ann("generated")
    for each in (implicit, gen, ann("accessor"), ann("logic"), ann("leaves"), ann("exhaustive"),
                 ann("effect"), ann("forbids"), ann("contract"), ann("callable")):
        if each is not None and len(each.words()) != len(each.values):
            raise LanguageError(f"{where}: @{each.name} takes a word")
    generated = feature.generated = next(iter(gen.words())) if gen is not None else ""
    added = bool(implicit) + bool(setter) + bool(generated)
    if (syntax is None) == (added == 0) or added > 1 or (feature.body is None) != (shorthand is None or bool(error)):
        raise LanguageError(f"{where} is a @shorthand with a body, or a @core, an @implicit, a @setter or a "
                            f"@generated feature without one")
    feature.precedence = syntax.number("precedence") if syntax else None
    feature.right = syntax is not None and "right" in syntax.words()
    feature.language = language
    generics = {**language.generic, **language.prelude_generic}
    if feature.result in generics and feature.of:  # an expression of a generic type: `Optional<T>`
        feature.result, feature.of = f"{feature.result}<{feature.of}>", None
    if feature.result == "Function":
        if overload is None or syntax is shorthand or feature.parameters:
            raise LanguageError(f"{where}: a feature returning `Function` is a @core @overload feature with no "
                                f"parameters")
        if feature.of is not None and not language.typed(feature.of, feature.generics):
            raise LanguageError(f"{where}: its result, {feature.of}, is no type or type parameter")
        feature.kind = "Function"
    elif feature.result == "Arguments":
        if feature.annotation("namedArgument") is None or syntax is shorthand:
            raise LanguageError(f"{where}: a feature returning `Arguments` is a @core @namedArgument feature")
        feature.kind, feature.named_argument = "Arguments", True
    elif (feature.result == TYPE) != (feature.of is not None) or (feature.of and syntax is shorthand):
        raise LanguageError(f"{where}: a feature that writes a type is a @core feature with the result `Type<T>`")
    else:
        feature.kind = VALUE
        if feature.result in language.kinds or feature.result == TYPE:
            feature.kind = feature.result
        elif not language.typed(feature.result, feature.generics):
            raise LanguageError(f"{where}: its result, {feature.result}, is no kind, type or type parameter")
    if overload is not None:
        texts, category = overload.texts(), overload.named.get("category")
        if feature.kind == "Function":
            if not texts or len(texts) != len(overload.values) or (
                    category is not None and not isinstance(category, str)):
                raise LanguageError(f"{where}: @overload on a `Function` feature names one or more pattern strings")
            feature.overloads = tuple(texts)
            feature.overload_category = str(category) if category is not None else None
        elif shorthand is not None and feature.kind == VALUE and not overload.values and not overload.named:
            feature.derived = True
        else:
            raise LanguageError(f"{where}: @overload on a feature goes on a `Function` feature with pattern strings, "
                                f"or on a @shorthand expression with no values")
    if feature.kind in language.lowers and shorthand is None:
        raise LanguageError(f"{where}: every feature of '{feature.kind}' is a @shorthand")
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
                p.of for p in feature.parameters if p.kind == TYPE or (p.kind in language.kinds and p.of is not None)):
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
            raise LanguageError(f"{where}: the kind of '{parameter.name}' is no kind, type or type parameter")
        language.meta.check(parameter.annotations, parameter.takes)
        modules = [each.name for each in feature.parameters if each.kind == "Module" and each is not parameter]
        for name, allowed, more in (("memberOf", [*names, *feature.generics], " or a type parameter"),
                                    ("where", names, ""), ("unless", names, ""), ("inside", modules, ", a `Module`")):
            if parameter.has(name) and str(parameter.annotation(name).values[0]) not in allowed:
                raise LanguageError(f"{where}: @{name} names another of its parameters{more}")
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
    if implicit and (feature.kind != VALUE or [each.takes for each in feature.parameters] != ["value"]):
        raise LanguageError(f"{where}: an @implicit feature is an expression made from one expression")
    declares = feature.declares = [each.takes for each in feature.parameters if each.has("declares")]
    if feature.annotation("native") and feature.kind != VALUE and ("Function" not in declares or any(
            each.has("body") for each in feature.parameters)):
        raise LanguageError(f"{where}: a @native feature declares a function, and has no @body")
    takes = [each.takes for each in feature.parameters]
    access = [name for name in ACCESS if ann(name) is not None]
    if len(access) > 1 or (access and not declares and "code" not in takes):
        raise LanguageError(f"{where}: a feature has one of @exported and @private, for what its code declares")
    if ann("inline") is not None and "code" not in takes:
        raise LanguageError(f"{where}: @inline goes on a feature that wraps a declaration")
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
                             "`Kind name<T>(Type<T> type, Number first)` or `Kind name<R>(Function<R> function)`"),
            "unreachable": (not takes and feature.kind in language.kinds, "`Kind name()`"),
            "cell": (feature.kind == VALUE and len(k) == 1 and k[0][:2] == ("value", r), "`T name<T>(T value)`"),
        }[generated]
        if not ok:
            raise LanguageError(f"{where}: a @generated({generated}) feature is {desc}")
    if error and not (shorthand or (implicit and "narrowed" in implicit.words())):
        raise LanguageError(f"{where}: @error goes on an @implicit(narrowed) feature, or on a @shorthand in place "
                            f"of its body")
    feature.error = error.texts() if error and shorthand else None  # an overload that is an error to use
    parse_pattern(feature, syntax, names, where)
    if (contextual := feature.annotation("contextual")) is not None:
        texts, literals = contextual.texts(), set(part_literals(feature.parts))
        if len(texts) != len(contextual.values) or any(not t.isidentifier() or t not in literals for t in texts):
            raise LanguageError(f"{where}: @contextual names identifier literals from the feature's pattern")
        feature.contextual = frozenset(texts)
    if (acc := ann("accessor")) is not None:
        has_fn_member = any(p.takes == "Function" and p.has("memberOf") for p in feature.parameters)
        if not ("code" in takes or "Function" in declares or has_fn_member):
            raise LanguageError(f"{where}: @accessor goes on a wrapper feature or a feature accessing a `Function`")
        feature.accessor = next(iter(acc.words()))
    if feature.annotation("namedArgument") is not None and (not feature.named_argument or takes != ["Name", "value"]):
        raise LanguageError(f"{where}: a @namedArgument feature is `Arguments name<T>(Name name, T value)`")
    feature.default_argument, feature.default_value = generated == "defaultArgument", ann("defaultValue") is not None
    if feature.default_value and ("Variable" not in declares or "value" not in takes):
        raise LanguageError(f"{where}: @defaultValue goes on a feature that declares a `Variable` with a value")
    if any(p.has("defaultValue") for p in feature.parameters) and not feature.default_value:
        raise LanguageError(f"{where}: @defaultValue on a parameter goes on a @defaultValue feature")
    feature.loops = any(p.has("loop") for p in feature.parameters)
    feature.setter_for = str(setter.values[0]) if setter else None
    if setter and feature.kind != VALUE:
        raise LanguageError(f"{where}: a @setter feature is an expression")
    feature.unwritten = [index for index, p in enumerate(feature.parameters)
                         if any(p.has(a) for a in ("self", "virtual", "count", "given", "overload", "defaultValue"))
                         or (p.has("binds") and p.takes == "Number")
                         or (p.has("variant") and p.takes == "Number")
                         or (p.has("result") and p.takes == "Variable")
                         or (p.has("extended") and not p.has("memberOf"))]
    if (var_ann := ann("variant")) is not None and var_ann.named:
        raise LanguageError(f"{where}: @variant on a feature takes no named values")
    underlying = [p for p in feature.parameters if p.has("underlying")]
    if len(underlying) > 1 or (underlying and "TypeName" not in declares):
        raise LanguageError(f"{where}: @underlying goes once on a feature that declares a type")
    has_member = any(p.has("memberOf") for p in feature.parameters)
    for p in feature.parameters:
        if p.has("variant") and "category" in p.annotation("variant").named and "TypeName" not in declares:
            raise LanguageError(f"{where}: @variant(category = ...) goes on a feature that declares a type")
        if p.has("variant") and p.takes == "Number" and not (
                "TypeName" in declares or var_ann is not None or has_member):
            raise LanguageError(f"{where}: @variant on a `Number` parameter needs a type, @variant, or @memberOf")
    if feature.variadic is not None:
        for index, p in enumerate(feature.parameters):
            is_var_bind = (p.has("binds") and p.takes == "code"
                           and str(p.annotation("binds").values[0]) == feature.variadic)
            if ((p.kind == feature.variadic and p.takes == "value") or is_var_bind) and index not in feature.repeats:
                raise LanguageError(f"{where}: variadic parameter '{p.name}' must repeat in the pattern")
    feature.callee = next((i for i, p in enumerate(feature.parameters) if p.takes == "Function"
                           and i not in feature.unwritten and not (p.has("declares") or p.has("memberOf"))), None)
    feature.cast, feature.table = bool(implicit and "subtype" in implicit.words()), generated == "virtualTable"
    ends = ann("ends")
    feature.exits = (ends is not None and not ends.values and not ends.named) or ann("leaves") is not None
    feature.inherits = any(p.has("extended") and not p.has("memberOf") for p in feature.parameters)
    for index, parameter in enumerate(feature.parameters):
        if parameter.has("count"):
            target = str(parameter.annotation("count").values[0])
            other = names.index(target) if target in names else -1
            if other in (-1, index) or not (other in feature.repeats or feature.parameters[other].takes == "String"):
                raise LanguageError(f"{where}: @count names another parameter that repeats or is a `String`")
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
    if (rc := feature.annotation("referenceCounted")) is not None:
        if "TypeName" not in declares:
            raise LanguageError(f"{where}: @referenceCounted goes on a feature that declares a type")
        code_names = {p.name for p in feature.parameters if p.takes == "code"}
        if len(rc.words()) != len(rc.values) or any(str(v) not in code_names for v in rc.values):
            raise LanguageError(f"{where}: @referenceCounted on a feature names its code parameters")
    if feature.annotation("default") and (shorthand or not set(feature.order) <= feature.repeats):
        raise LanguageError(f"{where}: a @default feature is a @core feature that a program can write with "
                            f"nothing in it: each parameter in its pattern repeats")
    for name in ("ends", "narrows"):
        if (ann_obj := feature.annotation(name)) is None:
            continue
        for value in ann_obj.values:
            if value not in names:
                raise LanguageError(f"{where}: @{name} names its parameters, and '{value}' isn't one")
        if name == "ends" and "all" in ann_obj.named:
            raw_target = ann_obj.named["all"]
            target = str(raw_target)
            if (ann_obj.values or not isinstance(raw_target, Bare) or target not in names
                    or names.index(target) not in feature.repeats
                    or feature.parameters[names.index(target)].takes != "code"):
                raise LanguageError(f"{where}: @ends(all = ...) names a repeating code parameter")
    scrut = next((i for i, p in enumerate(feature.parameters) if p.has("matches") and p.takes == "value"), None)
    arms = any(p.has("matches") and p.takes == "code" and i in feature.repeats
               for i, p in enumerate(feature.parameters))
    exh = ann("exhaustive")
    if exh is not None and "wildcard" not in exh.words():
        if scrut is None or not arms:
            raise LanguageError(f"{where}: @exhaustive requires a @matches value and a repeating @matches code "
                                f"parameter")
        feature.scrutinee = scrut
    elif scrut is not None and arms:
        raise LanguageError(f"{where}: @matches value and code parameters require @exhaustive")
    expressions = [parameter.takes == "value" for parameter in feature.parameters]
    if feature.annotation("narrows") and not all(expressions):
        raise LanguageError(f"{where}: @narrows goes on a feature whose parameters are expressions")
    if (logic := feature.annotation("logic")) is not None:
        feature.logic = next(iter(logic.words()))
        if not (all(expressions) and (feature.logic != "negation" or len(expressions) == 1)):
            raise LanguageError(f"{where}: @logic({feature.logic}) goes on a feature whose parameters are "
                                f"{'one expression' if feature.logic == 'negation' else 'expressions'}")
    feature.effects = tuple(str(v) for v in ann("effect").values) if ann("effect") else ()
    feature.forbids = tuple(str(v) for v in ann("forbids").values) if ann("forbids") else ()
    feature.scoped = ann("scope") is not None
    feature.owns_result = ann("retains") is not None
    if feature.owns_result and feature.kind != VALUE:
        raise LanguageError(f"{where}: @retains on a feature goes on an expression")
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
    if (contract := ann("contract")) is not None:
        feature.contract = next(iter(contract.words()))
        has_val = sum(1 for p in feature.parameters if p.takes == "value") == 1
        has_wrap = any(p.takes == "code" and p.kind == feature.kind for p in feature.parameters)
        res_vars = [p for p in feature.parameters if p.has("result") and p.takes == "Variable"]
        if not (has_val and has_wrap) or len(res_vars) != (1 if feature.contract == "postcondition" else 0):
            raise LanguageError(f"{where}: @contract({feature.contract}) wraps code with one condition"
                                f"{' and one @result Variable' if feature.contract == 'postcondition' else ''}")
    elif any(p.has("result") and p.takes == "Variable" for p in feature.parameters):
        raise LanguageError(f"{where}: @result on a `Variable` goes on a @contract(postcondition) feature")
    if (call := ann("callable")) is not None:
        feature.callable = next(iter(call.words()))
        has_var = feature.variadic is not None
        has_gen = "<" in feature.result
        ok_call = feature.kind == VALUE and shorthand is None and has_var and {
            "expression": (has_gen and sum(p.has("body") and p.takes == "value" for p in feature.parameters) == 1
                           and sum(not p.has("body") and p.takes == "code" for p in feature.parameters) == 1),
            "statements": (has_gen and sum(p.has("body") and p.takes == "code" for p in feature.parameters) == 1
                           and sum(not p.has("body") and p.takes == "code" for p in feature.parameters) == 1),
            "reference": (has_gen
                          and sum(p.takes == "Function" and not p.has("declares") for p in feature.parameters) == 1),
            "bound": (has_gen and sum(p.takes == "Function" and p.has("memberOf") for p in feature.parameters) == 1
                      and "value" in takes),
            "apply": (any(p.takes == "value" and p.kind == feature.variadic for p in feature.parameters)
                      and any(p.takes == "value" and p.kind != feature.variadic for p in feature.parameters)),
        }[feature.callable]
        if not ok_call:
            raise LanguageError(f"{where}: @callable({feature.callable}) doesn't match this feature's signature")
    if (weak := ann("weak")) is not None:
        if weak.values and (len(weak.words()) != 1 or str(weak.values[0]) not in language.categories):
            raise LanguageError(f"{where}: @weak names a declared category")
        if "Variable" not in declares and "code" not in takes:
            raise LanguageError(f"{where}: @weak goes on a wrapper or a variable declaration")
        feature.weak, feature.weak_category = True, str(weak.values[0]) if weak.values else None
    if ann("closes") is not None:
        if "code" not in takes:
            raise LanguageError(f"{where}: @closes goes on a feature that wraps a member, signature or parameter")
        feature.closes = True
    # Qualify @prelude type names in the signature so they always refer to the prelude's own types.
    if feature.kind == VALUE:
        feature.result = language.qualify(feature.result)
    for parameter in feature.parameters:
        if parameter.takes == "value":
            parameter.kind = language.qualify(parameter.kind)
        if parameter.of is not None:
            parameter.of = language.qualify(parameter.of)


def part_parameters(part: tuple) -> list[int]:
    """The parameter indices inside one pattern part."""
    if part[0] == REPEAT:
        return [each[1] for each in part[1] if each[0] != LITERAL]
    return [part[1]] if part[0] != LITERAL else []


def part_literals(parts: list[tuple]) -> list[str]:
    """Every literal keyword or symbol in a feature's pattern, including separators and repeating groups."""
    found = []
    for part in parts:
        found += [each[1] for each in part[1] if each[0] == LITERAL] if part[0] == REPEAT else []
        if part[0] != ONE and part[-1] is not None:
            found.append(part[-1])
    return found


def parse_pattern(feature: Feature, syntax, names: list[str], where: str) -> None:
    """Breaks a feature's pattern string into literals, parameters, optional groups and repeats."""
    parts, opened = feature.parts, None
    words, position = PATTERN.findall(syntax.text() if syntax else ""), 0
    while position < len(words):
        word = words[position]
        if word in GROUP:
            if (word == GROUP[0]) != (opened is None) or opened == len(parts):
                raise LanguageError(f"{where}: `[[` and `]]` go around a part of the pattern that a program "
                                    f"can leave out, and not inside one another")
            if opened is None:
                opened = len(parts)
            elif position + 1 < len(words) and words[position + 1] == "...":
                parts[opened:], opened, position = [repeat_group(parts[opened:], None, where)], None, position + 2
                continue
            elif (position + 2 < len(words) and words[position + 2] == "..."
                  and words[position + 1] not in GROUP and words[position + 1] not in names):
                parts[opened:] = [repeat_group(parts[opened:], words[position + 1], where)]
                opened, position = None, position + 3
                continue
            else:
                feature.groups.append((opened, len(parts)))
                opened = None
        elif word != "...":
            parts.append((ONE, names.index(word)) if word in names else (LITERAL, word))
        elif parts and parts[-1][0] == ONE:
            parts[-1] = (SEVERAL, parts[-1][1], None)
        elif len(parts) > 1 and parts[-1][0] == LITERAL and parts[-2][0] == ONE:
            parts[-2:] = [(SEVERAL, parts[-2][1], parts[-1][1])]
        else:
            raise LanguageError(f"{where}: `...` follows a parameter, or a parameter and its separator")
        position += 1
    if opened is not None:
        raise LanguageError(f"{where}: `[[` has no `]]`")
    feature.order = [index for part in feature.parts for index in part_parameters(part)]
    feature.repeats = {index for pos, part in enumerate(parts) for index in part_parameters(part)
                       if part[0] in (SEVERAL, REPEAT) or feature.optional(pos)}
    for parameter in (feature.parameters[index] for index in feature.repeats):
        if parameter.has("declares") or parameter.takes in ("Variable", "Function", "Name", "Character"):
            raise LanguageError(f"{where}: '{parameter.name}' is one name, so its pattern has it once and not "
                                f"in a part that a program can leave out")
    for index, parameter in enumerate(feature.parameters):
        before = [each.takes for each in feature.parameters[:index] if not each.has("declares")]
        if parameter.takes in ("Arguments", "TypeArguments") and (
                index not in feature.repeats or "Function" not in before):
            raise LanguageError(f"{where}: `{parameter.takes}` repeats, as `{parameter.name}, ...` does, and comes "
                                f"after the `Function` parameter that names the function they are for")
    literals = [part[1] for index, part in enumerate(parts) if part[0] == LITERAL and not feature.optional(index)]
    leading = []  # the words the pattern starts with, and the dots between them, as in `Console.print`
    for part in feature.parts:
        if part[0] != LITERAL or not (part[1] == "." or part[1][0].isalpha()):
            break
        leading.append(part[1])
    feature.label = "".join(leading) or (literals[0] if literals else feature.name)


def repeat_group(inner: list[tuple], separator: str | None, where: str) -> tuple:
    """Validates a repeating `[[...]]` group of literals and parameters."""
    if not any(each[0] == ONE for each in inner) or any(each[0] not in (LITERAL, ONE) for each in inner):
        raise LanguageError(f"{where}: a repeating `[[...]]` group holds parameters and literals")
    return REPEAT, tuple(inner), separator
