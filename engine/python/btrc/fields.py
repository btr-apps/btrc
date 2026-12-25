"""The fields that can't change once their object or structure is made, which this calls fixed.

Such a field is const, or private and assigned only by its type's constructors, and these use `self` for
nothing else, so that no other code sees the object before it is whole. A file has all the code that can
name its private fields, so its parse says which these are. What is read from one stays the same whatever a
program calls or stores: bounds.py keeps its proofs, and loop_reads.py has a loop read it once.
"""

from itertools import chain

from .loader import TYPE_NAME, Language, split
from .parser import LEAF, MANY, NODE

# What the parts of a node can be if the target's template for it is all that it runs. Their names are checked apart.
PLAIN = {"value", "code", "Type", "TypeName", "OfType", "TypeArguments", "Variable", "Function", "Arguments", "Field",
         "Name", "Number", "Character", "String"}


def uses(language: Language, tree: list, found: dict[str, set]) -> None:
    """Adds to the names that a declaration mentions two kinds about fields, and `Other` if one of its nodes isn't
    known to run only what its template has. `Assigned` has those that it
    assigns, without what a constructor assigns to its own object, and with "[]" after one that it only
    assigns a part of. `Self` has the members that it reads of `self`, "" for any other use of `self`, and
    "." for a function that it calls and for a member of anything else, unless that is a call such as `Math.min(a, b)`,
    whose object is one word. `Static` has these: "Math.min" where the object is one word, which can be a type, ".min"
    where it is anything else, and "min" for a function that is called without one. It also has "a." for each word whose
    value goes anywhere but to a function, or to where a member or an element of it is read."""
    assigned, read, static = (found.setdefault(kind, set()) for kind in ("Assigned", "Self", "Static"))

    def word_of(node: list | None) -> str:
        """The variable that a node is, if it is no more than that."""
        return node[4][0][2] if node and node[0] == NODE and len(node[4]) == 1 and node[4][0][0] == LEAF and (
            language.grammar.patterns[node[1]][0].parameters[0].takes == "Variable") else ""

    def visit(node: list, me: str, member: bool, place: str | None, inside: str) -> None:
        first = language.grammar.patterns[node[1]][0]
        own = next((each.name for each in first.parameters if each.has("self")), "")
        inside = "closure" if first.callable in ("expression", "statements") else inside or (
            "constructor" if first.annotation("constructor") is not None else "")
        children = [(first.parameters[index], each) for index, child in zip(first.order, node[4])
                    for each in (child[1] if child[0] == MANY else [child])]
        if first.callable or not {*first.effects} <= {language.error_effect} or any(
                each.takes not in PLAIN or each.has("context") for each in first.parameters):  # that is a variable
            found.setdefault("Other", set()).add("")
        name = next((each[2] for parameter, each in children if each[0] == LEAF and parameter.has("memberOf")), "")
        direct = bool(me) and any(word_of(each) == me for _, each in children)
        called = next((each[2] for parameter, each in children if each[0] == LEAF and parameter.takes == "Function"
                       and not parameter.has("declares") and each[2] not in language.types), "")
        word = next((each[2] for parameter, each in children if name and called and each[0] == LEAF
                     and parameter.takes == "Variable"), None)
        object = next((each for parameter, each in children if parameter.takes == "value"), None) if (
            name or first.annotation("lvalue") is not None) else None
        if (name or called) and not direct:
            static.add(f"{word or word_of(object)}.{name}" if name else called)
        static.update(f"{word_of(each)}." for parameter, each in children
                      if parameter.takes != "Arguments" and each is not object and word_of(each))
        read.update([name if direct else "."] if (name or called) and word is None else [], [""] if me and own else [])
        if name and place is not None and not (direct and inside == "constructor"):
            assigned.add(name + place)
        place = "[]" if place is not None and len(children) > 1 else place
        for parameter, each in children:
            if each[0] == NODE:
                held = bool(name) and inside != "closure"
                visit(each, me or own, held, "" if parameter.has("lvalue") else place, inside)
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


def imported(path: str, kind: str = "alone"):
    """The names that the modules which a module can use declare, what is harmless of those, and of itself."""
    [scope], [own] = (yield [("scope", path)]), (yield [("harmless", path)])
    others = yield [("declarations", other) for other in scope["visible"]]
    found = yield [(kind, other) for other in scope["visible"]]
    return {label.rpartition(".")[2] for each in others for label, *_ in each}, {*chain(*found)}, {*own}


def plain(language: Language) -> tuple[set[str], set[str]]:
    """The types of numbers and nothing, of what has only these in it, and the words that limit a type parameter to such
    a type, or to one without operators of its own. And the types of addresses."""
    kinds = [(name, each.categories, not (each.reference_counted or each.heap or each.native or each.abstract))
             for name, each in language.types.items()]
    return {name for name, _, number in kinds if number} | {
        word for _, words, number in kinds if number for word in words} - {
        word for _, words, number in kinds if not number for word in words} - {
        *language.operator_categories.values(), *(key for key, *_ in language.keys.values())} | {
        name for name, each in language.generic.items() if not (each.heap or each.native or each.abstract)}, {
        name for name, each in language.generic.items() if each.native}


def harmless(run, path: str):
    """What runs no code of the program's by the rules of changes.py: the cases of a module's enums that are stored as
    numbers, and of a @native module the static functions that forbid allocation, have no effect and take only numbers
    and addresses, the getters like that of a structure which give one, the classes that are made from numbers and texts
    only, and what reads or writes an element at an index. The name of a structure of such a module that has elements is
    there too, with a "<"."""
    language = run.language
    table, parsed = yield [("table",), ("parse", path)]
    if parsed is None or parsed["diagnostics"]:
        return []
    declared = parsed.get("declarations", ())  # none where the module doesn't parse
    cases = [f"{made['name']}.{case}" for each in declared if (made := each["declares"]).get("underlying")
             for case in made.get("variants", ())]
    if not language.cell or not table["native"][table["owner"][path]]:
        return cases
    (numbers, pointers), texts = plain(language), {each.rpartition(".")[2] for each in language.texts}
    classes = {each["label"] for each in declared if each["declares"].get("reference_counted")}
    found: dict[str, bool] = {}
    for each in declared:
        made, word = each["declares"], split(each["owner"] or "")[0]
        if not word or made.get("kind") != "Function":
            continue
        limits, given = dict(made["generics"]), {*made["parameters"]}
        indexes = [proof[2] for proof in made.get("proven", ()) if proof[0] == "index"]
        found.update((f"{word}.{name}", True) for name in indexes)
        if indexes and word not in classes:
            found[f"{word}<"] = True
        label = word if made.get("constructor") else each["label"]
        getter = word not in classes and made.get("accessor") == "get" and (
            split(made["result"])[0] in pointers or made["result"] in numbers)
        found[label] = bool(indexes) or found.get(label, True) and (
            word in classes and given <= numbers | texts if made.get("constructor") else (
                getter or not made["object"]) and not made.get("effects") and {
                *language.cell.effects} <= {*made.get("forbids", ())} and all(
                limits.get(type, type) in numbers or split(type)[0] in pointers for type in given))
    return cases + sorted(label for label, holds in found.items() if holds)


def alone(run, path: str):
    """What is harmless of a module, and what else of a @native one runs no other code by its text. That uses what is
    harmless of other modules, and not this of them, since two modules can use each other."""
    table, parsed, own = yield [("table",), ("parse", path), ("harmless", path)]
    if parsed is None or not table["native"][table["owner"][path]]:
        return own
    declared, found = parsed.get("declarations", ()), (yield from imported(path, "harmless"))
    inside = run_alone(run.language, declared, *found)
    return sorted({*own, *(each["label"] for each in declared)} - {
        each["label"] for each in declared if (each["label"], each["n"]) not in inside and each["label"] not in own})


def run_alone(language: Language, declared: list[dict], others: set[str], safe: set[str], own: set[str]) -> set:
    """The functions of a file, each as its name and number, that run no other code by their text. Each node of one
    runs only its template, or calls a function in `safe`, in `own` or of these. Each name is one of its own variables,
    of the numbers in the structure that it is a method of, or of the language's types, which nothing here or in
    `others` declares again. One that reads a module's constant isn't, since that can be a structure with operators of
    its own. A parameter can be a structure with elements that is in `safe`: the function reads and writes those, and
    does nothing else with it than what is in `safe`."""
    numbers, pointers = plain(language)
    types = {each["declares"]["name"]: each["declares"] for each in declared if not each["owner"]}
    here = {each["declares"]["name"] for each in declared}
    known = language.types.keys() - others - here | (pointers - others - here)
    safe = {each for each in safe if each.partition(".")[0].rstrip("<") not in here} | own

    def holds(each: dict, safe: set[str]) -> bool:
        made, mentions, word = each["declares"], each["mentions"], split(each["owner"] or "")[0]
        type, limits = types.get(word, {}), dict(made["generics"])
        if made.get("kind") != "Function" or not made.get("body") or made.get("constructor") or "Other" in mentions or (
                made["object"] and type.get("reference_counted")):
            return False

        def number(name: str) -> bool:
            return all(limits.get(one, one) in numbers for one in TYPE_NAME.findall(name))

        def elements(name: str, of) -> bool:
            head, given = split(name.rpartition("!")[2])
            return head in of and bool(given) and all(map(number, given))

        lent, address = {each[:-1] for each in safe if each[-1] == "<"}, split(made["result"])[0] in pointers
        given = dict(zip(made.get("labels", ()), made["parameters"]))
        names = {name for name, kind, *_ in type.get("fields", ()) if number(kind) or elements(kind, pointers)
                 or address and split(kind)[0] in pointers} if made["object"] else set()
        words = known | lent | {name for name, limit in limits.items() if address or limit in numbers}
        for use in mentions["Static"]:
            one, dot, name = use.partition(".")
            kind = split(given.get(one, "").rpartition("!")[2])[0]
            if use not in safe if one not in given and (name or not dot) else (
                    f"{kind}.{name}" not in safe if kind in lent else name):
                return False
            if one not in given and (name or not dot):
                words.add(one)
        return (address or number(made["result"])) and all(
            number(type) or elements(type, lent | pointers) for type in made["parameters"]) and (
                {*mentions["Self"]} <= {".", *names} and {*mentions["Function"], *mentions["TypeName"]} <= words)

    found, before = set(), None
    while found != before:
        before, labels = found, {each["label"] for each in declared if (each["label"], each["n"]) not in found}
        now = safe | {each["label"] for each in declared} - labels
        found = {(each["label"], each["n"]) for each in declared if holds(each, now)}
    return found


def fixed_fields(types, type) -> dict:
    """The fields of a type that never change, but for a constructor of its own, which can assign them."""
    return {} if split(type.name)[0] == types.starting else (type.shape or {}).get("fixed", {})


def mark(language: Language, declared: list[dict], types: dict[str, dict], functions: dict[str, list],
         others: set[str], safe: set[str], own: set[str]) -> None:
    """Adds to each class and structure of a file its fixed fields, each with whether its parts are fixed too.
    And to its functions whether a getter gives nothing else, and whether an inline one reads nothing else of an
    object that has no other fields. A structure is immutable if all its fields are fixed and it has no @mut method,
    so that only an assignment to its place changes it. A function also gets whether it runs no other code, and the
    numbers of its parameters whose default values run none."""
    assigned = {name for each in declared for name in each["mentions"].get("Assigned", ())}
    members: dict[str, list] = {}
    for each in declared:
        members.setdefault(split(each["owner"] or "")[0], []).append((each, {*each["mentions"].get("Self", ())}))
    for word, type in types.items():
        names, inside, consts = {name for name, *_ in type["fields"]}, members.get(word, ()), type.get("consts", ())
        if type["reference_counted"] is False or type["extends"] or any(
                each["declares"].get("constructor") and not used <= {".", *names} for each, used in inside):
            continue
        fixed = type["fixed"] = {
            name: name in consts or f"{name}[]" not in assigned for name, _, access, _, weak in type["fields"]
            if not weak and (name in consts or access == "private" and name not in assigned)}
        whole = {name for name in fixed if fixed[name]}
        if type["reference_counted"] is None and whole == names and not any(
                each.get("mutating") for functions in type["functions"].values() for each in functions):
            type["immutable"] = True
        for each, used in inside:
            alone = used == {*each["mentions"].get("Member", ())} <= whole
            copied = (type["reference_counted"] or type.get("immutable")) and used - {"."} <= whole == names
            for function in type["functions"].get(each["declares"]["name"], ()):
                if function["n"] == each["n"] and not function.get("virtual"):
                    function.update({key: True for key, holds in (
                        ("gives", alone and function.get("accessor") == "get"),
                        ("fixed", copied and function.get("inline"))) if holds})
    found = run_alone(language, declared, others, safe, own)
    for each in declared:
        made, word = each["declares"], split(each["owner"] or "")[0]
        inside = functions if not word or made.get("constructor") else types.get(word, {}).get("functions", {})
        for function in inside.get(made["name"], ()):
            if function["n"] == each["n"]:
                function.update({"alone": True} if (each["label"], each["n"]) in found else {})
                function.update({"settled": [index for index, said in zip(made["defaults"], made["constants"])
                                             if said == "" or said in safe | own]} if made.get("constants") else {})
