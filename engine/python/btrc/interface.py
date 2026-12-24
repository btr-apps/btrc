"""Declaration interfaces and mentions: the parse-time passes over a file's syntax trees.

Three passes over a file's trees need no type check and no other file, so the parse job runs them:
which members of a type are checked by themselves, each declaration's interface, and the names it
uses from other declarations.
"""

from collections.abc import Callable

from .lexer import number, unescape
from .loader import ACCESS, TYPE, TYPE_NAME, VALUE, Language, split
from .parser import LEAF, MANY, MEMBER, NODE
from .reader import LanguageError, qualifiers, qualify_type


def children(language: Language, node: list) -> list[tuple]:
    """A node's children, each with the parameter it was written for. Overloads differ only in the
    types of their parameters and in the parts they leave out, and the first overload of the node's
    pattern is the one that the children are for."""
    feature = language.grammar.patterns[node[1]][0]
    return [(feature.parameters[index], child) for index, child in zip(feature.order, node[4])]


def nodes(child: list) -> list:
    return child[1] if child[0] == MANY else [child]


def written(language: Language, node: list, leaf: Callable = lambda child, context: child[2], context=None) -> str:
    """The type that type code writes. The result of each feature of that kind says which type it
    writes, from the types that its own parameters write. `leaf` gives the type of a name: the
    name itself, unless the caller knows better."""
    if node[0] == MANY:  # each of several, as the arguments of a generic type are written
        return ",".join(written(language, each, leaf, context) for each in node[1])
    if node[0] != NODE:
        res = leaf(node, context)
        return language.aliases.get(res, res)
    feature = language.grammar.patterns[node[1]][0]
    if feature.of is None:  # helper kind inside a Type feature (e.g. a named/unnamed parameter type)
        return next(written(language, child, leaf, context) for index, child in zip(feature.order, node[4])
                    if feature.parameters[index].kind == TYPE)
    forbids, bad_eff, found = [], False, {}
    for index, child in zip(feature.order, node[4]):
        param = feature.parameters[index]
        if param.kind in language.effect_kinds:
            for each in nodes(child):
                if each[0] == NODE:
                    one_forbids: list[str] = []
                    collect_effects(language, each, [], one_forbids)
                    if not one_forbids:
                        bad_eff = True
                    else:
                        forbids.extend(e for e in one_forbids if e not in forbids)
        else:
            found[param.of] = written(language, child, leaf, context)
    if feature.of in found:
        made = found[feature.of]
    else:
        head, args = split(feature.of)
        if args:
            head = found.get(head, head)
            expanded = [part for arg in args for part in (
                [found[arg]] if arg in found
                else [TYPE_NAME.sub(lambda n: found.get(n.group(), n.group()), arg)]) if part]
            made = language.flat(f"{head}<{','.join(expanded)}>")
        else:
            made = language.flat(TYPE_NAME.sub(lambda name: found.get(name.group(), name.group()), feature.of))
    if bad_eff:
        return f"@!{qualifiers(made)[1]}"
    if forbids:
        prev, base = qualifiers(made)
        return qualify_type(prev | set(forbids), base)
    return made


def by_itself(language: Language, node: list) -> list | None:
    """The node with a @body, or declaring a Function, that this node is or wraps: a member of a
    type that is checked by itself."""
    first = language.grammar.patterns[node[1]][0]
    if first.kind == VALUE or first.annotation("variant") is not None:
        return None
    for parameter, child in children(language, node):
        if parameter.has("body") or (parameter.has("declares") and parameter.kind == "Function"):
            return node
    for parameter, child in children(language, node):
        if parameter.takes in ("value", TYPE):
            continue
        for each in nodes(child):
            found = each[0] == NODE and by_itself(language, each)
            if found:
                return found
    return None


def members(language: Language, node: list, owner: str | None, found: list) -> None:
    """Moves the members that have a @body or declare a function out of a type's declaration, so
    each is checked by itself, and leaves a MEMBER node where each was. `found` gets each one with
    that node, which the parse completes with the member's label and number."""
    parameters = children(language, node)
    declared = (child[2] for parameter, child in parameters
                if parameter.has("declares") and parameter.kind == "TypeName")
    owner = next(declared, owner)
    for position, (parameter, child) in enumerate(parameters):
        if parameter.has("body") or parameter.takes in ("value", TYPE):
            continue
        inside = child[1] if child[0] == MANY else node[4]
        for index in range(len(inside)) if child[0] == MANY else [position]:
            each = inside[index]
            member = owner is not None and each[0] == NODE and by_itself(language, each)
            if member:
                inside[index] = [MEMBER, member[1], each[2]]
                found.append((each, inside[index]))
            elif each[0] == NODE:
                members(language, each, owner, found)


def blank(language: Language, annotation: str, names: int = 0) -> dict[str, list]:
    """By kind of code: the tree of a feature that has this annotation, written with nothing in
    the parts of its pattern that repeat, and None for each of the `names` that it declares. Only
    a feature whose pattern has nothing else can be written so."""
    found: dict[str, list] = {}
    for pattern, overloads in enumerate(language.grammar.patterns):
        feature = overloads[0]
        named = [index for index in feature.order if index not in feature.repeats]
        if feature.annotation(annotation) is not None and len(named) == names and all(
                feature.parameters[index].has("declares") for index in named):
            found.setdefault(feature.kind, [NODE, pattern, 0, 0, [
                [MANY, []] if index in feature.repeats else None for index in feature.order]])
    return found


def renumber(node: list, number: Callable[[int], int]) -> list:
    """Maps every token number in a tree through `number`, and gives the tree back."""
    if node[0] == NODE:
        node[2], node[3] = number(node[2]), number(node[3])
    position = 1 if node[0] == LEAF else 2
    for each in node[4] if node[0] == NODE else node[1] if node[0] == MANY else []:
        renumber(each, number)
    if node[0] not in (NODE, MANY):
        node[position] = number(node[position])
    return node


def operator_arity(language: Language, owner: str | None, declared: dict) -> int | None:
    """The parameter count of a member operator declaration, or None for any other declaration."""
    return len(declared["parameters"]) if owner and declared["name"] in language.operators else None


def collect_effects(language: Language, node: list, effects_out: list[str], forbids_out: list[str]) -> str:
    """Extracts @effect (specialized with child labels when nested) and @forbids tags from an effect node."""
    feat = language.grammar.patterns[node[1]][0]
    names = [child[2] for param, child in children(language, node) if param.takes == "Annotation"]
    forbids_out += [f for f in (*feat.forbids, *(f":{name}" for name in names)) if f not in forbids_out]
    if feat.effects:
        sub = [language.grammar.patterns[e[1]][0].label for p, c in children(language, node)
               if p.takes == "code" for e in nodes(c) if e[0] == NODE and language.grammar.patterns[e[1]][0].effects]
        for eff in feat.effects:
            effects_out += [t for t in ([f"{eff}:{lbl}" for lbl in sub] if sub else [eff]) if t not in effects_out]
    return "".join([feat.label, *names])


def interface(language: Language, node: list, found: dict, access: str = "", inlined: bool = False,
              accessor: str = "", weak: bool = False, closes: bool = False, rng: list | None = None,
              mut: bool = False, align: int = 0) -> dict:
    """A declaration's interface, which is all that other declarations see of it: the function or
    type it declares, the types of its parameters, its result and its fields as written, and the
    token of its name. Nothing in a @body is read. `access` is who can use what the node
    declares: the annotation of the feature around it that says so, or "" for its package."""
    feature = language.grammar.patterns[node[1]][0]
    said = next((name for name in ACCESS if feature.annotation(name) is not None), "")
    if said and access:
        found["errors"].append([node[2], f"a declaration says once who can use it, and '{feature.label}' says it "
                                         f"again"])
    access, is_inline, acc = said or access, feature.annotation("inline") is not None, feature.accessor
    if (is_inline and inlined) or (feature.closes and closes) or (feature.mutating_wrap and mut) or (
            feature.align_wrap and align):
        found["errors"].append([node[2], f"'{feature.label}' is already on this declaration"])
    if acc and accessor:
        found["errors"].append([node[2], f"'{feature.label}' can't be combined with another property accessor"])
    inlined, accessor, weak = is_inline or inlined, acc or accessor, feature.weak or weak
    closes, mut, parameters = feature.closes or closes, feature.mutating_wrap or mut, children(language, node)
    if feature.align_wrap:
        raw_a = next((number(c[2]) for p, c in parameters if p.takes == "Number" and c[0] == LEAF), None)
        align = raw_a if isinstance(raw_a, int) and 1 <= raw_a <= 4096 and not (raw_a & (raw_a - 1)) else -1
        if align < 0:
            found["errors"].append([node[2], f"alignment must be a power of two from 1 to 4096, not {raw_a}"])
    is_effect_wrap = (bool(feature.order) and feature.parameters[feature.order[-1]].kind == feature.kind
                      and any(p.kind in language.effect_kinds for p in feature.parameters[:-1]))
    eff_label = (next((collect_effects(language, c, found.setdefault("effects", []), found.setdefault("forbids", []))
                       for p, c in parameters[:-1] if p.kind in language.effect_kinds and c[0] == NODE), "")
                 if is_effect_wrap else "")
    if is_effect_wrap:
        found.setdefault("promises", []).extend(language.grammar.patterns[c[1]][0].name for p, c in parameters[:-1]
                                                if p.kind in language.effect_kinds and c[0] == NODE)
    for key, vals in (("effects", feature.effects), ("forbids", feature.forbids)):
        if vals and not is_effect_wrap:
            found.setdefault(key, []).extend(v for v in vals if v not in found.get(key, ()))
    before, before_params = len(found["errors"]), len(found["parameters"])
    types = {parameter.of: written(language, child) for parameter, child in parameters if parameter.kind == TYPE}
    if any(p.has("body") or p.has("declares") for p in feature.parameters):
        found.update(label=found["label"] or feature.label, entry=found["entry"] or bool(feature.annotation("entry")))
    found["object"] = found["object"] or any(p.has("self") for p in feature.parameters)
    found.update({k: True for k, cond in (
        ("body", any(e.has("body") for e in feature.parameters) or feature.annotation("extern") is not None),
        ("constructor", feature.annotation("constructor")), ("abstract", feature.annotation("abstract")),
        ("overrides", feature.annotation("overrides"))) if cond})
    virt = any(e.has("virtual") for e in feature.parameters)
    if feature.annotation("native") is not None and "Function" in feature.declares:
        found["names"] = []
    if feature.constraint:
        cons = [(p.takes, c) for p, c in parameters if p.takes in ("TypeName", "OfType")]
        if len(cons) == 2:
            t_c, cat_c = (cons[0][1], cons[1][1]) if cons[0][0] == "TypeName" else (cons[1][1], cons[0][1])
            found.setdefault("constraints", []).append([t_c[2], cat_c[2], t_c[1]])
    if feature.bounds in ("min", "range"):
        nums = [number(c[2]) for p, c in parameters if p.takes == "Number" and c[0] == LEAF]
        if all(isinstance(v, int) for v in nums) and len(nums) == (1 if feature.bounds == "min" else 2):
            rng = [nums[0], None if len(nums) == 1 else nums[1]]
    if feature.proven:
        pnames = [c[2] for p, c in parameters if p.takes == "Name" and c[0] == LEAF]
        found.setdefault("proven", []).append([feature.proven, pnames[0] if len(pnames) == 2 else "", pnames[-1]])
    if feature.annotation("variant") is not None:
        return variant_interface(language, parameters, found) or found
    for parameter, child in parameters:
        if parameter.has("body") or (is_effect_wrap and parameter.kind != feature.kind):
            continue
        category = [nodes(each) for other, each in parameters if other.kind == "OfType" and other.of == parameter.of]
        if parameter.has("declares") and parameter.kind == "TypeName" and category:
            found["generics"].append([child[2], category[0][0][2] if category[0] else None, child[1]])
        elif parameter.has("declares") and (parameter.kind in ("Function", "TypeName") or feature.kind == language.top):
            rc = feature.annotation("referenceCounted")
            name = f"@{child[2]}" if parameter.kind == "Annotation" else child[2]  # a function can have its name too
            found.update(name=name, token=child[1], kind=parameter.kind, access=access, feature=feature.name,
                         result=types.get(parameter.of, parameter.of),
                         categories=[feature.generics.get(parameter.of), *feature.categories],
                         reference_counted=None if rc is not None and rc.values else (rc is not None),
                         constructed=language.constructed in [each.kind for each in feature.parameters])
            if parameter.kind == "Function":
                is_virt = virt and access != "private" and not inlined and not found.get("constraints")
                found.update({k: v for k, v in (("virtual", is_virt), ("inline", inlined), ("mutating", mut),
                                                ("accessor", accessor), ("closes", closes)) if v})
                if rng is not None:
                    found["result_range"] = rng
                closes, rng = False, None
            if parameter.kind == "TypeName":  # each member says its own access, @inline, @accessor, @weak, @closes
                if align > 0:
                    found["align"] = align
                access = accessor = ""
                inlined = weak = closes = mut = False
                rng, align = None, 0
                for p in feature.parameters:
                    if p.has("variant"):
                        if "category" in p.annotation("variant").named:
                            found["spare_category"] = str(p.annotation("variant").named["category"])
                        if "zeroCategory" in p.annotation("variant").named:
                            found["zero_category"] = str(p.annotation("variant").named["zeroCategory"])
            if parameter.kind == "Variable":
                val_node = next((c for p, c in parameters if p.takes == "value" and c[0] == NODE), None)
                if val_node is not None and len(val_node[4]) == 1 and val_node[4][0][0] == LEAF:
                    vfeat = language.grammar.patterns[val_node[1]][0]
                    vp = vfeat.parameters[0] if vfeat.parameters else None
                    if vp is not None and vp.kind == "Number":
                        parsed = number(val_node[4][0][2])
                        if isinstance(parsed, int):
                            found["const_value"] = -parsed if vp.has("negative") else parsed
                    elif vp is not None and vp.kind == "Character":
                        found["const_value"] = ord(unescape(val_node[4][0][2], "'"))
                    elif vp is not None and vp.kind == "Variable":
                        found["const_alias"] = val_node[4][0][2]
        elif parameter.has("declares") and parameter.kind == "Field":
            uninitialized = not any(each.takes == "value" and nodes(each_child) for each, each_child in parameters)
            found["fields"].append(
                [child[2], types.get(parameter.of, parameter.of), access, uninitialized, child[1], weak])
        elif parameter.has("declares") and parameter.kind == "Variable" and found.get("kind") == "TypeName":
            found.setdefault("static_fields", []).append(
                [child[2], types.get(parameter.of, parameter.of), access, parameter.has("immutable"), child[1]])
        elif parameter.has("trace"):
            found.setdefault("traced", []).append(child[2])
        elif parameter.has("declares"):
            found["parameters"].append(types.get(parameter.of, parameter.of))
            found["labels"].append(child[2])
            if closes:
                found.setdefault("closes_params", []).append(len(found["parameters"]) - 1)
            if rng is not None:
                found.setdefault("param_ranges", []).append([len(found["parameters"]) - 1, rng[0], rng[1]])
            if feature.default_value:
                found["defaults"].append(len(found["parameters"]) - 1)
            found.get("names", []).append(child[2])
        elif parameter.kind == "Annotation":
            found.setdefault("effects", []).append(f":{child[2]}")
        for k, fn in (("extends", "extends"), ("underlying", "underlying")):
            if parameter.has(fn) and types[parameter.of]:
                found[k] = types[parameter.of]
        if parameter.has("implements") and types[parameter.of]:
            found.setdefault("implements", []).append(types[parameter.of])
        if parameter.kind in language.variant_kinds and not nodes(child):
            found["errors"].append([node[2], f"'{found['name']}' needs at least one variant"])
        if parameter.takes in ("value", TYPE):
            continue
        for each in nodes(child):
            if each[0] == NODE:
                interface(language, each, found, access, inlined, accessor, weak, closes, rng, mut, align)
    bad_acc = (acc and len(found["errors"]) == before and (
        found.get("kind") != "Function" or not found["object"] or found.get("constructor")
        or found["generics"] or found["defaults"] or found["name"] in language.operators
        or len(found["parameters"]) != (0 if acc == "get" else 1)
        or (acc == "set" and found.get("result") != language.void_type)))
    role = "getter with no parameters" if acc == "get" else f"{language.void_type} setter with one parameter".strip()
    checks = [
        (said and feature.kind == language.top and found["name"] is None,
         f"'{feature.label}' is for a declaration with a name, which other code can use"),
        (feature.annotation("abstract") is not None and "TypeName" not in feature.declares
         and (found.get("kind") != "TypeName" or not found.get("constructed")
              or found.get("reference_counted") is not True),
         f"'{feature.label}' is for the declaration of a type" if found.get("kind") != "TypeName"
         else f"'{feature.label}' can't go on '{found['name']}'"),
        (feature.align_wrap and len(found["errors"]) == before
         and (found.get("kind") != "TypeName" or found.get("reference_counted") is True),
         f"'{feature.label}' is for a value type declaration"),
        (feature.mutating_wrap and len(found["errors"]) == before and (
            found.get("kind") != "Function" or not found["object"] or found.get("constructor")
            or found.get("accessor") or found.get("overrides") or not found.get("body")),
         f"'{feature.label}' is for a value type member function"),
        (is_inline and (not found.get("body") or found["name"] is None
                        or found.get("kind") == "TypeName"
                        or any(e in found.get("forbids", ()) for e in found.get("effects", ()))),
         f"'{feature.label}' is for a function or property with a body"),
        (is_effect_wrap and (not by_itself(language, node) or found.get("kind") == "TypeName"
                             or (found["name"] is None and not found.get("body"))),
         f"'{eff_label or feature.label}' is for a function or property"),
        (bool(feature.forbids) and not is_effect_wrap and feature.kind == language.top
         and ((found.get("kind") != "Function" and not found["entry"]) or not found.get("body")),
         f"'{feature.label}' is for a function with a body"),
        (feature.contract and (not by_itself(language, node) or not found.get("body")
                               or found.get("kind") == "TypeName"),
         f"'{feature.label}' is for a function or constructor with a body"),
        (feature.constraint and len(found["errors"]) == before and (
            not by_itself(language, node) or found.get("kind") != "Function" or found.get("constructor")
            or found.get("overrides") or (not found.get("body") and "names" not in found)),
         f"'{feature.label}' is for a non-overriding member function"),
        (feature.closes and len(found["errors"]) == before and not (
            (not by_itself(language, node) and len(found["parameters"]) > before_params)
            or (by_itself(language, node) and found.get("kind") == "Function" and found["object"]
                and not found.get("constructor") and not accessor)),
         f"'{feature.label}' is for an object function or parameter"),
        (feature.bounds in ("min", "range") and len(found["errors"]) == before and not (
            (not by_itself(language, node) and len(found["parameters"]) > before_params)
            or (by_itself(language, node) and found.get("kind") == "Function" and not found.get("constructor"))),
         f"'{feature.label}' is for a function, property or parameter"),
        (feature.proven and len(found["errors"]) == before and (
            not by_itself(language, node) or found.get("kind") != "Function" or found.get("constructor")),
         f"'{feature.label}' is for a member function"),
        (bad_acc, f"'{feature.label}' is for an object property {role}"),
    ]
    found["errors"].extend([node[2], msg] for bad, msg in checks if bad)
    if feature.contract:
        found.setdefault("contracts", []).append(node[2])
    return found


def variant_interface(language: Language, parameters: list[tuple], found: dict) -> None:
    """Collects one @variant declaration (field or payload function) into its enclosing type interface."""
    owner, access = found["name"], found["access"]
    for parameter, child in parameters:
        if parameter.has("declares") and parameter.kind == "Field":
            lit = next(((c[2], p.has("negative")) for p, c in parameters if p.kind == "Number"), (None, False))
            found["fields"].append([child[2], owner, access, False, child[1], False])
            found["variants"].append([child[2], child[1], lit[0], lit[1], None])
        elif parameter.has("declares") and parameter.kind == "Function":
            sub = {"name": child[2], "label": "", "entry": False, "parameters": [], "labels": [], "defaults": [],
                   "fields": [], "object": False, "access": access, "generics": [], "errors": [], "variants": [],
                   "variant_functions": []}
            for item in (i for o, ec in parameters if o.takes == "code" for i in nodes(ec) if i[0] == NODE):
                interface(language, item, sub, access)
            found["errors"].extend(sub["errors"])
            if not sub["parameters"]:
                found["errors"].append([child[1], f"'{child[2]}' needs at least one parameter"])
            found["variants"].append([child[2], child[1], None, False,
                                      (sub["parameters"], sub["labels"], sub["defaults"])])


def mentioned(language: Language) -> list[list[tuple]]:
    """For each pattern: the children that are the name of a function, a type or a module that the
    pattern uses without declaring it, each as its position, which of those it names, and for a
    module that is @inside another the position of that one. A name that any overload reads as a
    type is looked up as a type. So is a name read as a variable, so that a type's name used as a
    variable gets its own error message."""
    found = []
    for overloads, orders in zip(language.grammar.patterns, language.grammar.orders):
        names = set()
        for feature, (order, _) in zip(overloads, orders):
            inside = {parameter.name: str(parameter.annotation("inside").values[0])
                      for parameter in feature.parameters if parameter.has("inside")}
            places = {feature.parameters[index].name: position for position, index in enumerate(order)
                      if index is not None}
            for name, position in places.items():
                parameter = feature.parameters[order[position]]
                used = not parameter.has("declares") and not parameter.has("memberOf")
                if parameter.kind == "Module" and name not in inside.values():
                    names.add((position, parameter.kind, places.get(inside.get(name), -1)))
                elif used and parameter.kind in ("Function", "TypeName", "Variable", "Annotation"):
                    names.add((position, "TypeName" if parameter.kind == "Variable" else parameter.kind, -1))
                elif parameter.has("memberOf") and parameter.kind in ("Field", "Function"):
                    names.add((position, "Member", -1))
        found.append(sorted(names))
    return found


def mentions(language: Language, node: list, found: dict[str, set], modules: list[list],
             scopes: list[set[str]] | None = None) -> None:
    """The functions and types a declaration uses without declaring them, and the modules it names,
    with their tokens."""
    if scopes is None:
        scopes = [set()]
    if language.pattern_prelude[node[1]]:
        found.setdefault("Prelude", set()).update(language.pattern_prelude[node[1]])
    if language.pattern_members[node[1]]:
        found.setdefault("Member", set()).update(language.pattern_members[node[1]])
    if node[1] in language.pattern_named:
        found.setdefault("Arguments", set()).add("1")
    first = language.grammar.patterns[node[1]][0]
    if node[1] in language.grammar.word_calls:
        found.setdefault("Function", set()).add(language.grammar.word_calls[node[1]])
    if first.scrutinee is not None:
        found.setdefault("Exhaustive", set()).add("1")
    if first.forbids or any(p.has("forbids") for p in first.parameters):
        found.setdefault("Forbids", set()).add("1")
    skip_read = (first is language.reads and len(node[4]) == 1 and node[4][0][0] == LEAF
                 and any(node[4][0][2] in s for s in scopes))
    if not skip_read:
        for position, kind, outer in language.mentioned[node[1]]:
            prefix = "" if outer < 0 else f"{node[4][outer][2]}."
            for each in nodes(node[4][position]):
                if each[0] == LEAF and kind != "Module":
                    found.setdefault(kind, set()).add(each[2])
                elif each[0] == LEAF and [prefix + each[2], each[1]] not in modules:
                    modules.append([prefix + each[2], each[1]])
    pushed = (first.scoped or first.loops or "Function" in first.declares
              or first.callable in ("expression", "statements"))
    if pushed:
        scopes.append(set())
    pending_vars: list[str] = []
    for index, child in zip(first.order, node[4]):
        param = first.parameters[index]
        if param.has("declares") and param.takes == "Variable" and child[0] == LEAF:
            pending_vars.append(child[2])
            continue
        if param.has("binds"):
            bind_scope = [set()]
            for each in nodes(child):
                if each[0] == NODE:
                    mentions(language, each, found, modules, bind_scope)
            pending_vars.extend(bind_scope[0])
            continue
        if pending_vars and param.takes == "code":
            scopes[-1].update(pending_vars)
            pending_vars.clear()
        if param.has("lvalue") and child[0] == NODE:
            found.setdefault("Assigned", set()).update(child[4][at][2] for at, kind, _ in language.mentioned[child[1]]
                                                       if kind == "Member" and child[4][at][0] == LEAF)
        inner_scope = param.has("scope") or param.has("body")
        if inner_scope:
            scopes.append(set())
        for each in nodes(child):
            if each[0] == NODE:
                mentions(language, each, found, modules, scopes)
        if inner_scope:
            scopes.pop()
    if pending_vars:
        scopes[-1].update(pending_vars)
    if pushed:
        scopes.pop()
