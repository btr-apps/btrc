"""What stands at the level of a whole workgroup (`@workgroup`): shared memory, and a wait for the other threads.

Every thread of a workgroup has to come to each wait as often as the others, on every target. So a wait stands in the
body of the function or in a loop there, and nothing leaves one of those early (`E0149`). A target without threads of
its own, such as C, writes the code between two waits as a loop over the threads: see `waiting` and `kept`.
"""

from collections.abc import Iterator

from . import layout
from .flow_analysis import declared, escapes, every, given, reassigned
from .inference import Core
from .symbol_table import CheckError

CODE = "E0149"


def marks(code: Core | list) -> set[bool]:
    """What some code, or a node, has inside: True for a wait, and False for memory that threads share."""
    return {bool(mark.words()) for node in every(code)
            if node is not code and (mark := node.feature.annotation("workgroup")) is not None}


def level(statements: list[Core], loops: tuple = ()) -> Iterator[tuple[Core, tuple, bool]]:
    """Each statement that every thread comes to, the loops around it, and whether threads wait after it in its block:
    the statements of the body, of a block in it, and of a loop in which threads wait."""
    last = max((index for index, node in enumerate(statements) if True in marks([node])), default=-1)
    for index, node in enumerate(statements):
        yield node, loops, index < last
        for parameter, value in zip(node.feature.parameters, node.values):
            loop = parameter.has("loop") and True in marks([value])
            if loop or len(node.values) == 1 and parameter.takes == "code" and node.feature.annotation("terminates"):
                yield from level(value if isinstance(value, list) else [value], (*loops, node) if loop else loops)


def body(function: Core | None) -> list[Core]:
    """The statements of a function that the threads of a workgroup run together, or none of another function's."""
    return [] if function is None or function.feature.annotation("workgroup") is None else next(
        value for parameter, value in zip(function.feature.parameters, function.values) if parameter.has("body"))


def check(types, function: Core | None, declaration: Core) -> None:
    """Refuses a statement for a whole workgroup that only some of its threads may come to, and more shared memory than
    every target has."""
    around, shared = {id(node): loops for node, loops, _ in level(body(function))}, 0
    for node in every(declaration):
        if node is function or (mark := node.feature.annotation("workgroup")) is None:
            continue
        loops, wait = around.get(id(node)), bool(mark.words())
        if loops is None or loops and not wait:
            raise CheckError(node.word, CODE, f"'{node.feature.label}' is for the body of a compute function"
                                              f"{' or a loop there' * wait}, where every thread of a workgroup comes")
        if not wait:
            size, align = layout.type_layout(types, node.resolve("T")[1]) or (0, 1)
            shared += -(-size // align) * align * int(node.resolve("N")[1])
            if shared > mark.number("most"):
                raise CheckError(node.word, "E0103", f"a workgroup shares {shared} bytes here, and {mark.number('most')} "
                                                     "is the most that every target has")
        for local in reassigned(body(function)) & {*given(function)}:
            raise CheckError(node.word, CODE, f"a whole workgroup runs this function together, so it can't assign to its "
                                              f"parameter '{local.text}': copy it into a variable")
        for loop in loops:
            if escapes(loop.values):
                raise CheckError(loop.word, CODE, "threads wait for each other in this loop, so none can leave it or "
                                                  "a pass of it early")
        for each in every(body(function)):
            if (left := each.feature.annotation("terminates")) is not None and not (left.values or left.named):
                raise CheckError(each.word, CODE, "a whole workgroup runs this function together, so no thread can "
                                                  "return early")


def keep(writer, function: Core) -> list[str]:
    """Moves each variable that a thread keeps while others run, and the shared ones, into the memory of the workgroup.
    Gives the lines that declare them there."""
    lines = []
    for node, _, waited in level(body(function)):
        if waited or node.feature.annotation("workgroup") is not None:
            for local in declared(node):
                named = writer.target.emit(node, writer.types).named
                if "member" in named:
                    line, place = (named[each].fill(lambda slot: writer.slot(node, slot)[0]) for each in ("member", "at"))
                    lines.append(line)
                    writer.env_map[local] = place
    return lines
