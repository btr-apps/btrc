"""Which functions of C, Objective-C and WebIDL can wait, as the conventions and the manifests say."""

from .bind_report import check_bind
from .conventions import Convention, RawFunc, RawUnit


def waiting(conv: Convention, kinds: str) -> dict[str, str]:
    """The functions that the convention marks because they can wait, each with the kind of its work. A name goes with
    each of the rule's `endings` too."""
    def words(rule: dict, key: str) -> list[str]:
        return [word.strip() for word in rule.get(key, "").split(",")]
    rules = conv.rules_of("blocking")
    for rule in rules:
        check_bind(rule.get("to") not in kinds.split(","), f"rule '{rule['_id']}' needs one of these as `to`: {kinds}")
    return {name + end: rule["to"] for rule in reversed(rules) for name in words(rule, "symbols")
            for end in ("", *words(rule, "endings"))}


def blocking_kind(fn: RawFunc, ov: dict, unit: RawUnit, waits: dict[str, str], otherwise: str) -> str:
    """The kind of work that a caller waits for, or nothing: the manifest says, or the convention by the function's name
    in C. A method counts as the one of its class's superclasses and protocols does."""
    names = [f"{each}.{fn.name}" for each in unit.family(fn.owner)] if fn.owner else [fn.name, fn.symbol]
    return ov.get("blocking", next((waits[name] for name in names if name in waits), otherwise))
