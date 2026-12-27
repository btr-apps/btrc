"""What a call says of the objects that it gives as an interface: the class of each, or the caller's own parameter that
has it, also by way of a variable that never has another one, like the one that a loop has its items in. effect_graph.py
leaves out the methods of all other classes for that."""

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
        nodes = every(declaration)
        new = [(node.values[to], node.values[value]) for node in nodes for to, value in node.feature.assigns if (
            value is not None and isinstance(node.values[to], Local) and self.is_open(node.values[to].type))]
        if self.places or new:  # those that have the same object everywhere in the function's own code
            others = {*reassigned(declaration), *(each.source or each for node in nodes for each in (
                node.closure or {}).get("captures", ()))}
            self.places = {each: at for each, at in self.places.items() if each not in others}
            for local, value in new:
                self.places.update({} if local in others or (what := self.what(value)) == "" else {local: what})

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
                    has[at] = self.what(each)
        return (f"{CLASS}{at}{CLASS}{what}" for at, what in has.items() if what != "")

    def what(self, value: Core) -> int | str:
        """The place of the parameter that a value is, or its class, or "" if nobody can say."""
        value = releases.itself(self.language, value)
        return self.places.get(variable(value), self.known(value))

    def known(self, value: Core) -> str:
        """The class of the object that a value is, or one that it extends, or "" if its type doesn't say that."""
        type = self.types[name := self.language.present(value.type)]
        return type.name if value.values and isinstance(type, UserType) and type.heap and not (
            releases.is_abstract(type)) and self.concrete(name) else ""
