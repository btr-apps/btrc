"""What a tool finds in files that declare something, as the binder reads it."""

import json

from . import tools
from .conventions import BindingError, Convention, RawConst, RawFunc, RawParam, RawType, RawTypeRef

FOUND = {"RawConst": RawConst, "RawFunc": RawFunc, "RawParam": RawParam, "RawType": RawType, "RawTypeRef": RawTypeRef}


def declared(each: dict):
    """One object of a tool's answer, which says of which kind it is."""
    return FOUND.get(each.pop("is", ""), dict)(**each)


def ask(conv: Convention, name: str, *parts: bytes) -> list[bytes]:
    """The answer of a tool that reads declarations."""
    try:
        return tools.ask(conv.store, name, *parts)
    except tools.Refused as error:
        raise BindingError(": ".join(error.args)) from None


class Rows(dict):
    """The declarations of one kind by their names, each as the tool wrote it until something asks for it."""

    def __init__(self, text: bytes):
        super().__init__(line.split("\t", 1) for line in text.decode().split("\n")[:-1])

    def __getitem__(self, name: str):
        if type(row := super().__getitem__(name)) is str:
            row = self[name] = json.loads(row, object_hook=declared)
        return row

    def get(self, name: str, other=None):
        return self[name] if name in self else other

    def items(self) -> list[tuple]:
        return [(name, self[name]) for name in self]
