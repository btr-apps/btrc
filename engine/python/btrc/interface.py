"""Declaration interfaces and mentions: the parse-time passes over a file's syntax trees.

Three passes over a file's trees need no type check and no other file, so the parse job runs them:
which members of a type are checked by themselves, each declaration's interface, and the names it
uses from other declarations.
"""

from collections.abc import Callable
from functools import cache

from . import fields
from .fields import settled_default
from .lexer import number
from .loader import ACCESS, TYPE, TYPE_NAME, VALUE, Language
from .parser import LEAF, MANY, MEMBER, NODE
from .reader import qualifiers, split
from .type_names import children, collect_effects, constant, nodes, written


def by_itself(language: Language, node: list) -> list | None:
    """The node with a @body, or declaring a Function, that this node is or wraps: a member of a
    type that is checked by itself."""
    first = language.grammar.patterns[node[1]][0]
    if first.kind == VALUE or first.annotation("variant") is not None:
        return None
    for parameter, child in children(language, node):
        if parameter.has("body") or (parameter.has("declares") and parameter.kind == "Function"):
            return node
    return next((found for parameter, child in children(language, node) if parameter.takes not in ("value", TYPE)
                 for each in nodes(child) if each[0] == NODE and (found := by_itself(language, each))), None)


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


def repeated(language: Language, declarations: list[dict]) -> set[tuple[str, int]]:
    """The declarations of a file with a name that one before them has, each by its label and number. An operator can
    be there once for each number of operands, and a property once with each accessor. A field of a type is none of
    them, but it has a number, so only the accessors that are derived from it can be the first ones after it."""
    seen, found = {}, set()
    for each in declarations:
        said, before = each["declares"], seen.setdefault(each["label"], [])
        operator = each["owner"] and said["name"] in language.operators
        form = len(said["parameters"]) if operator else said.get("accessor") or None
        if not each["n"] or (before or said.get("derived")) and form not in before and None not in (form, *before):
            before.append(form)
        elif said["name"] is not None:
            found.add((each["label"], each["n"]))
    return found


def interface(language: Language, node: list, found: dict, access: str = "", inlined: bool = False,
              accessor: str = "", weak: bool = False, closes: bool = False, rng: list | None = None,
              mut: bool = False, align: int = 0) -> dict:
    """A declaration's interface, which is all that other declarations see of it: the function or
    type it declares, the types of its parameters, its result and its fields as written, and the
    token of its name. Nothing in a @body is read. `access` is who can use what the node
    declares: the annotation that says so of the feature around it, or of a word in it, or "" for its package."""
    feature = language.grammar.patterns[node[1]][0]
    words = [language.grammar.patterns[each[1]][0] for _, child in children(language, node)
             for each in nodes(child) if each[0] == NODE and not each[4]]
    said = next((name for name in ACCESS for each in (feature, *words) if each.annotation(name) is not None), "")
    if said and access and node[4]:
        found["errors"].append([
            node[2], f"a declaration says once who can use it, and '{feature.label}' says it again"])
    access, is_inline, acc = said or access, feature.annotation("inline") is not None, feature.accessor
    derives = feature.derives and "TypeName" not in feature.declares  # around the declaration of a type
    exported = feature.annotation("exported")
    if (is_inline and inlined) or (feature.weak and weak) or (feature.closes and closes) or (
            feature.mutating_wrap and mut) or (feature.align_wrap and align) or (derives and found.get("layout")) or (
            exported and found.get("exported")):
        found["errors"].append([node[2], f"'{feature.label}' is already on this declaration"])
    if acc and accessor:
        found["errors"].append([node[2], f"'{feature.label}' can't be combined with another property accessor"])
    inlined, accessor, weak = is_inline or inlined, acc or accessor, feature.weak or weak
    closes, mut, parameters = feature.closes or closes, feature.mutating_wrap or mut, children(language, node)
    if derives:
        found["layout"] = feature.name
    numbers = [number(c[2]) for p, c in parameters if p.takes == "Number" and c[0] == LEAF]
    if feature.align_wrap:
        [align] = numbers
        if not isinstance(align, int) or not 1 <= align <= 4096 or align & (align - 1):
            found["errors"].append([node[2], f"alignment must be a power of two from 1 to 4096, not {align}"])
            align = -1
    is_effect_wrap = (bool(feature.order) and feature.parameters[feature.order[-1]].kind == feature.kind
                      and any(p.kind in language.effect_kinds for p in feature.parameters[:-1]))
    promised = [c for p, c in parameters[:-1] if p.kind in language.effect_kinds and c[0] == NODE] * is_effect_wrap
    eff_label = next((collect_effects(language, c, found.setdefault("effects", []), found.setdefault("forbids", []))
                      for c in promised), "")
    if is_effect_wrap:
        found.setdefault("promises", []).extend(language.grammar.patterns[c[1]][0].name for c in promised)
    for key, vals in (("effects", feature.effects), ("forbids", feature.forbids)):
        if vals and not is_effect_wrap:
            found.setdefault(key, []).extend(v for v in vals if v not in found.get(key, ()))
    if feature.annotation("test") is not None:
        found["test"] = numbers or [0]
    if exported is not None:
        found["exported"] = [next(c[2] for p, c in parameters if p.takes == "String")[1:-1], str(exported.values[0])]
    before, before_params, fields = len(found["errors"]), len(found["parameters"]), len(found["fields"])
    types = {parameter.of: written(language, child) for parameter, child in parameters if parameter.kind == TYPE}
    value = next((constant(language, c) for p, c in parameters if p.takes == "value" and c[0] == NODE), None)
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
        if all(isinstance(v, int) for v in numbers) and len(numbers) == (1 if feature.bounds == "min" else 2):
            rng = [numbers[0], None if len(numbers) == 1 else numbers[1]]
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
            found.update(name=name, token=child[1], access=access, feature=feature.name,
                         kind=parameter.kind if feature.annotation("alias") is None else TYPE,
                         result=types.get(parameter.of, parameter.of),
                         categories=[feature.generics.get(parameter.of), *feature.categories],
                         reference_counted=None if rc is not None and rc.values else (rc is not None),
                         constructed=language.constructed in [each.kind for each in feature.parameters])
            if parameter.kind == "Function":
                is_virt = virt and access != "private" and not inlined and not found.get("constraints") and (
                    "test" not in found)
                found.update({k: v for k, v in (("virtual", is_virt), ("inline", inlined), ("mutating", mut),
                                                ("accessor", accessor), ("closes", closes),
                                                ("result_range", accessor != "set" and rng)) if v})
                closes, rng = False, None
            if parameter.kind == "TypeName":  # each member says its own access, @inline, @accessor, @weak, @closes
                if align > 0:
                    found["align"] = align
                access = accessor = ""
                inlined = weak = closes = mut = False
                rng, align = None, 0
                for p in feature.parameters:
                    for word, key in (("category", "spare_category"), ("zeroCategory", "zero_category")):
                        if p.has("variant") and word in p.annotation("variant").named:
                            found[key] = str(p.annotation("variant").named[word])
            if parameter.kind == "Variable":
                found["whole"] = value
        elif parameter.has("declares") and parameter.kind == "Field":
            uninitialized = not any(each.takes == "value" and nodes(each_child) for each, each_child in parameters)
            found["fields"].append(
                [child[2], types.get(parameter.of, parameter.of), access, uninitialized, child[1], weak])
        elif parameter.has("declares") and parameter.kind == "Variable" and found.get("kind") == "TypeName":
            found.setdefault("static_fields", []).append(
                [child[2], types.get(parameter.of, parameter.of), access, parameter.has("immutable"), child[1]])
            if parameter.has("immutable") and value:
                found.setdefault("wholes", {})[child[2]] = types.get(parameter.of), access, value
        elif parameter.has("trace"):
            found.setdefault("traced", []).append(child[2])
        elif parameter.has("declares"):
            given, type = parameter.annotation("given"), types.get(parameter.of, parameter.of)
            found["parameters"].append(type if given is None else f"{given.values[0]}<{type}>")
            found["labels"].append(child[2])
            if closes:
                found.setdefault("closes_params", []).append(len(found["parameters"]) - 1)
            if rng is not None:
                found.setdefault("param_ranges", []).append([len(found["parameters"]) - 1, rng[0], rng[1]])
            if feature.default_value:
                found["defaults"].append(len(found["parameters"]) - 1)
                [given] = [c for p, c in parameters if p.takes == "value"]
                found.setdefault("constants", []).append(settled_default(language, given))
                if given[0] == NODE and any(p.has("place") for p in language.grammar.patterns[given[1]][0].parameters):
                    found.setdefault("placed", {})[str(found["defaults"][-1])] = given[1]
            found.get("names", []).append(child[2])
        for inherits in ("extends", "underlying"):
            if parameter.has(inherits) and types[parameter.of]:
                found[inherits] = types[parameter.of]
        if parameter.has("implements") and types[parameter.of]:
            found.setdefault("implements", []).append(types[parameter.of])
        if parameter.kind in language.variant_kinds and not nodes(child):
            found["errors"].append([node[2], f"'{found['name']}' needs at least one variant"])
        if parameter.takes in ("value", TYPE):
            continue
        for each in nodes(child):
            if each[0] == NODE and parameter.kind in language.produced_kinds and not is_effect_wrap:  # a rule's list
                collect_effects(language, each, found.setdefault("effects", []), found["effects"])
            elif each[0] == NODE:
                interface(language, each, found, access, inlined, accessor, weak, closes, rng, mut, align)
    const, named = feature.annotation("immutable") is not None, found["fields"][fields:]
    consts = {each[0] for each in named if "." not in each[0]} & (  # a property's own field has a dot in its name
        {each[0] for each in named} if const else found.get("consts", {}).keys())
    if consts and (const or feature.bounds in ("min", "range")):
        found.setdefault("consts", {}).update(dict.fromkeys(consts, None if const else rng))
    closed = [e[0] for e in named if feature.closes and "." not in e[0] and found.get("reference_counted") is True]
    lazy, exclusive = feature.annotation("lazy") is not None, feature.annotation("exclusive")
    fine, alone = len(found["errors"]) == before, by_itself(language, node) is not None
    on_parameter, of_type = not alone and len(found["parameters"]) > before_params, found.get("kind") == "TypeName"
    function = alone and found.get("kind") == "Function" and not found.get("constructor")
    takes = exclusive is not None and (not alone or found.get("accessor") == "set")
    bad_acc = (acc and fine and (
        found.get("kind") != "Function" or not found["object"] or found.get("constructor")
        or found["generics"] or found["defaults"] or found["name"] in language.operators
        or len(found["parameters"]) != (0 if acc == "get" else 1)
        or (acc == "set" and found.get("result") != language.void_type)))
    role = "getter with no parameters" if acc == "get" else f"{language.void_type} setter with one parameter".strip()
    checks = [
        (said and feature.kind == language.top and found["name"] is None,
         f"'{feature.label}' is for a declaration with a name, which other code can use"),
        (feature.annotation("abstract") is not None and "TypeName" not in feature.declares
         and (not of_type or not found.get("constructed") or found.get("reference_counted") is not True),
         f"'{feature.label}' can't go on '{found['name']}'" if of_type
         else f"'{feature.label}' is for the declaration of a type"),
        ((feature.align_wrap or derives) and fine and (not of_type or found.get("reference_counted") is True),
         f"'{feature.label}' is for a value type declaration"),
        (feature.mutating_wrap and fine and (not function or not found["object"] or found.get("accessor")
                                             or found.get("overrides") or not found.get("body")),
         f"'{feature.label}' is for a value type member function"),
        (is_inline and (not found.get("body") or found["name"] is None or of_type
                        or any(e in found.get("forbids", ()) for e in found.get("effects", ()))),
         f"'{feature.label}' is for a function or property with a body"),
        (is_effect_wrap and (not alone or of_type or (found["name"] is None and not found.get("body"))),
         f"'{eff_label or feature.label}' is for a function or property"),
        (bool(feature.forbids) and not is_effect_wrap and feature.kind == language.top
         and ((found.get("kind") != "Function" and not found["entry"]) or not found.get("body")),
         f"'{feature.label}' is for a function with a body"),
        (feature.contract and (not alone or not found.get("body") or of_type),
         f"'{feature.label}' is for a function or constructor with a body"),
        (feature.constraint and fine and (not function or found.get("overrides")
                                          or (not found.get("body") and "names" not in found)),
         f"'{feature.label}' is for a non-overriding member function"),
        (feature.closes and fine and not (on_parameter or closed or (function and found["object"] and not accessor)),
         f"'{feature.label}' is for a function or a field of an object, or a parameter"),
        (lazy and fine and (found.get("kind") != "Function" or not reads(language, found["parameters"][-1])),
         f"'{feature.label}' is for a parameter that is a function with a result"),
        (feature.bounds in ("min", "range") and fine and not (consts or on_parameter or function),
         f"'{feature.label}' is for a function, property, parameter or const field"),
        (feature.proven and fine and not function, f"'{feature.label}' is for a member function"),
        (exclusive is not None and fine and not takes and (not function or found.get("result") == language.void_type),
         f"'{feature.label}' is for a parameter, or a function with a result"),
        (bad_acc, f"'{feature.label}' is for an object property {role}"),
        (feature.annotation("test") is not None and len(found["errors"]) == before and (
            found.get("kind") != "Function" or not found.get("body") or found.get("constructor") or found["parameters"]
            or found["generics"] or found.get("accessor") or found.get("result") != language.void_type
            or found["object"] != (feature.kind != language.top)),
         f"'{feature.label}' is for a function or a member function that takes nothing and returns nothing"),
        (exported and len(found["errors"]) == before and (
            found.get("kind") != "Function" or found["access"] != "public" or not found.get("body") or found["generics"]
            or found.get("inline")),
         f"'{feature.label}' is for a function that other packages can use, without type parameters and not inline"),
    ]
    found["errors"].extend([node[2], msg] for bad, msg in checks if bad)
    if closed:
        found.setdefault("closing", []).extend(closed)
    if feature.contract:
        found.setdefault("contracts", []).append(node[2])
    if lazy:
        found.setdefault("lazy", []).append(len(found["parameters"]) - 1)
    if takes:
        found.setdefault("exclusive_params", []).append(len(found["parameters"]) - 1)
    elif exclusive is not None:
        found["exclusive"] = "self" if exclusive.values else "result"
    return found


def unfit(language: Language, target, own: dict, known: dict[str, str]) -> str:
    """What is wrong with a function that a library gives to C, if something is. `known` has the types that its names
    stand for."""
    name, category = own["exported"]
    if not name.isidentifier() or not name.isascii() or target.separator in name or target.reserves(name):
        return f"'{name}' can't be the name of a function for C"
    fit = [each for each, type in language.types.items() if category in type.categories]
    for type in (*own["parameters"], own["result"]):
        if known.get(type, type) not in (*fit, language.void_type):
            return f"C can't have the type '{type}' in a function of a library, only {', '.join(fit)}"
    if "result" in own["labels"] and language.error_effect not in own["forbids"]:
        return "this function can throw, so C gets its result through a parameter with the name 'result'"
    return ""


def reads(language: Language, type: str) -> bool:
    """Whether a type is a function that returns a value, or an optional one."""
    head, given = split(qualifiers(language.present(qualifiers(type)[1]))[1])
    return head == split(language.block_lambda.result)[0] and given[0] != language.void_type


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


# What the name in a child of each kind is looked up as.
LOOKED_UP = {"Function": ("Function",), "TypeName": ("TypeName", TYPE), "Variable": ("TypeName",),
             "Annotation": ("Annotation",)}


def mentioned(language: Language) -> list[list[tuple]]:
    """For each pattern: the children that are the name of a function, a type or a module that the
    pattern uses without declaring it, each as its position, which of those it names, and for a
    module that is @inside another the position of that one. A name that any overload reads as a
    type is looked up as a type. So is a name read as a variable, so that a type's name used as a
    variable gets its own error message, but a constant that is a length counts only where a type names it."""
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
                elif used:
                    names |= {(position, each, -1) for each in LOOKED_UP.get(parameter.kind, ())}
                elif parameter.has("memberOf") and parameter.kind in ("Field", "Function"):
                    names.add((position, "Member", -1))
        found.append(sorted(names))
    return found


@cache
def asked(language: Language, pattern: int) -> tuple:
    """What `mentions` asks about a pattern, the same at each of its nodes: the names it uses by itself, for each
    kind, whether it begins a scope, the names of its `self`, and what each of its children is."""
    first = language.grammar.patterns[pattern][0]
    call = language.grammar.word_calls.get(pattern)
    names = (("Prelude", language.pattern_prelude[pattern]), ("Library", pattern in language.pattern_library and ("",)),
             ("Member", language.pattern_members[pattern]), ("Arguments", pattern in language.pattern_named and ("1",)),
             ("Function", call and (call,)),
             ("Forbids", (first.forbids or any(each.has("forbids") for each in first.parameters)) and ("1",)),
             ("Tests", any(each.has("tests") for each in first.parameters) and ("1",)))
    pushed = (first.scoped or first.loops or "Function" in first.declares
              or first.callable in ("expression", "statements"))
    return ([each for each in names if each[1]], pushed, [each.name for each in first.parameters if each.has("self")], [
        (each.has("declares") and each.takes == "Variable", each.has("binds"), each.takes == "code", each.has("lvalue"),
         each.has("scope") or each.has("body"), each.has("constant"))
        for each in (first.parameters[index] for index in first.order)])


def mentions(language: Language, node: list, found: dict[str, set], modules: list[list],
             scopes: list[set[str]] | None = None) -> None:
    """The functions and types a declaration uses without declaring them, and the modules it names,
    with their tokens."""
    if scopes is None:
        scopes = [set()]
        fields.uses(language, node, found)
    names, pushed, own, children = asked(language, node[1])
    for kind, each in names:
        found.setdefault(kind, set()).update(each)
    first = language.grammar.patterns[node[1]][0]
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
    if pushed:
        scopes.append({*own})
    pending_vars: list[str] = []
    for (declares, binds, code, lvalue, inner_scope, is_constant), child in zip(children, node[4]):
        if declares and child[0] == LEAF:
            pending_vars.append(child[2])
            continue
        if binds:
            bind_scope = [set()]
            for each in nodes(child):
                if each[0] == NODE:
                    mentions(language, each, found, modules, bind_scope)
            pending_vars.extend(bind_scope[0])
            continue
        if pending_vars and code:
            scopes[-1].update(pending_vars)
            pending_vars.clear()
        if lvalue and child[0] == NODE:
            empty = any(each[0] == NODE and not each[4] for each in node[4])  # `Cleared` are those that get a `null`
            for each in ("AssignedAnywhere", "Cleared")[:1 + empty]:  # in a constructor too, unlike `Assigned`
                found.setdefault(each, set()).update(
                    child[4][at][2] for at, kind, _ in language.mentioned[child[1]]
                    if kind == "Member" and child[4][at][0] == LEAF)
        if inner_scope:
            scopes.append(set())
        for each in nodes(child):
            if each[0] == NODE:
                mentions(language, each, found, modules, scopes)
            if is_constant:
                for kind in ("TypeName", TYPE):
                    found.setdefault(kind, set()).update(TYPE_NAME.findall(constant(language, each)))
        if inner_scope:
            scopes.pop()
    if pending_vars:
        scopes[-1].update(pending_vars)
    if pushed:
        scopes.pop()
