"""On-demand static C11 helper functions for first-class Span<T> operations."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Protocol

from src.compiler.python.analyzer.types import TypeSystem
from src.compiler.python.syntax.ast.generated import TypeExpr

from ..nodes import (
    CType,
    IRAssign,
    IRBinOp,
    IRBlock,
    IRCall,
    IRCast,
    IRCompoundLiteral,
    IRDeref,
    IRExpr,
    IRExprStmt,
    IRFieldAccess,
    IRFor,
    IRFunctionDecl,
    IRFunctionDef,
    IRGoto,
    IRIf,
    IRIndex,
    IRLabel,
    IRLiteral,
    IRModule,
    IRParam,
    IRReturn,
    IRSizeof,
    IRStmt,
    IRTernary,
    IRUnaryOp,
    IRVar,
    IRVarDecl,
)

if TYPE_CHECKING:
    from .session import LoweringSession

_ONE_BYTE_SCALARS = frozenset({"char", "signed char", "unsigned char", "byte", "int8_t", "uint8_t", "bool"})
_UNSIGNED_BYTE_SCALARS = frozenset({"unsigned char", "uint8_t", "bool"})
_FLOATING_SCALARS = frozenset({"float", "double", "long double"})
_ARITHMETIC_TYPE_WORDS = frozenset(
    {"_Bool", "bool", "char", "double", "float", "int", "long", "short", "signed", "unsigned"}
)


class SpanTypeRenderer(Protocol):
    """Type operations needed to specialize a span helper."""

    def render(self, type_expr: TypeExpr | None) -> str: ...

    def canonical_type(self, type_expr: TypeExpr | None) -> TypeExpr | None: ...


class SpanHelperRegistry:
    """Register and deterministically emit static C11 helpers for Span<T> operations."""

    _ERR_EXIT = "__btrc_span_err_exit"

    @staticmethod
    def _zero_value(c_type: str) -> IRExpr:
        text = c_type.strip()
        if text.endswith("*"):
            return IRLiteral(text="NULL")
        if all(word in _ARITHMETIC_TYPE_WORDS for word in text.split()):
            return IRLiteral(text="0")
        return IRCompoundLiteral(c_type=CType(text=text), fields=[])

    def __init__(self, session: LoweringSession, types: SpanTypeRenderer) -> None:
        self._session = session
        self._types = types
        self._helpers: dict[str, tuple[IRFunctionDecl, IRFunctionDef]] = {}

    def _plain_element(self, element: TypeExpr) -> TypeExpr:
        if element.pointer_depth == 0:
            return replace(element, is_const=False, is_volatile=False)
        return element

    def _const_span_type(self, span_type: TypeExpr) -> TypeExpr:
        element = span_type.generic_args[0]
        if element.pointer_depth == 0:
            const_elem = replace(element, is_const=True)
        else:
            const_elem = element
        return TypeExpr(base="Span", generic_args=[const_elem])

    def _register(self, name: str, decl: IRFunctionDecl, defn: IRFunctionDef) -> str:
        self._helpers[name] = (decl, defn)
        return name

    def return_c_type(self, name: str) -> str:
        return self._helpers[name][0].return_type.text

    def _fail_block(self, message: str, realtime: bool) -> list[IRStmt]:
        if realtime:
            self._session.module.realtime_safe_externals.add("__builtin_trap")
            return [IRExprStmt(expr=IRCall(callee="__builtin_trap", args=[], never_returns=True))]
        self._session.require_helper("__btrc_error_raise")
        return [
            IRExprStmt(
                expr=IRCall(
                    callee="__btrc_error_raise",
                    args=[IRLiteral(text=f'"{message}"')],
                    helper_ref="__btrc_error_raise",
                )
            ),
            IRGoto(name=self._ERR_EXIT),
        ]

    def _span_invalid_cond(self, span: IRVar) -> IRExpr:
        return IRBinOp(
            left=IRBinOp(
                left=IRFieldAccess(obj=span, field="data", arrow=False), op="==", right=IRLiteral(text="NULL")
            ),
            op="&&",
            right=IRBinOp(
                left=IRFieldAccess(obj=span, field="length", arrow=False), op="!=", right=IRLiteral(text="0")
            ),
        )

    def _empty_span(self, c_type: str) -> IRExpr:
        return IRCompoundLiteral(
            c_type=CType(text=c_type),
            fields=[("data", IRLiteral(text="NULL")), ("length", IRLiteral(text="0"))],
        )

    def _size_max(self) -> IRExpr:
        return IRCast(target_type=CType(text="size_t"), expr=IRUnaryOp(op="-", operand=IRLiteral(text="1")))

    def _canonical_base(self, element: TypeExpr) -> TypeExpr | None:
        return self._types.canonical_type(element)

    def _is_one_byte_scalar(self, element: TypeExpr) -> bool:
        canonical = self._canonical_base(element)
        return bool(
            canonical is not None
            and canonical.pointer_depth == 0
            and not canonical.is_array
            and not canonical.generic_args
            and canonical.base in _ONE_BYTE_SCALARS
        )

    def _uses_memcmp_compare(self, element: TypeExpr) -> bool:
        canonical = self._canonical_base(element)
        if canonical is None or canonical.pointer_depth > 0 or canonical.is_array:
            return False
        if canonical.base in _UNSIGNED_BYTE_SCALARS:
            return True
        return not (canonical.base in _FLOATING_SCALARS or TypeSystem.is_numeric_type(canonical))

    def _is_floating(self, element: TypeExpr) -> bool:
        canonical = self._canonical_base(element)
        return bool(
            canonical is not None
            and canonical.pointer_depth == 0
            and not canonical.is_array
            and canonical.base in _FLOATING_SCALARS
        )

    def require_get(self, span_type: TypeExpr, *, realtime: bool) -> str:
        symbol = self._types.render(span_type)
        prefix = "__btrc_span_rt_get_" if realtime else "__btrc_span_get_"
        name = f"{prefix}{symbol}"
        if name in self._helpers:
            return name
        elem_c = self._types.render(self._plain_element(span_type.generic_args[0]))
        params = [IRParam(c_type=CType(text=symbol), name="span"), IRParam(c_type=CType(text="size_t"), name="index")]
        span = IRVar(name="span")
        index = IRVar(name="index")
        data = IRFieldAccess(obj=span, field="data", arrow=False)
        length = IRFieldAccess(obj=span, field="length", arrow=False)
        oob = IRBinOp(
            left=IRBinOp(left=data, op="==", right=IRLiteral(text="NULL")),
            op="||",
            right=IRBinOp(left=index, op=">=", right=length),
        )
        stmts: list[IRStmt] = [
            IRIf(condition=oob, then_block=IRBlock(stmts=self._fail_block("Span index out of bounds", realtime))),
            IRReturn(value=IRIndex(obj=data, index=index)),
        ]
        if not realtime:
            stmts.extend(
                [
                    IRLabel(name=self._ERR_EXIT),
                    IRReturn(value=self._zero_value(elem_c)),
                ]
            )
        ret = CType(text=elem_c)
        decl = IRFunctionDecl(name=name, return_type=ret, params=list(params), is_static=True)
        defn = IRFunctionDef(
            name=name,
            return_type=ret,
            params=params,
            body=IRBlock(stmts=stmts),
            is_static=True,
            is_realtime=realtime,
            error_exit="" if realtime else self._ERR_EXIT,
            may_throw=not realtime,
        )
        return self._register(name, decl, defn)

    def require_set(self, span_type: TypeExpr, *, realtime: bool) -> str:
        symbol = self._types.render(span_type)
        prefix = "__btrc_span_rt_set_" if realtime else "__btrc_span_set_"
        name = f"{prefix}{symbol}"
        if name in self._helpers:
            return name
        elem_c = self._types.render(self._plain_element(span_type.generic_args[0]))
        params = [
            IRParam(c_type=CType(text=symbol), name="span"),
            IRParam(c_type=CType(text="size_t"), name="index"),
            IRParam(c_type=CType(text=elem_c), name="value"),
        ]
        span = IRVar(name="span")
        index = IRVar(name="index")
        data = IRFieldAccess(obj=span, field="data", arrow=False)
        length = IRFieldAccess(obj=span, field="length", arrow=False)
        oob = IRBinOp(
            left=IRBinOp(left=data, op="==", right=IRLiteral(text="NULL")),
            op="||",
            right=IRBinOp(left=index, op=">=", right=length),
        )
        stmts: list[IRStmt] = [
            IRIf(condition=oob, then_block=IRBlock(stmts=self._fail_block("Span index out of bounds", realtime))),
            IRExprStmt(expr=IRBinOp(left=IRIndex(obj=data, index=index), op="=", right=IRVar(name="value"))),
        ]
        if not realtime:
            stmts.extend([IRReturn(value=None), IRLabel(name=self._ERR_EXIT), IRReturn(value=None)])
        ret = CType(text="void")
        decl = IRFunctionDecl(name=name, return_type=ret, params=list(params), is_static=True)
        defn = IRFunctionDef(
            name=name,
            return_type=ret,
            params=params,
            body=IRBlock(stmts=stmts),
            is_static=True,
            is_realtime=realtime,
            error_exit="" if realtime else self._ERR_EXIT,
            may_throw=not realtime,
        )
        return self._register(name, decl, defn)

    def require_slice(self, span_type: TypeExpr, *, realtime: bool) -> str:
        symbol = self._types.render(span_type)
        prefix = "__btrc_span_rt_slice_" if realtime else "__btrc_span_slice_"
        name = f"{prefix}{symbol}"
        if name in self._helpers:
            return name
        params = [
            IRParam(c_type=CType(text=symbol), name="span"),
            IRParam(c_type=CType(text="size_t"), name="offset"),
            IRParam(c_type=CType(text="size_t"), name="count"),
        ]
        span = IRVar(name="span")
        offset = IRVar(name="offset")
        count = IRVar(name="count")
        data = IRFieldAccess(obj=span, field="data", arrow=False)
        length = IRFieldAccess(obj=span, field="length", arrow=False)
        oob = IRBinOp(
            left=IRBinOp(left=self._span_invalid_cond(span), op="||", right=IRBinOp(left=offset, op=">", right=length)),
            op="||",
            right=IRBinOp(left=count, op=">", right=IRBinOp(left=length, op="-", right=offset)),
        )
        sliced_ptr = IRTernary(
            condition=IRBinOp(left=data, op="!=", right=IRLiteral(text="NULL")),
            true_expr=IRBinOp(left=data, op="+", right=offset),
            false_expr=IRLiteral(text="NULL"),
        )
        result = IRCompoundLiteral(c_type=CType(text=symbol), fields=[("data", sliced_ptr), ("length", count)])
        stmts: list[IRStmt] = [
            IRIf(condition=oob, then_block=IRBlock(stmts=self._fail_block("Span slice out of bounds", realtime))),
            IRReturn(value=result),
        ]
        if not realtime:
            stmts.extend([IRLabel(name=self._ERR_EXIT), IRReturn(value=self._empty_span(symbol))])
        ret = CType(text=symbol)
        decl = IRFunctionDecl(name=name, return_type=ret, params=list(params), is_static=True)
        defn = IRFunctionDef(
            name=name,
            return_type=ret,
            params=params,
            body=IRBlock(stmts=stmts),
            is_static=True,
            is_realtime=realtime,
            error_exit="" if realtime else self._ERR_EXIT,
            may_throw=not realtime,
        )
        return self._register(name, decl, defn)

    def require_slice_from(self, span_type: TypeExpr, *, realtime: bool) -> str:
        symbol = self._types.render(span_type)
        prefix = "__btrc_span_rt_slice_from_" if realtime else "__btrc_span_slice_from_"
        name = f"{prefix}{symbol}"
        if name in self._helpers:
            return name
        params = [
            IRParam(c_type=CType(text=symbol), name="span"),
            IRParam(c_type=CType(text="size_t"), name="offset"),
        ]
        span = IRVar(name="span")
        offset = IRVar(name="offset")
        data = IRFieldAccess(obj=span, field="data", arrow=False)
        length = IRFieldAccess(obj=span, field="length", arrow=False)
        oob = IRBinOp(left=self._span_invalid_cond(span), op="||", right=IRBinOp(left=offset, op=">", right=length))
        sliced_ptr = IRTernary(
            condition=IRBinOp(left=data, op="!=", right=IRLiteral(text="NULL")),
            true_expr=IRBinOp(left=data, op="+", right=offset),
            false_expr=IRLiteral(text="NULL"),
        )
        result = IRCompoundLiteral(
            c_type=CType(text=symbol),
            fields=[("data", sliced_ptr), ("length", IRBinOp(left=length, op="-", right=offset))],
        )
        stmts: list[IRStmt] = [
            IRIf(condition=oob, then_block=IRBlock(stmts=self._fail_block("Span slice out of bounds", realtime))),
            IRReturn(value=result),
        ]
        if not realtime:
            stmts.extend([IRLabel(name=self._ERR_EXIT), IRReturn(value=self._empty_span(symbol))])
        ret = CType(text=symbol)
        decl = IRFunctionDecl(name=name, return_type=ret, params=list(params), is_static=True)
        defn = IRFunctionDef(
            name=name,
            return_type=ret,
            params=params,
            body=IRBlock(stmts=stmts),
            is_static=True,
            is_realtime=realtime,
            error_exit="" if realtime else self._ERR_EXIT,
            may_throw=not realtime,
        )
        return self._register(name, decl, defn)

    def require_try_slice(self, span_type: TypeExpr) -> str:
        symbol = self._types.render(span_type)
        name = f"__btrc_span_try_slice_{symbol}"
        if name in self._helpers:
            return name
        params = [
            IRParam(c_type=CType(text=symbol), name="span"),
            IRParam(c_type=CType(text="size_t"), name="offset"),
            IRParam(c_type=CType(text="size_t"), name="count"),
            IRParam(c_type=CType(text="bool*"), name="ok"),
        ]
        span = IRVar(name="span")
        offset = IRVar(name="offset")
        count = IRVar(name="count")
        ok = IRVar(name="ok")
        data = IRFieldAccess(obj=span, field="data", arrow=False)
        length = IRFieldAccess(obj=span, field="length", arrow=False)
        oob = IRBinOp(
            left=IRBinOp(left=self._span_invalid_cond(span), op="||", right=IRBinOp(left=offset, op=">", right=length)),
            op="||",
            right=IRBinOp(left=count, op=">", right=IRBinOp(left=length, op="-", right=offset)),
        )
        sliced_ptr = IRTernary(
            condition=IRBinOp(left=data, op="!=", right=IRLiteral(text="NULL")),
            true_expr=IRBinOp(left=data, op="+", right=offset),
            false_expr=IRLiteral(text="NULL"),
        )
        stmts: list[IRStmt] = [
            IRIf(
                condition=oob,
                then_block=IRBlock(
                    stmts=[
                        IRIf(
                            condition=IRBinOp(left=ok, op="!=", right=IRLiteral(text="NULL")),
                            then_block=IRBlock(
                                stmts=[IRAssign(target=IRDeref(expr=ok), value=IRLiteral(text="false"))]
                            ),
                        ),
                        IRReturn(value=self._empty_span(symbol)),
                    ]
                ),
            ),
            IRIf(
                condition=IRBinOp(left=ok, op="!=", right=IRLiteral(text="NULL")),
                then_block=IRBlock(stmts=[IRAssign(target=IRDeref(expr=ok), value=IRLiteral(text="true"))]),
            ),
            IRReturn(
                value=IRCompoundLiteral(c_type=CType(text=symbol), fields=[("data", sliced_ptr), ("length", count)])
            ),
        ]
        ret = CType(text=symbol)
        decl = IRFunctionDecl(name=name, return_type=ret, params=list(params), is_static=True)
        defn = IRFunctionDef(
            name=name, return_type=ret, params=params, body=IRBlock(stmts=stmts), is_static=True, is_realtime=True
        )
        return self._register(name, decl, defn)

    def require_try_slice_from(self, span_type: TypeExpr) -> str:
        symbol = self._types.render(span_type)
        name = f"__btrc_span_try_slice_from_{symbol}"
        if name in self._helpers:
            return name
        params = [
            IRParam(c_type=CType(text=symbol), name="span"),
            IRParam(c_type=CType(text="size_t"), name="offset"),
            IRParam(c_type=CType(text="bool*"), name="ok"),
        ]
        span = IRVar(name="span")
        offset = IRVar(name="offset")
        ok = IRVar(name="ok")
        data = IRFieldAccess(obj=span, field="data", arrow=False)
        length = IRFieldAccess(obj=span, field="length", arrow=False)
        oob = IRBinOp(left=self._span_invalid_cond(span), op="||", right=IRBinOp(left=offset, op=">", right=length))
        sliced_ptr = IRTernary(
            condition=IRBinOp(left=data, op="!=", right=IRLiteral(text="NULL")),
            true_expr=IRBinOp(left=data, op="+", right=offset),
            false_expr=IRLiteral(text="NULL"),
        )
        stmts: list[IRStmt] = [
            IRIf(
                condition=oob,
                then_block=IRBlock(
                    stmts=[
                        IRIf(
                            condition=IRBinOp(left=ok, op="!=", right=IRLiteral(text="NULL")),
                            then_block=IRBlock(
                                stmts=[IRAssign(target=IRDeref(expr=ok), value=IRLiteral(text="false"))]
                            ),
                        ),
                        IRReturn(value=self._empty_span(symbol)),
                    ]
                ),
            ),
            IRIf(
                condition=IRBinOp(left=ok, op="!=", right=IRLiteral(text="NULL")),
                then_block=IRBlock(stmts=[IRAssign(target=IRDeref(expr=ok), value=IRLiteral(text="true"))]),
            ),
            IRReturn(
                value=IRCompoundLiteral(
                    c_type=CType(text=symbol),
                    fields=[("data", sliced_ptr), ("length", IRBinOp(left=length, op="-", right=offset))],
                )
            ),
        ]
        ret = CType(text=symbol)
        decl = IRFunctionDecl(name=name, return_type=ret, params=list(params), is_static=True)
        defn = IRFunctionDef(
            name=name, return_type=ret, params=params, body=IRBlock(stmts=stmts), is_static=True, is_realtime=True
        )
        return self._register(name, decl, defn)

    def require_copy_from(self, span_type: TypeExpr) -> str:
        symbol = self._types.render(span_type)
        const_symbol = self._types.render(self._const_span_type(span_type))
        name = f"__btrc_span_copy_from_{symbol}"
        if name in self._helpers:
            return name
        elem_c = self._types.render(self._plain_element(span_type.generic_args[0]))
        params = [
            IRParam(c_type=CType(text=symbol), name="dst"),
            IRParam(c_type=CType(text=const_symbol), name="src"),
        ]
        dst = IRVar(name="dst")
        src = IRVar(name="src")
        dst_len = IRFieldAccess(obj=dst, field="length", arrow=False)
        src_len = IRFieldAccess(obj=src, field="length", arrow=False)
        bad = IRBinOp(
            left=IRBinOp(left=self._span_invalid_cond(dst), op="||", right=self._span_invalid_cond(src)),
            op="||",
            right=IRBinOp(left=src_len, op=">", right=dst_len),
        )
        elem_size = IRSizeof(operand=CType(text=elem_c))
        overflow = IRBinOp(left=src_len, op=">", right=IRBinOp(left=self._size_max(), op="/", right=elem_size))
        move_call = IRCall(
            callee="memmove",
            args=[
                IRFieldAccess(obj=dst, field="data", arrow=False),
                IRFieldAccess(obj=src, field="data", arrow=False),
                IRBinOp(left=src_len, op="*", right=IRSizeof(operand=CType(text=elem_c))),
            ],
            realtime_provenance="Span.copyFrom",
        )
        stmts: list[IRStmt] = [
            IRIf(condition=bad, then_block=IRBlock(stmts=[IRReturn(value=IRLiteral(text="false"))])),
            IRIf(
                condition=IRBinOp(left=src_len, op="==", right=IRLiteral(text="0")),
                then_block=IRBlock(stmts=[IRReturn(value=IRLiteral(text="true"))]),
            ),
            IRIf(condition=overflow, then_block=IRBlock(stmts=[IRReturn(value=IRLiteral(text="false"))])),
            IRExprStmt(expr=move_call),
            IRReturn(value=IRLiteral(text="true")),
        ]
        ret = CType(text="bool")
        decl = IRFunctionDecl(name=name, return_type=ret, params=list(params), is_static=True)
        defn = IRFunctionDef(
            name=name, return_type=ret, params=params, body=IRBlock(stmts=stmts), is_static=True, is_realtime=True
        )
        return self._register(name, decl, defn)

    def require_fill(self, span_type: TypeExpr) -> str:
        symbol = self._types.render(span_type)
        name = f"__btrc_span_fill_{symbol}"
        if name in self._helpers:
            return name
        element = span_type.generic_args[0]
        elem_c = self._types.render(self._plain_element(element))
        params = [
            IRParam(c_type=CType(text=symbol), name="span"),
            IRParam(c_type=CType(text=elem_c), name="value"),
        ]
        span = IRVar(name="span")
        value = IRVar(name="value")
        data = IRFieldAccess(obj=span, field="data", arrow=False)
        length = IRFieldAccess(obj=span, field="length", arrow=False)
        if self._is_one_byte_scalar(element):
            set_call = IRCall(
                callee="memset",
                args=[data, IRCast(target_type=CType(text="unsigned char"), expr=value), length],
                realtime_provenance="Span.fill",
            )
            stmts: list[IRStmt] = [
                IRIf(
                    condition=IRBinOp(
                        left=IRBinOp(left=data, op="!=", right=IRLiteral(text="NULL")),
                        op="&&",
                        right=IRBinOp(left=length, op=">", right=IRLiteral(text="0")),
                    ),
                    then_block=IRBlock(stmts=[IRExprStmt(expr=set_call)]),
                )
            ]
        else:
            ptr = IRVar(name="__p")
            count = IRVar(name="__n")
            idx = IRVar(name="__i")
            stmts = [
                IRIf(
                    condition=IRBinOp(left=data, op="==", right=IRLiteral(text="NULL")),
                    then_block=IRBlock(stmts=[IRReturn(value=None)]),
                ),
                IRVarDecl(c_type=CType(text=f"{elem_c}*"), name="__p", init=data),
                IRVarDecl(c_type=CType(text="size_t"), name="__n", init=length),
                IRFor(
                    init=IRVarDecl(c_type=CType(text="size_t"), name="__i", init=IRLiteral(text="0")),
                    condition=IRBinOp(left=idx, op="<", right=count),
                    update=IRUnaryOp(op="++", operand=idx, prefix=False),
                    body=IRBlock(stmts=[IRAssign(target=IRIndex(obj=ptr, index=idx), value=value)]),
                    realtime_bounded=True,
                ),
            ]
        ret = CType(text="void")
        decl = IRFunctionDecl(name=name, return_type=ret, params=list(params), is_static=True)
        defn = IRFunctionDef(
            name=name, return_type=ret, params=params, body=IRBlock(stmts=stmts), is_static=True, is_realtime=True
        )
        return self._register(name, decl, defn)

    def require_compare(self, span_type: TypeExpr) -> str:
        symbol = self._types.render(span_type)
        const_symbol = self._types.render(self._const_span_type(span_type))
        name = f"__btrc_span_compare_{symbol}"
        if name in self._helpers:
            return name
        element = span_type.generic_args[0]
        elem_c = self._types.render(self._plain_element(element))
        params = [
            IRParam(c_type=CType(text=symbol), name="left"),
            IRParam(c_type=CType(text=const_symbol), name="right"),
        ]
        left = IRVar(name="left")
        right = IRVar(name="right")
        left_data = IRFieldAccess(obj=left, field="data", arrow=False)
        right_data = IRFieldAccess(obj=right, field="data", arrow=False)
        left_len = IRFieldAccess(obj=left, field="length", arrow=False)
        right_len = IRFieldAccess(obj=right, field="length", arrow=False)
        min_len = IRVar(name="__n")
        stmts: list[IRStmt] = [
            IRVarDecl(
                c_type=CType(text="size_t"),
                name="__n",
                init=IRTernary(
                    condition=IRBinOp(left=left_len, op="<", right=right_len),
                    true_expr=left_len,
                    false_expr=right_len,
                ),
            )
        ]
        both_nonnull = IRBinOp(
            left=IRBinOp(left=left_data, op="!=", right=IRLiteral(text="NULL")),
            op="&&",
            right=IRBinOp(left=right_data, op="!=", right=IRLiteral(text="NULL")),
        )
        if self._uses_memcmp_compare(element):
            cmp_var = IRVar(name="__cmp")
            cmp_call = IRCall(
                callee="memcmp",
                args=[left_data, right_data, IRBinOp(left=min_len, op="*", right=IRSizeof(operand=CType(text=elem_c)))],
                realtime_provenance="Span.compare",
            )
            stmts.append(
                IRIf(
                    condition=IRBinOp(
                        left=IRBinOp(left=min_len, op=">", right=IRLiteral(text="0")), op="&&", right=both_nonnull
                    ),
                    then_block=IRBlock(
                        stmts=[
                            IRVarDecl(c_type=CType(text="int"), name="__cmp", init=cmp_call),
                            IRIf(
                                condition=IRBinOp(left=cmp_var, op="!=", right=IRLiteral(text="0")),
                                then_block=IRBlock(
                                    stmts=[
                                        IRReturn(
                                            value=IRTernary(
                                                condition=IRBinOp(left=cmp_var, op="<", right=IRLiteral(text="0")),
                                                true_expr=IRLiteral(text="-1"),
                                                false_expr=IRLiteral(text="1"),
                                            )
                                        )
                                    ]
                                ),
                            ),
                        ]
                    ),
                )
            )
        else:
            idx = IRVar(name="__i")
            stmts.append(
                IRIf(
                    condition=both_nonnull,
                    then_block=IRBlock(
                        stmts=[
                            IRFor(
                                init=IRVarDecl(c_type=CType(text="size_t"), name="__i", init=IRLiteral(text="0")),
                                condition=IRBinOp(left=idx, op="<", right=min_len),
                                update=IRUnaryOp(op="++", operand=idx, prefix=False),
                                body=IRBlock(
                                    stmts=[
                                        IRIf(
                                            condition=IRBinOp(
                                                left=IRIndex(obj=left_data, index=idx),
                                                op="<",
                                                right=IRIndex(obj=right_data, index=idx),
                                            ),
                                            then_block=IRBlock(stmts=[IRReturn(value=IRLiteral(text="-1"))]),
                                        ),
                                        IRIf(
                                            condition=IRBinOp(
                                                left=IRIndex(obj=left_data, index=idx),
                                                op=">",
                                                right=IRIndex(obj=right_data, index=idx),
                                            ),
                                            then_block=IRBlock(stmts=[IRReturn(value=IRLiteral(text="1"))]),
                                        ),
                                    ]
                                ),
                                realtime_bounded=True,
                            )
                        ]
                    ),
                )
            )
        stmts.extend(
            [
                IRIf(
                    condition=IRBinOp(left=left_len, op="<", right=right_len),
                    then_block=IRBlock(stmts=[IRReturn(value=IRLiteral(text="-1"))]),
                ),
                IRIf(
                    condition=IRBinOp(left=left_len, op=">", right=right_len),
                    then_block=IRBlock(stmts=[IRReturn(value=IRLiteral(text="1"))]),
                ),
                IRReturn(value=IRLiteral(text="0")),
            ]
        )
        ret = CType(text="int")
        decl = IRFunctionDecl(name=name, return_type=ret, params=list(params), is_static=True)
        defn = IRFunctionDef(
            name=name, return_type=ret, params=params, body=IRBlock(stmts=stmts), is_static=True, is_realtime=True
        )
        return self._register(name, decl, defn)

    def require_equals(self, span_type: TypeExpr) -> str:
        symbol = self._types.render(span_type)
        const_symbol = self._types.render(self._const_span_type(span_type))
        name = f"__btrc_span_equals_{symbol}"
        if name in self._helpers:
            return name
        element = span_type.generic_args[0]
        elem_c = self._types.render(self._plain_element(element))
        params = [
            IRParam(c_type=CType(text=symbol), name="left"),
            IRParam(c_type=CType(text=const_symbol), name="right"),
        ]
        left = IRVar(name="left")
        right = IRVar(name="right")
        left_data = IRFieldAccess(obj=left, field="data", arrow=False)
        right_data = IRFieldAccess(obj=right, field="data", arrow=False)
        left_len = IRFieldAccess(obj=left, field="length", arrow=False)
        right_len = IRFieldAccess(obj=right, field="length", arrow=False)
        stmts: list[IRStmt] = [
            IRIf(
                condition=IRBinOp(left=left_len, op="!=", right=right_len),
                then_block=IRBlock(stmts=[IRReturn(value=IRLiteral(text="false"))]),
            ),
            IRIf(
                condition=IRBinOp(left=left_len, op="==", right=IRLiteral(text="0")),
                then_block=IRBlock(stmts=[IRReturn(value=IRLiteral(text="true"))]),
            ),
            IRIf(
                condition=IRBinOp(
                    left=IRBinOp(left=left_data, op="==", right=IRLiteral(text="NULL")),
                    op="||",
                    right=IRBinOp(left=right_data, op="==", right=IRLiteral(text="NULL")),
                ),
                then_block=IRBlock(stmts=[IRReturn(value=IRLiteral(text="false"))]),
            ),
        ]
        if self._is_floating(element):
            idx = IRVar(name="__i")
            count = IRVar(name="__n")
            stmts.extend(
                [
                    IRVarDecl(c_type=CType(text="size_t"), name="__n", init=left_len),
                    IRFor(
                        init=IRVarDecl(c_type=CType(text="size_t"), name="__i", init=IRLiteral(text="0")),
                        condition=IRBinOp(left=idx, op="<", right=count),
                        update=IRUnaryOp(op="++", operand=idx, prefix=False),
                        body=IRBlock(
                            stmts=[
                                IRIf(
                                    condition=IRBinOp(
                                        left=IRIndex(obj=left_data, index=idx),
                                        op="!=",
                                        right=IRIndex(obj=right_data, index=idx),
                                    ),
                                    then_block=IRBlock(stmts=[IRReturn(value=IRLiteral(text="false"))]),
                                )
                            ]
                        ),
                        realtime_bounded=True,
                    ),
                    IRReturn(value=IRLiteral(text="true")),
                ]
            )
        else:
            cmp_call = IRCall(
                callee="memcmp",
                args=[
                    left_data,
                    right_data,
                    IRBinOp(left=left_len, op="*", right=IRSizeof(operand=CType(text=elem_c))),
                ],
                realtime_provenance="Span.compare",
            )
            stmts.append(IRReturn(value=IRBinOp(left=cmp_call, op="==", right=IRLiteral(text="0"))))
        ret = CType(text="bool")
        decl = IRFunctionDecl(name=name, return_type=ret, params=list(params), is_static=True)
        defn = IRFunctionDef(
            name=name, return_type=ret, params=params, body=IRBlock(stmts=stmts), is_static=True, is_realtime=True
        )
        return self._register(name, decl, defn)

    def require_as_bytes(self, span_type: TypeExpr, *, realtime: bool) -> str:
        symbol = self._types.render(span_type)
        prefix = "__btrc_span_rt_as_bytes_" if realtime else "__btrc_span_as_bytes_"
        name = f"{prefix}{symbol}"
        if name in self._helpers:
            return name
        element = span_type.generic_args[0]
        is_const = element.is_const and element.pointer_depth == 0
        byte_elem = TypeExpr(base="unsigned char", is_const=is_const)
        byte_span_type = TypeExpr(base="Span", generic_args=[byte_elem])
        byte_symbol = self._types.render(byte_span_type)
        elem_c = self._types.render(self._plain_element(element))
        params = [IRParam(c_type=CType(text=symbol), name="span")]
        span = IRVar(name="span")
        data = IRFieldAccess(obj=span, field="data", arrow=False)
        length = IRFieldAccess(obj=span, field="length", arrow=False)
        overflow = IRBinOp(
            left=self._span_invalid_cond(span),
            op="||",
            right=IRBinOp(
                left=length,
                op=">",
                right=IRBinOp(left=self._size_max(), op="/", right=IRSizeof(operand=CType(text=elem_c))),
            ),
        )
        void_ptr = "const void*" if is_const else "void*"
        byte_ptr = "const unsigned char*" if is_const else "unsigned char*"
        cast_data = IRCast(target_type=CType(text=byte_ptr), expr=IRCast(target_type=CType(text=void_ptr), expr=data))
        result = IRCompoundLiteral(
            c_type=CType(text=byte_symbol),
            fields=[
                ("data", cast_data),
                ("length", IRBinOp(left=length, op="*", right=IRSizeof(operand=CType(text=elem_c)))),
            ],
        )
        stmts: list[IRStmt] = [
            IRIf(condition=overflow, then_block=IRBlock(stmts=self._fail_block("Span byte length overflow", realtime))),
            IRReturn(value=result),
        ]
        if not realtime:
            stmts.extend([IRLabel(name=self._ERR_EXIT), IRReturn(value=self._empty_span(byte_symbol))])
        ret = CType(text=byte_symbol)
        decl = IRFunctionDecl(name=name, return_type=ret, params=list(params), is_static=True)
        defn = IRFunctionDef(
            name=name,
            return_type=ret,
            params=params,
            body=IRBlock(stmts=stmts),
            is_static=True,
            is_realtime=realtime,
            error_exit="" if realtime else self._ERR_EXIT,
            may_throw=not realtime,
        )
        return self._register(name, decl, defn)

    def require_reinterpret(self, src_type: TypeExpr, dst_type: TypeExpr, *, realtime: bool) -> str:
        src_symbol = self._types.render(src_type)
        dst_symbol = self._types.render(dst_type)
        prefix = "__btrc_span_rt_reinterpret_" if realtime else "__btrc_span_reinterpret_"
        name = f"{prefix}{src_symbol}_to_{dst_symbol}"
        if name in self._helpers:
            return name
        src_elem = src_type.generic_args[0]
        dst_elem = dst_type.generic_args[0]
        src_plain_c = self._types.render(self._plain_element(src_elem))
        dst_plain_c = self._types.render(self._plain_element(dst_elem))
        dst_ptr_c = f"{self._types.render(dst_elem)}*"
        void_ptr = "const void*" if (src_elem.is_const and src_elem.pointer_depth == 0) else "void*"
        params = [IRParam(c_type=CType(text=src_symbol), name="span")]
        span = IRVar(name="span")
        data = IRFieldAccess(obj=span, field="data", arrow=False)
        length = IRFieldAccess(obj=span, field="length", arrow=False)
        byte_len = IRBinOp(left=length, op="*", right=IRSizeof(operand=CType(text=src_plain_c)))
        overflow = IRBinOp(
            left=length,
            op=">",
            right=IRBinOp(left=self._size_max(), op="/", right=IRSizeof(operand=CType(text=src_plain_c))),
        )
        size_mismatch = IRBinOp(
            left=IRBinOp(left=byte_len, op="%", right=IRSizeof(operand=CType(text=dst_plain_c))),
            op="!=",
            right=IRLiteral(text="0"),
        )
        align_mismatch = IRBinOp(
            left=IRBinOp(
                left=IRCast(target_type=CType(text="uintptr_t"), expr=data),
                op="%",
                right=IRLiteral(text=f"_Alignof({dst_plain_c})"),
            ),
            op="!=",
            right=IRLiteral(text="0"),
        )
        invalid = IRBinOp(
            left=IRBinOp(
                left=IRBinOp(left=self._span_invalid_cond(span), op="||", right=overflow), op="||", right=size_mismatch
            ),
            op="||",
            right=align_mismatch,
        )
        cast_data = IRCast(target_type=CType(text=dst_ptr_c), expr=IRCast(target_type=CType(text=void_ptr), expr=data))
        out_len = IRBinOp(
            left=IRBinOp(left=length, op="*", right=IRSizeof(operand=CType(text=src_plain_c))),
            op="/",
            right=IRSizeof(operand=CType(text=dst_plain_c)),
        )
        result = IRCompoundLiteral(c_type=CType(text=dst_symbol), fields=[("data", cast_data), ("length", out_len)])
        stmts: list[IRStmt] = [
            IRIf(
                condition=invalid,
                then_block=IRBlock(stmts=self._fail_block("Span reinterpret alignment or size mismatch", realtime)),
            ),
            IRReturn(value=result),
        ]
        if not realtime:
            stmts.extend([IRLabel(name=self._ERR_EXIT), IRReturn(value=self._empty_span(dst_symbol))])
        ret = CType(text=dst_symbol)
        decl = IRFunctionDecl(name=name, return_type=ret, params=list(params), is_static=True)
        defn = IRFunctionDef(
            name=name,
            return_type=ret,
            params=params,
            body=IRBlock(stmts=stmts),
            is_static=True,
            is_realtime=realtime,
            error_exit="" if realtime else self._ERR_EXIT,
            may_throw=not realtime,
        )
        return self._register(name, decl, defn)

    def require_try_reinterpret(self, src_type: TypeExpr, dst_type: TypeExpr) -> str:
        src_symbol = self._types.render(src_type)
        dst_symbol = self._types.render(dst_type)
        name = f"__btrc_span_try_reinterpret_{src_symbol}_to_{dst_symbol}"
        if name in self._helpers:
            return name
        src_elem = src_type.generic_args[0]
        dst_elem = dst_type.generic_args[0]
        src_plain_c = self._types.render(self._plain_element(src_elem))
        dst_plain_c = self._types.render(self._plain_element(dst_elem))
        dst_ptr_c = f"{self._types.render(dst_elem)}*"
        void_ptr = "const void*" if (src_elem.is_const and src_elem.pointer_depth == 0) else "void*"
        params = [
            IRParam(c_type=CType(text=src_symbol), name="span"),
            IRParam(c_type=CType(text="bool*"), name="ok"),
        ]
        span = IRVar(name="span")
        ok = IRVar(name="ok")
        data = IRFieldAccess(obj=span, field="data", arrow=False)
        length = IRFieldAccess(obj=span, field="length", arrow=False)
        byte_len = IRBinOp(left=length, op="*", right=IRSizeof(operand=CType(text=src_plain_c)))
        overflow = IRBinOp(
            left=length,
            op=">",
            right=IRBinOp(left=self._size_max(), op="/", right=IRSizeof(operand=CType(text=src_plain_c))),
        )
        size_mismatch = IRBinOp(
            left=IRBinOp(left=byte_len, op="%", right=IRSizeof(operand=CType(text=dst_plain_c))),
            op="!=",
            right=IRLiteral(text="0"),
        )
        align_mismatch = IRBinOp(
            left=IRBinOp(
                left=IRCast(target_type=CType(text="uintptr_t"), expr=data),
                op="%",
                right=IRLiteral(text=f"_Alignof({dst_plain_c})"),
            ),
            op="!=",
            right=IRLiteral(text="0"),
        )
        invalid = IRBinOp(
            left=IRBinOp(
                left=IRBinOp(left=self._span_invalid_cond(span), op="||", right=overflow), op="||", right=size_mismatch
            ),
            op="||",
            right=align_mismatch,
        )
        cast_data = IRCast(target_type=CType(text=dst_ptr_c), expr=IRCast(target_type=CType(text=void_ptr), expr=data))
        out_len = IRBinOp(
            left=IRBinOp(left=length, op="*", right=IRSizeof(operand=CType(text=src_plain_c))),
            op="/",
            right=IRSizeof(operand=CType(text=dst_plain_c)),
        )
        result = IRCompoundLiteral(c_type=CType(text=dst_symbol), fields=[("data", cast_data), ("length", out_len)])
        stmts: list[IRStmt] = [
            IRIf(
                condition=invalid,
                then_block=IRBlock(
                    stmts=[
                        IRIf(
                            condition=IRBinOp(left=ok, op="!=", right=IRLiteral(text="NULL")),
                            then_block=IRBlock(
                                stmts=[IRAssign(target=IRDeref(expr=ok), value=IRLiteral(text="false"))]
                            ),
                        ),
                        IRReturn(value=self._empty_span(dst_symbol)),
                    ]
                ),
            ),
            IRIf(
                condition=IRBinOp(left=ok, op="!=", right=IRLiteral(text="NULL")),
                then_block=IRBlock(stmts=[IRAssign(target=IRDeref(expr=ok), value=IRLiteral(text="true"))]),
            ),
            IRReturn(value=result),
        ]
        ret = CType(text=dst_symbol)
        decl = IRFunctionDecl(name=name, return_type=ret, params=list(params), is_static=True)
        defn = IRFunctionDef(
            name=name, return_type=ret, params=params, body=IRBlock(stmts=stmts), is_static=True, is_realtime=True
        )
        return self._register(name, decl, defn)

    def emit_into(self, module: IRModule) -> None:
        for name in sorted(self._helpers):
            decl, defn = self._helpers[name]
            module.function_decls.append(decl)
            module.function_defs.append(defn)
