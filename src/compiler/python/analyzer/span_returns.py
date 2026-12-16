"""Prove the caller owns the storage projected by a class Span method."""

from __future__ import annotations

from ..syntax.ast import generated as ast
from .types import SPAN_SLICE_PARAMETERS

# Cannot collide with a source access path. Carries non-returnable storage
# through local Span aliases without registering a mutable named owner.
TEMPORARY_OWNER = "<temporary>"


def pointer_fields(types, record: ast.TypeExpr):
    """Only an external buffer, never storage inside a by-value record."""
    declaration = types.index.struct_table.get(types.record_tag_name(record.base))
    if declaration is None or declaration.is_union:
        return
    for field in types.record_fields(declaration):
        backing = types.canonical_type(field.type)
        if backing is not None and backing.pointer_depth == 1 and not backing.is_array:
            yield field.name


class SpanProjection:
    """Track immutable Span aliases and require one external root on all paths.

    This runs at declaration time, before expression analysis. An empty view
    (the empty root name) can join any proven root. None means no proof.
    """

    def __init__(self, types, member: ast.MethodDecl) -> None:
        self.types = types
        self.parameters = {p.name: types.canonical_type(p.type) for p in member.params}
        self.returned: str | None = None

    def proves(self, body: ast.Block) -> bool:
        aliases = {
            name: name
            for name, t in self.parameters.items()
            if t is not None and t.base == "Span" and not t.pointer_depth and not t.is_array
        }
        return self._block(body, aliases) and self.returned is not None

    @staticmethod
    def _join(left: str | None, right: str | None) -> str | None:
        if left is None or right is None or (left and right and left != right):
            return None
        return left or right

    def _block(self, block: ast.Block, incoming: dict[str, str]) -> bool:
        aliases = incoming.copy()
        for statement in block.statements:
            if isinstance(statement, ast.VarDeclStmt):
                if statement.name in self.parameters or statement.name in aliases:
                    return False
                if not self._pure(statement.initializer, aliases):
                    return False
                root = self._origin(statement.initializer, aliases)
                if root is not None:
                    aliases[statement.name] = root
            elif isinstance(statement, ast.ReturnStmt):
                if not self._pure(statement.value, aliases):
                    return False
                root = self._origin(statement.value, aliases)
                self.returned = self._join(self.returned or "", root)
                if self.returned is None:
                    return False
            elif isinstance(statement, ast.IfStmt):
                if not self._branch(statement, aliases):
                    return False
            elif isinstance(statement, ast.Block):
                if not self._block(statement, aliases):
                    return False
            else:
                return False
        return True

    def _branch(self, branch: ast.IfStmt, aliases: dict[str, str]) -> bool:
        if not self._pure(branch.condition, aliases) or not self._block(branch.then_block, aliases):
            return False
        other = branch.else_block
        if isinstance(other, ast.ElseIf):
            return self._branch(other.if_stmt, aliases)
        return other is None or isinstance(other, ast.ElseBlock) and self._block(other.body, aliases)

    def _pure(self, expression, aliases: dict[str, str]) -> bool:
        """Reject even nested writes, exposed addresses, and unproved calls."""
        pending = [expression]
        while pending:
            node = pending.pop()
            if isinstance(node, (ast.Identifier, ast.IntLiteral, ast.BoolLiteral, ast.NullLiteral, ast.SizeofExpr)):
                continue
            if isinstance(node, ast.UnaryExpr) and node.op in {"!", "~", "-", "+"}:
                pending.append(node.operand)
            elif isinstance(node, ast.BinaryExpr):
                pending.extend((node.left, node.right))
            elif isinstance(node, ast.TernaryExpr):
                pending.extend((node.condition, node.true_expr, node.false_expr))
            elif isinstance(node, ast.CastExpr):
                pending.append(node.expr)
            elif isinstance(node, ast.FieldAccessExpr):
                pending.append(node.obj)
            elif isinstance(node, ast.IndexExpr):
                pending.extend((node.obj, node.index))
            elif isinstance(node, ast.CallExpr):
                target = node.callee
                if isinstance(target, ast.FieldAccessExpr) and target.field in {"isEmpty", "isValid", "length"}:
                    if self._origin(target.obj, aliases) is None:
                        return False
                elif self._origin(node, aliases) is None:
                    return False
                if isinstance(target, ast.FieldAccessExpr) and not isinstance(target.obj, ast.GenericTypeRef):
                    pending.append(target.obj)
                pending.extend(node.args)
            else:
                return False
        return True

    def _origin(self, expression, aliases: dict[str, str]) -> str | None:
        if isinstance(expression, ast.Identifier):
            return aliases.get(expression.name)
        if isinstance(expression, ast.TernaryExpr):
            return self._join(self._origin(expression.true_expr, aliases), self._origin(expression.false_expr, aliases))
        if not isinstance(expression, ast.CallExpr):
            return None
        target, args = expression.callee, expression.args
        if isinstance(target, ast.Identifier) and target.name == "Span" and len(args) == 2:
            return self._buffer(args[0], args[1])
        if not isinstance(target, ast.FieldAccessExpr):
            return None
        if target.field in {"trySlice", "trySliceFrom", "tryReinterpret"}:
            if not args or not isinstance(args[-1], ast.NullLiteral):
                return None
        if target.field in SPAN_SLICE_PARAMETERS or target.field == "asBytes":
            return self._origin(target.obj, aliases)
        if (
            isinstance(target.obj, ast.GenericTypeRef)
            and target.obj.type.base == "Span"
            and target.field in {"reinterpret", "tryReinterpret"}
            and args
        ):
            return self._origin(args[0], aliases)
        return None

    def _buffer(self, source, count) -> str | None:
        while isinstance(source, ast.CastExpr):
            cast = self.types.canonical_type(source.target_type)
            if cast is None or cast.pointer_depth != 1 or cast.is_array:
                return None
            source = source.expr
        if isinstance(source, ast.NullLiteral):
            while isinstance(count, ast.CastExpr):
                count = count.expr
            return "" if isinstance(count, ast.IntLiteral) and count.value == 0 else None
        if not isinstance(source, ast.FieldAccessExpr) or source.optional or not isinstance(source.obj, ast.Identifier):
            return None
        name = source.obj.name
        record = self.parameters.get(name)
        if record is None or record.is_array or record.pointer_depth != int(source.arrow):
            return None
        if not source.arrow and not self.types.is_realtime_pod(record):
            return None
        return name if source.field in pointer_fields(self.types, record) else None
