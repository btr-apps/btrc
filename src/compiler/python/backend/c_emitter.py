"""C code emitter for the btrc compiler.

Walks an IR tree and serializes it to C text. This is intentionally simple --
all lowering (class layout, generics, method-to-function, etc.) is done
during IR generation. The emitter just formats.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from typing import ClassVar

from ..ir.lowering.types import CodegenError
from ..ir.nodes import (
    CType,
    IRAddressOf,
    IRAssign,
    IRBinOp,
    IRBlock,
    IRBreak,
    IRCall,
    IRCast,
    IRCommaExpr,
    IRCompoundLiteral,
    IRContinue,
    IRCxxDelete,
    IRCxxExceptionBoundary,
    IRCxxNew,
    IRDeref,
    IRDesignation,
    IRDoWhile,
    IREnumDef,
    IRExpr,
    IRExprStmt,
    IRFieldAccess,
    IRFor,
    IRFunctionDecl,
    IRFunctionDef,
    IRFunctionPointerTypedef,
    IRFunctionRef,
    IRGlobalDecl,
    IRGoto,
    IRGpuDescriptor,
    IRGpuEntry,
    IRGpuInterfaceRole,
    IRGpuModule,
    IRGpuStage,
    IRGpuTypeKind,
    IRIf,
    IRInclude,
    IRIndex,
    IRInitializerList,
    IRLabel,
    IRLineMarker,
    IRLiteral,
    IRMacroDef,
    IRMacroUndef,
    IRModule,
    IRObjectiveCAutoreleasePool,
    IRObjectiveCBlock,
    IRObjectiveCClass,
    IRObjectiveCExceptionBoundary,
    IRObjectiveCMessage,
    IRObjectiveCMethod,
    IRObjectiveCSelector,
    IRReturn,
    IRSizeof,
    IRStaticAssert,
    IRStmt,
    IRStmtExpr,
    IRStructDef,
    IRStructField,
    IRStructForward,
    IRSwitch,
    IRTaggedUnionDef,
    IRTernary,
    IRTypedefDef,
    IRUnaryOp,
    IRVar,
    IRVarDecl,
    IRWhile,
)
from ..ir.verifier import IRVerifier
from .gpu_shaders import GpuEmissionError, GpuShaderEmitters, GpuShaderPayload, GpuTargetError
from .runtime_state import RuntimeUnitState

_INLINE_EXPRESSION_LIMIT = 1000
# What marks an @export symbol visible outside a shared library: the build
# hides every other symbol (a version script or exported-symbol list), and
# Windows exports only the symbols marked dllexport.
EXPORT_MACRO = (
    "#if defined(_WIN32)",
    "#define __BTRC_EXPORT __declspec(dllexport)",
    "#else",
    '#define __BTRC_EXPORT __attribute__((visibility("default")))',
    "#endif",
    "",
)


_FRAGMENT_CFILE = "__BTRC_FRAG_CFILE__"
_FRAGMENT_RESET_PREFIX = "#line 0 /*__btrc_frag_reset__*/"


@dataclass(slots=True)
class FragmentPayload:
    """Serialized emitted C sections of one cached template fragment (btrc-fragment-payload-v1)."""

    exported: tuple[str, ...] = ()
    extra_includes: tuple[str, ...] = ()
    local_forwards: dict[str, str] = dataclass_field(default_factory=dict)
    local_enums: dict[str, str] = dataclass_field(default_factory=dict)
    local_fnptrs: dict[str, str] = dataclass_field(default_factory=dict)
    local_decls: dict[str, str] = dataclass_field(default_factory=dict)
    local_globals: dict[str, str] = dataclass_field(default_factory=dict)
    local_fn_defs: dict[str, str] = dataclass_field(default_factory=dict)
    own_types: str = ""
    own_gpu: str = ""
    own_globals: str = ""
    own_objc_iface: str = ""
    own_objc_impl: str = ""
    own_functions: str = ""

    HEADER = "btrc-fragment-payload-v1\n"

    @staticmethod
    def _utf8_len(text: str) -> int:
        return len(text) if text.isascii() else len(text.encode("utf-8"))

    @classmethod
    def _append_list(cls, parts: list[str], label: str, items: Sequence[str]) -> None:
        ordered = sorted(set(items))
        parts.append(f"{label}\t{len(ordered)}\n")
        for item in ordered:
            parts.append(f"{cls._utf8_len(item)}:{item}\n")

    @classmethod
    def _append_map(cls, parts: list[str], label: str, entries: Mapping[str, str]) -> None:
        keys = sorted(entries)
        parts.append(f"{label}\t{len(keys)}\n")
        for key in keys:
            value = entries[key]
            parts.append(f"{cls._utf8_len(key)}:{key}\t{cls._utf8_len(value)}:{value}\n")

    @classmethod
    def _append_blob(cls, parts: list[str], label: str, text: str) -> None:
        parts.append(f"{label}\t{cls._utf8_len(text)}\n{text}\n")

    def encode(self) -> str:
        """Encode every section with exact UTF-8 byte lengths."""
        parts = [self.HEADER]
        self._append_list(parts, "exported", self.exported)
        self._append_list(parts, "extra-includes", self.extra_includes)
        self._append_map(parts, "local-forwards", self.local_forwards)
        self._append_map(parts, "local-enums", self.local_enums)
        self._append_map(parts, "local-fnptrs", self.local_fnptrs)
        self._append_map(parts, "local-decls", self.local_decls)
        self._append_map(parts, "local-globals", self.local_globals)
        self._append_map(parts, "local-fn-defs", self.local_fn_defs)
        self._append_blob(parts, "own-types", self.own_types)
        self._append_blob(parts, "own-gpu", self.own_gpu)
        self._append_blob(parts, "own-globals", self.own_globals)
        self._append_blob(parts, "own-objc-iface", self.own_objc_iface)
        self._append_blob(parts, "own-objc-impl", self.own_objc_impl)
        self._append_blob(parts, "own-functions", self.own_functions)
        return "".join(parts)

    @staticmethod
    def _parse_int(raw: bytes) -> int:
        if not raw or (len(raw) > 1 and raw[0] == ord("0")) or not raw.isdigit():
            raise ValueError("malformed fragment payload integer")
        value = int(raw)
        if value > 2147483647:
            raise ValueError("fragment payload integer overflow")
        return value

    @classmethod
    def _read_header(cls, data: bytes, offset: int, label: bytes) -> tuple[int, int]:
        nl = data.index(b"\n", offset)
        line = data[offset:nl]
        prefix = label + b"\t"
        if not line.startswith(prefix):
            raise ValueError("unexpected fragment section")
        return cls._parse_int(line[len(prefix) :]), nl + 1

    @classmethod
    def _read_len_prefixed(cls, data: bytes, offset: int, delim: bytes) -> tuple[str, int]:
        colon = data.index(b":", offset)
        size = cls._parse_int(data[offset:colon])
        start = colon + 1
        end = start + size
        if end + len(delim) > len(data) or data[end : end + len(delim)] != delim:
            raise ValueError("truncated fragment field")
        return data[start:end].decode("utf-8"), end + len(delim)

    @classmethod
    def _read_list(cls, data: bytes, offset: int, label: bytes) -> tuple[tuple[str, ...], int]:
        count, offset = cls._read_header(data, offset, label)
        items: list[str] = []
        previous: str | None = None
        for _ in range(count):
            item, offset = cls._read_len_prefixed(data, offset, b"\n")
            if previous is not None and item <= previous:
                raise ValueError("unsorted or duplicate fragment list item")
            previous = item
            items.append(item)
        return tuple(items), offset

    @classmethod
    def _read_map(cls, data: bytes, offset: int, label: bytes) -> tuple[dict[str, str], int]:
        count, offset = cls._read_header(data, offset, label)
        entries: dict[str, str] = {}
        previous: str | None = None
        for _ in range(count):
            key, offset = cls._read_len_prefixed(data, offset, b"\t")
            if previous is not None and key <= previous:
                raise ValueError("unsorted or duplicate fragment map key")
            previous = key
            value, offset = cls._read_len_prefixed(data, offset, b"\n")
            entries[key] = value
        return entries, offset

    @classmethod
    def _read_blob(cls, data: bytes, offset: int, label: bytes) -> tuple[str, int]:
        size, offset = cls._read_header(data, offset, label)
        end = offset + size
        if end + 1 > len(data) or data[end : end + 1] != b"\n":
            raise ValueError("truncated fragment blob")
        return data[offset:end].decode("utf-8"), end + 1

    @classmethod
    def decode(cls, text: str) -> FragmentPayload | None:
        """Decode and validate a fragment payload, returning None if malformed."""
        if not text.startswith(cls.HEADER) or "\0" in text:
            return None
        try:
            data = text.encode("utf-8")
            offset = len(cls.HEADER)
            exported, offset = cls._read_list(data, offset, b"exported")
            extra_includes, offset = cls._read_list(data, offset, b"extra-includes")
            local_forwards, offset = cls._read_map(data, offset, b"local-forwards")
            local_enums, offset = cls._read_map(data, offset, b"local-enums")
            local_fnptrs, offset = cls._read_map(data, offset, b"local-fnptrs")
            local_decls, offset = cls._read_map(data, offset, b"local-decls")
            local_globals, offset = cls._read_map(data, offset, b"local-globals")
            local_fn_defs, offset = cls._read_map(data, offset, b"local-fn-defs")
            own_types, offset = cls._read_blob(data, offset, b"own-types")
            own_gpu, offset = cls._read_blob(data, offset, b"own-gpu")
            own_globals, offset = cls._read_blob(data, offset, b"own-globals")
            own_objc_iface, offset = cls._read_blob(data, offset, b"own-objc-iface")
            own_objc_impl, offset = cls._read_blob(data, offset, b"own-objc-impl")
            own_functions, offset = cls._read_blob(data, offset, b"own-functions")
            if offset != len(data):
                return None
            return cls(
                exported=exported,
                extra_includes=extra_includes,
                local_forwards=local_forwards,
                local_enums=local_enums,
                local_fnptrs=local_fnptrs,
                local_decls=local_decls,
                local_globals=local_globals,
                local_fn_defs=local_fn_defs,
                own_types=own_types,
                own_gpu=own_gpu,
                own_globals=own_globals,
                own_objc_iface=own_objc_iface,
                own_objc_impl=own_objc_impl,
                own_functions=own_functions,
            )
        except ValueError, UnicodeError, IndexError:
            return None


@dataclass(slots=True)
class _BinaryGroup:
    node: IRBinOp
    opening: int
    operator: int = -1
    left_width: int = 0


type FunctionBatch = list[tuple[int, str]]
type FunctionRenderer = Callable[[int, Callable[[int, int], FunctionBatch]], Iterable[FunctionBatch]]


class CEmitter:
    """Emits C source text from an IRModule."""

    def __init__(self, *, function_renderer: FunctionRenderer | None = None):
        self._function_renderer = function_renderer
        self._avx2_body = False
        self._lines: list[str] = []
        self._indent: int = 0
        self._module = None  # set by emit(); archive header/impl paths leave None
        self._dbg_enabled = False  # stamp #line on each content line (in func bodies)
        self._dbg_loc: IRLineMarker | None = None
        self._generated_resets: list[int] = []
        # The mapping the next physical line already has, as the last #line
        # left it: (file, line), (file, None) for the unit's own lines, or None
        # when unknown; and the file that #line last named.
        self._dbg_next: tuple[str, int | None] | None = None
        self._dbg_presumed: str | None = None
        self._debug_cfile = ""  # this unit's own path for #line resets
        self._line_filenames: dict[str, str] = {}
        # Several units share one program: functions and globals lose internal
        # linkage, and a secondary unit only declares the globals and kernels.
        self._shared_linkage = False
        self._declarations_only = False
        # A module-unit program guards each native include so a precompiled
        # prelude that already included it leaves the unit's copy out.
        self._include_once = False
        # The layout checks of each record, written after its definition.
        self._static_asserts: dict[str, list[IRStaticAssert]] = {}
        # The C symbols this unit's module exports (@export).
        self._exported: frozenset[str] = frozenset()
        # Fragment emission mode: emits #line reset placeholders resolved during shard assembly.
        self._fragment_mode = False
        # Modular header mode: wrap forwards and structural types in idempotent include guards.
        self._header_guards = False

    @staticmethod
    def _prepare_module(module: IRModule) -> None:
        """Validate the complete optimizer-prepared IR input."""

        IRVerifier(module).validate()

    @staticmethod
    def _export_symbols(module: IRModule) -> frozenset[str]:
        return frozenset(
            item.name
            for declarations in (module.function_defs, module.global_decls)
            for item in declarations
            if item.c_export
        )

    def emit(self, module: IRModule, *, validated: bool = False, header_guards: bool = False) -> str:
        """Emit the entire IR module as C source text.

        ``validated`` says the caller ran the complete IR verification on this
        module and changed nothing since, so it is not repeated.
        """
        if not validated:
            self._prepare_module(module)
        self._line_filenames = {}
        return self._emit_unit(module, -1, 0, len(module.function_defs), header_guards=header_guards)

    @staticmethod
    def is_structural_type_name(name: str) -> bool:
        """Whether `name` is a structural compiler-synthesized record that may appear in multiple headers."""
        return (
            name.startswith("btrc_Tuple_")
            or name.startswith("btrc_Span_")
            or name.startswith("Tuple_")
            or name.startswith("Span_")
            or name.startswith("__btrc_value_")
        )

    @staticmethod
    def is_modular_header_name(header: str) -> bool:
        """Whether `header` is a compiler-emitted modular header in the units directory."""
        return (
            header.endswith(".h")
            and "/" not in header
            and "\\" not in header
            and (header.startswith("unit-") or header.startswith("inst-") or header.startswith("pkg-"))
        )

    def emit_module_unit(
        self,
        module: IRModule,
        unit_path: str = "",
        *,
        extra_exported: frozenset[str] = frozenset(),
        header_provided: Sequence[set[str] | frozenset[str]] | None = None,
        omit_helpers: bool = False,
        header_guards: bool = False,
    ) -> str:
        """Emit one compilation group's unit of a module-unit program.

        Lowering already chose each definition's linkage, so it is kept. The
        unit declares the runtime helpers it uses; the program's runtime unit
        defines them. When ``header_provided`` is supplied, declarations already
        emitted into the unit's own headers are omitted from the `.c` body.
        """
        self._prepare_module(module)
        self._line_filenames = {}
        return self._emit_unit(
            module,
            -1,
            0,
            len(module.function_defs),
            runtime_definitions=False,
            unit_path=unit_path,
            extra_exported=extra_exported,
            header_provided=header_provided,
            omit_helpers=omit_helpers,
            header_guards=header_guards,
        )

    def emit_runtime_header(self, module: IRModule, guard_name: str, *, has_exports: bool = False) -> str:
        """Emit the shared module-unit runtime header (`unit-runtime.h`)."""
        self._prepare_module(module)
        self._line_filenames = {}
        self._reset_lines()
        self._indent = 0
        self._module = module
        self._shared_linkage = False
        self._declarations_only = False
        self._include_once = True
        self._header_guards = False
        self._line("/* Generated by btrc */")
        self._line(f"#ifndef {guard_name}")
        self._line(f"#define {guard_name}")
        self._line("")
        for line in self._build_preprocessor_lines(module):
            self._line(line)
        if has_exports:
            self._line("#ifndef __BTRC_EXPORT")
            for line in EXPORT_MACRO[:-1]:
                self._line(line)
            self._line("#endif")
            self._line("")
        for helper in module.helper_decls:
            self._raw(RuntimeUnitState.runtime_linkage(helper.c_source, False))
            self._line("")
        self._line("#endif")
        return "\n".join(self._lines) + "\n"

    def emit_unit_header(
        self,
        module: IRModule,
        guard_name: str,
        *,
        extra_exported: frozenset[str] = frozenset(),
    ) -> str:
        """Emit one compilation group's, program's, or generic instance's C header."""
        self._prepare_module(module)
        self._line_filenames = {}
        self._reset_lines()
        self._indent = 0
        self._module = module
        self._exported = extra_exported
        self._shared_linkage = False
        self._declarations_only = False
        self._include_once = True
        self._header_guards = True
        try:
            self._line("/* Generated by btrc */")
            self._line(f"#ifndef {guard_name}")
            self._line(f"#define {guard_name}")
            self._line("")
            for line in self._build_preprocessor_lines(module):
                self._line(line)
            if self._exported:
                self._line("#ifndef __BTRC_EXPORT")
                for line in EXPORT_MACRO[:-1]:
                    self._line(line)
                self._line("#endif")
                self._line("")
            for declaration in module.struct_forwards:
                self._emit_struct_forward(declaration)
            if module.struct_forwards:
                self._line("")
            self._index_static_asserts(module)
            for declaration in module.ordered_type_declarations:
                self._emit_type_declaration(declaration)
            self._emit_remaining_static_asserts()
            self._emit_gpu_descriptors(module, define=False, declare_external=False)
            emitted_fn = False
            for declaration in module.function_decls:
                if declaration.is_static:
                    continue
                self._emit_function_decl(declaration)
                emitted_fn = True
            if emitted_fn:
                self._line("")
            prev_decls_only = self._declarations_only
            emitted_global = False
            try:
                self._declarations_only = True
                for declaration in module.global_decls:
                    if declaration.is_static:
                        continue
                    self._emit_global_decl(declaration)
                    emitted_global = True
            finally:
                self._declarations_only = prev_decls_only
            if emitted_global:
                self._line("")
            self._line("#endif")
            return "\n".join(self._lines) + "\n"
        finally:
            self._header_guards = False

    def emit_package_header(self, guard_name: str, include_headers: Sequence[str]) -> str:
        """Emit a package aggregate header including each group header in topological order."""
        self._reset_lines()
        self._indent = 0
        self._include_once = True
        self._line("/* Generated by btrc */")
        self._line(f"#ifndef {guard_name}")
        self._line(f"#define {guard_name}")
        self._line("")
        for header in include_headers:
            for line in self._include_once_text(IRInclude(header=header, is_system=False)).split("\n"):
                self._line(line)
        if include_headers:
            self._line("")
        self._line("#endif")
        return "\n".join(self._lines) + "\n"

    def emit_fragment(
        self,
        module: IRModule,
        shared_provided: Sequence[set[str] | frozenset[str]],
        shared_includes: set[str] | frozenset[str],
        *,
        header_guards: bool = False,
    ) -> FragmentPayload:
        """Emit one template fragment (base, class instance, or method instance).

        Skip declarations supplied by modular headers. Deduplicate unit-local
        declarations and definitions by key within the shard, and emit
        fragment-owned definitions verbatim.
        """
        self._prepare_module(module)
        self._line_filenames = {}
        self._module = module
        self._exported = self._export_symbols(module)
        self._shared_linkage = False
        self._declarations_only = False
        self._include_once = True
        self._debug_cfile = _FRAGMENT_CFILE
        self._fragment_mode = True
        self._header_guards = header_guards
        try:
            extra_includes = sorted(
                {
                    ("1:" if declaration.is_system else "0:") + declaration.header
                    for declaration in module.preprocessor_decls
                    if isinstance(declaration, IRInclude)
                    and (("1:" if declaration.is_system else "0:") + declaration.header) not in shared_includes
                }
            )
            local_forwards: dict[str, str] = {}
            for declaration in module.struct_forwards:
                if declaration.name not in shared_provided[0] and declaration.name not in local_forwards:
                    self._reset_lines()
                    self._indent = 0
                    self._emit_struct_forward(declaration)
                    local_forwards[declaration.name] = "\n".join(self._lines)

            local_enums: dict[str, str] = {}
            local_fnptrs: dict[str, str] = {}
            own_type_lines: list[str] = []
            self._index_static_asserts(module)
            for declaration in module.ordered_type_declarations:
                if isinstance(declaration, IREnumDef):
                    if declaration.name:
                        if declaration.name in shared_provided[1]:
                            continue
                    elif declaration.values and all(value.name in shared_provided[1] for value in declaration.values):
                        continue
                    self._reset_lines()
                    self._indent = 0
                    self._emit_enum_def(declaration)
                    if not declaration.name:
                        key = declaration.values[0].name if declaration.values else ""
                        if key and key not in local_enums:
                            local_enums[key] = "\n".join(self._lines) + "\n"
                    else:
                        own_type_lines.extend(self._lines)
                elif isinstance(declaration, IRFunctionPointerTypedef):
                    if declaration.name in shared_provided[2]:
                        continue
                    if declaration.name not in local_fnptrs:
                        self._reset_lines()
                        self._indent = 0
                        self._emit_function_pointer_typedef(declaration)
                        self._line("")
                        local_fnptrs[declaration.name] = "\n".join(self._lines) + "\n"
                elif isinstance(declaration, IRTypedefDef):
                    if declaration.name in shared_provided[3]:
                        continue
                    self._reset_lines()
                    self._indent = 0
                    self._emit_typedef(declaration)
                    own_type_lines.extend(self._lines)
                elif isinstance(declaration, IRTaggedUnionDef):
                    if declaration.name in shared_provided[4]:
                        continue
                    self._reset_lines()
                    self._indent = 0
                    self._emit_tagged_union(declaration)
                    own_type_lines.extend(self._lines)
                elif isinstance(declaration, IRStructDef):
                    if declaration.name in shared_provided[5]:
                        continue
                    self._reset_lines()
                    self._indent = 0
                    self._emit_struct(declaration)
                    self._emit_static_asserts(declaration.name)
                    own_type_lines.extend(self._lines)
            self._reset_lines()
            self._indent = 0
            self._emit_remaining_static_asserts()
            own_type_lines.extend(self._lines)
            own_types = "\n".join(own_type_lines) + "\n" if own_type_lines else ""

            local_decls: dict[str, str] = {}
            for declaration in module.function_decls:
                if (declaration.is_static or declaration.name not in shared_provided[6]) and (
                    declaration.name not in local_decls
                ):
                    self._reset_lines()
                    self._indent = 0
                    self._emit_function_decl(declaration)
                    local_decls[declaration.name] = "\n".join(self._lines)
            for func in module.function_defs:
                if (func.is_static or func.name not in shared_provided[6]) and func.name not in local_decls:
                    local_decls[func.name] = f"{self._function_signature(func)};"

            local_globals: dict[str, str] = {}
            for ext_name in sorted(module.external_gpu_entries):
                key = "__gpu_ext_" + ext_name
                if key not in local_globals:
                    local_globals[key] = f"extern const BtrcGpuShaderDescriptor {ext_name};"

            self._reset_lines()
            self._indent = 0
            self._emit_gpu_descriptors(module, define=True, declare_external=False)
            own_gpu = "\n".join(self._lines) + "\n" if self._lines else ""

            own_global_lines: list[str] = []
            for declaration in module.global_decls:
                if declaration.is_extern:
                    if declaration.name not in shared_provided[7] and declaration.name not in local_globals:
                        self._reset_lines()
                        self._indent = 0
                        self._emit_global_decl(declaration)
                        local_globals[declaration.name] = "\n".join(self._lines)
                else:
                    self._reset_lines()
                    self._indent = 0
                    self._emit_global_decl(declaration)
                    own_global_lines.extend(self._lines)
            if own_global_lines:
                own_global_lines.append("")
            own_globals = "\n".join(own_global_lines) + "\n" if own_global_lines else ""

            own_objc_iface_lines: list[str] = []
            if module.objective_c_classes:
                self._reset_lines()
                self._indent = 0
                for declaration in module.objective_c_classes:
                    self._line(f"@class {declaration.name};")
                self._line("")
                for declaration in module.objective_c_classes:
                    self._emit_objective_c_interface(declaration)
                own_objc_iface_lines.extend(self._lines)
            own_objc_iface = "\n".join(own_objc_iface_lines) + "\n" if own_objc_iface_lines else ""

            own_objc_impl_lines: list[str] = []
            if module.objective_c_classes:
                self._reset_lines()
                self._indent = 0
                for declaration in module.objective_c_classes:
                    self._emit_objective_c_implementation(declaration)
                own_objc_impl_lines.extend(self._lines)
            own_objc_impl = "\n".join(own_objc_impl_lines) + "\n" if own_objc_impl_lines else ""

            local_fn_defs: dict[str, str] = {}
            own_fn_lines: list[str] = []
            for func in module.function_defs:
                self._reset_lines()
                self._indent = 0
                self._emit_function(func)
                if func.is_static:
                    if func.name not in local_fn_defs:
                        local_fn_defs[func.name] = "\n".join(self._lines) + "\n"
                else:
                    own_fn_lines.extend(self._lines)
            own_functions = "\n".join(own_fn_lines) + "\n" if own_fn_lines else ""

            return FragmentPayload(
                exported=tuple(sorted(self._exported)),
                extra_includes=tuple(extra_includes),
                local_forwards=local_forwards,
                local_enums=local_enums,
                local_fnptrs=local_fnptrs,
                local_decls=local_decls,
                local_globals=local_globals,
                local_fn_defs=local_fn_defs,
                own_types=own_types,
                own_gpu=own_gpu,
                own_globals=own_globals,
                own_objc_iface=own_objc_iface,
                own_objc_impl=own_objc_impl,
                own_functions=own_functions,
            )
        finally:
            self._fragment_mode = False
            self._header_guards = False

    @classmethod
    def fix_fragment_line_resets(cls, text: str, debug_cfile: str) -> str:
        """Resolve placeholder generated-#line directives across an assembled shard."""
        if _FRAGMENT_RESET_PREFIX not in text:
            return text
        escaped = cls._c_line_filename(debug_cfile or "<btrc-generated>")
        placeholder_file = f' "{_FRAGMENT_CFILE}"'
        actual_file = f' "{escaped}"'
        lines = text.split("\n")
        prefix_len = len(_FRAGMENT_RESET_PREFIX)
        for index, line in enumerate(lines):
            if line.startswith(_FRAGMENT_RESET_PREFIX):
                rest = line[prefix_len:]
                if rest == placeholder_file:
                    rest = actual_file
                lines[index] = f"#line {index + 2}{rest}"
        return "\n".join(lines)

    def emit_runtime_unit(self, module: IRModule) -> str:
        """Emit the runtime unit of a module-unit program: a module holding
        only the program's helpers and their prologue, whose helper functions
        and state are defined here once with external linkage."""
        self._prepare_module(module)
        self._line_filenames = {}
        return self._emit_unit(module, -1, 0, len(module.function_defs), runtime_definitions=True)

    def _render_definitions(self, module: IRModule) -> Iterable[tuple[int, str]]:
        """Non-debug C definitions are independent of the final file and line offsets."""

        def render(first: int, end: int) -> FunctionBatch:
            emitter = CEmitter()
            emitter._module = module
            emitter._shared_linkage = self._shared_linkage
            emitter._exported = self._exported
            batch = []
            for index in range(first, end):
                emitter._reset_lines()
                emitter._emit_function(module.function_defs[index])
                # Leave the final newline to the surrounding unit's line join.
                batch.append((len(emitter._lines), "\n".join(emitter._lines)))
            return batch

        count = len(module.function_defs)
        if self._function_renderer is None or count < 2:
            yield from render(0, count)
        else:
            for batch in self._function_renderer(count, render):
                yield from batch

    def emit_units(
        self, module: IRModule, target_lines: int, units_prefix: str | None = None, *, validated: bool = False
    ) -> list[str]:
        """The module as one primary unit followed by secondaries of about
        `target_lines` lines of function definitions each. Every unit carries
        the prologue, helpers, types and prototypes; the primary defines the
        globals and kernels and the secondaries declare them. Functions are
        split in module order. Objective-C and C++ modules stay one unit.
        ``validated`` is as for ``emit``."""
        if not validated:
            self._prepare_module(module)
        self._line_filenames = {}
        if module.language != "c" or module.objective_c_classes or target_lines <= 0:
            return [self._emit_unit(module, -1, 0, len(module.function_defs))]
        self._module = module
        self._shared_linkage = True
        self._debug_cfile = module.debug_cfile
        self._exported = self._export_symbols(module)
        sizes: list[int] = []
        definitions: list[str] | None = None
        if module.debug:
            # The line map depends on its final secondary filename and offset.
            for func in module.function_defs:
                self._reset_lines()
                self._indent = 0
                self._emit_function(func)
                sizes.append(len(self._lines))
        else:
            definitions = []
            for size, text in self._render_definitions(module):
                sizes.append(size)
                definitions.append(text)
        starts = self._unit_starts(module, sizes, target_lines)
        return [
            self._emit_unit(
                module,
                unit,
                first,
                starts[unit + 1] if unit + 1 < len(starts) else len(sizes),
                units_prefix,
                definitions=definitions,
            )
            for unit, first in enumerate(starts)
        ]

    @staticmethod
    def _unit_starts(module: IRModule, sizes: list[int], target_lines: int) -> list[int]:
        """Units are runs of consecutive functions from the same source module
        packed to about `target_lines` each (at most 64 units), so editing one
        module changes that module's unit and leaves the others byte-identical
        for the native object cache. Synthesized functions join the preceding
        module's run."""
        total = sum(sizes)
        target = max(target_lines, total // 64 + 1)
        starts = [0]
        run_file = module.function_defs[0].source_file if module.function_defs else ""
        run_start = 0
        unit_lines = 0
        for index in range(len(sizes) + 1):
            file = module.function_defs[index].source_file if index < len(sizes) else ""
            if index < len(sizes) and (not file or file == run_file):
                continue
            run_lines = sum(sizes[run_start:index])
            if unit_lines and unit_lines + run_lines > target:
                starts.append(run_start)
                unit_lines = 0
            unit_lines += run_lines
            run_start, run_file = index, file
        return starts

    def _emit_unit(
        self,
        module: IRModule,
        unit_index: int,
        first: int,
        end: int,
        units_prefix: str | None = None,
        *,
        definitions: list[str] | None = None,
        runtime_definitions: bool | None = None,
        unit_path: str = "",
        extra_exported: frozenset[str] = frozenset(),
        header_provided: Sequence[set[str] | frozenset[str]] | None = None,
        omit_helpers: bool = False,
        header_guards: bool = False,
    ) -> str:
        """unit_index -1 is the whole program as one unit; 0 the primary of a
        split program; higher indices are secondaries. [first, end) selects
        function definitions. `runtime_definitions` marks a module-unit
        program: its runtime unit defines the helpers (True) and every other
        unit declares them (False)."""
        self._reset_lines()
        self._indent = 0
        self._module = module
        self._exported = self._export_symbols(module) | extra_exported
        self._shared_linkage = unit_index >= 0
        self._declarations_only = unit_index > 0
        self._include_once = runtime_definitions is not None
        self._header_guards = header_guards
        self._debug_cfile = module.debug_cfile
        if unit_index > 0 and (units_prefix or module.debug_cfile):
            self._debug_cfile = f"{units_prefix or module.debug_cfile}.unit-{unit_index}.c"
        if unit_path:
            self._debug_cfile = unit_path

        try:
            self._line("/* Generated by btrc */")
            if unit_index >= 0 or runtime_definitions is not None:
                # Every unit carries every helper the program selected; the ones
                # this unit's functions do not reach are unused here by design.
                self._line('#pragma GCC diagnostic ignored "-Wunused-function"')

            # Reserve the preprocessor slot. In freestanding mode whether btrc_rt.h is
            # needed depends on what the body actually references (e.g. print ->
            # printf is emitted directly, registering no helper), so the prologue is
            # filled in at the end once the whole unit is known.
            preprocessor_slot = len(self._lines)

            for declaration in module.objective_c_classes:
                self._line(f"@class {declaration.name};")
            if module.objective_c_classes:
                self._line("")

            # Runtime helpers; a split program defines their file-scope state in
            # the primary unit and declares it extern in the others, and a
            # module-unit program defines every helper in its runtime unit alone.
            if not omit_helpers:
                for helper in module.helper_decls:
                    source = helper.c_source
                    if unit_index >= 0:
                        source = RuntimeUnitState.unit_state(source, unit_index == 0)
                    elif runtime_definitions is not None:
                        source = RuntimeUnitState.runtime_linkage(source, runtime_definitions)
                    self._raw(source)
                    self._line("")

            # Type forwards precede the module's already-planned heterogeneous type
            # declarations. Ordinary function declarations follow complete types.
            emitted_forward = False
            for declaration in module.struct_forwards:
                if header_provided is not None and declaration.name in header_provided[0]:
                    continue
                self._emit_struct_forward(declaration)
                emitted_forward = True
            if emitted_forward:
                self._line("")

            self._index_static_asserts(module)
            if header_provided is not None:
                for struct_name in header_provided[5]:
                    self._static_asserts.pop(struct_name, None)
            for declaration in module.ordered_type_declarations:
                if header_provided is not None:
                    if isinstance(declaration, IREnumDef):
                        if not declaration.is_private:
                            if declaration.name and declaration.name in header_provided[1]:
                                continue
                            if (
                                not declaration.name
                                and declaration.values
                                and all(v.name in header_provided[1] for v in declaration.values)
                            ):
                                continue
                    elif isinstance(declaration, IRFunctionPointerTypedef):
                        if declaration.name in header_provided[2]:
                            continue
                    elif isinstance(declaration, IRTypedefDef):
                        if declaration.name in header_provided[3]:
                            continue
                    elif isinstance(declaration, IRTaggedUnionDef):
                        if declaration.name in header_provided[4]:
                            continue
                    elif isinstance(declaration, IRStructDef):
                        if not declaration.is_private and declaration.name in header_provided[5]:
                            continue
                self._emit_type_declaration(declaration)
            self._emit_remaining_static_asserts()

            emitted_fn_decl = False
            for declaration in module.function_decls:
                if header_provided is not None and not declaration.is_static and declaration.name in header_provided[6]:
                    continue
                self._emit_function_decl(declaration)
                emitted_fn_decl = True
            if emitted_fn_decl:
                self._line("")
            self._emit_gpu_descriptors(
                module,
                define=not self._declarations_only,
                declare_external=True,
            )
            if self._shared_linkage:
                # Functions defined in another unit need a prototype here; the
                # module only declares some of them itself.
                for func in module.function_defs:
                    self._line(f"{self._function_signature(func)};")
                if module.function_defs:
                    self._line("")

            # Global variables
            emitted_global = False
            for declaration in module.global_decls:
                if header_provided is not None and declaration.is_extern and declaration.name in header_provided[7]:
                    continue
                self._emit_global_decl(declaration)
                emitted_global = True
            if emitted_global:
                self._line("")

            for declaration in module.objective_c_classes:
                self._emit_objective_c_interface(declaration)
            for declaration in module.objective_c_classes:
                self._emit_objective_c_implementation(declaration)

            # Split definitions have already been checked and sized. Release
            # each run as soon as the corresponding unit takes ownership.
            if definitions is not None:
                for index in range(first, end):
                    self._lines.append(definitions[index])
                    definitions[index] = ""
            elif (
                self._function_renderer is not None
                and not module.debug
                and module.language == "c"
                and not module.objective_c_classes
                and runtime_definitions is None
                and unit_index < 0
                and len(module.function_defs) > 1
            ):
                self._lines.extend(text for _, text in self._render_definitions(module))
            else:
                for func in module.function_defs[first:end]:
                    self._emit_function(func)

            # Fill in the reserved include slot now that the body is complete.
            preprocessor_lines = self._build_preprocessor_lines(module)
            if self._exported:
                if header_guards:
                    preprocessor_lines.append("#ifndef __BTRC_EXPORT")
                    preprocessor_lines.extend(EXPORT_MACRO[:-1])
                    preprocessor_lines.append("#endif")
                    preprocessor_lines.append("")
                else:
                    preprocessor_lines.extend(EXPORT_MACRO)
            self._lines[preprocessor_slot:preprocessor_slot] = preprocessor_lines

            # All generated-file directives follow the slot reserved for the prologue.
            if module.debug:
                self._fix_cline_resets(len(preprocessor_lines))

            return "\n".join(self._lines) + "\n"
        finally:
            self._header_guards = False

    def _objective_c_method_signature(self, method: IRObjectiveCMethod) -> str:
        prefix = "+" if method.is_class_method else "-"
        signature = f"{prefix} ({method.return_type.text})"
        if not method.params:
            return signature + method.selector
        return signature + " ".join(
            f"{piece}:({parameter.c_type.text}){parameter.name}"
            for piece, parameter in zip(method.selector.split(":")[:-1], method.params, strict=True)
        )

    def _emit_objective_c_interface(self, declaration: IRObjectiveCClass) -> None:
        protocols = f" <{', '.join(declaration.protocols)}>" if declaration.protocols else ""
        self._line(f"@interface {declaration.name} : {declaration.superclass}{protocols} {{")
        self._line("@private")
        self._indent += 1
        for value in declaration.fields:
            c_type = value.c_type.qualify_volatile_object(
                value.c_type.text, value.is_volatile or value.effective_is_volatile
            )
            self._line(f"{c_type} {value.name};")
        self._indent -= 1
        self._line("}")
        for method in declaration.methods:
            self._line(self._objective_c_method_signature(method) + ";")
        self._line("@end")
        self._line("")

    def _emit_objective_c_implementation(self, declaration: IRObjectiveCClass) -> None:
        self._line(f"@implementation {declaration.name}")
        for method in declaration.methods:
            self._line(self._objective_c_method_signature(method) + " {")
            self._indent += 1
            for statement in method.body.stmts:
                self._emit_stmt(statement)
            self._indent -= 1
            self._line("}")
        self._line("@end")
        self._line("")

    def emit_header(
        self,
        module: IRModule,
        shared_decls: dict | None = None,
        *,
        guard_name: str = "BTRC_STDLIB_H",
        export_all_globals: bool = False,
        include_def_prototypes: bool = False,
    ) -> str:
        """Emit the public header for a precompiled archive."""

        if module.language != "c":
            raise ValueError("native adapters require separate translation units, not a C archive header")
        self._prepare_module(module)
        shared_decls = shared_decls or {}
        self._reset_lines()
        self._indent = 0

        self._line(f"#ifndef {guard_name}")
        self._line(f"#define {guard_name}")
        self._line("")
        self._emit_preprocessor_declarations(module)

        for helper in module.helper_decls:
            self._raw(shared_decls.get(helper.name, helper.c_source))
            self._line("")

        for declaration in module.struct_forwards:
            self._emit_struct_forward(declaration)
        if module.struct_forwards:
            self._line("")

        self._index_static_asserts(module)
        for declaration in module.ordered_type_declarations:
            self._emit_type_declaration(declaration)
        self._emit_remaining_static_asserts()
        self._emit_gpu_descriptors(module, define=False)

        declared_functions: set[str] = set()
        emitted_any_func = False
        for declaration in module.function_decls:
            if declaration.is_static:
                continue
            self._emit_function_decl(declaration)
            declared_functions.add(declaration.name)
            emitted_any_func = True
        if include_def_prototypes:
            for func in module.function_defs:
                if func.is_static or func.name in declared_functions:
                    continue
                self._line(f"{self._function_signature(func)};")
                declared_functions.add(func.name)
                emitted_any_func = True
        if emitted_any_func:
            self._line("")

        prev_decls_only = self._declarations_only
        try:
            for declaration in module.global_decls:
                if declaration.is_extern:
                    self._declarations_only = False
                    self._emit_global_decl(declaration)
                elif export_all_globals and not declaration.is_static:
                    self._declarations_only = True
                    self._emit_global_decl(declaration)
        finally:
            self._declarations_only = prev_decls_only

        self._line("#endif")
        return "\n".join(self._lines) + "\n"

    def emit_impl(
        self,
        module: IRModule,
        header_include: str,
        shared_names: set | None = None,
        *,
        export_kernels: bool = False,
    ) -> str:
        """Emit the definition-only implementation for a precompiled archive."""

        if module.language != "c":
            raise ValueError("native adapters require separate translation units, not a C archive implementation")
        self._prepare_module(module)
        shared_names = shared_names or set()
        self._reset_lines()
        self._module = None  # Archive definitions do not carry source directives.
        self._indent = 0

        self._line(self._include_text(IRInclude(header=header_include, is_system=False)))
        self._line("")
        self._exported = self._export_symbols(module)
        if self._exported:
            for line in EXPORT_MACRO:
                self._line(line)

        private_declarations = [declaration for declaration in module.function_decls if declaration.is_static]
        for declaration in private_declarations:
            self._emit_function_decl(declaration)
        if private_declarations:
            self._line("")

        for helper in module.helper_decls:
            if helper.name in shared_names:
                self._raw(helper.c_source)
                self._line("")

        self._emit_gpu_descriptors(module, define=True, declare_external=False)

        for declaration in module.global_decls:
            self._emit_global_decl(declaration)
        if module.global_decls:
            self._line("")

        for function in module.function_defs:
            self._emit_function(function)

        return "\n".join(self._lines) + "\n"

    def _build_preprocessor_lines(
        self,
        module: IRModule,
    ) -> list[str]:
        """Build the translation unit's include prologue.

        Hosted mode lists the system headers the IR gen recorded. Freestanding
        mode emits no system header at all: every runtime dependency is funneled
        through one project-local seam, ``btrc_rt.h`` (the embedder retargets it
        — e.g. malloc->kmalloc, printf->printk). A unit that references no
        runtime symbol (the pure subset) and no explicit ``#include`` gets an
        empty prologue, so its translation unit is fully self-contained.

        Runtime requirements are materialized from structured IR before this
        formatting pass; the emitter never scans generated C to infer them."""
        if module.freestanding and not module.bootstrap_runtime:
            if any(
                isinstance(declaration, IRInclude) and declaration.is_system
                for declaration in module.preprocessor_decls
            ):
                raise ValueError("freestanding system includes must be lowered before C emission")
            has_seam = any(
                isinstance(declaration, IRInclude) and declaration.header == "btrc_rt.h"
                for declaration in module.preprocessor_decls
            )
            if module.needs_runtime and not has_seam:
                raise ValueError("freestanding runtime dependency lacks a typed btrc_rt.h include")
        lines = [
            line
            for declaration in module.preprocessor_decls
            for line in self._preprocessor_text(declaration).split("\n")
        ]
        if self._may_reach_windows_header(module):
            lines.extend(self.WINDOWS_NAME_MACROS)
        if lines:
            lines.append("")
        return lines

    # --- Function emission ---

    @staticmethod
    def _wide_kernel(func: IRFunctionDef) -> bool:
        # Clone only self-contained realtime code. Duplicating a static local
        # would split its identity, and volatile formals cannot be read twice.
        if not func.is_realtime or func.body is None or func.c_linkage or func.role:
            return False
        if any(not param.name or param.is_volatile or str(param.c_type) == "..." for param in func.params):
            return False
        uses_wide = False
        for node in func.body.walk():
            if isinstance(node, IRVarDecl) and node.is_static:
                return False
            if isinstance(node, IRVar) and node.name == "__func__":
                return False
            if isinstance(node, IRCall) and isinstance(node.callee, str) and node.callee.startswith("__btrc_simd8_"):
                uses_wide = True
        return uses_wide

    def _emit_function(self, func: IRFunctionDef):
        wide = self._wide_kernel(func)
        if wide:
            # The public entry and all function pointers keep the portable ABI.
            # One startup-cached feature flag guards the complete native body.
            fast = "__btrc_avx2_kernel_" + func.name
            self._line("#ifdef __BTRC_TARGET_AVX2")
            self._line(f"static __BTRC_TARGET_AVX2 {func.return_type} {fast}({self._parameter_list(func)}) {{")
            self._avx2_body = True
            self._indent += 1
            self._emit_block_contents(func.body)
            self._indent -= 1
            self._avx2_body = False
            self._line("}")
            self._line("#endif")
        # LLDB uses the signature for a function lookup. Keep unmarked
        # prologues, generated helpers and closing braces in generated code.
        self._dbg_enabled = getattr(self._module, "debug", False)
        self._dbg_loc = func.declaration_marker
        self._line(f"{self._function_signature(func)} {{")
        self._dbg_loc = None
        if func.body:
            self._indent += 1
            if wide:
                call = fast + "(" + ", ".join(param.name for param in func.params) + ")"
                action = f"{call}; return;" if str(func.return_type) == "void" else f"return {call};"
                self._line("#ifdef __BTRC_TARGET_AVX2")
                self._line(f"if (__btrc_avx2_ready) {{ {action} }}")
                self._line("#endif")
            self._emit_block_contents(func.body)
            self._indent -= 1
        self._line("}")
        self._dbg_enabled = False
        self._line("")

    # --- Output helpers ---
    def _reset_lines(self) -> None:
        """Start an empty unit, whose line mapping is not yet known."""
        self._lines = []
        self._generated_resets.clear()
        self._dbg_next = None
        self._dbg_presumed = None
        self._include_once = False

    def _append(self, line: str) -> None:
        """Append one physical line; a btrc mapping advances past it."""
        self._lines.append(line)
        if self._dbg_next is not None and self._dbg_next[1] is not None:
            self._dbg_next = (self._dbg_next[0], self._dbg_next[1] + 1)

    def _line(self, text: str):
        """Emit physical lines with current indentation."""
        for part in text.split("\n"):
            if part.strip():
                if self._dbg_enabled:
                    self._emit_line_directive()
                    # C11 #line has no column operand. Bound extra whitespace
                    # for single-line functions containing many statements.
                    if self._dbg_loc is not None and 1 <= self._dbg_loc.column <= 256:
                        self._append(" " * (self._dbg_loc.column - 1) + part)
                        continue
                self._append("    " * min(self._indent, 8) + part)
            else:
                self._append("")

    def _raw(self, text: str):
        """Emit raw text without indentation adjustment."""
        for line in text.rstrip("\n").split("\n"):
            self._append(line)

    @staticmethod
    def _c_line_filename(path: str) -> str:
        """Encode a source path as one C string-literal payload."""

        escaped: list[str] = []
        for character in path:
            codepoint = ord(character)
            if character in {"\\", '"', "?"}:
                escaped.append("\\" + character)
            elif codepoint < 0x20 or codepoint == 0x7F:
                escaped.append(f"\\{codepoint:03o}")
            else:
                escaped.append(character)
        return "".join(escaped)

    def _emit_line_directive(self):
        """Map the next C line to its btrc origin or generated source.

        A directive that restates the mapping the next line already has is
        left out, and one naming the file already in effect gives only the
        line, so every C line keeps exactly the mapping it would have had."""

        if self._dbg_loc is None:
            filename, line = self._debug_cfile or "<btrc-generated>", None
        else:
            filename, line = self._dbg_loc.file, self._dbg_loc.line
        mapping = (filename, line)
        if mapping == self._dbg_next:
            return
        self._dbg_next = mapping
        suffix = ""
        if filename != self._dbg_presumed:
            self._dbg_presumed = filename
            if filename not in self._line_filenames:
                self._line_filenames[filename] = self._c_line_filename(filename)
            suffix = f' "{self._line_filenames[filename]}"'
        if line is None:
            if self._fragment_mode:
                self._lines.append(f"{_FRAGMENT_RESET_PREFIX}{suffix}")
            else:
                self._generated_resets.append(len(self._lines))
                self._lines.append(suffix)
        else:
            self._lines.append(f"#line {line}{suffix}")

    def _fix_cline_resets(self, prologue_length: int):
        """Fill only the reserved directives. User strings and paths are opaque."""
        for slot in self._generated_resets:
            index = slot + prologue_length
            self._lines[index] = f"#line {index + 2}{self._lines[index]}"

    @staticmethod
    def _inline_width(text: str) -> int:
        """Measure emitted UTF-8 bytes. A multiline or oversized child forces a break."""
        if len(text) > _INLINE_EXPRESSION_LIMIT or "\n" in text or "\r" in text:
            return _INLINE_EXPRESSION_LIMIT + 1
        return len(text) if text.isascii() else len(text.encode("utf-8"))

    def _compound(
        self,
        opening: str,
        values: list[str],
        closing: str,
        *,
        inline_separator: str = "",
        line_separator: str = "\n",
    ) -> str:
        """Keep one structured expression group within the inline budget."""

        inline = opening + inline_separator.join(values) + closing
        if self._inline_width(inline) <= _INLINE_EXPRESSION_LIMIT:
            return inline
        return opening + "\n" + line_separator.join(values) + "\n" + closing

    def _delimited(
        self,
        opening: str,
        values: list[str],
        closing: str,
    ) -> str:
        """Format a structured expression list without oversized C lines."""

        return self._compound(
            opening,
            values,
            closing,
            inline_separator=", ",
            line_separator=",\n",
        )

    def _cond_expr(self, expression: IRExpr) -> str:
        """Emit an expression for use as a control-flow condition."""

        result = self._expr(expression)
        if result.startswith("(") and result.endswith(")"):
            depth = 0
            quote = None
            escaped = False
            for index, character in enumerate(result):
                if quote is not None:
                    if escaped:
                        escaped = False
                    elif character == "\\":
                        escaped = True
                    elif character == quote:
                        quote = None
                    continue
                if character in ("'", '"'):
                    quote = character
                    continue
                if character == "(":
                    depth += 1
                elif character == ")":
                    depth -= 1
                if depth == 0 and index < len(result) - 1:
                    break
            else:
                result = result[1:-1]
        return result

    def _discarded_expr(self, expression: IRExpr) -> str:
        """Render an expression whose value is intentionally discarded."""

        return self._compound("(void)(", [self._expr(expression)], ")")

    @staticmethod
    def _without_trigraphs(text: str) -> str:
        """Escape every '?' that follows another, so literal text never spells a C11 trigraph."""
        if "??" not in text:
            return text
        pieces: list[str] = []
        for index, character in enumerate(text):
            pieces.append("\\?" if character == "?" and index > 0 and text[index - 1] == "?" else character)
        return "".join(pieces)

    def _binary_expr(self, expression: IRBinOp) -> str:
        """Lay out each group once, in operand order, without nesting host calls."""
        parts: list[str] = []
        groups: list[_BinaryGroup] = []
        current = expression
        while True:
            while isinstance(current, IRBinOp):
                groups.append(_BinaryGroup(current, len(parts)))
                parts.append("(")
                current = current.left
            leaf = self._expr(current)
            parts.append(leaf)
            width = self._inline_width(leaf)
            while groups:
                group = groups[-1]
                if group.operator < 0:
                    group.left_width = width
                    group.operator = len(parts)
                    parts.append(f" {group.node.op} ")
                    current = group.node.right
                    break
                width += group.left_width + len(group.node.op) + 4
                if width > _INLINE_EXPRESSION_LIMIT:
                    parts[group.opening] = "(\n"
                    parts[group.operator] = f"\n{group.node.op}\n"
                    parts.append("\n)")
                    width = _INLINE_EXPRESSION_LIMIT + 1
                else:
                    parts.append(")")
                groups.pop()
            else:
                return "".join(parts)

    def _expr(self, expression: IRExpr) -> str:
        if expression is None:
            raise TypeError("cannot emit a null IR expression")

        if isinstance(expression, IRLiteral):
            return self._without_trigraphs(expression.text)
        if isinstance(expression, (IRVar, IRFunctionRef)):
            return expression.name
        if isinstance(expression, IRBinOp):
            return self._binary_expr(expression)
        if isinstance(expression, IRCommaExpr):
            return self._delimited(
                "(",
                [self._expr(item) for item in expression.expressions],
                ")",
            )
        if isinstance(expression, IRUnaryOp):
            if expression.prefix:
                return self._compound(
                    f"({expression.op}",
                    [self._expr(expression.operand)],
                    ")",
                )
            return self._compound(
                "(",
                [self._expr(expression.operand)],
                f"{expression.op})",
            )
        if isinstance(expression, IRCall):
            arguments = self._delimited(
                "(",
                [self._expr(argument) for argument in expression.args],
                ")",
            )
            callee = expression.callee if isinstance(expression.callee, str) else self._expr(expression.callee)
            if self._avx2_body and isinstance(expression.callee, str) and callee.startswith("__btrc_simd8_"):
                callee = "__btrc_avx2_" + callee.removeprefix("__btrc_simd8_")
            # A call through a struct member is parenthesized: a function-like macro of
            # the same name (the Windows POSIX layer defines open(...)) would otherwise
            # capture `obj->open(` while leaving the member declaration alone.
            if isinstance(expression.callee, IRFieldAccess):
                callee = f"({callee})"
            return self._compound("", [callee, arguments], "")
        if isinstance(expression, IRObjectiveCSelector):
            return f"@selector({expression.selector})"
        if isinstance(expression, IRCxxNew):
            return f"new {expression.value_type}({', '.join(self._expr(argument) for argument in expression.args)})"
        if isinstance(expression, IRObjectiveCMessage):
            parts = [self._expr(expression.receiver)]
            if expression.args:
                parts.extend(
                    f"{piece}:{self._expr(argument)}"
                    for piece, argument in zip(expression.selector.split(":"), expression.args)
                )
            else:
                parts.append(expression.selector)
            return self._compound("[", parts, "]", inline_separator=" ")
        if isinstance(expression, IRObjectiveCBlock):
            body = CEmitter()
            body._module = self._module
            body._indent = 1
            body._emit_block_contents(expression.body)
            parameters = (
                ", ".join(
                    f"{'register ' if param.is_register else ''}{CType.qualify_volatile_object(str(param.c_type), param.is_volatile)} {param.name}"
                    for param in expression.params
                )
                or "void"
            )
            return f"^{expression.return_type}({parameters}) {{\n" + "\n".join(body._lines) + "\n}"
        if isinstance(expression, IRFieldAccess):
            operator = "->" if expression.arrow else "."
            return self._compound(
                "",
                [self._expr(expression.obj), f"{operator}{expression.field}"],
                "",
            )
        if isinstance(expression, IRCast):
            bridge = {"": "", "borrow": "__bridge ", "retain": "__bridge_retained ", "transfer": "__bridge_transfer "}[
                expression.bridge
            ]
            return self._compound(
                f"(({bridge}{expression.target_type})",
                [self._expr(expression.expr)],
                ")",
            )
        if isinstance(expression, IRTernary):
            return self._compound(
                "(",
                [
                    self._expr(expression.condition),
                    "?",
                    self._expr(expression.true_expr),
                    ":",
                    self._expr(expression.false_expr),
                ],
                ")",
                inline_separator=" ",
            )
        if isinstance(expression, IRSizeof):
            operand = (
                self._expr(expression.operand) if isinstance(expression.operand, IRExpr) else str(expression.operand)
            )
            return self._compound("sizeof(", [operand], ")")
        if isinstance(expression, IRInitializerList):
            values = [self._expr(value) for value in expression.elements] or ["0"]
            return self._delimited("{", values, "}")
        if isinstance(expression, IRDesignation):
            designator = f".{expression.field}" if expression.field else f"[{self._expr(expression.index)}]"
            return self._compound(f"{designator} = ", [self._expr(expression.value)], "")
        if isinstance(expression, IRCompoundLiteral):
            # An entry named "" is positional (array and scalar literals).
            fields = [
                self._compound(
                    f".{name} = ",
                    [self._expr(value)],
                    "",
                )
                if name
                else self._expr(value)
                for name, value in expression.fields
            ] or ["0"]
            return self._compound(
                f"({expression.c_type})",
                [self._delimited("{", fields, "}")],
                "",
            )
        if isinstance(expression, IRIndex):
            index = self._compound("[", [self._expr(expression.index)], "]")
            return self._compound("", [self._expr(expression.obj), index], "")
        if isinstance(expression, IRAddressOf):
            return self._compound("(&", [self._expr(expression.expr)], ")")
        if isinstance(expression, IRDeref):
            return self._compound("(*", [self._expr(expression.expr)], ")")
        if isinstance(expression, IRStmtExpr):
            for statement in expression.stmts:
                safe_initializer = isinstance(statement, IRVarDecl) and (
                    statement.init is None
                    or (isinstance(statement.init, IRLiteral) and statement.init.text in {"0", "NULL", "false"})
                )
                if not safe_initializer:
                    raise ValueError(
                        "IRStmtExpr setup permits uninitialized variable declarations "
                        "or declarations with a literal zero initializer only"
                    )
                self._emit_stmt(statement)
            return self._expr(expression.result)
        raise TypeError(f"unsupported IR expression: {type(expression).__name__}")

    @staticmethod
    def _qualified_decl_type(declaration: IRVarDecl) -> str:
        """Format a local declaration's storage and volatile qualifiers."""

        if declaration.is_static and declaration.is_extern:
            raise ValueError(f"IR variable {declaration.name!r} is both static and extern")
        storage = (
            "register "
            if declaration.is_register
            else "static "
            if declaration.is_static
            else "extern "
            if declaration.is_extern
            else ""
        )
        return storage + CType.qualify_volatile_object(
            str(declaration.c_type),
            declaration.is_volatile,
        )

    def _qualified_global_type(self, declaration: IRGlobalDecl) -> str:
        if declaration.is_static and declaration.is_extern:
            raise ValueError(f"IR global {declaration.name!r} is both static and extern")
        if self._declarations_only or declaration.is_extern:
            storage = "extern "
        elif declaration.c_export:
            storage = "__BTRC_EXPORT "
        elif declaration.is_static and not self._shared_linkage:
            storage = "static "
        else:
            storage = ""
        return storage + CType.qualify_volatile_object(
            str(declaration.c_type),
            declaration.is_volatile,
        )

    def _emit_global_decl(self, declaration: IRGlobalDecl):
        suffix = (
            f"[{self._expr(declaration.array_size)}]"
            if declaration.array_size is not None
            else "[]"
            if declaration.is_unsized_array
            else ""
        )
        initializer = f" = {self._expr(declaration.init)}" if declaration.init and not self._declarations_only else ""
        self._line(f"{self._qualified_global_type(declaration)} {declaration.name}{suffix}{initializer};")

    def _emit_block_contents(self, block):
        self._emit_statements(block.stmts)

    def _emit_statements(self, statements):
        enclosing = self._dbg_loc
        for statement in statements:
            self._emit_stmt(statement)
        self._dbg_loc = enclosing

    def _emit_stmt(self, statement: IRStmt):
        if isinstance(statement, IRLineMarker):
            self._dbg_loc = statement
            return
        if isinstance(statement, IRVarDecl):
            c_type = self._qualified_decl_type(statement)
            array = (
                f"[{self._expr(statement.array_size)}]"
                if statement.array_size is not None
                else "[]"
                if statement.is_unsized_array
                else ""
            )
            initializer = f" = {self._expr(statement.init)}" if statement.init else ""
            self._line(f"{c_type} {statement.name}{array}{initializer};")
        elif isinstance(statement, IRAssign):
            self._line(f"{self._expr(statement.target)} = {self._expr(statement.value)};")
        elif isinstance(statement, IRReturn):
            value = f" {self._expr(statement.value)}" if statement.value else ""
            self._line(f"return{value};")
        elif isinstance(statement, IRBlock):
            self._line("{")
            self._indent += 1
            self._emit_block_contents(statement)
            self._indent -= 1
            self._line("}")
        elif isinstance(statement, IRCxxDelete):
            self._line(f"delete {self._expr(statement.value)};")
        elif isinstance(statement, IRCxxExceptionBoundary):
            self._line("try {")
            self._indent += 1
            self._emit_block_contents(statement.body)
            self._indent -= 1
            if statement.allocation_failure is not None:
                self._line("} catch (const std::bad_alloc&) {")
                self._indent += 1
                self._emit_block_contents(statement.allocation_failure)
                self._indent -= 1
            self._line("} catch (...) {")
            self._indent += 1
            self._emit_block_contents(statement.failure)
            self._indent -= 1
            self._line("}")
        elif isinstance(statement, (IRObjectiveCAutoreleasePool, IRObjectiveCExceptionBoundary)):
            self._line("@autoreleasepool {" if isinstance(statement, IRObjectiveCAutoreleasePool) else "@try {")
            self._indent += 1
            self._emit_block_contents(statement.body)
            self._indent -= 1
            if isinstance(statement, IRObjectiveCExceptionBoundary):
                self._line("} @catch (...) {")
                self._indent += 1
                self._emit_block_contents(statement.failure)
                self._indent -= 1
            self._line("}")
        elif isinstance(statement, IRIf):
            self._line(f"if ({self._cond_expr(statement.condition)}) {{")
            if statement.then_block:
                self._indent += 1
                self._emit_block_contents(statement.then_block)
                self._indent -= 1
            self._emit_else_tail(statement)
        elif isinstance(statement, IRWhile):
            self._line(f"while ({self._cond_expr(statement.condition)}) {{")
            if statement.body:
                self._indent += 1
                self._emit_block_contents(statement.body)
                self._indent -= 1
            self._line("}")
        elif isinstance(statement, IRDoWhile):
            condition = self._cond_expr(statement.condition)
            self._line("do {")
            if statement.body:
                self._indent += 1
                self._emit_block_contents(statement.body)
                self._indent -= 1
            self._line(f"}} while ({condition});")
        elif isinstance(statement, IRFor):
            initialization = self._for_init_text(statement.init)
            condition = self._expr(statement.condition) if statement.condition else ""
            update = self._expr(statement.update) if statement.update else ""
            self._line(f"for ({initialization}; {condition}; {update}) {{")
            if statement.body:
                self._indent += 1
                self._emit_block_contents(statement.body)
                self._indent -= 1
            self._line("}")
        elif isinstance(statement, IRSwitch):
            self._line(f"switch ({self._expr(statement.value)}) {{")
            self._indent += 1
            for index, case in enumerate(statement.cases):
                label = f"case {self._expr(case.value)}:" if case.value else "default:"
                self._line(label)
                self._line("{")
                self._indent += 1
                self._emit_statements(case.body)
                self._indent -= 1
                self._line("}")
                if case.falls_through and index + 1 < len(statement.cases):
                    self._line("/* fall through */")
            self._indent -= 1
            self._line("}")
        elif isinstance(statement, IRExprStmt):
            self._line(f"{self._discarded_expr(statement.expr)};")
        elif isinstance(statement, IRGoto):
            self._line(f"goto {statement.name};")
        elif isinstance(statement, IRLabel):
            if statement.falls_through:
                self._line("/* fall through */")
            self._line(f"{statement.name}: ;")
        elif isinstance(statement, IRBreak):
            self._line("break;")
        elif isinstance(statement, IRContinue):
            self._line("continue;")
        else:
            raise TypeError(f"unsupported IR statement: {type(statement).__name__}")

    def _for_init_text(self, initialization) -> str:
        if isinstance(initialization, IRVarDecl):
            c_type = self._qualified_decl_type(initialization)
            array = (
                f"[{self._expr(initialization.array_size)}]"
                if initialization.array_size is not None
                else "[]"
                if initialization.is_unsized_array
                else ""
            )
            initializer = f" = {self._expr(initialization.init)}" if initialization.init else ""
            return f"{c_type} {initialization.name}{array}{initializer}"
        if isinstance(initialization, IRAssign):
            return f"{self._expr(initialization.target)} = {self._expr(initialization.value)}"
        if isinstance(initialization, IRExprStmt):
            return self._discarded_expr(initialization.expr)
        if initialization is None:
            return ""
        raise TypeError(f"unsupported IR for-loop initializer: {type(initialization).__name__}")

    def _emit_else_tail(self, statement: IRIf):
        if not statement.else_block or not statement.else_block.stmts:
            self._line("}")
            return
        self._line("} else {")
        self._indent += 1
        self._emit_block_contents(statement.else_block)
        self._indent -= 1
        self._line("}")

    def _emit_type_declaration(self, declaration):
        """Format one already-ordered typed declaration."""

        if isinstance(declaration, IREnumDef):
            self._emit_enum_def(declaration)
        elif isinstance(declaration, IRFunctionPointerTypedef):
            self._emit_function_pointer_typedef(declaration)
            self._line("")
        elif isinstance(declaration, IRTypedefDef):
            self._emit_typedef(declaration)
        elif isinstance(declaration, IRTaggedUnionDef):
            self._emit_tagged_union(declaration)
        elif isinstance(declaration, IRStructDef):
            self._emit_struct(declaration)
            self._emit_static_asserts(declaration.name)
        else:
            raise TypeError(f"unsupported typed declaration {type(declaration).__name__}")

    # ---- the C side of GPU entry points (gpu-native.md 2.6 and 4.3) -------

    def _index_static_asserts(self, module: IRModule) -> None:
        self._static_asserts = {}
        for check in module.static_asserts:
            self._static_asserts.setdefault(check.record_name, []).append(check)

    def _emit_static_asserts(self, record: str) -> None:
        checks = self._static_asserts.pop(record, ())
        for check in checks:
            if check.measure == "size":
                measured = f"sizeof({check.record})"
            elif check.measure == "align":
                measured = f"_Alignof({check.record})"
            else:
                measured = f"offsetof({check.record}, {check.member})"
            self._line(f'_Static_assert({measured} == {check.value}, "{check.message}");')
        if checks:
            self._line("")

    def _emit_remaining_static_asserts(self) -> None:
        """Checks of a record this unit does not define here keep their order after the types."""
        for record in list(self._static_asserts):
            self._emit_static_asserts(record)

    _PAYLOAD_FORMATS: ClassVar[dict[int, str]] = {
        1: "BTRC_GPU_PAYLOAD_MSL_SOURCE",
        2: "BTRC_GPU_PAYLOAD_METALLIB",
        3: "BTRC_GPU_PAYLOAD_SPIRV",
        4: "BTRC_GPU_PAYLOAD_PTX",
        5: "BTRC_GPU_PAYLOAD_WGSL",
        6: "BTRC_GPU_PAYLOAD_DXBC",
    }
    _DIMENSIONS: ClassVar[dict[int, str]] = {
        1: "BTRC_GPU_TEXTURE_2D",
        2: "BTRC_GPU_TEXTURE_2D_ARRAY",
        3: "BTRC_GPU_TEXTURE_3D",
    }
    _SAMPLE_TYPES: ClassVar[dict[str, str]] = {
        "f32": "BTRC_GPU_SAMPLE_FLOAT",
        "i32": "BTRC_GPU_SAMPLE_INT",
        "u32": "BTRC_GPU_SAMPLE_UINT",
    }
    _VERTEX_SCALARS: ClassVar[dict[str, str]] = {"f32": "FLOAT", "i32": "INT", "u32": "UINT"}
    # Values per line of an embedded payload array.
    _BYTES_PER_LINE: ClassVar[int] = 16
    _WORDS_PER_LINE: ClassVar[int] = 8

    def _emit_gpu_descriptors(self, module: IRModule, *, define: bool, declare_external: bool = True) -> None:
        """Each entry's payloads, tables and descriptor; extern declarations of the others."""
        names = sorted(module.external_gpu_entries) if declare_external else []
        if not define:
            names = sorted({*names, *(descriptor.entry for descriptor in module.gpu_descriptors)})
        for name in names:
            self._line(f"extern const BtrcGpuShaderDescriptor {name};")
        if names:
            self._line("")
        if not define or not module.gpu_descriptors:
            return
        gpu = module.gpu_module
        entries = {entry.c_name: entry for entry in gpu.entries}
        registry = GpuShaderEmitters(
            module.gpu_targets, module.gpu_metallib, runtime_targets=module.gpu_runtime_targets
        )
        for descriptor in module.gpu_descriptors:
            if descriptor.entry in module.external_gpu_entries:
                continue
            entry = entries[descriptor.entry]
            try:
                payloads = registry.payloads(gpu, entry)
            except (GpuTargetError, GpuEmissionError) as error:
                raise CodegenError(str(error)) from error
            self._emit_gpu_descriptor(gpu, entry, descriptor, payloads)

    def _emit_payload_array(self, name: str, payload: GpuShaderPayload) -> None:
        if payload.words is not None:
            element = "uint32_t"
            values = [f"0x{word:08x}u" for word in payload.words]
            per_line = self._WORDS_PER_LINE
        else:
            text = payload.data if payload.data is not None else payload.text.encode("utf-8") + b"\0"
            element = "unsigned char" if payload.data is not None else "char"
            # A byte past 127 does not fit a signed char; its cast is explicit.
            values = [str(byte) if byte < 128 or payload.data is not None else f"(char){byte}" for byte in text]
            per_line = self._BYTES_PER_LINE
        self._line(f"static const {element} {name}[] = {{")
        self._indent += 1
        for start in range(0, len(values), per_line):
            self._line(", ".join(values[start : start + per_line]) + ",")
        self._indent -= 1
        self._line("};")

    def _emit_gpu_descriptor(
        self,
        module: IRGpuModule,
        entry: IRGpuEntry,
        descriptor: IRGpuDescriptor,
        payloads: tuple[GpuShaderPayload, ...],
    ) -> None:
        name = entry.c_name
        for payload in payloads:
            self._emit_payload_array(f"{name}__{payload.suffix}", payload)
        if payloads:
            self._line(f"static const BtrcGpuShaderPayload {name}__payloads[] = {{")
            self._indent += 1
            for payload in payloads:
                array = f"{name}__{payload.suffix}"
                self._line(
                    f'{{{self._PAYLOAD_FORMATS[payload.format]}, 0u, {array}, sizeof {array}, "{entry.symbol}"}},'
                )
            self._indent -= 1
            self._line("};")
        if entry.resources:
            self._line(f"static const BtrcGpuBindingDescriptor {name}__bindings[] = {{")
            self._indent += 1
            for index, resource in enumerate(entry.resources):
                flags = []
                if resource.element_indexed:
                    flags.append("BTRC_GPU_BINDING_ELEMENT_INDEXED")
                if resource.element is not None and resource.element.kind == IRGpuTypeKind.ATOMIC:
                    flags.append("BTRC_GPU_BINDING_ATOMIC")
                length = descriptor.length_offsets[index]
                sample = resource.sample_type.value if resource.sample_type is not None else ""
                fields = [
                    f'"{descriptor.binding_names[index]}"',
                    f"{resource.slot}u",
                    f"BTRC_GPU_BINDING_{resource.kind.name}",
                    f"BTRC_GPU_ACCESS_{resource.access.name}",
                    " | ".join(flags) or "0u",
                    self._DIMENSIONS.get(resource.dimension, "0u"),
                    self._SAMPLE_TYPES.get(sample, "0u"),
                    f"{resource.format}u",
                    "BTRC_GPU_NO_LENGTH" if length < 0 else f"{length}u",
                    f"{descriptor.element_sizes[index]}u",
                ]
                self._line("{" + ", ".join(fields) + "},")
            self._indent -= 1
            self._line("};")
        attributes = [field for field in entry.inputs if field.role == IRGpuInterfaceRole.ATTRIBUTE]
        if entry.stage == IRGpuStage.VERTEX and attributes:
            self._line(f"static const BtrcGpuVertexAttribute {name}__attributes[] = {{")
            self._indent += 1
            for attribute, source_name in zip(attributes, descriptor.attribute_names, strict=True):
                width = attribute.type.rows if attribute.type.kind == IRGpuTypeKind.VECTOR else 1
                vertex_format = "BTRC_GPU_VERTEX_" + self._VERTEX_SCALARS[attribute.type.scalar.value]
                vertex_format += str(width) if width > 1 else ""
                self._line(
                    f'{{"{source_name}", {attribute.location}u, {vertex_format}, {attribute.offset}u, {attribute.buffer}u}},'
                )
            self._indent -= 1
            self._line("};")
        if entry.vertex_buffers:
            self._line(f"static const BtrcGpuVertexBufferLayout {name}__vertexBuffers[] = {{")
            self._indent += 1
            for buffer in entry.vertex_buffers:
                step = "BTRC_GPU_STEP_INSTANCE" if buffer.per_instance else "BTRC_GPU_STEP_VERTEX"
                self._line(f"{{{buffer.stride}u, {step}}},")
            self._indent -= 1
            self._line("};")
        is_stage = entry.stage in (IRGpuStage.POINTWISE, IRGpuStage.ELEMENT)
        if is_stage:
            from src.compiler.python.backend.gpu_cpu_c_emitter import GpuCpuStageCEmitter

            for cpu_line in GpuCpuStageCEmitter.emit(module, entry):
                self._line(cpu_line)
        compute = entry.stage in (IRGpuStage.COMPUTE, IRGpuStage.POINTWISE, IRGpuStage.ELEMENT)
        workgroup = entry.workgroup_size if compute else (0, 0, 0)
        colors = sum(1 for field in entry.outputs if field.role == IRGpuInterfaceRole.COLOR)
        members = [
            ("abi", "BTRC_GPU_DRIVER_ABI"),
            ("stage", f"BTRC_GPU_STAGE_{entry.stage.name}"),
            ("name", f'"{entry.name}"'),
            ("payloads", f"{name}__payloads" if payloads else "NULL"),
            ("payloadCount", f"{len(payloads)}u"),
            ("requiredFeatures", f"{entry.required_features}u"),
            ("bindings", f"{name}__bindings" if entry.resources else "NULL"),
            ("bindingCount", f"{len(entry.resources)}u"),
            ("uniformSize", f"{descriptor.uniform_size}u"),
            ("dispatchShape", f"BTRC_GPU_DISPATCH_{entry.dispatch_shape.name}" if compute else "0u"),
            ("workgroupSize", "{" + ", ".join(f"{extent}u" for extent in workgroup) + "}"),
            ("attributes", f"{name}__attributes" if attributes else "NULL"),
            ("attributeCount", f"{len(attributes)}u"),
            ("vertexBufferCount", f"{len(entry.vertex_buffers)}u"),
            ("vertexBuffers", f"{name}__vertexBuffers" if entry.vertex_buffers else "NULL"),
            ("interfaceHash", f"0x{entry.interface_hash:x}u" if not compute else "0u"),
            ("colorTargetCount", f"{colors if entry.stage == IRGpuStage.PIXEL else 0}u"),
            ("reserved", "0u"),
        ]
        if is_stage:
            members.extend(
                [
                    ("cpuEval", f"{name}__cpu"),
                    ("elementByteSize", f"{descriptor.element_byte_size}u"),
                ]
            )
        if entry.specializations:
            types = ", ".join("BTRC_GPU_SPECIALIZE_" + slot.type.scalar.value.upper() for slot in entry.specializations)
            self._line(f"static const uint32_t {name}__specializations[] = {{{types}}};")
            members.extend(
                [
                    ("specializationCount", f"{len(entry.specializations)}u"),
                    ("specializationTypes", name + "__specializations"),
                ]
            )
        self._line(f"const BtrcGpuShaderDescriptor {name} = {{")
        self._indent += 1
        for member, value in members:
            self._line(f".{member} = {value},")
        self._indent -= 1
        self._line("};")
        self._line("")

    def _emit_enum_def(self, enum: IREnumDef):
        self._line(f"typedef enum {enum.name} {{" if enum.name is not None else "enum {")
        self._indent += 1
        for index, value in enumerate(enum.values):
            comma = "," if index < len(enum.values) - 1 else ""
            suffix = f" = {self._expr(value.value)}" if value.value is not None else ""
            self._line(f"{value.name}{suffix}{comma}")
        self._indent -= 1
        self._line(f"}} {enum.name};" if enum.name is not None else "};")
        self._line("")

    def _emit_struct_forward(self, declaration: IRStructForward):
        keyword = "union" if declaration.is_union else "struct"
        if self._header_guards:
            self._line(f"#ifndef BTRC_FWD_{declaration.name}")
            self._line(f"#define BTRC_FWD_{declaration.name}")
            self._line(f"typedef {keyword} {declaration.name} {declaration.name};")
            self._line("#endif")
            return
        self._line(f"typedef {keyword} {declaration.name} {declaration.name};")

    def _emit_function_pointer_typedef(
        self,
        declaration: IRFunctionPointerTypedef,
    ):
        parameters = ", ".join(map(str, declaration.param_types)) or "void"
        if self._header_guards:
            self._line(f"#ifndef BTRC_DECL_{declaration.name}")
            self._line(f"#define BTRC_DECL_{declaration.name}")
            self._line(f"typedef {declaration.return_type} (*{declaration.name})({parameters});")
            self._line("#endif")
            return
        self._line(f"typedef {declaration.return_type} (*{declaration.name})({parameters});")

    @staticmethod
    def _parameter_list(declaration: IRFunctionDecl | IRFunctionDef) -> str:
        # An unnamed prototype parameter is an abstract declarator: its type alone.
        return (
            ", ".join(
                " ".join(
                    filter(
                        None,
                        (
                            "register" if parameter.is_register else "",
                            CType.qualify_volatile_object(str(parameter.c_type), parameter.is_volatile),
                            parameter.name,
                        ),
                    )
                )
                for parameter in declaration.params
            )
            or "void"
        )

    def _function_signature(self, declaration: IRFunctionDecl | IRFunctionDef) -> str:
        parameters = self._parameter_list(declaration)
        internal = declaration.is_static and not self._shared_linkage
        storage = 'extern "C" ' if declaration.c_linkage else "static " if internal else ""
        if declaration.name in self._exported:
            storage = "__BTRC_EXPORT "
        return f"{storage}{declaration.return_type} {declaration.name}({parameters})"

    def _emit_function_decl(self, declaration: IRFunctionDecl):
        attributes = f" {declaration.attributes}" if declaration.attributes else ""
        self._line(f"{self._function_signature(declaration)}{attributes};")

    def _emit_typedef(self, typedef: IRTypedefDef):
        target_type = CType.qualify_volatile_object(
            str(typedef.target_type),
            typedef.is_volatile,
        )
        if typedef.array_size is not None:
            self._line(f"typedef {target_type} {typedef.name}[{self._expr(typedef.array_size)}];")
        else:
            self._line(f"typedef {target_type} {typedef.name};")
        self._line("")

    def _emit_tagged_union(self, tagged: IRTaggedUnionDef):
        payload_variants = [variant for variant in tagged.variants if variant.fields]
        for variant in payload_variants:
            data_name = f"{tagged.name}_{variant.name}_Data"
            self._line(f"typedef struct {data_name} {{")
            self._indent += 1
            for field in variant.fields:
                c_type = CType.qualify_volatile_object(
                    str(field.c_type),
                    field.is_volatile,
                )
                self._line(f"{c_type} {field.name};")
            self._indent -= 1
            self._line(f"}} {data_name};")
            self._line("")

        self._line(f"struct {tagged.name} {{")
        self._indent += 1
        self._line(f"{tagged.tag_type} tag;")
        if payload_variants:
            self._line("union {")
            self._indent += 1
            for variant in payload_variants:
                data_name = f"{tagged.name}_{variant.name}_Data"
                self._line(f"{data_name} {variant.name};")
            self._indent -= 1
            self._line("} data;")
        self._indent -= 1
        self._line("};")
        self._line("")

    def _emit_struct(self, struct: IRStructDef):
        guard = self._header_guards and (struct.is_structural or self.is_structural_type_name(struct.name))
        if guard:
            self._line(f"#ifndef BTRC_DECL_{struct.name}")
            self._line(f"#define BTRC_DECL_{struct.name}")
        if struct.pack_alignment is not None:
            self._line(f"#pragma pack(push, {struct.pack_alignment})")
        keyword = "union" if struct.is_union else "struct"
        self._line(f"{keyword} {struct.name} {{")
        self._emit_struct_fields(struct.fields, first_align=struct.struct_alignment)
        self._line("};")
        if struct.pack_alignment is not None:
            self._line("#pragma pack(pop)")
        if guard:
            self._line("#endif")
        self._line("")

    def _emit_struct_fields(self, fields: list[IRStructField], *, first_align: int | None = None):
        self._indent += 1
        for index, field in enumerate(fields):
            align_prefix = f"_Alignas({first_align}) " if index == 0 and first_align is not None else ""
            if field.record_fields is not None:
                # An anonymous member: its untagged record is emitted inline.
                self._line(f"{align_prefix}{field.c_type} {{")
                self._emit_struct_fields(field.record_fields)
                self._line("};")
                continue
            if field.array_size is not None:
                suffix = f"[{self._expr(field.array_size)}]"
            elif field.is_unsized_array:
                suffix = "[]"
            elif field.bit_width is not None:
                suffix = f" : {field.bit_width}"
            else:
                suffix = ""
            c_type = CType.qualify_volatile_object(
                str(field.c_type),
                field.is_volatile,
            )
            declarator = f"{c_type} {field.name}" if field.name else c_type
            self._line(f"{align_prefix}{declarator}{suffix};")
        self._indent -= 1

    # windows.h defines these ordinary names as macros (minwindef.h), so a
    # btrc function, parameter or local named `near` would vanish from the C.
    # A unit whose includes are all C11 and POSIX headers (PORTABLE_HEADERS)
    # never reaches windows.h, so it leaves the block out; a native header or
    # any other system header gets it. Nothing is included after the
    # prologue, so undefining the names there is safe; FAR and NEAR, which
    # MSVC defines as far and near, become empty.
    WINDOWS_NAME_MACROS = (
        "#ifdef _WIN32",
        "#undef near",
        "#undef far",
        "#undef pascal",
        "#undef cdecl",
        "#ifdef FAR",
        "#undef FAR",
        "#define FAR",
        "#endif",
        "#ifdef NEAR",
        "#undef NEAR",
        "#define NEAR",
        "#endif",
        "#endif",
    )

    # The C11 and POSIX headers, plus sys/file.h and sys/ioctl.h. None of them
    # reaches windows.h, with MinGW-w64 or through the windows-posix overlay.
    # The self-hosted emitter keeps the same list.
    PORTABLE_HEADERS = frozenset(
        (
            "assert.h",
            "complex.h",
            "ctype.h",
            "errno.h",
            "fenv.h",
            "float.h",
            "inttypes.h",
            "iso646.h",
            "limits.h",
            "locale.h",
            "math.h",
            "setjmp.h",
            "signal.h",
            "stdalign.h",
            "stdarg.h",
            "stdatomic.h",
            "stdbool.h",
            "stddef.h",
            "stdint.h",
            "stdio.h",
            "stdlib.h",
            "stdnoreturn.h",
            "string.h",
            "tgmath.h",
            "threads.h",
            "time.h",
            "uchar.h",
            "wchar.h",
            "wctype.h",
            "aio.h",
            "arpa/inet.h",
            "cpio.h",
            "dirent.h",
            "dlfcn.h",
            "fcntl.h",
            "fmtmsg.h",
            "fnmatch.h",
            "ftw.h",
            "glob.h",
            "grp.h",
            "iconv.h",
            "langinfo.h",
            "libgen.h",
            "monetary.h",
            "mqueue.h",
            "ndbm.h",
            "net/if.h",
            "netdb.h",
            "netinet/in.h",
            "netinet/tcp.h",
            "nl_types.h",
            "poll.h",
            "pthread.h",
            "pwd.h",
            "regex.h",
            "sched.h",
            "search.h",
            "semaphore.h",
            "spawn.h",
            "strings.h",
            "stropts.h",
            "sys/file.h",
            "sys/ioctl.h",
            "sys/ipc.h",
            "sys/mman.h",
            "sys/msg.h",
            "sys/resource.h",
            "sys/select.h",
            "sys/sem.h",
            "sys/shm.h",
            "sys/socket.h",
            "sys/stat.h",
            "sys/statvfs.h",
            "sys/time.h",
            "sys/times.h",
            "sys/types.h",
            "sys/uio.h",
            "sys/un.h",
            "sys/utsname.h",
            "sys/wait.h",
            "syslog.h",
            "tar.h",
            "termios.h",
            "trace.h",
            "ulimit.h",
            "unistd.h",
            "utime.h",
            "utmpx.h",
            "wordexp.h",
        )
    )

    @classmethod
    def _may_reach_windows_header(cls, module: IRModule) -> bool:
        return any(
            isinstance(declaration, IRInclude)
            and (
                (not declaration.is_system and not cls.is_modular_header_name(declaration.header))
                or (declaration.is_system and declaration.header not in cls.PORTABLE_HEADERS)
            )
            for declaration in module.preprocessor_decls
        )

    @staticmethod
    def _include_text(include: IRInclude) -> str:
        if include.is_system:
            return f"#include <{include.header}>"
        return f'#include "{include.header}"'

    @staticmethod
    def _macro_text(macro: IRMacroDef) -> str:
        parameters = "" if macro.params is None else f"({', '.join(macro.params)})"
        replacement = f" {macro.replacement}" if macro.replacement else ""
        return f"#define {macro.name}{parameters}{replacement}"

    def _preprocessor_text(
        self,
        declaration: IRInclude | IRMacroDef | IRMacroUndef,
    ) -> str:
        if isinstance(declaration, IRInclude):
            if self._include_once and not declaration.is_system:
                return self._include_once_text(declaration)
            return self._include_text(declaration)
        if isinstance(declaration, IRMacroUndef):
            return f"#undef {declaration.name}"
        return self._macro_text(declaration)

    @classmethod
    def _include_once_text(cls, include: IRInclude) -> str:
        """A native include behind a guard named for its header. A unit
        includes each header once, so the guard changes nothing unless a
        precompiled prelude already included the header."""
        guard = "BTRC_INCLUDE_" + hashlib.sha256(include.header.encode("utf-8")).hexdigest()[:16].upper()
        return f"#ifndef {guard}\n#define {guard}\n{cls._include_text(include)}\n#endif"

    def _emit_preprocessor_declarations(self, module: IRModule) -> None:
        for declaration in module.preprocessor_decls:
            self._line(self._preprocessor_text(declaration))
        if self._may_reach_windows_header(module):
            for line in self.WINDOWS_NAME_MACROS:
                self._line(line)
        if module.preprocessor_decls:
            self._line("")
