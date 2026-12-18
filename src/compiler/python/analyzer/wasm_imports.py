"""Web imports: ``@wasmImport`` declarations and ``@wasmHandle`` handle structs.

A standard-library module compiled for target ``web`` reaches the browser by
importing a WebAssembly function by its module and name:

    @wasmHandle struct DomNode { int id; };
    @wasmImport("btrc_dom", "create") DomNode domCreate(string tag, bool visible);

``@wasmImport`` takes exactly two string literals, the import module and the
import name, each matching ``[A-Za-z_][A-Za-z0-9_.$-]*``. It marks a top-level
bodyless function in the standard library and is valid only when the selected
target's operating system is ``web``. It does not combine with other
annotations except ``@noThrow`` and ``@noreturn``, and two different functions
cannot import the same module and name.

Parameters may be ``bool``, integer and floating scalars, ``string`` (passed as
a borrowed pointer and its byte length), ``Span<T>`` or ``Span<const T>`` of a
scalar or handle element (a pointer and an element count) and ``@wasmHandle``
structs (their int32 field). Results may be ``void``, ``bool``, a scalar or a
handle struct.

``@wasmHandle`` marks a standard-library struct with exactly one ``int`` or
``int32_t`` field. It stays an ordinary distinct value type in btrc; only at a
wasm import boundary does it become that int32.

The self-hosted compiler's ``WasmImportValidator``
(src/compiler/btrc/analyzer/WasmImports.btrc) makes the same checks in the same
order with the same messages.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from src.compiler.python.analyzer.unsafe import stdlib_source
from src.compiler.python.syntax.ast.generated import (
    FieldDef,
    FunctionDecl,
    ImportDecl,
    StringConcat,
    StringLiteral,
    StructDecl,
)

if TYPE_CHECKING:
    from src.compiler.python.analyzer.program import AnalysisSession, DeclarationIndex
    from src.compiler.python.analyzer.types import TypeSystem

WASM_IMPORT_DECORATOR = "wasmImport"
WASM_HANDLE_DECORATOR = "wasmHandle"
# C scalars a wasm import passes as one i32, i64, f32 or f64. An explicit list,
# so both compilers accept exactly the same spellings.
WASM_SCALAR_TYPES = frozenset(
    {
        "bool",
        "char",
        "signed char",
        "unsigned char",
        "short",
        "unsigned short",
        "int",
        "unsigned int",
        "unsigned",
        "uint",
        "long",
        "unsigned long",
        "long long",
        "unsigned long long",
        "int8_t",
        "uint8_t",
        "int16_t",
        "uint16_t",
        "int32_t",
        "uint32_t",
        "int64_t",
        "uint64_t",
        "size_t",
        "float",
        "double",
    }
)
_IMPORT_NAME = re.compile(r'"([A-Za-z_][A-Za-z0-9_.$-]*)"')
# The only decorator an import carries. @noThrow and @noreturn are flags, not
# decorators, and stay allowed: neither changes how the call crosses the boundary.
_ALLOWED_FLAGS = frozenset({WASM_IMPORT_DECORATOR})


class WasmImportAnalyzer:
    """Check every ``@wasmImport`` function and ``@wasmHandle`` struct of one program."""

    def __init__(
        self,
        session: AnalysisSession,
        index: DeclarationIndex,
        types: TypeSystem,
        *,
        stdlib_root: str | None,
        target_operating_system: str,
    ) -> None:
        self.session = session
        self.index = index
        self.types = types
        self.stdlib_root = stdlib_root
        self.target_operating_system = target_operating_system

    @staticmethod
    def import_names(decl: FunctionDecl) -> tuple[str, str] | None:
        """The checked (module, name) of an import, or None for any other function."""
        for decorator in getattr(decl, "decorators", None) or ():
            if decorator.name != WASM_IMPORT_DECORATOR or len(decorator.args) != 2:
                continue
            names = []
            for argument in decorator.args:
                match = _IMPORT_NAME.fullmatch(argument.value) if isinstance(argument, StringLiteral) else None
                if match is None:
                    return None
                names.append(match.group(1))
            return names[0], names[1]
        return None

    @staticmethod
    def is_handle(record) -> bool:
        """Whether a struct declaration is marked ``@wasmHandle``."""
        return isinstance(record, StructDecl) and any(
            decorator.name == WASM_HANDLE_DECORATOR for decorator in record.decorators or ()
        )

    def handle_record(self, type_expr):
        """The ``@wasmHandle`` struct a by-value type names, or None."""
        canonical = self.types.canonical_type(type_expr)
        if canonical is None or canonical.pointer_depth or canonical.is_array or canonical.is_nullable:
            return None
        record = self.index.struct_table.get(self.types.record_tag_name(canonical.base))
        return record if self.is_handle(record) else None

    def _standard_library(self, decl) -> bool:
        # The same ownership answer the @unsafe library rule gives.
        return stdlib_source(getattr(decl, "source_file", None), self.stdlib_root)

    def analyze(self, program) -> None:
        imported: dict[tuple[str, str], str] = {}
        for decl in program.declarations:
            if isinstance(decl, ImportDecl):
                continue
            with self.session.source(getattr(decl, "source_file", None)):
                if isinstance(decl, StructDecl):
                    self._check_handle(decl)
                elif isinstance(decl, FunctionDecl):
                    names = self._check_import(decl)
                    if names is None:
                        continue
                    owner = imported.setdefault(names, decl.name)
                    if owner != decl.name:
                        self.session.error(
                            f'@wasmImport "{names[0]}" "{names[1]}" is already imported by function \'{owner}\'',
                            decl.line,
                            decl.col,
                        )

    def _check_handle(self, decl: StructDecl) -> None:
        decorators = [decorator for decorator in decl.decorators or () if decorator.name == WASM_HANDLE_DECORATOR]
        if not decorators:
            return
        if len(decorators) > 1:
            self.session.error(
                f"struct '{decl.name}' is marked @wasmHandle twice", decorators[1].line, decorators[1].col
            )
            return
        if decorators[0].args:
            self.session.error("@wasmHandle takes no arguments", decorators[0].line, decorators[0].col)
            return
        if not self._standard_library(decl):
            self.session.error(
                "@wasmHandle is reserved for the standard library", decorators[0].line, decorators[0].col
            )
            return
        fields = decl.fields or []
        field = fields[0] if len(fields) == 1 else None
        if (
            decl.is_union
            or decl.is_forward
            or not isinstance(field, FieldDef)
            or field.type is None
            or field.type.base not in ("int", "int32_t")
            or field.type.pointer_depth
            or field.type.is_array
            or field.type.is_nullable
        ):
            self.session.error(
                f"@wasmHandle struct '{decl.name}' must have exactly one int or int32_t field", decl.line, decl.col
            )

    def _check_import(self, decl: FunctionDecl) -> tuple[str, str] | None:
        decorators = [decorator for decorator in decl.decorators or () if decorator.name == WASM_IMPORT_DECORATOR]
        if not decorators:
            return None
        decorator = decorators[0]
        if len(decorators) > 1:
            self.session.error(
                f"function '{decl.name}' is marked @wasmImport twice", decorators[1].line, decorators[1].col
            )
            return None
        if not self._standard_library(decl):
            self.session.error("@wasmImport is reserved for the standard library", decorator.line, decorator.col)
            return None
        if self.target_operating_system != "web":
            self.session.error("@wasmImport requires target web", decorator.line, decorator.col)
            return None
        if len(decorator.args) != 2 or any(decorator.arg_names):
            self.session.error(
                "@wasmImport takes two string literals: the import module and the import name",
                decorator.line,
                decorator.col,
            )
            return None
        names = []
        for role, argument in zip(("module", "name"), decorator.args, strict=True):
            if isinstance(argument, StringConcat):
                self.session.error(
                    f"@wasmImport {role} must be one string literal, not a concatenation",
                    argument.line,
                    argument.col,
                )
                return None
            if not isinstance(argument, StringLiteral):
                self.session.error(
                    "@wasmImport takes two string literals: the import module and the import name",
                    decorator.line,
                    decorator.col,
                )
                return None
            match = _IMPORT_NAME.fullmatch(argument.value)
            if match is None:
                self.session.error(
                    f"@wasmImport {role} {argument.value} is not a valid import name", argument.line, argument.col
                )
                return None
            names.append(match.group(1))
        if decl.body is not None:
            self.session.error(f"@wasmImport function '{decl.name}' must be bodyless", decl.line, decl.col)
            return None
        combined = self._combined_annotation(decl)
        if combined:
            self.session.error(
                f"@wasmImport function '{decl.name}' cannot be combined with {combined}", decl.line, decl.col
            )
            return None
        for parameter in decl.params:
            if parameter.default is not None:
                self.session.error(
                    f"@wasmImport function '{decl.name}': parameter '{parameter.name}' cannot have a default value",
                    parameter.line,
                    parameter.col,
                )
                return None
            if not self._parameter_type(parameter.type):
                self.session.error(
                    f"@wasmImport function '{decl.name}': parameter '{parameter.name}' has no wasm type",
                    parameter.line,
                    parameter.col,
                )
                return None
        if not self._result_type(decl.return_type):
            self.session.error(
                f"@wasmImport function '{decl.name}': its return type has no wasm type", decl.line, decl.col
            )
            return None
        return names[0], names[1]

    @staticmethod
    def _combined_annotation(decl: FunctionDecl) -> str:
        for decorator in decl.decorators or ():
            if decorator.name not in _ALLOWED_FLAGS:
                return f"@{decorator.name}"
        if decl.gpu is not None:
            return "@gpu"
        if decl.is_realtime:
            return "@realtime"
        if decl.dsp_mode:
            return "@dsp"
        if decl.is_ui:
            return "@ui"
        if decl.ui_effect:
            return "@blocking"
        if decl.requires_clauses:
            return "@requires"
        if decl.ensures_clauses:
            return "@ensures"
        return ""

    def _scalar(self, type_expr) -> bool:
        canonical = self.types.canonical_type(type_expr)
        if canonical is None or canonical.pointer_depth or canonical.is_array or canonical.is_nullable:
            return False
        return canonical.base in WASM_SCALAR_TYPES and not canonical.generic_args

    def _parameter_type(self, type_expr) -> bool:
        if self._scalar(type_expr) or self.handle_record(type_expr) is not None:
            return True
        canonical = self.types.canonical_type(type_expr)
        if canonical is None or canonical.pointer_depth or canonical.is_array or canonical.is_nullable:
            return False
        if canonical.base == "string":
            return not canonical.generic_args
        if canonical.base == "Span" and len(canonical.generic_args) == 1:
            element = canonical.generic_args[0]
            return self._scalar(element) or self.handle_record(element) is not None
        return False

    def _result_type(self, type_expr) -> bool:
        canonical = self.types.canonical_type(type_expr)
        if canonical is not None and canonical.base == "void" and not canonical.pointer_depth:
            return True
        return self._scalar(type_expr) or self.handle_record(type_expr) is not None
