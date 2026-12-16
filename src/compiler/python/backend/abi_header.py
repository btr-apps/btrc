"""Project a checked declaration module into a standalone C11 data ABI.

No target-native layout is inferred from the compiler host. The wire convention
is natural alignment by scalar width. Every scalar, offset and record stride
is checked again by each consumer's C compiler, including atomic storage.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

from ..ir.lowering.types import CodegenError
from ..syntax.ast.generated import FieldDef, Identifier, IntLiteral, StructDecl, TypedefDecl, TypeExpr, VarDeclStmt

_WIDTHS = {
    "char": 1, "int8_t": 1, "uint8_t": 1,
    "int16_t": 2, "uint16_t": 2,
    "int32_t": 4, "uint32_t": 4, "float": 4,
    "int64_t": 8, "uint64_t": 8, "double": 8,
}
_RESERVED = frozenset(
    "auto break case char const continue default do double else enum extern float for goto if inline int long "
    "register restrict return short signed sizeof static struct switch typedef union unsigned void volatile while "
    "size_t ptrdiff_t max_align_t wchar_t offsetof NULL".split()
)
_MAX_SIZE = 2147483647
_CONTRACT = "--emit-abi-header requires fixed-layout structs, scalar typedefs and literal int or uint constants"


@dataclass(frozen=True)
class _Layout:
    name: str
    size: int
    alignment: int


def _aligned(size: int, alignment: int) -> int:
    return (size + alignment - 1) // alignment * alignment


def _plain(t: TypeExpr, *, constant: bool = False, field: bool = False) -> bool:
    return (
        t.is_const == constant and (field or not t.is_array) and not t.pointer_depth
        and not t.array_pointer_depth and not t.is_nullable and not t.is_volatile and not t.is_static
        and not t.is_extern and not t.is_register and not t.is_auto and not t.generic_args
        and not t.elements and t.generic_value is None
    )


def _identifier(name: str) -> bool:
    return re.fullmatch("[a-zA-Z][a-zA-Z0-9_]*", name) is not None and name not in _RESERVED


class AbiHeader:
    """One checked declaration sequence. Projection options never alter source types."""

    def __init__(self) -> None:
        self._types = {name: _Layout(name, width, width) for name, width in _WIDTHS.items()}
        self._names: dict[str, str] = {}
        self._constants: dict[str, int] = {}
        self._rows: list[str] = []

    def _projections(self, aliases: tuple[str, ...]) -> None:
        mapped = set()
        for rule in aliases:
            source, _, target = rule.partition("=")
            prefix = source.endswith("*") and target.endswith("*")
            if prefix:
                source, target = source[:-1], target[:-1]
            if not _identifier(source) or not _identifier(target):
                raise CodegenError(f"invalid --abi-alias '{rule}'")
            matches = [key for key in self._names if (key.startswith(source) if prefix else key == source)]
            if not matches or mapped.intersection(matches):
                raise CodegenError(f"unmatched or overlapping --abi-alias '{rule}'")
            for key in matches:
                self._names[key] = target + key[len(source):]
            mapped.update(matches)
        claimed = set(_WIDTHS)
        for name in self._names.values():
            if not _identifier(name) or name in claimed:
                raise CodegenError(f"invalid or duplicate ABI name '{name}'")
            claimed.add(name)

    def _constant(self, decl: VarDeclStmt) -> None:
        typ, init = decl.type, decl.initializer
        if typ is None or not _plain(typ, constant=True) or decl.is_state or decl.is_weak:
            raise CodegenError(_CONTRACT)
        unsigned = typ.base in ("unsigned", "unsigned int", "uint")
        if (not unsigned and typ.base != "int") or not isinstance(init, IntLiteral):
            raise CodegenError(_CONTRACT)
        if not 0 <= init.value <= (4294967295 if unsigned else _MAX_SIZE):
            raise CodegenError(f"ABI constant '{decl.name}' is out of range")
        self._constants[decl.name] = init.value
        suffix = "u" if unsigned else ""
        self._rows.append(f"#define {self._names[decl.name]} {init.value}{suffix}\n")

    def _typedef(self, decl: TypedefDecl, atomic: bool) -> None:
        typ = decl.original
        if not _plain(typ) or typ.base not in _WIDTHS:
            raise CodegenError(_CONTRACT)
        base, name = typ.base, self._names[decl.alias]
        size = _WIDTHS[base]
        if atomic:
            if base not in ("uint32_t", "uint64_t"):
                raise CodegenError(f"--abi-atomic requires a uint32_t or uint64_t typedef, got '{decl.alias}'")
            self._rows.append(f"typedef _Atomic({base}) {name};\n")
            self._rows.append(
                f"_Static_assert(_Generic(({base})0, unsigned int: ATOMIC_INT_LOCK_FREE, "
                "unsigned long: ATOMIC_LONG_LOCK_FREE, unsigned long long: ATOMIC_LLONG_LOCK_FREE, "
                f'default: 0) == 2, "{name} must be lock-free");\n'
            )
        else:
            self._rows.append(f"typedef {base} {name};\n")
        self._types[decl.alias] = _Layout(name, size, size)
        self._assert_layout(self._types[decl.alias])

    def _assert_layout(self, layout: _Layout) -> None:
        self._rows.append(
            f"_Static_assert(sizeof({layout.name}) == {layout.size} && "
            f'_Alignof({layout.name}) == {layout.alignment}, "{layout.name} layout");\n'
        )

    def _extent(self, typ: TypeExpr, field: str) -> tuple[int, str]:
        if not typ.is_array:
            return 1, ""
        bound = typ.array_size
        if isinstance(bound, IntLiteral) and 0 < bound.value <= _MAX_SIZE:
            return bound.value, f"[{bound.value}]"
        if isinstance(bound, Identifier) and 0 < self._constants.get(bound.name, 0) <= _MAX_SIZE:
            return self._constants[bound.name], f"[{self._names[bound.name]}]"
        raise CodegenError(f"ABI field '{field}' needs a positive literal or earlier constant array bound")

    def _record(self, decl: StructDecl) -> None:
        if decl.is_forward or decl.is_union or decl.decorators or not decl.fields:
            raise CodegenError(_CONTRACT)
        name = self._names[decl.name]
        self._rows.append(f"\ntypedef struct {name} {{\n")
        assertions = []
        size, alignment = 0, 1
        for field in decl.fields:
            if not isinstance(field, FieldDef) or field.is_flat or field.is_position or field.value is not None:
                raise CodegenError(_CONTRACT)
            key = f"{decl.name}.{field.name}"
            typ = field.type
            layout = self._types.get(typ.base)
            if layout is None or not _plain(typ, field=True):
                raise CodegenError(f"ABI field '{key}' needs a fixed-width scalar or earlier record")
            if not _identifier(field.name) or field.name in self._names.values():
                raise CodegenError(f"invalid or conflicting ABI field '{key}'")
            count, suffix = self._extent(typ, key)
            alignment = max(alignment, layout.alignment)
            offset = _aligned(size, layout.alignment)
            size = offset + layout.size * count
            if _aligned(size, alignment) > _MAX_SIZE:
                raise CodegenError(f"ABI record '{decl.name}' exceeds the portable layout limit")
            self._rows.append(f"\t{layout.name} {field.name}{suffix};\n")
            assertions.append(
                f'_Static_assert(offsetof({name}, {field.name}) == {offset}, "{name}.{field.name} offset");\n'
            )
        self._rows.append(f"}} {name};\n")
        record = _Layout(name, _aligned(size, alignment), alignment)
        self._types["struct " + decl.name] = record
        self._assert_layout(record)
        self._rows.extend(assertions)

    def emit(self, declarations: list, atomics: tuple[str, ...], aliases: tuple[str, ...]) -> str:
        if not declarations:
            raise CodegenError(_CONTRACT)
        typedefs = set()
        for decl in declarations:
            if isinstance(decl, TypedefDecl):
                key = decl.alias
                typedefs.add(key)
            elif isinstance(decl, (VarDeclStmt, StructDecl)):
                key = decl.name
            else:
                raise CodegenError(_CONTRACT)
            if key in self._names:
                raise CodegenError(f"invalid or duplicate ABI name '{key}'")
            self._names[key] = key
        self._projections(aliases)
        for key in atomics:
            if key not in typedefs:
                raise CodegenError(f"unknown or duplicate --abi-atomic typedef '{key}'")
            typedefs.remove(key)
        self._rows.append("#include <limits.h>\n#include <stddef.h>\n#include <stdint.h>\n")
        if atomics:
            self._rows.append("#include <stdatomic.h>\n")
        self._rows.append(
            '\n_Static_assert(CHAR_BIT == 8 && sizeof(int) == 4 && sizeof(float) == 4 && sizeof(double) == 8, '
            '"ABI scalar widths");\n'
        )
        for decl in declarations:
            if isinstance(decl, TypedefDecl):
                self._typedef(decl, decl.alias in atomics)
            elif isinstance(decl, VarDeclStmt):
                self._constant(decl)
            else:
                self._record(decl)
        body = "".join(self._rows)
        guard = "BTRC_ABI_" + hashlib.sha256(body.encode("ascii")).hexdigest()
        return f"#ifndef {guard}\n#define {guard}\n\n{body}\n#endif\n"
