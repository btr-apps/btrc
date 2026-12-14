"""``@export("symbol")``: a top-level function a library exports under a fixed C name.

A shared library's exports are C functions a foreign program calls by name, so
an exported function takes and returns only what C can represent (numbers,
``bool``, enums, plain structs, pointers and ``CFunction`` values), has a body,
and is ``@noThrow``: an error has no way across the C ABI. The self-hosted
compiler's ``ExportValidator`` (src/compiler/btrc/analyzer/Exports.btrc) makes
the same checks in the same order with the same messages.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from src.compiler.python.abi.hosted import HOSTED_ABI
from src.compiler.python.analyzer.types import TypeSystem
from src.compiler.python.syntax.ast.generated import (
    ClassDecl,
    EnumDecl,
    FunctionDecl,
    ImportDecl,
    InterfaceDecl,
    RichEnumDecl,
    StringConcat,
    StringLiteral,
    StructDecl,
    TypedefDecl,
    VarDeclStmt,
)

if TYPE_CHECKING:
    from src.compiler.python.analyzer.program import AnalysisSession, DeclarationIndex

EXPORT_DECORATOR = "export"
_SYMBOL = re.compile(r'"([A-Za-z_][A-Za-z0-9_]*)"')


class ExportAnalyzer:
    """Check every ``@export`` function and its symbol."""

    def __init__(self, session: AnalysisSession, index: DeclarationIndex, types: TypeSystem) -> None:
        self.session = session
        self.index = index
        self.types = types

    @staticmethod
    def _symbol_literal(decorator):
        """Return the StringLiteral AST node naming the exported symbol, or None."""
        if len(decorator.args) == 1 and not decorator.arg_names[0]:
            return decorator.args[0]
        if (
            len(decorator.args) == 2
            and not decorator.arg_names[0]
            and decorator.arg_names[1] == "name"
            and isinstance(decorator.args[0], StringLiteral)
            and decorator.args[0].value == '"C"'
        ):
            return decorator.args[1]
        return None

    @staticmethod
    def symbol(decl: FunctionDecl) -> str:
        """The C symbol a checked ``@export`` function is exported under, or "".

        The check refused a ``StringConcat`` symbol, so only a ``StringLiteral`` is read here.
        """
        for decorator in decl.decorators:
            if decorator.name != EXPORT_DECORATOR:
                continue
            literal = ExportAnalyzer._symbol_literal(decorator)
            if isinstance(literal, StringLiteral):
                match = _SYMBOL.fullmatch(literal.value)
                if match is not None:
                    return match.group(1)
        return ""

    @staticmethod
    def program_symbols(functions) -> tuple[str, ...]:
        """The sorted symbols a checked program's functions export."""
        return tuple(sorted({symbol for function in functions if (symbol := ExportAnalyzer.symbol(function))}))

    def analyze(self, program) -> None:
        declarations = [decl for decl in program.declarations if not isinstance(decl, ImportDecl)]
        exported: dict[str, str] = {}
        for decl in declarations:
            if not isinstance(decl, FunctionDecl):
                continue
            decorators = [decorator for decorator in decl.decorators if decorator.name == EXPORT_DECORATOR]
            if not decorators:
                continue
            with self.session.source(decl.source_file):
                symbol = self._check(decl, decorators)
                if not symbol:
                    continue
                if symbol in exported:
                    self.session.error(
                        f"@export symbol '{symbol}' is already exported by function '{exported[symbol]}'",
                        decl.line,
                        decl.col,
                    )
                    continue
                exported[symbol] = decl.name
                if symbol != decl.name and any(self._top_level_name(other) == symbol for other in declarations):
                    self.session.error(
                        f"@export symbol '{symbol}' is the name of another declaration", decl.line, decl.col
                    )

    @staticmethod
    def _top_level_name(decl) -> str:
        if isinstance(decl, TypedefDecl):
            return decl.alias
        if isinstance(
            decl, ClassDecl | InterfaceDecl | FunctionDecl | StructDecl | EnumDecl | RichEnumDecl | VarDeclStmt
        ):
            return decl.name
        return ""

    def _check(self, decl: FunctionDecl, decorators: list) -> str:
        """Report what is wrong with one exported function; return its symbol when its name may be checked."""
        decorator = decorators[0]
        if len(decorators) > 1:
            self.session.error(f"function '{decl.name}' is exported twice", decorators[1].line, decorators[1].col)
            return ""
        if len(decorator.args) == 2 and not decorator.arg_names[0] and decorator.arg_names[1] == "name":
            abi = decorator.args[0]
            if not isinstance(abi, StringLiteral) or abi.value != '"C"':
                self.session.error('@export ABI must be "C"', abi.line, abi.col)
                return ""
            literal = decorator.args[1]
        else:
            literal = decorator.args[0] if len(decorator.args) == 1 and not decorator.arg_names[0] else None
        if isinstance(literal, StringConcat):
            self.session.error(
                "@export symbol must be one string literal, not a concatenation", literal.line, literal.col
            )
            return ""
        if not isinstance(literal, StringLiteral):
            self.session.error("@export takes one string literal naming the C symbol", decorator.line, decorator.col)
            return ""
        match = _SYMBOL.fullmatch(literal.value)
        if match is None:
            self.session.error(
                f"@export symbol {literal.value} is not a plain C identifier", decorator.line, decorator.col
            )
            return ""
        symbol = match.group(1)
        if symbol.startswith(("__btrc_", "__BTRC_")):
            self.session.error(
                f"@export symbol '{symbol}' is reserved for the btrc runtime", decorator.line, decorator.col
            )
            return ""
        if symbol[0] == "_" and symbol[1:2].isupper():
            self.session.error(
                f"@export symbol '{symbol}' is reserved for the C implementation", decorator.line, decorator.col
            )
            return ""
        if HOSTED_ABI.owned_name(symbol):
            self.session.error(f"@export symbol '{symbol}' names a C library function", decorator.line, decorator.col)
            return ""
        if decl.name == "main" or decl.gpu is not None or decl.body is None:
            self.session.error(
                f"@export function '{decl.name}' must be an ordinary function with a body", decl.line, decl.col
            )
            return ""
        if not decl.is_nothrow and not decl.is_realtime:
            self.session.error(
                f"@export function '{decl.name}' must be @noThrow: an error cannot cross the C ABI",
                decl.line,
                decl.col,
            )
            return ""
        for parameter in decl.params:
            if parameter.default is not None:
                self.session.error(
                    f"@export function '{decl.name}': parameter '{parameter.name}' cannot have a default value",
                    parameter.line,
                    parameter.col,
                )
                return ""
            if not self._c_type(parameter.type, allow_void=False):
                self.session.error(
                    f"@export function '{decl.name}': parameter '{parameter.name}' has no C type",
                    parameter.line,
                    parameter.col,
                )
                return ""
        if not self._c_type(decl.return_type, allow_void=True):
            self.session.error(f"@export function '{decl.name}': its return type has no C type", decl.line, decl.col)
            return ""
        return symbol

    def _c_type(self, type_expr, *, allow_void: bool) -> bool:
        """Whether C represents a value of this type the way btrc stores it."""
        canonical = self.types.canonical_type(type_expr)
        if canonical is None or canonical.is_array:
            return False
        if canonical.is_nullable:
            # C spells a nullable pointer as the pointer; `int?` adds storage C has no name for.
            stripped = TypeSystem.without_nullable(canonical)
            if stripped.is_nullable or stripped.pointer_depth == canonical.pointer_depth:
                return False
            canonical = stripped
        if canonical.base == "__fn_ptr":
            arguments = canonical.generic_args
            return (
                bool(arguments)
                and self._c_type(arguments[0], allow_void=True)
                and all(self._c_type(argument, allow_void=False) for argument in arguments[1:])
            )
        if canonical.base == "void" and canonical.pointer_depth == 0:
            return allow_void
        return self.types.is_plain_c_object(canonical)
