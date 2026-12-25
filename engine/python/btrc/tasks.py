"""Which variables can have a task that nothing has joined yet, at each node of some code."""

from .closes import OPEN, UNCLOSED, ClosesFlow
from .inference import Core
from .loader import Language, split
from .symbol_table import Local, Word


def present(language: Language, type: str | None) -> str:
    """The type of an optional's value where there is one, or the type itself."""
    head, arguments = split(type or "")
    return arguments[0] if head in language.flattens else type or ""


class Tasks(ClosesFlow):
    """Where a variable can have a task that nothing has joined yet. A method of a task that has an effect joins it. A
    task that nothing joins goes on when its variable ends or gets another value, and is `left` from there on."""

    def __init__(self, checker):
        super().__init__(checker, [], lambda checker, type: (self.has(type), type not in self.names), "")
        self.names = checker.language.tasks
        self.open: dict[Core, set[Local]] = {}  # the variables with such a task after each node
        self.left: dict[Local, Local] = {}  # by variable, what stands for the tasks that it had and that go on
        self.words: dict[Local, Word] = {}  # where a variable lets go of its task, the first of these places

    def has(self, type: str | None) -> bool:
        """Whether a value of a type is a task, or can be one."""
        return split(present(self.checker.language, type))[0] in self.names

    def refuse(self, word: Word, text: str) -> None:
        pass

    def ensure_closed(self, env: dict[Local, int], locs, word: Word, tail: str) -> None:
        for each in locs:
            if env.get(each) in UNCLOSED and each not in self.left.values():
                self.words.setdefault(each, word)
                env[self.left.setdefault(each, Local(each.text, each.type, True))] = OPEN

    def within(self, env: dict[Local, int], outer) -> dict[Local, int]:
        return super().within(env, {*outer, *self.left.values()})

    def join(self, envs: list[dict | None]) -> dict[Local, int] | None:
        after = super().join(envs)
        for each in envs if after is not None else ():
            after.update((local, state) for local, state in (each or {}).items() if local in self.left.values())
        return after

    def closes(self, function: dict, receiver) -> bool:
        return isinstance(receiver, Core | Local) and self.has(receiver.type) and bool(function.get("effects"))

    def saw(self, node: Core, env: dict[Local, int] | None) -> None:
        open = self.open.setdefault(node, set())
        open.update(each for each, state in (env or {}).items() if state in UNCLOSED)

    def expr(self, node: Core, env: dict[Local, int], consume) -> int | None:
        state = None if node.closure and "captures" in node.closure else super().expr(node, env, consume)
        self.saw(node, env)
        return state

    def assign_expr(self, node: Core, env: dict[Local, int]) -> int:
        state = super().assign_expr(node, env)
        self.saw(node.values[node.feature.assigns[0][0]], env)  # the place is written to after the value is there
        return state

    def stmt(self, node: Core, env: dict[Local, int], owned: list[Local]) -> dict[Local, int] | None:
        after = super().stmt(node, env, owned)
        self.saw(node, after)
        return after
