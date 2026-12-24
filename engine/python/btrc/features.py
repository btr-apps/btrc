"""Checks a language's features and parses each feature's pattern.

loader.py reads the files into declarations and features, and calls `resolve` on each feature
once every kind and type is known. Splitting this out keeps both files small.
"""

from .meta import read_feature_meta
from .reader import (GROUP, LENGTH, LITERAL, ONE, PATTERN, REPEAT, SEVERAL, Bare, Feature, LanguageError, parse_pattern,
                     part_literals, part_parameters, qualify_type)

ACCESS = ("public", "private")  # the annotations of a feature that says who can use what its code declares
VALUE = "Expression"  # the kind of all code that has a type
TYPE = "Type"  # the kind of the code that writes a type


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
        elif shorthand is not None and feature.kind in (VALUE, *language.lowers) and not overload.named and (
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
    if implicit and (feature.kind != VALUE or [each.takes for each in feature.parameters] != ["value"]):
        raise LanguageError(f"{where}: a @coercion feature is an expression made from one expression")
    declares = feature.declares = [each.takes for each in feature.parameters if each.has("declares")]
    if feature.annotation("native") and feature.kind != VALUE and ("Function" not in declares or any(
            each.has("body") for each in feature.parameters)) and [
            each.kind for each in feature.parameters] != [feature.kind]:
        raise LanguageError(f"{where}: a @native feature declares a function, and has no @body, or wraps a declaration")
    takes = [each.takes for each in feature.parameters]
    access = [name for name in ACCESS if ann(name) is not None]
    if len(access) > 1 or (access and takes and not declares and "code" not in takes):
        raise LanguageError(f"{where}: a feature has one of @{ACCESS[0]} and @{ACCESS[1]}, for what its code declares")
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
                             "`Node name<T>(Type<T> type, Number first)` or `Node name<R>(Function<R> function)`"),
            "unreachable": (not takes and feature.kind in language.kinds, "`Node name()`"),
            "cell": (feature.kind == VALUE and len(k) == 1 and k[0][:2] == ("value", r), "`T name<T>(T value)`"),
        }[generated]
        if not ok:
            raise LanguageError(f"{where}: a @synthesized({generated}) feature is {desc}")
    if error and not (shorthand or (implicit and "narrowed" in implicit.words())):
        raise LanguageError(f"{where}: @compileError goes on a @coercion(narrowed) feature, or on a @reducible in "
                            f"place of its body")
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
    feature.endless = next((str(each) for p in feature.parameters if p.has("loop")
                            for each in p.annotation("loop").values), "")
    if setter:
        feature.setter_for = str(setter.values[0])
        feature.part, feature.part_call = setter.named.get("part"), setter.named.get("around")
    if setter and feature.kind != VALUE:
        raise LanguageError(f"{where}: an @assignTarget feature is an expression")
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
    for name in ("virtual", "super", "overrides"):
        used = feature.annotation(name) or any(each.has(name) for each in feature.parameters)
        if used and not any(each.has("self") for each in feature.parameters):
            raise LanguageError(f"{where}: @{name} is for a function that is called on an object, so the "
                                f"feature has a parameter for that object")
        if used and name != "super" and "Function" not in declares:
            raise LanguageError(f"{where}: @{name} goes on a feature that declares a function")
    if feature.annotation("is") and "TypeName" not in declares:
        raise LanguageError(f"{where}: @is goes on a feature that declares a type")
    if (rc := feature.annotation("referenceCounted")) is not None:
        if "TypeName" not in declares:
            raise LanguageError(f"{where}: @referenceCounted goes on a feature that declares a type")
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
        if "Variable" not in declares and "code" not in takes and [p.takes for p in feature.parameters] != ["Variable"]:
            raise LanguageError(f"{where}: @weak goes on a wrapper, a variable declaration or a read of a variable")
        feature.weak, feature.weak_category = True, str(weak.values[0]) if weak.values else None
    if ann("closes") is not None:
        if "code" not in takes:
            raise LanguageError(f"{where}: @closes goes on a feature that wraps a member, signature or parameter")
        feature.closes = True
    if ann("constraint") is not None:
        if "TypeName" not in takes or "OfType" not in takes or "code" not in takes:
            raise LanguageError(f"{where}: @constraint wraps a member with `TypeName` and `OfType` parameters")
        feature.constraint = True
    if (bnd := ann("bounds")) is not None:
        feature.bounds = next(iter(bnd.words()))
        need = {"min": (1, True), "range": (2, True)}.get(feature.bounds)
        if need is not None:
            if takes.count("Number") != need[0] or "code" not in takes:
                msg = f"{where}: @bounds({feature.bounds}) wraps code with {need[0]} `Number` parameter(s)"
                raise LanguageError(msg)
        elif feature.kind != VALUE or takes != ["value"] * (1 if feature.bounds == "same" else 2):
            raise LanguageError(f"{where}: @bounds({feature.bounds}) goes on a "
                                f"{'one' if feature.bounds == 'same' else 'two'}-operand expression")
    if (prv := ann("proven")) is not None:
        feature.proven = next(iter(prv.words()))
        need_n = 2 if feature.proven == "index" else 1
        feature.otherwise = prv.named.get("otherwise")
        if feature.kind == VALUE:
            if feature.otherwise is None or takes.count(LENGTH) != 1 or takes.count("value") != 2:
                raise LanguageError(f"{where}: @proven({feature.proven}) goes on an expression with a value, its index "
                                    f"and its length, and names the feature for any `otherwise`")
        elif "code" not in takes or takes.count("Name") != need_n * (feature.proven != "loop"):
            raise LanguageError(f"{where}: @proven({feature.proven}) wraps a member with {need_n} `Name` parameter(s)")
    if (ar := ann("arity")) is not None:
        pname, count = ar.values
        if (feature.body is not None or not isinstance(pname, Bare) or type(count) is not int or count <= 0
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
    elif comp_params:
        raise LanguageError(f"{where}: @components on a parameter goes on a @components feature")
    read_feature_meta(feature, where)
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
