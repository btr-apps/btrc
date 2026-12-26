"""The fields that can't change once their object or structure is made, which this calls fixed.

Such a field is const, or private and assigned only by its type's constructors, and these use `self` for
nothing else, so that no other code sees the object before it is whole. A file has all the code that can
name its private fields, so its parse says which these are. A property without code, such as
`{ get; private set; }`, is a private field under another name, unless a class of the program replaces it.
What is read from a fixed field stays the same whatever a program calls or stores: bounds.py keeps its proofs,
and loop_reads.py has a loop read it once.
"""


from functools import cache

from .loader import Language, split
from .parser import LEAF, MANY, NODE

# What the parts of a node can be if the target's template for it is all that it runs. Their names are checked apart.
PLAIN = {"value", "code", "Type", "TypeName", "TypeArguments", "Variable", "Function", "Arguments", "Field", "Name",
         "Number", "Character"}


@cache
def asked(language: Language, pattern: int) -> tuple:
    """What `uses` asks about a pattern, the same at each of its nodes: the name of its `self`, whether it is a closure
    or a constructor, whether it runs more than its template, and what each of its children is."""
    first = language.grammar.patterns[pattern][0]
    return (next((each.name for each in first.parameters if each.has("self")), ""),
            "closure" if first.callable in ("expression", "statements") else "",
            "constructor" if first.annotation("constructor") is not None else "",
            bool(first.callable or not {each.takes for each in first.parameters} <= PLAIN or not {
                *first.effects} <= {language.error_effect}),
            [(each.has("memberOf"), each.takes == "Function" and not each.has("declares"), each.takes == "Variable",
              each.has("counted"), each.has("lvalue")) for each in (first.parameters[index] for index in first.order)])


def uses(language: Language, tree: list, found: dict[str, set]) -> None:
    """Adds to the names that a declaration mentions two kinds about fields, and `Other` if one of its nodes isn't
    known to run only what its template has. `Assigned` has those that it
    assigns, without what a constructor assigns to its own object, and with "[]" after one that it only
    assigns a part of. `Self` has the members that it reads of `self`, "" for any other use of `self`, and
    "." for a function that it calls and for a member of anything else. `Asked` has the fields whose references it asks
    about. A call such as `Math.min(a, b)`, whose object
    is one word, isn't in that but in `Static`, since the word can be a type."""
    assigned, read = found.setdefault("Assigned", set()), found.setdefault("Self", set())

    def visit(node: list, me: str, member: bool, place: str | None, inside: str) -> None:
        own, closure, constructor, other, parameters = asked(language, node[1])
        inside = closure or inside or constructor
        children = [(parameter, each) for parameter, child in zip(parameters, node[4])
                    for each in (child[1] if child[0] == MANY else [child])]
        if other:
            found.setdefault("Other", set()).add("")
        name, direct, calls, word = "", False, False, None
        for (of_object, function, variable, *_), each in children:
            if each[0] == LEAF:
                name = name or (each[2] if of_object else "")
                calls = calls or (function and each[2] not in language.types)
                word = each[2] if variable and word is None else word
            elif each[0] == NODE and len(each[4]) == 1 and each[4][0][::2] == [LEAF, me]:
                direct = True
        word = word if name and calls else None
        if word is not None:
            found.setdefault("Static", set()).add(f"{word}.{name}")
        read.update([name if direct else "."] if (name or calls) and word is None else [], [""] if me and own else [])
        if name and place is not None and not (direct and inside == "constructor"):
            assigned.add(name + place)
        place = "[]" if place is not None and len(children) > 1 else place
        for (*_, counted, lvalue), each in children:
            if counted:  # `self` is more than its fields to it, whose references it asks about
                found.setdefault("Asked", set()).update(child[2] for child in each[4] if child[0] == LEAF)
                read.add("")
            if each[0] == NODE:
                held = bool(name) and inside != "closure"
                visit(each, me or own, held, "" if lvalue else place, inside)
            elif me and each[0] == LEAF and each[2] == me and not member:
                read.add("")

    visit(tree, "", False, None, "")


def settled_default(language: Language, node: list) -> str | None:
    """What a default value is that no code has to run for: "" for a number, also a negative one, or a text, or two
    names such as `Quality.Full`, which can be a case of an enum. None for any other."""
    first, words = language.grammar.patterns[node[1]][0], node[4]
    if first.callable or first.effects or any(each[0] == MANY for each in words):
        return None
    if {each.takes for each in first.parameters} <= {"value", "Number", "Character", "String"}:
        return "" if len(words) < 2 and all(
            each[0] == LEAF or settled_default(language, each) == "" for each in words) else None
    names = [each if each[0] == LEAF else each[4][0] for each in words if each[0] == LEAF or len(each[4]) == 1]
    return ".".join(each[2] for each in names) if len(names) == len(words) == 2 and names[0][0] == names[1][0] == LEAF \
        else None


def is_literal(language: Language, node: list) -> bool:
    """Whether a default value is a number or a text in quotes, or a word such as `true`: it can stand at the call."""
    takes = {each.takes for each in language.grammar.patterns[node[1]][0].parameters}
    return takes <= {"Number", "Character", "String"} and settled_default(language, node) == ""


def imported(path: str):
    """The names that the modules which a module can use declare, and what is harmless of those and of its own."""
    [scope] = yield [("scope", path)]
    others = yield [("declarations", other) for other in scope["visible"]]
    own, *found = yield [("harmless", other) for other in (path, *scope["visible"])]
    return {label.rpartition(".")[2] for each in others for label, *_ in each}, set().union(*found), {*own}


def harmless(run, path: str):
    """What runs no code of the program's by the rules of changes.py: the cases of a module's enums that are stored as
    numbers, and the static functions of a @native module's types that forbid allocation, have no effect and take only
    numbers."""
    language = run.language
    table = yield from run.table_of(path)
    [parsed] = yield [("parse", path)]
    if parsed is None or parsed["diagnostics"]:
        return []
    declared = [each["declares"] for each in parsed.get("declarations", ())]  # none where the module doesn't parse
    cases = [f"{made['name']}.{case}" for made in declared if made.get("underlying")
             for case in made.get("variants", ())]
    if not language.cell or not table["native"][table["owner"][path]]:
        return cases
    kinds = [(each.name, each.categories, not (each.reference_counted or each.heap or each.native or each.abstract))
             for each in language.types.values()]
    plain = {name for name, _, number in kinds if number} | {
        word for _, words, number in kinds if number for word in words} - {
        word for _, words, number in kinds if not number for word in words}
    found: dict[str, bool] = {}
    for each in parsed.get("declarations", ()):
        made = each["declares"]
        if each["owner"] and made.get("kind") == "Function" and not made.get("constructor"):
            limits = dict(made["generics"])
            found[each["label"]] = found.get(each["label"], True) and not (made["object"] or made.get("effects")) and {
                *language.cell.effects} <= {*made.get("forbids", ())} and all(
                limits.get(type, type) in plain for type in (*made["parameters"], *filter(None, [made["result"]])))
    return cases + sorted(label for label, holds in found.items() if holds)


def fixed_fields(types, type) -> dict:
    """The fields of a type that never change, but for a constructor of its own, which can assign them."""
    return {} if split(type.name)[0] == types.starting else (type.shape or {}).get("fixed", {})


def mark(language: Language, declared: list[dict], types: dict[str, dict], functions: dict[str, list],
         others: set[str], safe: set[str], mine: set[str]) -> None:
    """Adds to each class and structure of a file its fixed fields, each with whether its parts are fixed too, and
    those that code asks about: see intervals.place_key.
    And to its functions whether a getter gives nothing else, and whether an inline one reads nothing else of an
    object that has no other fields. A function that has no object, or a structure, is alone if each node of it is
    one that runs only its template or calls a function in `safe`, and each name is one of its own variables, of the
    structure's fields or of the language's types, which nothing here or in `others` declares again: True if it can't
    make an object either. One
    that reads a module's constant isn't, since that can be a structure with operators of its own. A structure
    is immutable if all its fields are fixed and it has no @mut method, so that only an assignment to its place
    changes it. A function also gets the numbers of its parameters whose default values run no code, and whether it is
    one of those in `mine` that are harmless, so that changes.py says of a call what `safe` says of it here."""
    assigned = {name for each in declared for name in each["mentions"].get("Assigned", ())}
    here = {each["declares"]["name"] for each in declared}
    asked = {name for each in declared for name in each["mentions"].get("Asked", ())}
    known = language.types.keys() - others - here
    members: dict[str, list] = {}
    for each in declared:
        members.setdefault(split(each["owner"] or "")[0], []).append((each, {*each["mentions"].get("Self", ())}))
    for word, type in (*types.items(), ("", {"fields": (), "functions": functions, "reference_counted": False})):
        names, own = {name for name, *_ in type["fields"]}, members.get(word, ())
        # The properties without code that no class replaces, each with whether only this file can assign it.
        stored = {name: all(each["access"] == "private" for each in found if each["accessor"] == "set")
                  for name, found in type["functions"].items()
                  if all(each.get("backing") and not each.get("virtual") for each in found)}
        consts = type.get("consts", ())
        for each, used in own:
            mentions, static = each["mentions"], {*each["mentions"].get("Static", ())}
            owners = {name.partition(".")[0] for name in static}
            plain = "Prelude" not in mentions or "Library" not in mentions and all(
                kind in language.types for name, kind, *_ in type["fields"] if name in used)  # what an error is made of
            inside = each["declares"].get("kind") == "Function" and "Other" not in mentions and not owners & here and (
                static <= safe and used <= names) and known >= {*mentions["Function"], *mentions["TypeName"]} - owners
            for function in type["functions"].get(each["declares"]["name"], ()):
                if inside and function["n"] == each["n"] and (plain or function.get("forbids")) and not (
                        type["reference_counted"] and function.get("object")):
                    function["alone"] = plain
        if type["reference_counted"] is False or type["extends"] or any(
                each["declares"].get("constructor") and not used <= {".", *names, *stored} for each, used in own):
            continue
        called = {name: name.split(".")[1] if "." in name else name for name in names}  # by what code calls them
        fixed = type["fixed"] = {
            name: name in consts or f"{called[name]}[]" not in assigned for name, _, access, _, weak in type["fields"]
            if not weak and (name in consts or access == "private" and called[name] not in assigned
                             and stored.get(called[name], called[name] == name))}
        if counted := sorted(name for name in fixed if called[name] in asked):
            type["asked"] = counted
        whole = {name for name in fixed if fixed[name]}
        steady = whole | {called[name] for name in whole}
        if type["reference_counted"] is None and whole == names and not any(
                each.get("mutating") for functions in type["functions"].values() for each in functions):
            type["immutable"] = True
        for each, used in own:
            alone = used == {*each["mentions"].get("Member", ())} <= steady
            copied = (type["reference_counted"] or type.get("immutable")) and whole == names and used <= {".", *steady}
            for function in type["functions"].get(each["declares"]["name"], ()):
                if function["n"] == each["n"] and not function.get("virtual"):
                    function.update({key: True for key, holds in (
                        ("gives", alone and function.get("accessor") == "get"),
                        ("fixed", copied and function.get("inline"))) if holds})
    cases = safe | {f"{word}.{case}" for word, type in types.items() if type.get("underlying")
                    for case in type.get("variants", ())}
    for each in declared:
        made, word = each["declares"], split(each["owner"] or "")[0]
        inside = functions if not word or made.get("constructor") else types.get(word, {}).get("functions", {})
        for function in inside.get(made["name"], ()):
            if function["n"] == each["n"] and made.get("constants"):
                function["settled"] = [index for index, said in zip(made["defaults"], made["constants"])
                                       if said == "" or said in cases]
            if each["label"] in mine:
                function["harmless"] = True
