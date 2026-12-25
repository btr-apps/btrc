"""What stays the same while a loop or a call runs: a loop reads it before it starts, and a call needs no
reference of its own to it."""

from contextlib import contextmanager

from . import releases
from .changes import call_parts, replaces
from .flow_analysis import declared, every
from .inference import Core
from .intervals import assigned_locals, expr_key, place_key, steady, unwrap_expr
from .symbol_table import Local


def loses(writer, node: Core, value: Core) -> bool:
    """Whether a node gives a function an object from a place where it can be gone before the function ends. It
    can't from a fixed field that is read through a variable, which keeps the object that has the field, unless code
    can ask how many have it."""
    if (supplied := writer.target.supplies.get(node.feature.name)) is not None:
        return not supplied[2]  # one that has a restriction, as @realtime is, runs no code of the program
    if node.feature.callable != "apply" and not any(map(releases.calls, node.feature.parameters)):
        return False
    key = place_key(value, writer)
    while isinstance(key, tuple) and key[0] == "fixed":
        key = key[1]
    return (not isinstance(key, Local) or key in assigned_locals(node)) and replaces(writer.types, node)


def held(node: Core, types):
    """The object or structure of a call that reads only fixed fields of it, if its type is the one of the function."""
    _, function, value, _ = call_parts(node) or (0, {}, None, ())
    if value is None or not function.get("fixed"):
        return None
    value = unwrap_expr(value)
    # A call made direct through an interface marks the method as an entry in the object's table.
    kind = types[value.type]
    return value if kind.module == function["module"] and kind.word == function["name"].rpartition(".")[0] else None


@contextmanager
def copied(writer, loop: Core):
    """Has a loop read a copy of each object or structure that has only fixed fields: one in a variable that the loop
    doesn't assign, or in a fixed field read through one. Nothing else can reach a copy, so the C compiler
    keeps its fields in registers, and it needs no reference. Each is made before the statement that the
    loop is in."""
    before, types, nodes = writer.copies, writer.types, every(loop) if loop.feature.loops else []
    writer.copies = dict(before)
    moved = assigned_locals(nodes, types).union(*map(declared, nodes))
    for value in filter(None, (held(node, types) for node in nodes if not types.starting)):
        key, kind = expr_key(value, writer), types[value.type]
        base = key[1] if isinstance(key, tuple) and key[0] == "fixed" else key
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
    return writer.copies.get(expr_key(value, writer), "") if held(node, writer.types) is unwrap_expr(value) else ""
