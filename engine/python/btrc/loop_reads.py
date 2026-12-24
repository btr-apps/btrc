"""What a loop reads before it starts, because it stays the same in it."""

from contextlib import contextmanager

from .flow_analysis import declared, every
from .inference import Core
from .intervals import assigned_locals, call_parts, expr_key, steady
from .symbol_table import Local


def held(node: Core):
    """The object of a call that reads only fixed fields of it."""
    return parts[2] if (parts := call_parts(node)) is not None and parts[1].get("fixed") else None


@contextmanager
def copied(writer, loop: Core):
    """Has a loop read a copy of each object that has only fixed fields: one in a variable that the loop
    doesn't assign, or in a fixed field read through one. Nothing else can reach a copy, so the C compiler
    keeps its fields in registers, and it needs no reference. Each is made before the statement that the
    loop is in."""
    before, types, nodes = writer.copies, writer.types, every(loop) if loop.feature.loops else []
    writer.copies = dict(before)
    moved = assigned_locals(nodes, types).union(*map(declared, nodes))
    for value in {id(each): each for each in map(held, nodes) if each is not None and not types.starting}.values():
        key = expr_key(value, writer)
        base, kind = key[1] if isinstance(key, tuple) and key[0] == "fixed" else key, types[value.type]
        if isinstance(base, Local) and key not in writer.copies and base not in moved and types[base.type].heap and all(
                steady(types, each) for each in (*(type for type, *_ in kind.fields.values()),
                                                 *map(kind.of, kind.shape.get("private_rc", ())))):
            writer.temporaries += 1
            text = writer.local(value) if isinstance(value, Local) else writer.emit(value)[0]
            writer.copies[key] = str(writer.temporaries)
            writer.statements[-1][0].append(writer.type(value.type, "copy", text, writer.copies[key]))
    yield
    writer.copies = before


def copy(writer, node: Core, value) -> str:
    """The number of the copy that a node reads instead of a value, if there is one."""
    return writer.copies.get(expr_key(value, writer), "") if held(node) is value else ""
