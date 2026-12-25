"""What the restrictions of a function, such as `throws` and `blocks`, say of an effect and of each other."""

from collections.abc import Iterable


def plain(effect: str) -> str:
    """An effect as a message names it: one that a program declares without its module."""
    return effect.rpartition(".")[2]


def covers(forbids: Iterable[str], others: Iterable[str]) -> bool:
    """Whether some effects include all of some others: `blocks` is of every kind, so it includes `blocks:io`."""
    return all(each in forbids or each.partition(":")[0] in forbids for each in others)


def matching_forbid(forbids: Iterable[str], effect: str) -> str | None:
    """The first of some forbidden effects that `effect` is, or can be: `blocks` forbids `blocks:io`, and code of which
    only `blocks` is known can be `blocks:io`."""
    return next((each for each in forbids if covers((each,), (effect,)) or covers((effect,), (each,))), None)


def ends_later(language, forbids: Iterable[str]) -> bool:
    """Whether no object ends in code with some restrictions: it ends in the code after it (@endsLater)."""
    return any(each <= {*forbids} for each in language.ends_later)


def advice(language, forbids: Iterable[str], effect: str) -> str:
    """What to do about an effect that some code may not have, if the restriction that forbids it says so. What a
    restriction says is left out where the code has a wider one."""
    return next((f": {text}" for tags, text in language.advice if tags <= {*forbids} and covers(tags, (effect,))
                 and not any(tags < wider <= {*forbids} for wider, _ in language.forbid_labels)), "")
