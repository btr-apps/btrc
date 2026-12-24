"""Code that a feature's body gets from what a program declares: a node for each part of a type, which is a field of a
struct or a case of an enum, and one for each test of a package. The language names the features of the nodes. The
build's queries for the tests are here too."""

from collections.abc import Sequence

from .inference import Core
from .lexer import lex, location
from .loader import VALUE, Language, split
from .parser import LEAF, MANY, NODE, PARAMETER
from .reader import Feature, Parameter
from .symbol_table import CheckError, Expansion, UserType, Word


def node(language: Language, token: int, feature: Feature, given) -> list:
    """A node of a feature. For each parameter `given` has a node, or the text of a name or a literal."""
    children = [given(feature.parameters[index]) for index in feature.order]
    pattern = next(n for n, found in enumerate(language.grammar.patterns) if feature in found)
    return [NODE, pattern, token, token, [
        each if isinstance(each, list) else [LEAF, token, each] for each in children]]


def inside(core: Core) -> Expansion:
    """For code that stands in a feature's body."""
    return Expansion(core.word.expansion.number, core.feature, core.values, core.word, core.types)


def filled(checker, core: Core, parameter: Parameter) -> Word | tuple:
    """What a @typeName or a @parts parameter has, for the type of the expression that it names."""
    own, language, token = core.feature.by_name, checker.language, core.word.token
    said = parameter.annotation("parts") or parameter.annotation("typeName")
    value = core.values[own[str(said.values[0])]]
    if value.type is None:
        raise CheckError(value.word, "E0104", "can't infer which type this is", False)
    type = checker.types[value.type]
    if parameter.takes == "String":
        return Word(language.spell(type.name), token, core.word.expansion)
    each, reads = (language.by_name[str(name)] for name in said.values[1:])
    others = language.by_name[str(said.named["others"])] if "others" in said.named else None

    def part(feature: Feature, name: str, values: Sequence[str] = ()) -> list:
        """A node gets what the feature around it has under the same names, the name of the part and the part. For the
        `values` of an enum's case there are nodes of the feature that its own @parts names."""
        def given(one: Parameter) -> list | str:
            if (inner := one.annotation("part")) is not None and inner.values:
                return [MANY, [part(language.by_name[str(inner.values[0])], each) for each in values]]
            if one.takes == "TypeName":  # where an expression can stand too, it is read as one
                return type.name if feature.kind != VALUE else node(
                    language, token, language.reads, lambda _: type.name)
            if one.takes in ("String", "Field", "Function", "Variable") and not (
                    one.takes == "String" and one.name in own):
                return f'"{name}"' if one.takes == "String" else name
            return part(reads, name) if one.has("part") else [
                PARAMETER, own[one.name if one.name in own else str(said.values[0])], token]
        return node(language, token, feature, given)

    fields = type.fields.items() if isinstance(type, UserType) else ()
    cases = [part(language.by_name[str(said.named["values"])], name, case["labels"]) for name, [case, *_] in (
        type.functions.items() if "values" in said.named else ()) if "tag" in case]
    seen = [name for name, (_, access, *_) in fields if others is None or access == "public"]
    return [MANY, cases + [part(each, name) for name in seen] + [
        part(others, "") for _ in range(len(seen) < len(fields))]], inside(core)


def listed(checker, core: Core, parameter: Parameter) -> list[Core]:
    """What a @tests parameter has: the tests of the package, each as a value."""
    language, token, found = checker.language, core.word.token, []
    case, function, method = (language.by_name[str(name)] for name in parameter.annotation("tests").values)
    for module, type, name, limit, line in checker.table.tests:
        kind = node(language, token, language.reads, lambda _: f"{module}.{type}")
        body = node(language, token, method, lambda one: kind if one.takes == "TypeName" else name) if type else (
            node(language, token, function, lambda _: f"{module}.{name}"))
        own = f"{type}.{name}" if type else name
        suite = ".".join([module.removeprefix(checker.table.own["package"] + "."), *filter(None, [type])])
        said = {"body": body, "limit": str(limit), "line": str(line),
                **{key: f'"{text}"' for key, text in (
                    ("suite", suite), ("name", name), ("module", module), ("function", own))}}
        found.append(checker.node(node(language, token, case, lambda one: said[one.name]), inside(core)))
    return found


def confirm(checker) -> None:
    """A test in a class needs a new object, so the class has to be one that can be made without arguments."""
    if (owner := checker.table.owner) is not None:
        type = checker.types[owner]
        made = [each for each in type.shape["constructors"] if len(each["parameters"]) == len(each.get("defaults", ()))]
        if type.shape["generics"] or type.shape["abstract"] or not made:
            raise CheckError(Word("", 0, checker.root_exp), "E0103", f"a test gets a new object, and a "
                             f"'{split(owner)[0].rpartition('.')[2]}' can't be made without arguments")


def tests(run, root: int):
    """The tests in the modules of a package: each as its module, its type or None, its name, the milliseconds that it
    may take and its line."""
    [table], found = (yield [("table",)]), []
    paths = sorted((path for path, owner in table["owner"].items() if owner == root), key=table["modules"].get)
    for path, parsed in zip(paths, (yield [("parse", path) for path in paths])):
        marked = [each for each in (parsed or {}).get("declarations", []) if each["declares"].get("test")]
        source = run.read(path) if marked else ""
        starts = lex(source, run.language.symbols).starts
        found += [[table["modules"][path], each["owner"], each["declares"]["name"], *each["declares"]["test"],
                   location(source, starts[each["first"] + each["declares"]["token"]])[0]] for each in marked]
    return found


def emitted(run, path: str):
    """The declarations of a module that the program has, as `declarations` gives them: its tests are only in one that
    lists them."""
    declarations, parsed, table = yield [("declarations", path), ("parse", path), ("table",)]
    marked = [bool(each["declares"].get("test")) for each in (parsed or {}).get("declarations", [])]
    if not any(marked):
        return declarations
    own = yield [("parse", other) for other, owner in table["owner"].items() if owner == table["owner"][path]]
    if any("Tests" in each["mentions"] for module in own if module for each in module.get("declarations", [])):
        return declarations
    return [each for each, test in zip(declarations, marked) if not test]
