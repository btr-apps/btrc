"""The annotations that a program declares: effects of its own, and rules, which forbid effects.

A parse can't know what an annotation of a program stands for, so an interface has it as `:name`, and a type as
`@:name`. The build looks each one up where a module names it, and puts in its place the effects that it stands for.
From there on a rule of a program is checked as the language's own are, by the same code.

    annotations(path)            the annotations that a module declares
    annotation(path, name)       what one that a module names stands for
    rule names                   how a message names what each rule of the program forbids
"""

import json
import re

from .reader import qualify_type
from .symbol_table import usable

QUALIFIED = re.compile(r"(?:@[\w.:]+)+!")  # what a type has before it for the effects that it forbids


def settled(text: str, known: dict[str, list]) -> str:
    """Types with each annotation of a program, which they have as `@:name`, replaced by the effects that its rule
    forbids. One that is an effect and no rule can't go on a type, so it leaves what `written` gives for that."""
    def forbidden(found: re.Match) -> str:
        rules = [known.get(tag, ["", [tag]])[1] for tag in found.group()[1:-1].split("@")]
        return "@!" if None in rules else qualify_type({each for rule in rules for each in rule}, "")

    return QUALIFIED.sub(forbidden, text) if known else text


def settle(interface: dict, known: dict[str, list]) -> dict:
    """An interface with each annotation of a program, which it has as `:name`, replaced by what that stands for:
    the effect that it is, or the effects that its rule forbids."""
    if not known:
        return interface
    made = json.loads(settled(json.dumps(interface), known))
    given = [known.get(each, ["", [each]]) for each in made.get("forbids", ())]
    made["effects"] = [*made.get("effects", ()), *(name for name, rule in given if rule is None)]
    made["forbids"] = list(dict.fromkeys(each for _, rule in given for each in rule or ()))
    return made


class Annotations:
    """The build's queries for them."""

    def annotations(self, path: str):
        """The annotations that a module declares, each with who can use it and the effects that its rule names."""
        [parsed] = yield [("parse", path)]
        return {each["label"][1:]: {"access": each["access"], "rule": each["declares"].get("effects")}
                for each in (parsed or {}).get("declarations", [])
                if each["declares"].get("kind") == "Annotation" and not each["n"]}

    def annotation(self, path: str, word: str, listed: bool = False):
        """What an annotation is where a module names it: its full name, which is an effect, and for a rule the
        effects that it forbids. None if there is none that the module can use. A rule can't be `listed` in another."""
        scope, table = yield [("scope", path), ("table",)]
        files = [path, *scope["visible"]]
        declared = yield [("annotations", other) for other in files]
        for other, found in ((other, each[word]) for other, each in zip(files, declared) if word in each):
            if usable(table, path, other, found):
                names = [each[1:] for each in found["rule"] or () if each[0] == ":" and not listed]
                inside = yield [("annotation", other, name, True) for name in names]
                return [f"{table['modules'][other]}.{word}", found["rule"] and sorted(
                    {*(each for each in found["rule"] if each[0] != ":"), *(each[0] for each in inside if each)})]
        return None

    def rule_names(self):
        """The effects that each rule of the program forbids, with the rule's name. Only the check of a declaration
        that has an error asks for them. Of two rules that forbid the same, a message names the first."""
        [table] = yield [("table",)]
        declared = yield [("annotations", path) for path in table["modules"]]
        rules = [(path, word) for path, each in zip(table["modules"], declared) for word in each if each[word]["rule"]]
        found = yield [("annotation", *each) for each in rules]
        return sorted([forbids, f"@{word}"] for (_, word), (_, forbids) in zip(rules, found))

    def meant(self, path: str, declarations: list[dict]):
        """What each annotation of a program that some declarations name stands for, as `settle` takes it."""
        names = sorted({name for each in declarations for name in each["mentions"].get("Annotation", ())})
        found = (yield [("annotation", path, name) for name in names]) if names else ()
        return {f":{name}": each for name, each in zip(names, found) if each}
