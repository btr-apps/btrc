"""The members that a type has without declaring them: the constructor of a struct with a parameter for each field, the
operators that are made from the fields and the accessors of public fields, as trees that are checked like written ones,
and the values of an enum."""

from collections.abc import Callable

from .layout import finish_enum_categories
from .lexer import lex, number
from .loader import ACCESS, TYPE, VALUE, Language
from .parser import LEAF, MANY, NODE, Parser

TYPE_TREE, VALUE_TREE = 6, 7  # where a row of a type's fields has the trees of the field's type and initial value


def unplaced(tree: list, place: Callable[[int], int] = lambda token: 0) -> list:
    """A copy of a tree that stands nowhere in the file, or in another place."""
    if tree[0] == LEAF:
        return [LEAF, place(tree[1]), tree[2]]
    if tree[0] == MANY:
        return [MANY, [unplaced(each, place) for each in tree[1]]]
    return [NODE, tree[1], place(tree[2]), place(tree[3]), [unplaced(each, place) for each in tree[4]]] if (
        tree[0] == NODE) else [*tree]


def columns(rows: list, *places: int) -> list[list]:
    """For each of these places the trees that all rows have there, as a list of the program: a name, or a tree. Only
    an initial value keeps its place, for the lines of what it makes."""
    return [[MANY, [[LEAF, 0, row[at]] if isinstance(row[at], str) else row[at] if at == VALUE_TREE else unplaced(
        row[at]) for row in rows]] for at in places]


def called(name: str) -> str:
    """The name that a program gives a field: the property's for the field behind one, which has dots in its name."""
    return name.split(".")[1] if "." in name else name


def memberwise_constructor(loaded: Language, declared: dict, fields: list[list]) -> tuple[list, str]:
    """The constructor of a struct that writes none, as the use of a shorthand with the struct's fields, and who can
    call it. The last fields that have an initial value are the parameters with a default."""
    fields = [[*each, called(each[0])] for each in fields]
    first = next((at for at in range(len(fields), 0, -1) if fields[at - 1][VALUE_TREE] is None), 0)
    hidden = any(access == ACCESS[1] and "." not in name for name, _, access, *_ in fields)
    return [NODE, loaded.from_fields, 0, 0, [
        [LEAF, 0, declared["name"]], *columns(fields[:first], TYPE_TREE, -1), *columns(
            fields[first:], TYPE_TREE, -1, VALUE_TREE), *columns(fields, 0, -1)]
            ], ACCESS[1] if hidden else declared["access"]


def derived_members(language: Language, declared: dict, fields: list[list], names: list[str]) -> list[tuple]:
    """The members that a type can get without declaring them, each with what is known of it: the operators that are
    made from its fields (@derives), and the accessors of its public fields, for the interfaces that it implements."""
    feature, generics, made = language.by_name.get(declared.get("feature")), [n for n, _ in declared["generics"]], []
    for _, category, _, makes in feature.derives if feature is not None else ():
        if makes and all(language.operator_categories.get(name) != category for name in names):
            written = lex(declared["name"] + f"<{','.join(generics)}>" * bool(generics), language.symbols)
            type = unplaced(Parser(written, language.grammar).node(TYPE))
            made.append(([NODE, language.grammar.named[makes], 0, 0, [type, *columns(declared["fields"], 0)]], {}))
    consts, weak = declared.get("consts", {}), {name for name, *_, weak in declared["fields"] if weak}
    for name, _, access, *_, type, _ in fields if declared.get("implements") or declared.get("extends") else ():
        for role, makes in language.field_accessors.items():
            if (access or declared["access"]) == ACCESS[0] and "." not in name and name not in (*weak, *names) and (
                    role == "get" or name not in consts and declared["reference_counted"]):
                made.append(([NODE, language.grammar.named[makes], 0, 0, [unplaced(type), [LEAF, 0, name]]],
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
