"""What a call gives to the parameters of a function: arguments by position and by name, default values, and arguments
that the function reads again."""

from .flow_analysis import origin
from .inference import Core
from .loader import split
from .parser import LEAF, MANY, NODE
from .reader import Parameter, qualifiers
from .symbol_table import CheckError, Expansion, Word
from .type_names import unknown
from .type_text import plural


def kept(checker, word: Word, name: str, types: list[str], category: str) -> list[int]:
    """Which parameters of a function get something from a call that leaves out the one whose type is in a category."""
    found = [n for n, each in enumerate(types) if category not in checker.types[each].categories]
    if len(types) - len(found) > 1:
        raise CheckError(word, "E0103", f"'{name}' has more than one parameter that a call leaves out")
    return found


def check(checker, core: Core, index: int, function: dict | None, value: list, deferred: list) -> None:
    """Checks call arguments, reordering named arguments by parameter label and inserting
    @synthesized(defaultArgument) nodes for omitted parameters with default values."""
    expected = function["parameters"] if function else []
    if function is None:
        if value:
            raise CheckError(value[0].word, "E0103", f"'{checker.types[checker.table.owner].word}' extends no "
                                                     f"type, so nothing takes these")
        return
    if without := core.feature.parameters[index].annotation("without"):
        takes = kept(checker, core.word, function["name"], expected, str(without.values[0]))
        function = {**function, **{key: [function[key][n] for n in takes] for key in ("parameters", "labels")
                                   if key in function}}
        expected = function["parameters"]
    labels, defaults, again = function.get("labels", []), set(function.get("defaults", [])), function.get("lazy", ())
    named, takes = any(each.feature.named_argument for each in value), plural(len(expected), "argument")
    if not defaults and not named and len(value) != len(expected):
        raise CheckError(core.word, "E0103", f"'{function['name']}' takes {takes}, not {len(value)}")
    ordered, seen_named, pos = [None] * len(expected), False, 0
    for each in value:
        if each.feature.named_argument:
            seen_named, (label_word, expr) = True, each.values
            if label_word.text not in labels:
                raise CheckError(label_word, "E0103", f"'{function['name']}' has no parameter '{label_word.text}'")
            slot = labels.index(label_word.text)
            if ordered[slot] is not None:
                raise CheckError(label_word, "E0103", f"argument for '{label_word.text}' is already given")
            ordered[slot], expr.raw = expr, each.raw and (each.raw[0][4][1], each.raw[1])
        elif seen_named:
            raise CheckError(each.word, "E0103", "positional argument can't follow a named argument")
        elif pos >= len(expected):
            raise CheckError(core.word, "E0103", f"'{function['name']}' takes at most {takes}, not {len(value)}")
        else:
            ordered[pos], pos = each, pos + 1
    for slot, (wanted, each) in enumerate(zip(expected, ordered)):
        if each is not None:
            ordered[slot] = lazy(checker, core, wanted, each) if slot in again else each
            checker.expect(core, wanted, ordered[slot], deferred)
    for slot, wanted in enumerate(expected):
        if ordered[slot] is not None:
            continue
        if slot not in defaults:
            least = plural(len(expected) - len(defaults), "argument")
            msg = (f"'{function['name']}' takes at least {least}, not {len(value)}"
                   if not named and defaults else f"'{function['name']}' needs an argument for '{labels[slot]}'")
            raise CheckError(core.word, "E0103", msg)
        if (placed := function.get("placed", {}).get(str(slot))) is not None:  # it stands at the call: see @place
            ordered[slot] = checker.node([NODE, placed, *[core.word.token] * 2, []], core.word.expansion)
            checker.expect(core, wanted, ordered[slot], deferred)
            continue
        arg = Core(checker.language.default_argument,
                   [function, Word(str(slot), core.word.token, core.word.expansion)], core.word)
        arg.generics = {**arg.feature.generics, **function.get("generics", {})}
        known, resolved = core.resolve(wanted)
        if known:
            arg.type, arg.types[arg.feature.result] = resolved, resolved
        else:
            arg.pending = resolved
            deferred.append((wanted, arg))
        ordered[slot] = arg
    if core.feature.body is None:
        core.values[index] = ordered


def lazy(checker, core: Core, wanted: str, value: Core) -> Core:
    """What a call gives to a @lazy parameter: the argument if the parameter takes it, or a lambda that it is the body
    of, which is checked at the argument's place."""
    trial, deferred, raw = Core(core.feature, core.values, core.word), [], value.raw
    trial.generics, trial.types, trial.packs, trial.loose = core.generics, dict(core.types), core.packs, None
    try:
        if value.closure is None:
            checker.expect(trial, wanted, value, deferred)
            checker.compatible(trial, deferred)
        return value
    except CheckError:
        if raw is None:
            raise
        feature = next(each for each in checker.language.features if each.callable == "expression")
        given = split(qualifiers(trial.resolve(wanted)[1])[1])[1]
        while split(given[0])[0] == split(feature.result)[0]:  # an optional function
            given = split(given[0])[1]
        [kind] = [each.kind for each in feature.parameters if not each.has("body")]
        plain = next(n for n, each in enumerate(checker.language.grammar.patterns)
                     if each[0].kind == kind and len(each[0].order) == 1)
        checker.expansions += 1  # what the function is given has names that the argument can't write
        inside = Expansion(checker.expansions, feature, [], value.word, {})
        hidden = [[NODE, plain, 0, 0, [[LEAF, 0, f"{kind}{n}"]]] for n in range(len(given) - 1)]
        values = [raw if each.has("body") else ([MANY, hidden], inside) for each in feature.parameters]
        return checker.fitted(Core(feature, values, value.word), None)


def place_of(checker, core: Core, parameter: Parameter) -> Word:
    """What a @place parameter has: a line, which is counted when the file is put together, a module, or else the name
    of the function."""
    text = {"line": f"\x00N{origin(core.word)}\x00", "module": checker.table.module}.get(
        str(parameter.annotation("place").values[0]), checker.table.own["name"])
    return Word(text, core.word.token, core.word.expansion)


def ambiguous(given: list, where: Word, label: str) -> CheckError:
    """The error where more than one declaration fits some expressions. One of them may have no type yet, so that every
    declaration fits it."""
    return next((unknown(each) for value in given for each in (value if isinstance(value, list) else [value])
                 if isinstance(each, Core) and each.pending is not None and each.category is None),
                CheckError(where, "E0107", f"'{label}' is ambiguous here: more than one declaration matches"))
