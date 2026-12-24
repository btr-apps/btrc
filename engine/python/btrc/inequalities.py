"""What is known about the integers of a function: linear inequalities between its variables.

`r[y * stride + x]` is in range where `y * stride + x - r.length + 1` is at most 0. A sum has how often
each product of variables is in it, and the lowest and the highest value of the rest. A fact is a sum
that is at most 0. To find the highest value of a sum, each product in it is replaced in turn by what
a fact allows for it: `y - height + 1`, which is at most 0, says that `y * stride` is at most
`height * stride - stride`, if `stride` isn't negative.

A variable is a `Local`, or a tuple for something that is read through one, as `r.length` is. The
numbers here have no limits: intervals.py makes a sum only of code that can't wrap around.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator

Sum = tuple[dict[tuple, int], int, int]
UNKNOWN = (-2**64, 2**64)  # wider than every integer type
DEEPEST = 8  # how many products one after another are replaced by what a fact allows for them


def number(low: int, high: int | None = None) -> Sum:
    return {}, low, low if high is None else high


def only(variable) -> Sum:
    return {(variable,): 1}, 0, 0


def plus(a: Sum, b: Sum, by: int = 1) -> Sum:
    """a + b * by"""
    terms = dict(a[0])
    for product, count in b[0].items():
        terms[product] = terms.get(product, 0) + count * by
    ends = b[1] * by, b[2] * by
    return {product: count for product, count in terms.items() if count}, a[1] + min(ends), a[2] + max(ends)


def times(a: Sum, b: Sum) -> Sum:
    """a * b, where the rest of each is one number."""
    made = number(0)
    for product, count in (*a[0].items(), ((), a[1])):
        terms = {tuple(sorted(product + each, key=hash)): n for each, n in (*b[0].items(), ((), b[1])) if n}
        rest = terms.pop((), 0)
        made = plus(made, (terms, rest, rest), count)
    return made


class Env:
    """What is known at one place in a function: the lowest and highest value of each variable, facts
    about several, sums that aren't 0, and the class of the object in a variable. `types` has the
    lowest and highest value that each variable can ever have, and every place shares it. `settled` is
    whether what the code at this place reads through a variable is still so when that code has run, and
    `impossible` whether two of the facts contradict each other, so that no program gets here."""
    __slots__ = ("iv", "facts", "unequal", "concrete", "types", "settled", "impossible")

    def __init__(self, iv=None, facts=None, unequal=(), concrete=None, types=None):
        self.iv: dict = dict(iv or ())
        self.facts: dict[frozenset, Sum] = dict(facts or ())
        self.unequal: list[Sum] = list(unequal)
        self.concrete: dict = dict(concrete or ())
        self.types: dict = {} if types is None else types
        self.settled, self.impossible = True, False

    def copy(self) -> Env:
        made = Env(self.iv, self.facts, self.unequal, self.concrete, self.types)
        made.settled, made.impossible = self.settled, self.impossible
        return made

    def range(self, product: tuple) -> tuple[int, int]:
        """The lowest and the highest value of a product, as far as each variable in it says."""
        low, high = 1, 1
        for each in product:
            ends = [one * other for one in (low, high) for other in self.iv.get(each) or self.types.get(each, UNKNOWN)]
            low, high = min(ends), max(ends)
        return low, high

    def about(self, product: tuple) -> Iterator[Sum]:
        """The facts with a product in them. For `y * stride` those are also the facts about `y`, times
        `stride`, where that isn't negative."""
        yield from (fact for fact in self.facts.values() if product in fact[0])
        for at, each in enumerate(product if len(product) > 1 else ()):
            rest = product[:at] + product[at + 1:]
            if self.range(rest)[0] >= 0:
                low, high = self.range((each,))
                known = [({(each,): 1}, -high, -high), ({(each,): -1}, low, low), *self.about((each,))]
                yield from (times(fact, ({rest: 1}, 0, 0)) for fact in known)

    def highest(self, sum: Sum, replaced: frozenset = frozenset()) -> int:
        """The highest value that is known for a sum."""
        terms, _, high = sum
        if not terms:
            return high
        product, count = next(iter(terms.items()))
        replaced |= {product}
        rest = {each: n for each, n in terms.items() if each != product}
        found = self.highest((rest, 0, high + count * self.range(product)[count > 0]), replaced)
        for fact in self.about(product) if len(replaced) <= DEEPEST else ():
            by = fact[0].get(product, 0)
            if by * count > 0 and count % by == 0 and replaced.isdisjoint(fact[0].keys() - {product}):
                found = min(found, self.highest(plus((terms, high, high), fact, -(count // by)), replaced))
        return found

    def ends(self, sum: Sum) -> tuple[int, int]:
        """The lowest and the highest value that are known for a sum."""
        return -self.highest(plus(number(0), sum, -1)), self.highest(sum)

    def learn(self, sum: Sum) -> None:
        """Adds that a sum is at most 0, and what follows for each variable in it."""
        terms, low, _ = sum
        for product, count in terms.items():
            if len(product) == 1:
                rest = {each: -n for each, n in terms.items() if each != product}
                most = self.highest((rest, -low, -low)) // abs(count)
                ends = self.range(product)
                ends = (ends[0], min(ends[1], most)) if count > 0 else (max(ends[0], -most), ends[1])
                if ends[0] <= ends[1]:
                    self.iv[product[0]] = ends
        name = frozenset(terms.items())
        if any(len(each) + len(terms) > 2 for each in terms) and (
                name not in self.facts or self.facts[name][1] < low):
            self.facts[name] = terms, low, low

    def nonzero(self, sum: Sum) -> bool:
        """Whether a sum is known not to be 0."""
        low, high = self.ends(sum)
        return low > 0 or high < 0 or any(self.ends(plus(sum, each, by)) == (0, 0)
                                          for each in self.unequal for by in (1, -1))

    def drop(self, changed: Callable[[object], bool], grows: dict | None = None) -> None:
        """Forgets what is known about each variable that changes. Of one that only gets higher, which
        is 1 in `grows`, or only lower, which is -1, the facts stay that this can't make false."""
        ways = grows or {}

        def kept(terms: dict[tuple, int]) -> bool:
            return all(count * ways[product[0]] < 0 if len(product) == 1 and product[0] in ways
                       else not any(each in ways or changed(each) for each in product)
                       for product, count in terms.items())

        self.iv = {each: ends for each, ends in self.iv.items() if not changed(each)}
        self.facts = {name: fact for name, fact in self.facts.items() if kept(fact[0])}
        self.unequal = [each for each in self.unequal if not any(
            one in ways or changed(one) for product in each[0] for one in product)]
        self.concrete = {each: name for each, name in self.concrete.items() if not changed(each)}

    def share(self, old, new) -> None:
        """Says of `new`, which has the same object as `old`, what is known about what is read through that."""
        def moved(each):
            return new if each == old else (each[0], moved(each[1]), *each[2:]) if isinstance(each, tuple) else each

        for known in (self.iv, self.types):
            known.update([(moved(each), ends) for each, ends in known.items() if moved(each) != each])
        for terms, low, high in list(self.facts.values()):
            terms = {tuple(sorted(map(moved, product), key=hash)): count for product, count in terms.items()}
            self.facts.setdefault(frozenset(terms.items()), (terms, low, high))

    def assign(self, variable, value: Sum | None, changed: Callable[[object], bool]) -> None:
        """Gives a variable a new value. Where that is its old one and a number, the facts about it move."""
        moved = [plus(fact, number(-fact[0].get((variable,), 0) * value[1])) for fact in self.facts.values()
                 if all(product == (variable,) or not any(map(changed, product)) for product in fact[0])
                 ] if value is not None and value[0] == {(variable,): 1} and value[1] == value[2] else []
        if value is not None and any(map(changed, (each for product in value[0] for each in product))):
            value = number(*self.ends(value))
        self.drop(changed)
        self.facts.update((frozenset(fact[0].items()), fact) for fact in moved)
        if value is not None:
            self.learn(plus(only(variable), value, -1))
            self.learn(plus(value, only(variable), -1))


def join(envs: Iterable[Env]) -> Env:
    """What is known after one of several paths: what is known at the end of each that a program can take."""
    every = list(envs)
    first, *others = [each for each in every if not each.impossible] or every[:1]
    made = first.copy()
    for each in others:
        both = {name: min(fact, each.facts[name], key=lambda one: one[1])
                for name, fact in made.facts.items() if name in each.facts}
        both.update((name, fact) for one, other in ((made, each), (each, made)) for name, fact in one.facts.items()
                    if name not in both and other.highest(fact) <= 0)
        made.iv = {name: (min(ends[0], each.iv[name][0]), max(ends[1], each.iv[name][1]))
                   for name, ends in made.iv.items() if name in each.iv}
        made.facts = both
        made.unequal = [one for one in made.unequal if one in each.unequal]
        made.concrete = {name: value for name, value in made.concrete.items() if each.concrete.get(name) == value}
    return made
