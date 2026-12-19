"""Function bodies as flat arrays, children first.

A node comes right after its last child, and `size` counts the node and everything under it, so a
node's last child is at node - 1 and each child's previous sibling is at child - size[child].
Parsing only appends: an infix operator's left side is already in the arrays when the operator is
read, so nothing is ever inserted. Carbon stores its parse tree this way. A Feature node is a
pattern from core.btrd or features/: `data` says which one, and its children are its holes in order.
"""

from array import array
from enum import IntEnum


class NodeKind(IntEnum):
    Block = 0      # token: '{'. children: statements
    Variable = 1   # token: the name. children: an optional TypeName, then the value
    Return = 2     # children: the value, if there is one
    Evaluate = 3   # an expression used as a statement. children: the expression
    Feature = 4    # token: the pattern's first word or operator. data: the syntax id. children: the holes
    Name = 5
    Number = 6
    Call = 7       # token: the function's name. data: 1 when there's a receiver, its first child (Console.print)
    TypeName = 8
    Field = 9      # token: the field's name. children: the object (counter.count)


class Tree:
    def __init__(self) -> None:
        self.kinds = array("B")
        self.tokens = array("I")
        self.sizes = array("I")
        self.data = array("I")

    def __len__(self) -> int:
        return len(self.kinds)

    def add(self, kind: NodeKind, token: int, first: int | None = None, data: int = 0) -> int:
        """Appends a node whose children start at node `first`. A leaf leaves it out."""
        node = len(self.kinds)
        self.kinds.append(kind)
        self.tokens.append(token)
        self.sizes.append(node - (node if first is None else first) + 1)
        self.data.append(data)
        return node

    def kind(self, node: int) -> NodeKind:
        return NodeKind(self.kinds[node])

    def children(self, node: int) -> list[int]:
        result, child, first = [], node - 1, node - self.sizes[node] + 1
        while child >= first:
            result.append(child)
            child -= self.sizes[child]
        result.reverse()
        return result
