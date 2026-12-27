"""What the restrictions of a function, such as `throws` and `blocks`, say of an effect and of each other, and the signs
in the summaries that effects.py writes and effect_graph.py reads."""

from collections.abc import Iterable

WRITE = "="  # in a summary, beside the effects of the code: it changes an object
STATIC = "~"  # what a function does that reaches a static field whose object the program changes
KEPT = "^"  # C gets a closure that can change objects, and calls it on the thread that gave it
CALLED = "!"  # it calls such a closure
FACTS = KEPT, CALLED, STATIC  # what it takes for some errors that a function reaches one of these
VALUE = ("", "a function value#", 0)  # what a call of a value reaches whose type lets it leave objects to the caller
OWN, SELF = 2, 4  # added to a call's `caught`: what the call has can't be changed by another thread, or is `self`
CLOSED = 16  # the same: the code that calls it closes what it gives
HAS = 32  # the same, for a static field: the code has what the field leads to, and doesn't read the field itself
CALLED_BY_C = "_tramp_"  # before a callback's name, in the name of the function that C calls for it
CLASS = ":"  # after a call's type arguments, before a place and the object there: its class, or the caller's own place
ITSELF = -1  # the place of the object that has the method. The others are those of the parameters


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
