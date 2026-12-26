"""What a call says of the objects that it gives as an interface: the class of each, or the caller's own parameter that
has it. effect_graph.py leaves out the methods of all other classes for that."""

from collections.abc import Iterator

from . import releases
from .flow_analysis import every, reassigned, variable
from .inference import Core
from .restrictions import CLASS, ITSELF
from .symbol_table import Local, TypeParameter, UserType


class Passed:
    """What the calls in a declaration pass on."""

    def __init__(self, checker, declaration: Core, takes: list[Local]):
        self.types, self.language = checker.types, checker.language
        self.places = {each: at for at, each in enumerate(takes) if self.is_open(each.type)}
        if self.places:  # those that have the same object everywhere in the function's own code
            for each in {*reassigned(declaration), *(each.source or each for node in every(declaration) for each in (
                    node.closure or {}).get("captures", ()))}:
                self.places.pop(each, None)

    def is_open(self, name: str) -> bool:
        """Whether a value of a type is an object, or `null`, of a class that the type doesn't say."""
        return name in self.types and releases.is_abstract(self.types[self.language.present(name)])

    def concrete(self, name: str) -> bool:
        type = self.types[name]
        return not isinstance(type, TypeParameter) and all(map(self.concrete, releases.arguments(type)))

    def signs(self, node: Core, on: Core | Local | None, me: Local | None, owner: tuple[str, str]) -> Iterator[str]:
        """What the row of a call says at its end. It has the method of an `owner` `on` an object, which is in the
        variable `me`. The class of that object counts if it inherits the method."""
        chain = [] if on is None else self.types.chain(on.type)
        inherits = any((each.module, each.word) == owner for each in chain[1:])
        has = {ITSELF: chain[0].name if inherits else self.places.get(me, "")}
        if node.feature.callable not in ("reference", "bound"):
            for at, each in enumerate(releases.gets(node)):
                if self.is_open(each.type):
                    value = releases.itself(self.language, each)
                    has[at] = self.places.get(variable(value), self.known(value))
        return (f"{CLASS}{at}{CLASS}{what}" for at, what in has.items() if what != "")

    def known(self, value: Core) -> str:
        """The class of the object that a value is, or one that it extends, or "" if its type doesn't say that."""
        type = self.types[name := self.language.present(value.type)]
        return type.name if value.values and isinstance(type, UserType) and type.heap and not (
            releases.is_abstract(type)) and self.concrete(name) else ""
