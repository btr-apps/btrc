"""Declaration interfaces and mentions: the parse-time passes over a file's syntax trees.

Three passes over a file's trees need no type check and no other file, so the parse job runs them:
which members of a type are checked by themselves, each declaration's interface, and the names it
uses from other declarations.
"""

from __future__ import annotations

from collections.abc import Callable

from .lexer import number, unescape
from .loader import ACCESS, TYPE, TYPE_NAME, Language, split
from .parser import LEAF, MANY, MEMBER, NODE, PARAMETER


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
        return leaf(node, context)
    feature = language.grammar.patterns[node[1]][0]
    found = {feature.parameters[index].of: written(language, child, leaf, context)
             for index, child in zip(feature.order, node[4])}
    if feature.of in found:
        return found[feature.of]
    head, args = split(feature.of)
    if args:
        head = found.get(head, head)
        expanded = [part for arg in args for part in (
            [found[arg]] if arg in found else [TYPE_NAME.sub(lambda n: found.get(n.group(), n.group()), arg)]) if part]
        return language.flat(f"{head}<{','.join(expanded)}>")
    return language.flat(TYPE_NAME.sub(lambda name: found.get(name.group(), name.group()), feature.of))


def peel_wrappers(language: Language, node: list) -> tuple[list[tuple], list]:
    """Peels same-kind core wrapper nodes (access, @inline, effects, contracts), preserving siblings."""
    wrappers, inner = [], node
    while inner[0] == NODE:
        feat = language.grammar.patterns[inner[1]][0]
        is_fn_wrap = (feat.contract or any(p.kind in language.effect_kinds for p in feat.parameters[:-1]))
        if feat.order and feat.parameters[feat.order[-1]].kind == feat.kind and feat.body is None and (
                len(feat.order) == 1 or is_fn_wrap):
            is_acc = any(feat.annotation(a) is not None for a in ACCESS)
            wrappers.append((inner[1], inner[2], inner[3], inner[4][:-1], is_acc, bool(is_fn_wrap)))
            inner = inner[4][-1]
            continue
        break
    return wrappers, inner


def subst_tree(language: Language, node: list, args: dict[int, list] | None, at: int = 0, first: int = 0,
               rename: dict[str, str] | None = None, as_field: bool = False) -> list:
    """Clones a tree; when `args` is given, substitutes PARAMETER nodes and renames literal fields."""
    if args is not None and node[0] == PARAMETER:
        return subst_tree(language, args[node[1]], None)
    if node[0] == LEAF:
        return [LEAF, at, rename.get(node[2], node[2]) if as_field else node[2]] if args is not None else list(node)
    if node[0] == MANY:
        return [MANY, [item for each in node[1] for item in (
            [subst_tree(language, e, None) for e in args[each[1]][1]]
            if args is not None and each[0] == PARAMETER and args[each[1]][0] == MANY
            else [subst_tree(language, each, args, at, first, rename, as_field)])]]
    if node[0] != NODE:
        return list(node)
    overloads, orders = language.grammar.patterns[node[1]], language.grammar.orders[node[1]]
    return [NODE, node[1], at if args is not None else node[2], first if args is not None else node[3],
            [subst_tree(language, c, args, at, first, rename, any(
                f.parameters[o[pos]].kind == "Field" for f, (o, _) in zip(overloads, orders) if o[pos] is not None))
             for pos, c in enumerate(node[4])]]


def expand_item(language: Language, node: list, owner: str | None) -> list[list]:
    """Expands a structural @shorthand (with outer modifier wrappers preserved) into 1+ trees."""
    wrappers, inner = peel_wrappers(language, node)
    if inner[0] != NODE or (feat := language.grammar.patterns[inner[1]][0]).trees is None:
        return [node]
    args = dict(zip(feat.order, inner[4]))
    name_leaf = next((args[i] for i in feat.order if feat.parameters[i].kind == "Name" and args[i][0] == LEAF), None)
    at, first = name_leaf[1] if name_leaf else inner[2], wrappers[0][2] if wrappers else inner[3]
    rename = {name: f"{owner or '0'}.{name_leaf[2] if name_leaf else feat.name}.{name}" for name in feat.literal_fields}
    expanded = []
    for tree in feat.trees:
        made = subst_tree(language, tree, args, at, first, rename)
        made_wraps, made_inner = peel_wrappers(language, made)
        already = any(w[4] for w in made_wraps)
        is_field = (made_inner[0] == NODE and any(
            p.has("declares") and p.kind == "Field" for p in language.grammar.patterns[made_inner[1]][0].parameters))
        for w_pat, w_at, _, siblings, is_acc, fn_only in reversed(wrappers):
            if not (already and is_acc) and not (is_field and fn_only):
                cloned = [subst_tree(language, s, None) for s in siblings]
                made = [NODE, w_pat, w_at, first, [*cloned, made]]
        expanded.extend(expand_item(language, made, owner))
    return expanded


def expand_structural(language: Language, node: list, owner: str | None = None) -> list[list]:
    """Expands declaration/member structural shorthands across a parsed tree before member splitting."""
    items = expand_item(language, node, owner)
    for item in items:
        if item[0] != NODE:
            continue
        feat = language.grammar.patterns[item[1]][0]
        if not any(p.takes == "code" and not p.has("body") for p in feat.parameters):
            continue
        params = children(language, item)
        next_owner = next((c[2] for p, c in params if p.has("declares") and p.kind == "TypeName"), owner)
        for pos, (p, child) in enumerate(params):
            if not p.has("body") and p.takes == "code":
                if child[0] == MANY and p.kind in language.structural:
                    child[1] = [out for each in child[1] for out in expand_structural(language, each, next_owner)]
                elif child[0] == NODE:
                    replaced = expand_structural(language, child, next_owner)
                    if len(replaced) == 1:
                        item[4][pos] = replaced[0]
    return items


def by_itself(language: Language, node: list) -> list | None:
    """The node with a @body, or declaring a Function, that this node is or wraps: a member of a
    type that is checked by itself."""
    if language.grammar.patterns[node[1]][0].annotation("variant") is not None:
        return None
    for parameter, child in children(language, node):
        if parameter.has("body") or (parameter.has("declares") and parameter.kind == "Function"):
            return node
    for parameter, child in children(language, node):
        if parameter.takes == "value":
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
        if parameter.has("body"):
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
    forbids_out += [f for f in feat.forbids if f not in forbids_out]
    if feat.effects:
        sub = [language.grammar.patterns[e[1]][0].label for p, c in children(language, node)
               if p.takes == "code" for e in nodes(c) if e[0] == NODE and language.grammar.patterns[e[1]][0].effects]
        for eff in feat.effects:
            effects_out += [t for t in ([f"{eff}:{lbl}" for lbl in sub] if sub else [eff]) if t not in effects_out]
    return feat.label


def interface(language: Language, node: list, found: dict, access: str = "", inlined: bool = False,
              accessor: str = "") -> dict:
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
    if is_inline and inlined:
        found["errors"].append([node[2], f"'{feature.label}' is already on this declaration"])
    if acc and accessor:
        found["errors"].append([node[2], f"'{feature.label}' can't be combined with another property accessor"])
    inlined, accessor, parameters = is_inline or inlined, acc or accessor, children(language, node)
    is_effect_wrap = (bool(feature.order) and feature.parameters[feature.order[-1]].kind == feature.kind
                      and any(p.kind in language.effect_kinds for p in feature.parameters[:-1]))
    eff_label = ""
    if is_effect_wrap:
        for p, child in parameters[:-1]:
            if p.kind in language.effect_kinds and child[0] == NODE:
                eff_label = collect_effects(language, child, found.setdefault("effects", []),
                                            found.setdefault("forbids", []))
    elif feature.effects or feature.forbids:
        found.setdefault("effects", []).extend(e for e in feature.effects if e not in found.get("effects", ()))
        found.setdefault("forbids", []).extend(f for f in feature.forbids if f not in found.get("forbids", ()))
    before = len(found["errors"])
    types = {parameter.of: written(language, child) for parameter, child in parameters if parameter.kind == TYPE}
    if any(p.has("body") or p.has("declares") for p in feature.parameters):
        found.update(label=found["label"] or feature.label, entry=found["entry"] or bool(feature.annotation("entry")))
    found["object"] = found["object"] or any(p.has("self") for p in feature.parameters)
    found.update({name: True for name in ("constructor", "abstract", "overrides") if feature.annotation(name)})
    has_body, virt = any(e.has("body") for e in feature.parameters), any(e.has("virtual") for e in feature.parameters)
    if has_body:
        found["body"] = True
    if feature.annotation("native") is not None:  # the target's template names the function's parameters
        found["names"] = []
    if feature.annotation("variant") is not None:
        variant_interface(language, parameters, found)
        return found
    for parameter, child in parameters:
        if parameter.has("body") or (is_effect_wrap and parameter.kind != feature.kind):
            continue
        category = [nodes(each) for other, each in parameters if other.kind == "OfType" and other.of == parameter.of]
        if parameter.has("declares") and parameter.kind == "TypeName" and category:
            found["generics"].append([child[2], category[0][0][2] if category[0] else None, child[1]])
        elif parameter.has("declares") and (parameter.kind in ("Function", "TypeName") or feature.kind == language.top):
            rc = feature.annotation("referenceCounted")
            found.update(name=child[2], token=child[1], kind=parameter.kind, access=access, feature=feature.name,
                         result=types.get(parameter.of, parameter.of),
                         categories=[feature.generics.get(parameter.of), *feature.categories],
                         reference_counted=None if rc is not None and rc.values else (rc is not None),
                         constructed=language.constructed in [each.kind for each in feature.parameters])
            if parameter.kind == "Function":
                found.update({k: v for k, v in (("virtual", virt and access != "private" and not inlined),
                                                ("inline", inlined), ("accessor", accessor)) if v})
            if parameter.kind == "TypeName":  # each member of a type says its own access, @inline and @accessor
                access, inlined, accessor = "", False, ""
                spare = next((str(p.annotation("variant").named["category"]) for p in feature.parameters
                              if p.has("variant") and "category" in p.annotation("variant").named), None)
                if spare is not None:
                    found["spare_category"] = spare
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
                        found["const_value"] = ord(unescape(val_node[4][0][2]))
                    elif vp is not None and vp.kind == "Variable":
                        found["const_alias"] = val_node[4][0][2]
        elif parameter.has("declares") and parameter.kind == "Field":
            uninitialized = not any(each.takes == "value" and nodes(each_child) for each, each_child in parameters)
            found["fields"].append([child[2], types.get(parameter.of, parameter.of), access, uninitialized, child[1]])
        elif parameter.has("declares"):
            found["parameters"].append(types.get(parameter.of, parameter.of))
            found["labels"].append(child[2])
            if feature.default_value:
                found["defaults"].append(len(found["parameters"]) - 1)
            found.get("names", []).append(child[2])
        elif parameter.has("extends") and types[parameter.of]:
            found["extends"] = types[parameter.of]
        elif parameter.has("implements") and types[parameter.of]:
            found.setdefault("implements", []).append(types[parameter.of])
        elif parameter.has("underlying") and types[parameter.of]:
            found["underlying"] = types[parameter.of]
        if parameter.kind in language.variant_kinds and not nodes(child):
            found["errors"].append([node[2], f"'{found['name']}' needs at least one variant"])
        if parameter.takes == "value":
            continue
        for each in nodes(child):
            if each[0] == NODE:
                interface(language, each, found, access, inlined, accessor)
    if said and feature.kind == language.top and found["name"] is None:
        found["errors"].append([node[2], f"'{feature.label}' is for a declaration with a name, which other code "
                                         f"can use"])
    if feature.annotation("abstract") is not None and "TypeName" not in feature.declares and (
            found.get("kind") != "TypeName" or not found.get("constructed")):
        found["errors"].append([node[2], f"'{feature.label}' is for the declaration of a type"
                                         if found.get("kind") != "TypeName"
                                         else f"'{feature.label}' can't go on '{found['name']}'"])
    if is_inline and (not found.get("body") or found.get("constructor") or found["name"] is None
                      or found.get("kind") == "TypeName"):
        found["errors"].append([node[2], f"'{feature.label}' is for a function or property with a body"])
    if is_effect_wrap and (not by_itself(language, node) or found.get("kind") == "TypeName"
                           or (found["name"] is None and not found.get("body"))):
        found["errors"].append([node[2], f"'{eff_label or feature.label}' is for a function or property"])
    if feature.contract and (not by_itself(language, node) or not found.get("body") or found.get("kind") == "TypeName"):
        found["errors"].append([node[2], f"'{feature.label}' is for a function or constructor with a body"])
    if acc and len(found["errors"]) == before and (
            found.get("kind") != "Function" or not found["object"] or found.get("constructor")
            or found["generics"] or found["defaults"] or found["name"] in language.operators
            or len(found["parameters"]) != (0 if acc == "get" else 1)
            or (acc == "set" and found.get("result") != language.void_type)):
        role = ("getter with no parameters" if acc == "get"
                else f"{language.void_type + ' ' if language.void_type else ''}setter with one parameter")
        found["errors"].append([node[2], f"'{feature.label}' is for an object property {role}"])
    return found


def variant_interface(language: Language, parameters: list[tuple], found: dict) -> None:
    """Collects one @variant declaration (field or payload function) into its enclosing type interface."""
    owner, access = found["name"], found["access"]
    for parameter, child in parameters:
        if parameter.has("declares") and parameter.kind == "Field":
            lit = next(((c[2], p.has("negative")) for p, c in parameters if p.kind == "Number"), (None, False))
            found["fields"].append([child[2], owner, access, False, child[1]])
            found["variants"].append([child[2], child[1], lit[0], lit[1], None])
        elif parameter.has("declares") and parameter.kind == "Function":
            sub = {"name": child[2], "label": "", "entry": False, "parameters": [], "labels": [], "defaults": [],
                   "fields": [], "object": False, "access": access, "generics": [], "errors": [],
                   "variants": [], "variant_functions": []}
            for other, each_child in parameters:
                if other.takes == "code":
                    for item in nodes(each_child):
                        if item[0] == NODE:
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
                elif used and parameter.kind in ("Function", "TypeName", "Variable"):
                    names.add((position, "TypeName" if parameter.kind == "Variable" else parameter.kind, -1))
                elif parameter.has("memberOf") and parameter.kind in ("Field", "Function"):
                    names.add((position, "Member", -1))
        found.append(sorted(names))
    return found


def body_prelude(language: Language, node, names: set[str], patterns: set[int]) -> None:
    """Collects @prelude type names and pattern numbers referenced inside a shorthand's body."""
    if node is None:
        return
    if node[0] == LEAF and node[2] in language.prelude:
        names.add(language.prelude[node[2]])
    elif node[0] == MANY:
        for each in node[1]:
            body_prelude(language, each, names, patterns)
    elif node[0] == NODE:
        patterns.add(node[1])
        for child in node[4]:
            body_prelude(language, child, names, patterns)


def prelude_uses(language: Language) -> list[tuple[str, ...]]:
    """For each feature: the @prelude types it requires. For each pattern: the @prelude types and
    operator member names any of its overloads or their shorthand bodies may use."""
    known = set(language.prelude.values())
    required, possible, ops, refs = {}, {}, {}, {}
    for feature in language.features:
        specs = [feature.result, *(p.kind for p in feature.parameters), *(p.of for p in feature.parameters if p.of),
                 *(p.subtype for p in feature.parameters if p.subtype)]
        sig_direct = {name for each in specs if each for name in TYPE_NAME.findall(each) if name in known}
        feature.sig_prelude = tuple(sorted(sig_direct))
        direct = set(sig_direct)
        patterns: set[int] = set()
        for each in ([feature.tree] if feature.tree is not None else []) + list(feature.trees or ()) + [
                part for step in (feature.steps or ()) for part in step[1:] if isinstance(part, list)]:
            body_prelude(language, each, direct, patterns)
        setter = language.setters.get(feature.name)
        direct_ops = ({language.setter_operators[setter.name][0]}
                      if setter is not None and setter.name in language.setter_operators else set())
        direct_ops |= {language.pattern_operators[p][0] for p in patterns if p in language.pattern_operators}
        required[feature.name], possible[feature.name], ops[feature.name], refs[feature.name] = (
            set(direct), set(direct), direct_ops, patterns)
    named_feat, changed = {feature.name for feature in language.features if feature.named_argument}, True
    while changed:
        changed = False
        for feature in language.features:
            for pattern in refs[feature.name]:
                overloads = language.grammar.patterns[pattern]
                must = (set() if pattern in language.pattern_operators
                        else set.intersection(*(required[each.name] for each in overloads)))
                may = set().union(*(possible[each.name] for each in overloads))
                op_may = set().union(*(ops[each.name] for each in overloads))
                if not (must <= required[feature.name] and may <= possible[feature.name]
                        and op_may <= ops[feature.name]):
                    required[feature.name] |= must
                    possible[feature.name] |= may
                    ops[feature.name] |= op_may
                    changed = True
                if feature.name not in named_feat and any(each.name in named_feat for each in overloads):
                    named_feat.add(feature.name)
                    changed = True
    for feature in language.features:
        feature.prelude = tuple(sorted(required[feature.name]))
    language.pattern_named = {i for i, overloads in enumerate(language.grammar.patterns)
                              if any(each.name in named_feat for each in overloads)}
    language.pattern_members = [
        tuple(sorted({*(language.pattern_operators[i][:1] if i in language.pattern_operators else ()),
                      *(op for feature in overloads for op in ops[feature.name])}))
        for i, overloads in enumerate(language.grammar.patterns)]
    return [tuple(sorted({name for feature in overloads for name in possible[feature.name]}))
            for overloads in language.grammar.patterns]


def mentions(language: Language, node: list, found: dict[str, set], modules: list[list]) -> None:
    """The functions and types a declaration uses without declaring them, and the modules it names,
    with their tokens."""
    if language.pattern_prelude[node[1]]:
        found.setdefault("Prelude", set()).update(language.pattern_prelude[node[1]])
    if language.pattern_members[node[1]]:
        found.setdefault("Member", set()).update(language.pattern_members[node[1]])
    if node[1] in language.pattern_named:
        found.setdefault("Arguments", set()).add("1")
    if language.grammar.patterns[node[1]][0].scrutinee is not None:
        found.setdefault("Exhaustive", set()).add("1")
    for position, kind, outer in language.mentioned[node[1]]:
        prefix = "" if outer < 0 else f"{node[4][outer][2]}."
        for each in nodes(node[4][position]):
            if each[0] == LEAF and kind != "Module":
                found.setdefault(kind, set()).add(each[2])
            elif each[0] == LEAF and [prefix + each[2], each[1]] not in modules:
                modules.append([prefix + each[2], each[1]])
    for child in node[4]:
        for each in nodes(child):
            if each[0] == NODE:
                mentions(language, each, found, modules)
