"""Function bodies as flat arrays in preorder.

A node's children follow it, and `size` counts the node and everything under it, so node i's
next sibling is at i + size[i]. Four arrays hold the whole tree, with no node objects and no
pointers. A Feature node is a pattern from core.btrd: `data` says which one, and its children are
the pattern's holes in order.
"""

from array import array
from enum import IntEnum


class NodeKind(IntEnum):
    Block = 0      # children: statements
    Variable = 1   # token: the name. children: an optional TypeName, then the value
    Assign = 2     # token: the target. children: the value
    Return = 3     # children: the value, if there is one
    Evaluate = 4   # an expression used as a statement. children: the expression
    Feature = 5    # token: the pattern's first word. data: the syntax id. children: the holes
    Name = 6
    Number = 7
    Call = 8       # token: the function's name. data: 1 when there's a receiver (Console.print)
    TypeName = 9


class Tree:
    def __init__(self) -> None:
        self.kinds = array("B")
        self.tokens = array("I")
        self.sizes = array("I")
        self.data = array("I")

    def __len__(self) -> int:
        return len(self.kinds)

    def begin(self, kind: NodeKind, token: int, data: int = 0) -> int:
        """Adds a node. A leaf is complete; a parent needs `end` after its children."""
        self.kinds.append(kind)
        self.tokens.append(token)
        self.sizes.append(1)
        self.data.append(data)
        return len(self.kinds) - 1

    def end(self, node: int) -> None:
        self.sizes[node] = len(self.kinds) - node

    def wrap(self, first: int, kind: NodeKind, token: int, data: int = 0) -> int:
        """Inserts a parent before node `first`. An infix operator needs this, because its left
        operand is parsed before the operator is seen."""
        self.kinds.insert(first, kind)
        self.tokens.insert(first, token)
        self.sizes.insert(first, 1)
        self.data.insert(first, data)
        return first

    def kind(self, node: int) -> NodeKind:
        return NodeKind(self.kinds[node])

    def children(self, node: int) -> list[int]:
        result, child, stop = [], node + 1, node + self.sizes[node]
        while child < stop:
            result.append(child)
            child += self.sizes[child]
        return result
