"""Lower a checked ``@wasmImport`` declaration to a wasm import and its adapter.

For

    @wasmHandle struct DomNode { int id; };
    @wasmImport("btrc_dom", "create") DomNode domCreate(string tag, Span<const float> values);

the module gets one import prototype that clang turns into a WebAssembly
import, and a definition of ``domCreate`` under its own C name and signature
that converts the arguments and calls it:

    int32_t __btrc_wasm_domCreate(const char* tag, int32_t tag_length, const float* values,
        int32_t values_count) __attribute__((import_module("btrc_dom"), import_name("create")));
    DomNode domCreate(char* tag, Span_const_float values) {
        if (values.length > (size_t)2147483647) { fputs("...", stderr); abort(); }
        DomNode __btrc_wasm_result;
        __btrc_wasm_result.id = __btrc_wasm_domCreate(tag, __btrc_string_length(tag), values.data,
            (int32_t)values.length);
        return __btrc_wasm_result;
    }

A string passes as its pointer and byte length, a span as its data pointer and
an int32 element count, and a ``@wasmHandle`` struct as its one int32 field.
The span count is checked first: a span longer than ``INT32_MAX`` aborts.
The self-hosted twin is src/compiler/btrc/ir/lowering/WasmImports.btrc.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from src.compiler.python.analyzer.types import TypeSystem
from src.compiler.python.analyzer.wasm_imports import WasmImportAnalyzer
from src.compiler.python.ir.nodes import (
    CType,
    IRAssign,
    IRBinOp,
    IRBlock,
    IRCall,
    IRCast,
    IRExprStmt,
    IRFieldAccess,
    IRFunctionDecl,
    IRFunctionDef,
    IRIf,
    IRLiteral,
    IRParam,
    IRReturn,
    IRVar,
    IRVarDecl,
)

if TYPE_CHECKING:
    from src.compiler.python.analyzer.program import AnalyzedProgram
    from src.compiler.python.syntax.ast.generated import FunctionDecl

    from .session import LoweringSession
    from .types import CTypeLowerer

WASM_IMPORT_PREFIX = "__btrc_wasm_"
WASM_RESULT = "__btrc_wasm_result"
STRING_LENGTH_HELPER = "__btrc_string_length"


class WasmImportLowerer:
    """Emit the import prototype and the adapter of one ``@wasmImport`` function."""

    def __init__(self, session: LoweringSession, analyzed: AnalyzedProgram, types: CTypeLowerer) -> None:
        self._session = session
        self._analyzed = analyzed
        self._types = types

    def handle_field(self, type_expr) -> str | None:
        """The int32 field of the ``@wasmHandle`` struct a by-value type names, or None."""
        canonical = self._types.canonical_type(type_expr)
        if canonical is None or canonical.pointer_depth or canonical.is_array or canonical.is_nullable:
            return None
        record = self._analyzed.struct_table.get(TypeSystem.record_tag_name(canonical.base))
        if not WasmImportAnalyzer.is_handle(record):
            return None
        return record.fields[0].name

    def lower(self, decl: FunctionDecl, c_name: str, return_type: str, params: list[IRParam], is_static: bool):
        """Append the import prototype and define ``c_name`` as the adapter that calls it."""
        names = WasmImportAnalyzer.import_names(decl)
        if names is None:
            return
        module_name, import_name = names
        imported = f"{WASM_IMPORT_PREFIX}{decl.name}"
        import_params: list[IRParam] = []
        arguments = []
        statements = []
        for parameter, lowered in zip(decl.params, params, strict=True):
            value = IRVar(name=lowered.name)
            field = self.handle_field(parameter.type)
            canonical = self._types.canonical_type(parameter.type)
            if field is not None:
                import_params.append(IRParam(c_type=CType(text="int32_t"), name=lowered.name))
                arguments.append(IRFieldAccess(obj=value, field=field, arrow=False))
            elif canonical.base == "string":
                self._session.require_helper(STRING_LENGTH_HELPER)
                import_params.append(IRParam(c_type=CType(text="const char*"), name=lowered.name))
                import_params.append(IRParam(c_type=CType(text="int32_t"), name=f"{lowered.name}_length"))
                arguments.append(value)
                arguments.append(
                    IRCall(callee=STRING_LENGTH_HELPER, args=[IRVar(name=lowered.name)], helper_ref=STRING_LENGTH_HELPER)
                )
            elif canonical.base == "Span":
                element = canonical.generic_args[0]
                element_field = self.handle_field(element)
                element_type = "int32_t" if element_field is not None else self._types.render(element)
                if element.is_const and not element_type.startswith("const "):
                    element_type = f"const {element_type}"
                pointer = f"{element_type}*"
                import_params.append(IRParam(c_type=CType(text=pointer), name=lowered.name))
                import_params.append(IRParam(c_type=CType(text="int32_t"), name=f"{lowered.name}_count"))
                data = IRFieldAccess(obj=IRVar(name=lowered.name), field="data", arrow=False)
                arguments.append(IRCast(target_type=CType(text=pointer), expr=data) if element_field is not None else data)
                arguments.append(
                    IRCast(
                        target_type=CType(text="int32_t"),
                        expr=IRFieldAccess(obj=IRVar(name=lowered.name), field="length", arrow=False),
                    )
                )
                statements.append(
                    self._count_guard(
                        decl.name, lowered.name, IRFieldAccess(obj=IRVar(name=lowered.name), field="length", arrow=False)
                    )
                )
            else:
                import_params.append(IRParam(c_type=lowered.c_type, name=lowered.name))
                arguments.append(value)
        result_field = self.handle_field(decl.return_type)
        self._session.module.function_decls.append(
            IRFunctionDecl(
                name=imported,
                return_type=CType(text="int32_t" if result_field is not None else return_type),
                params=import_params,
                attributes=(
                    f"__attribute__((import_module({json.dumps(module_name)}), import_name({json.dumps(import_name)})))"
                ),
            )
        )
        call = IRCall(callee=imported, args=arguments)
        if return_type == "void":
            statements.append(IRExprStmt(expr=call))
        elif result_field is not None:
            result = IRVar(name=WASM_RESULT)
            statements.append(IRVarDecl(c_type=CType(text=return_type), name=WASM_RESULT))
            statements.append(IRAssign(target=IRFieldAccess(obj=result, field=result_field, arrow=False), value=call))
            statements.append(IRReturn(value=result))
        else:
            statements.append(IRReturn(value=call))
        self._session.module.function_defs.append(
            IRFunctionDef(
                name=c_name,
                return_type=CType(text=return_type),
                params=list(params),
                body=IRBlock(stmts=statements),
                is_static=is_static,
            )
        )

    @staticmethod
    def _count_guard(function: str, parameter: str, length) -> IRIf:
        """Abort before the call when a span holds more elements than an int32 counts."""
        message = f"Wasm import {function}: span length out of range for {parameter}"
        return IRIf(
            condition=IRBinOp(
                left=length, op=">", right=IRCast(target_type=CType(text="size_t"), expr=IRLiteral(text="2147483647"))
            ),
            then_block=IRBlock(
                stmts=[
                    IRExprStmt(
                        expr=IRCall(
                            callee="fputs", args=[IRLiteral(text=json.dumps(message + "\n")), IRVar(name="stderr")]
                        )
                    ),
                    IRExprStmt(expr=IRCall(callee="abort", args=[], never_returns=True)),
                ]
            ),
        )
