"""The members that a type has without declaring them: the constructor of a struct with a parameter for each field, the
operators that are made from the fields and the accessors of public fields, as trees that are checked like written ones,
and the values of an enum."""

from .layout import finish_enum_categories
from .lexer import lex, number
from .loader import ACCESS, TYPE, VALUE, Language
from .parser import LEAF, MANY, NODE, Parser


def unplaced(tree: list) -> list:
    """A copy of a tree that stands nowhere in the file."""
    if tree[0] == LEAF:
        return [LEAF, 0, tree[2]]
    if tree[0] == MANY:
        return [MANY, [unplaced(each) for each in tree[1]]]
    return [NODE, tree[1], 0, 0, [unplaced(each) for each in tree[4]]] if tree[0] == NODE else [*tree]


def stored(loaded: Language, whole: list, name: str) -> list[tuple]:
    """The fields that a type's tree declares, and those of its properties: who can use each, the tree of its type, its
    name, the name that a program gives it, and the tree of its initial value if it has one."""
    pats, fields = loaded.grammar.patterns, []

    def scan(node: list, acc: str, outer_acc: str) -> None:
        if node[0] != NODE:
            return
        f = pats[node[1]][0]
        hit = next((a for a in ACCESS if f.annotation(a)), "")
        cur, next_outer = (hit, acc) if hit else (acc, outer_acc)
        if "Field" in f.declares and not f.annotation("variant"):
            ps = {f.parameters[i].takes: c for i, c in zip(f.order, node[4])}
            fn = next((c[2] for i, c in zip(f.order, node[4])
                       if f.parameters[i].has("declares") and f.parameters[i].kind == "Field"), "")
            if ps.get(TYPE) is not None and fn:
                if "." not in fn:
                    fields.append((cur, ps[TYPE], fn, fn, ps.get("value")))
                elif len(parts := fn.split(".")) == 3 and parts[0] == name:
                    fields.append((outer_acc, ps[TYPE], fn, parts[1], ps.get("value")))
            return
        for i, ch in zip(f.order, node[4]):
            if not f.parameters[i].has("body") and f.parameters[i].takes == "code":
                for e in (ch[1] if ch[0] == MANY else [ch]):
                    scan(e, cur, next_outer)

    scan(whole, "", "")
    return fields


def memberwise_constructor(loaded: Language, whole: list, declared: dict) -> tuple[list, str]:
    """Builds a synthesized memberwise constructor AST for a non-heap type with no explicit constructor."""
    pats, name = loaded.grammar.patterns, declared["name"]
    fields, cats = stored(loaded, whole, name), set(declared["categories"])
    acc = (ACCESS[1] if any(a == ACCESS[1] for a, *_ in fields) else ACCESS[0]
           if declared["access"] == ACCESS[0] and all(a == ACCESS[0] for a, *_ in fields) else "")
    c_pat = next((i for i, o in enumerate(pats) if any(
        f.annotation("constructor") and next((f.generics.get(p.kind) for p in f.parameters
                                              if p.has("self")), None) in cats for f in o)),
        loaded.default_constructor[1])
    ctor_f = pats[c_pat][0]
    p_kind = next((p.kind for p in ctor_f.parameters if p.takes == "code" and not p.has("body")
                   and any(f.kind == p.kind and "Variable" in f.declares for f in loaded.features)), None)
    if not fields or p_kind is None:
        return [NODE, c_pat, 0, 0, [[LEAF, 0, name] if ctor_f.parameters[pi].has("declares") else [MANY, []]
                                    for pi in ctor_f.order]], acc
    sk = next(p.kind for p in ctor_f.parameters if p.has("body"))

    def find(fn):
        return next((i for i, o in enumerate(pats) if fn(o[0])), None)

    p_pat = find(lambda f: len(f.order) == 2 and not f.default_value and f.kind == p_kind
                 and [f.parameters[j].takes for j in f.order] == [TYPE, "Variable"])
    dp_pat, rd = find(lambda f: f.default_value and f.kind == p_kind), find(lambda f: f is loaded.reads)
    as_p = find(lambda f: f.assigns and len(f.order) == 2 and f.kind == VALUE
                and f.parameters[f.order[0]].has("lvalue") and f.parameters[f.order[1]].has("retains"))
    es_p = find(lambda f: f.kind == sk and not f.annotation("extern") and len(f.order) == 1
                and f.parameters[f.order[0]].takes == "value" and f.parameters[f.order[0]].kind in f.generics)
    mb_p = find(lambda f: f.annotation("lvalue") and len(f.order) == 2 and not f.components
                and f.parameters[f.order[0]].takes == "value" and f.parameters[f.order[1]].takes == "Field"
                and f.parameters[f.order[1]].has("memberOf"))
    self_n = next(p.name for p in ctor_f.parameters if p.has("self"))
    fdef = next((i for i in range(len(fields), 0, -1) if fields[i - 1][4] is None), 0) if dp_pat else len(fields)
    params = [[NODE, dp_pat, 0, 0, [unplaced(tn), [LEAF, 0, pn], unplaced(vn)]] if idx >= fdef and vn and dp_pat
              else [NODE, p_pat, 0, 0, [unplaced(tn), [LEAF, 0, pn]]] for idx, (_, tn, _, pn, vn) in enumerate(fields)]
    stmts = [[NODE, es_p, 0, 0, [[NODE, as_p, 0, 0, [
        [NODE, mb_p, 0, 0, [[NODE, rd, 0, 0, [[LEAF, 0, self_n]]], [LEAF, 0, fn]]],
        [NODE, rd, 0, 0, [[LEAF, 0, pn]]]]]]] for _, _, fn, pn, _ in fields]
    return [NODE, c_pat, 0, 0, [
        [LEAF, 0, name] if ctor_f.parameters[pi].has("declares") else [MANY, stmts] if ctor_f.parameters[pi].has("body")
        else [MANY, params] if ctor_f.parameters[pi].kind == p_kind else [MANY, []] for pi in ctor_f.order]], acc


def derived_members(language: Language, declared: dict, tree: list, names: list[str]) -> list[tuple[list, dict]]:
    """The members that a type can get without declaring them, each with what is known of it: the operators that are
    made from its fields (@derives), and the accessors of its public fields, for the interfaces that it implements."""
    feature, generics, made = language.by_name.get(declared.get("feature")), [n for n, _ in declared["generics"]], []
    patterns = {each[0].name: index for index, each in enumerate(language.grammar.patterns)}
    for _, category, _, makes in feature.derives if feature is not None else ():
        if makes and all(language.operator_categories.get(name) != category for name in names):
            written = lex(declared["name"] + f"<{','.join(generics)}>" * bool(generics), language.symbols)
            type = unplaced(Parser(written, language.grammar).node(TYPE))
            fields = [[LEAF, 0, name] for name, *_ in declared["fields"]]
            made.append(([NODE, patterns[makes], 0, 0, [type, [MANY, fields]]], {}))
    consts, weak = declared.get("consts", {}), {name for name, *_, weak in declared["fields"] if weak}
    fields = stored(language, tree, declared["name"]) if declared.get("implements") or declared.get("extends") else ()
    for access, type, name, called, _ in fields:
        for role, makes in language.field_accessors.items():
            if access == ACCESS[0] and name == called and name not in (*weak, *names) and (
                    role == "get" or name not in consts and declared["reference_counted"]):
                made.append(([NODE, patterns[makes], 0, 0, [unplaced(type), [LEAF, 0, name]]],
                             {"result_range": consts[name]} if role == "get" and consts.get(name) else {}))
    return made


def finish_variants(language: Language, found: dict, counts: dict, again) -> None:
    """Computes variant values or 1-based tags, spare value, and source-order duplicate checks."""
    raw_variants = found.pop("variants")
    found.pop("variant_functions", None)
    spare_cat = found.pop("spare_category", None)
    if not raw_variants:
        return
    owner, underlying = found["name"], found.get("underlying")
    backing = language.types.get(underlying) if underlying else None
    is_int = backing is not None and backing.lowest is not None and backing.mantissa is None
    variants, kept_fns, next_val = {}, [], 0 if underlying else 1
    for name, token, lit, neg, fn_info in raw_variants:
        if underlying is not None:
            parsed = number(lit) if lit is not None else None
            val = (-parsed if neg else parsed) if isinstance(parsed, int) else next_val
            next_val = val + 1
        else:
            val, next_val = next_val, next_val + 1
        member = f"{owner}.{name}"
        counts[member] = counts.get(member, 0) + 1
        if counts[member] == 1:
            variants[name] = val
            if fn_info is not None:
                kept_fns.append({"name": name, "parameters": fn_info[0], "labels": fn_info[1], "defaults": fn_info[2],
                                 "tag": val})
        else:
            again(name, owner, token)
    found["variants"] = variants
    if is_int:
        finish_enum_categories(backing, variants, found, spare_cat, found.pop("zero_category", None))
    if kept_fns:
        found["variant_functions"] = kept_fns
