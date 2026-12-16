"""The source boundary between ordinary values and raw pointer operations."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from ..frontend.native.models import NativeGeneratedSource, NativeHeaderSource
from ..frontend.sources import CompilerStdlibSource
from ..syntax.ast import generated as ast
from ..syntax.ast.binary_schema import CONSTRUCTORS
from ..frontend.protected import protected_source


# Walk only child-bearing fields, in the same order as the self-host AST.
_CHILDREN = {
    getattr(ast, name): tuple(key for key, kind in reversed(fields) if kind in ("node", "nodelist"))
    for name, _, fields in CONSTRUCTORS
}
_NATIVE = (NativeHeaderSource, NativeGeneratedSource)
_OPERATORS = frozenset({"op_add", "op_sub", "op_mul", "op_div", "op_neg"})
RAW_POINTER = "Raw pointer use requires @unsafe"
UNSAFE_CALL = "Use of an @unsafe callable requires @unsafe"


def declared_unsafe(declaration) -> bool:
    decorators = getattr(declaration, "decorators", ())
    return bool(decorators) and any(dec.name == "unsafe" for dec in decorators)


def _valid_target(node, owner) -> bool:
    if isinstance(node, ast.FunctionDecl):
        return node.body is not None
    return (
        isinstance(node, ast.MethodDecl)
        and node.body is not None
        and not node.is_abstract
        and not node.is_constructor
        and node.name != "toString"
        and not (node.name.startswith("__") and node.name.endswith("__"))
        and node.name.partition("__")[0] not in _OPERATORS
        and not owner.is_aspect
    )


def stdlib_source(source: str | None, root: str | None) -> bool:
    # Imported files have an authenticated stamp. A direct compilation of
    # an SDK file is a user root to the importer, so check its real owner.
    if CompilerStdlibSource.authenticated(source):
        return True
    if not source or not root:
        return False
    try:
        return Path(source).resolve().is_relative_to(Path(root).resolve())
    except (OSError, ValueError, RuntimeError):
        return True


def _check_target(session, node, owner, restriction) -> None:
    seen = False
    for dec in node.decorators:
        if dec.name != "unsafe":
            continue
        reason = restriction(session.current_source_file)
        if reason:
            session.error(reason, dec.line, dec.col)
        elif not _valid_target(node, owner):
            session.error("@unsafe applies only to functions and methods", dec.line, dec.col)
        elif dec.args:
            session.error("@unsafe takes no arguments", dec.line, dec.col)
        elif seen:
            session.error("Duplicate @unsafe annotation", dec.line, dec.col)
        seen = True


def check_source(session, program, types, stdlib_root, *, unsafe: bool = False) -> None:
    """Check source spellings before rewriting classes, lambdas and state.

    A source star is significant even on a class. Later the compiler adds
    pointer layers for managed references, so resolved checks also need the
    nominal type. A lambda is a new callable, even inside an unsafe body.
    """
    # Compiler-stamped paths can compare equal to ordinary strings. Keep the
    # distinction and forget all ownership decisions at the end of this pass.
    @lru_cache(maxsize=None, typed=True)
    def restriction(source: str | None) -> str:
        if isinstance(source, _NATIVE):
            return "@unsafe is forbidden in protected code"
        if session.provider_abi or stdlib_source(source, stdlib_root):
            return "@unsafe is forbidden in the standard library"
        if protected_source(source):
            return "@unsafe is forbidden in protected code"
        return "" if unsafe else "@unsafe requires --unsafe"

    for declaration in session.declarations(program):
        if isinstance(session.current_source_file, _NATIVE):
            # A binding projects ABI types. It cannot opt in to unsafe calls.
            for node in (declaration, *getattr(declaration, "members", ()), *getattr(declaration, "methods", ())):
                if getattr(node, "decorators", None):
                    _check_target(session, node, declaration, restriction)
            continue
        if isinstance(declaration, ast.AnnotationDecl) or (
            isinstance(declaration, ast.ClassDecl) and declaration.is_aspect
        ):
            if declaration.name == "unsafe":
                session.error("Cannot redeclare built-in annotation @unsafe", declaration.line, declaration.col)
        parameters = frozenset(getattr(declaration, "generic_params", ()))
        pending = [(declaration, declaration, False, parameters)]
        while pending:
            node, owner, allowed, shadowed = pending.pop()
            if getattr(node, "decorators", None):
                _check_target(session, node, declaration, restriction)
            if isinstance(node, (ast.MethodDecl, ast.FunctionDecl, ast.LambdaExpr)):
                owner = node
                allowed = declared_unsafe(node)
                if isinstance(node, ast.MethodDecl) and node.generic_params:
                    shadowed = shadowed.union(node.generic_params)
            if not allowed and not session.provider_abi and isinstance(node, (ast.TypeExpr, ast.UnaryExpr)):
                if isinstance(node, ast.TypeExpr):
                    raw = node.pointer_depth > int(node.is_nullable) or node.array_pointer_depth > 0
                    if not raw and node.base not in shadowed and node.base in types.index.typedef_table:
                        raw = raw_value(types.canonical_type(node), types.index)
                else:
                    raw = node.op in ("&", "*")
                if raw and id(owner) not in session.raw_pointer_reports:
                    session.error(RAW_POINTER, node.line, node.col)
                    session.raw_pointer_reports.add(id(owner))
            for field in _CHILDREN[type(node)]:
                child = getattr(node, field)
                if isinstance(child, (list, tuple)):
                    for item in reversed(child):
                        if item is not None:
                            pending.append((item, owner, allowed, shadowed))
                elif child is not None:
                    pending.append((child, owner, allowed, shadowed))


def raw_value(value, index) -> bool:
    """Distinguish pointer values from ordinary nullable and managed values."""
    if value is None:
        return False
    if value.is_array:
        return value.array_pointer_depth > 0
    if value.pointer_depth <= int(value.is_nullable):
        return False
    return value.pointer_depth > 1 or (value.base not in index.class_table and value.base not in index.interface_table)


def _unsafe_caller(session) -> bool:
    # ABI projections may represent raw storage, but only an explicitly
    # annotated function may take responsibility for an unsafe call.
    return declared_unsafe(session.current_callable) and not session.lambda_capture_contexts


def _raw_storage_allowed(session) -> bool:
    return (
        session.provider_abi
        or isinstance(session.current_source_file, _NATIVE)
        or _unsafe_caller(session)
    )


def require_raw(session, node) -> None:
    if _raw_storage_allowed(session):
        return
    key = id(session.current_callable or node)
    if key not in session.raw_pointer_reports:
        session.raw_pointer_reports.add(key)
        session.error(RAW_POINTER, node.line, node.col)


def check_call(session, target, line, col, *, direct=True) -> None:
    if not declared_unsafe(target):
        return
    if not direct:
        # A bare callback type cannot carry this calling obligation.
        session.error("An @unsafe callable must be called directly", line, col)
    elif not _unsafe_caller(session):
        session.error(UNSAFE_CALL, line, col)
