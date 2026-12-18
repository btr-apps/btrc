"""Typed runtime primitives for compiler-owned runtime providers.

A runtime provider is a ``--bootstrap-runtime`` source under the SDK runtime
root. It may name ``ObjectRef``, ``TypeRef``, ``FieldSlot``, ``NativeBlock``,
``CallbackRef`` and ``ThreadLocal`` and nothing else that holds a raw pointer.
No other source can name them. Each operation lowers to one call of a C name
from ``src/language/intrinsic_effects.toml``. The call carries the
``Receiver.member`` provenance the bootstrap checker certifies. The C bodies
are in :data:`CATALOG_SOURCE`, which the runtime generator publishes as one
hosted helper. Both compilers read the same rows and emit the same C.

The handles map onto the existing ABI with no extra indirection:

* ``ObjectRef`` is the object address, a ``void*`` that starts with the
  ``__btrc_arc_header`` every managed object carries. Its atomic views name
  header fields in place.
* ``TypeRef`` is the ``const __btrc_arc_type*`` descriptor the compiler emits
  for each class, with the seven ``BtrcArcType`` fields of ArcMetadata.btrc.
* ``FieldSlot`` is the storage address and typed accessor pair that a class
  visitor passes for one managed field.
* ``NativeBlock`` is the start of a zeroed, aligned byte block. Its size and
  alignment live in a header just before the data.
* ``CallbackRef<R, A...>`` is a C function pointer. It is ``CFunction`` with
  the raw-pointer argument types removed: its arguments and result must be
  safe values, so a call through it can't move an untyped address.
* ``ThreadLocal<T>`` is file-scope ``_Thread_local`` storage of a scalar.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from src.compiler.python.syntax.ast.generated import TypeExpr

# Bootstrap: these names are the ABI between compiled providers and the
# hosted runtime. The generator publishes CATALOG_SOURCE under this name.
CATALOG_HELPER = "__btrc_runtime_primitives"
CATALOG_DEPENDENCIES = ("__btrc_arc_callback_types",)
CATALOG_HEADERS = ("stdatomic.h", "stdbool.h", "stddef.h", "stdint.h", "stdlib.h", "string.h")

HANDLE_TYPES = frozenset({"ObjectRef", "TypeRef", "FieldSlot", "NativeBlock"})
GENERIC_TYPES = frozenset({"CallbackRef", "ThreadLocal"})
TYPES = HANDLE_TYPES | GENERIC_TYPES

# One C word per handle. ABI: these are the exact spellings the runtime's
# native callers already pass, so a provider signature needs no adapter.
C_SPELLINGS = {
    "ObjectRef": "void*",
    "TypeRef": "const __btrc_arc_type*",
    "FieldSlot": "__btrc_rt_field_slot",
    "NativeBlock": "uint8_t*",
}

PRIVILEGE = "Runtime primitive '{name}' is reserved for compiler runtime providers"
CALLBACK_SPELLING = "Runtime providers spell C callbacks as CallbackRef<R, ...>"
CALLBACK_RAW = "CallbackRef arguments and results cannot be raw pointers"
THREAD_LOCAL_PLACEMENT = "ThreadLocal<T> is only valid as the type of a file-scope variable"
THREAD_LOCAL_PAYLOAD = "ThreadLocal<T> payload must be a scalar, enum or runtime handle"
REDECLARED = "Cannot redeclare runtime primitive '{name}'"
VIEW_GENERIC = "NativeBlock.view<T>() requires exactly one record type argument"


@dataclass(frozen=True, slots=True)
class PrimitiveMember:
    """One typed operation. Spellings use T for a view and P for a payload."""

    receiver: str
    name: str
    parameters: tuple[str, ...]
    result: str
    # The C form takes the receiver's address so it can replace the handle.
    address: bool = False
    static: bool = False

    @property
    def provenance(self) -> str:
        return f"{self.receiver}.{self.name}"


MEMBERS = (
    # The header type pointer, or null before a constructor installs one.
    PrimitiveMember("ObjectRef", "typeRef", (), "TypeRef?"),
    # Hashing and ordering only. It never reconstructs a reference.
    PrimitiveMember("ObjectRef", "identity", (), "uintptr_t"),
    # Header atomics in place: rc, edge_rc and state.
    PrimitiveMember("ObjectRef", "strong", (), "Atomic<int>"),
    PrimitiveMember("ObjectRef", "edges", (), "Atomic<int>"),
    PrimitiveMember("ObjectRef", "flags", (), "Atomic<int>"),
    PrimitiveMember("TypeRef", "isLeaf", (), "bool"),
    PrimitiveMember("TypeRef", "traces", (), "bool"),
    PrimitiveMember("TypeRef", "destroys", (), "bool"),
    PrimitiveMember("TypeRef", "destroy", ("ObjectRef",), "void"),
    PrimitiveMember("TypeRef", "hooks", (), "bool"),
    PrimitiveMember("TypeRef", "hook", ("ObjectRef",), "void"),
    PrimitiveMember("TypeRef", "interfaceCount", (), "size_t"),
    PrimitiveMember("TypeRef", "identity", (), "uintptr_t"),
    PrimitiveMember("FieldSlot", "load", (), "ObjectRef?"),
    PrimitiveMember("FieldSlot", "exchange", ("ObjectRef?", "ObjectRef?"), "ObjectRef?"),
    PrimitiveMember("FieldSlot", "identity", (), "uintptr_t"),
    PrimitiveMember("FieldSlot", "offset", ("ObjectRef",), "size_t"),
    PrimitiveMember("NativeBlock", "allocate", ("size_t", "size_t"), "NativeBlock?", static=True),
    PrimitiveMember("NativeBlock", "size", (), "size_t"),
    PrimitiveMember("NativeBlock", "bytes", (), "Span<uint8_t>"),
    PrimitiveMember("NativeBlock", "resize", ("size_t",), "bool", address=True),
    PrimitiveMember("NativeBlock", "release", (), "void", address=True),
    PrimitiveMember("NativeBlock", "view", (), "T"),
    PrimitiveMember("ThreadLocal", "get", (), "P"),
    PrimitiveMember("ThreadLocal", "set", ("P",), "void"),
)
_MEMBER_INDEX = {(member.receiver, member.name): member for member in MEMBERS}


def runtime_root(stdlib_root: str | None) -> str | None:
    """The SDK runtime tree beside the compiler's own standard library."""
    if not stdlib_root:
        stdlib_root = os.path.join(os.path.dirname(__file__), "..", "..", "..", "stdlib")
    return os.path.join(os.path.dirname(os.path.realpath(stdlib_root)), "runtime")


def runtime_provider_file(source: str | None, stdlib_root: str | None) -> bool:
    """Whether a bootstrap source is a provider the compiler itself owns.

    The resolved file must be inside the resolved runtime root and the spelled
    file inside either spelling of it, so a link into the tree or out of it
    never gains the privilege. A path, flag or manifest cannot widen the root.
    """
    root = runtime_root(stdlib_root)
    if not source or not root or (source.startswith("<") and source.endswith(">")):
        return False
    try:
        canonical_root = Path(root).resolve()
        lexical = Path(os.path.abspath(source))
        if not Path(source).resolve().is_relative_to(canonical_root):
            return False
        return lexical.is_relative_to(Path(os.path.abspath(root))) or lexical.is_relative_to(canonical_root)
    except (OSError, ValueError, RuntimeError):
        return False


def user_declared(name: str, tables) -> bool:
    """A program type with this name keeps its own meaning everywhere."""
    return any(
        name in getattr(tables, table, ())
        for table in ("class_table", "struct_table", "typedef_table", "enum_table", "rich_enum_table", "interface_table")
    )


def static_allocation(callee, tables, is_local) -> bool:
    """``NativeBlock.allocate(...)`` with the primitive, not a program name, as receiver."""
    obj = getattr(callee, "obj", None)
    return (
        getattr(callee, "field", None) == "allocate"
        and type(obj).__name__ == "Identifier"
        and obj.name == "NativeBlock"
        and not is_local(obj.name)
        and not user_declared(obj.name, tables)
    )


def member(receiver: str, name: str) -> PrimitiveMember | None:
    return _MEMBER_INDEX.get((receiver, name))


def receiver_base(type_expr: TypeExpr | None) -> str | None:
    """The primitive a receiver value names, or None for every other value."""
    if type_expr is None or type_expr.is_array or type_expr.base not in TYPES or type_expr.base == "CallbackRef":
        return None
    if type_expr.pointer_depth != int(type_expr.is_nullable):
        return None
    if type_expr.base == "ThreadLocal" and len(type_expr.generic_args) != 1:
        return None
    return type_expr.base


def spelled(spelling: str, receiver: TypeExpr | None = None, view: TypeExpr | None = None) -> TypeExpr:
    """Build the semantic type of one table spelling."""
    if spelling == "T":
        if view is None:
            raise ValueError("view type is required")
        return view
    if spelling == "P":
        if receiver is None or not receiver.generic_args:
            raise ValueError("payload type is required")
        return receiver.generic_args[0]
    nullable = spelling.endswith("?")
    base = spelling.removesuffix("?")
    arguments: list[TypeExpr] = []
    if "<" in base:
        base, argument = base[:-1].split("<", 1)
        arguments = [TypeExpr(base=argument)]
    return TypeExpr(base=base, generic_args=arguments, pointer_depth=int(nullable), is_nullable=nullable)


def parameter_types(found: PrimitiveMember, receiver: TypeExpr | None) -> list[TypeExpr]:
    return [spelled(parameter, receiver) for parameter in found.parameters]


def result_type(found: PrimitiveMember, receiver: TypeExpr | None, view: TypeExpr | None = None) -> TypeExpr:
    return spelled(found.result, receiver, view)


def c_spelling(type_expr: TypeExpr, render) -> str | None:
    """The C type of a primitive. ``T?`` collapses into the same handle word."""
    if type_expr.base in C_SPELLINGS and not type_expr.generic_args:
        return C_SPELLINGS[type_expr.base]
    if type_expr.base == "ThreadLocal" and len(type_expr.generic_args) == 1:
        return "_Thread_local " + render(type_expr.generic_args[0])
    return None


def lower_call(catalog, found: PrimitiveMember, receiver, arguments, *, view_c_type: str = "", span_c_type: str = ""):
    """Lower one validated primitive operation to its certified C form."""
    from src.compiler.python.ir.lowering.types import CodegenError
    from src.compiler.python.ir.nodes import IRCall, IRLiteral, IRUnaryOp

    definition = catalog.intrinsic_definition(found.receiver, found.name)
    if definition is None or definition.c_callee is None:
        raise CodegenError(f"unsupported runtime primitive '{found.provenance}'")
    operands = []
    if found.name == "view":
        operands.append(IRLiteral(text=view_c_type))
    elif found.name == "bytes":
        operands.append(IRLiteral(text=span_c_type))
    if not found.static:
        operands.append(IRUnaryOp(op="&", operand=receiver) if found.address else receiver)
    operands.extend(arguments)
    return IRCall(callee=definition.c_callee, args=operands, realtime_provenance=definition.provenance)


# The hosted C bodies. Macros stay where the result must be an lvalue (the
# atomic views and the record view). Every other operation evaluates each
# operand once. ABI: the field names are those of __btrc_arc_header and
# BtrcArcType, so a layout change breaks this helper at C compile time.
CATALOG_SOURCE = """\
/* Typed runtime primitives lowered by both compilers. See
 * src/compiler/python/runtime/primitives.py for the rules. */
typedef struct {
    volatile void* storage;
    __btrc_arc_slot_access_fn access;
} __btrc_rt_field_slot;
typedef struct {
    size_t bytes;
    size_t align;
    void* base;
} __btrc_rt_block_header;
#define __btrc_rt_object_header(object) ((__btrc_arc_header*)(void*)(object))
#define __btrc_rt_object_strong(object) (*(_Atomic(int)*)&__btrc_rt_object_header(object)->rc)
#define __btrc_rt_object_edges(object) (*(_Atomic(int)*)&__btrc_rt_object_header(object)->edge_rc)
#define __btrc_rt_object_flags(object) (*(_Atomic(int)*)&__btrc_rt_object_header(object)->state)
static inline const __btrc_arc_type* __btrc_rt_object_type(void* object) {
    return __btrc_rt_object_header(object)->type;
}
static inline uintptr_t __btrc_rt_object_identity(void* object) {
    return (uintptr_t)object;
}
static inline bool __btrc_rt_type_is_leaf(const __btrc_arc_type* type) {
    return type->destroy != NULL && type->visit == NULL;
}
static inline bool __btrc_rt_type_traces(const __btrc_arc_type* type) {
    return type->visit != NULL;
}
static inline bool __btrc_rt_type_destroys(const __btrc_arc_type* type) {
    return type->destroy != NULL;
}
static inline void __btrc_rt_type_destroy(const __btrc_arc_type* type, void* object) {
    if (type->destroy != NULL) type->destroy(object);
}
static inline bool __btrc_rt_type_hooks(const __btrc_arc_type* type) {
    return type->hook != NULL;
}
static inline void __btrc_rt_type_hook(const __btrc_arc_type* type, void* object) {
    if (type->hook != NULL) type->hook(object);
}
static inline size_t __btrc_rt_type_interface_count(const __btrc_arc_type* type) {
    return type->interface_count;
}
static inline uintptr_t __btrc_rt_type_identity(const __btrc_arc_type* type) {
    return (uintptr_t)(const void*)type;
}
static inline void* __btrc_rt_slot_load(__btrc_rt_field_slot slot) {
    return slot.access(slot.storage, NULL, NULL, 0);
}
static inline void* __btrc_rt_slot_exchange(__btrc_rt_field_slot slot, void* expected, void* replacement) {
    return slot.access(slot.storage, expected, replacement, 1);
}
static inline uintptr_t __btrc_rt_slot_identity(__btrc_rt_field_slot slot) {
    return (uintptr_t)(const volatile void*)slot.storage;
}
static inline size_t __btrc_rt_slot_offset(__btrc_rt_field_slot slot, void* owner) {
    return (size_t)((uintptr_t)(const volatile void*)slot.storage - (uintptr_t)owner);
}
static inline __btrc_rt_block_header* __btrc_rt_block_header_of(const uint8_t* block) {
    return (__btrc_rt_block_header*)(uintptr_t)(block - sizeof(__btrc_rt_block_header));
}
/* A zeroed block whose data starts at a power-of-two alignment. */
static inline uint8_t* __btrc_rt_block_allocate(size_t bytes, size_t align) {
    if (align == 0 || (align & (align - 1)) != 0) return NULL;
    if (align < _Alignof(__btrc_rt_block_header)) align = _Alignof(__btrc_rt_block_header);
    size_t prefix = sizeof(__btrc_rt_block_header) + align - 1;
    if (bytes > SIZE_MAX - prefix) return NULL;
    unsigned char* base = calloc(1, prefix + (bytes ? bytes : 1));
    if (base == NULL) return NULL;
    uintptr_t first = (uintptr_t)(base + sizeof(__btrc_rt_block_header));
    uint8_t* data = base + (((first + (align - 1)) & ~(uintptr_t)(align - 1)) - (uintptr_t)base);
    __btrc_rt_block_header* header = __btrc_rt_block_header_of(data);
    header->bytes = bytes;
    header->align = align;
    header->base = base;
    return data;
}
static inline size_t __btrc_rt_block_size(const uint8_t* block) {
    return __btrc_rt_block_header_of(block)->bytes;
}
/* A failed resize leaves the original block and its contents in place. */
static inline bool __btrc_rt_block_resize(uint8_t** slot, size_t bytes) {
    __btrc_rt_block_header previous = *__btrc_rt_block_header_of(*slot);
    uint8_t* fresh = __btrc_rt_block_allocate(bytes, previous.align);
    if (fresh == NULL) return false;
    memcpy(fresh, *slot, previous.bytes < bytes ? previous.bytes : bytes);
    free(previous.base);
    *slot = fresh;
    return true;
}
static inline void __btrc_rt_block_release(uint8_t** slot) {
    if (*slot == NULL) return;
    free(__btrc_rt_block_header_of(*slot)->base);
    *slot = NULL;
}
/* A record view must fit the block and its alignment. */
static inline void* __btrc_rt_block_checked(uint8_t* block, size_t size, size_t align) {
    const __btrc_rt_block_header* header = __btrc_rt_block_header_of(block);
    if (size > header->bytes || align > header->align || ((uintptr_t)block & (uintptr_t)(align - 1)) != 0) abort();
    return block;
}
#define __btrc_rt_block_view(type, block) (*(type*)__btrc_rt_block_checked((block), sizeof(type), _Alignof(type)))
#define __btrc_rt_block_bytes(span, block) ((span){.data = (block), .length = __btrc_rt_block_size(block)})
#define __btrc_rt_tls_get(storage) (storage)
#define __btrc_rt_tls_set(storage, value) ((void)((storage) = (value)))"""


__all__ = [
    "CALLBACK_RAW",
    "CALLBACK_SPELLING",
    "CATALOG_DEPENDENCIES",
    "CATALOG_HEADERS",
    "CATALOG_HELPER",
    "CATALOG_SOURCE",
    "C_SPELLINGS",
    "GENERIC_TYPES",
    "HANDLE_TYPES",
    "MEMBERS",
    "PRIVILEGE",
    "PrimitiveMember",
    "REDECLARED",
    "THREAD_LOCAL_PAYLOAD",
    "THREAD_LOCAL_PLACEMENT",
    "TYPES",
    "VIEW_GENERIC",
    "c_spelling",
    "lower_call",
    "member",
    "parameter_types",
    "receiver_base",
    "result_type",
    "runtime_provider_file",
    "runtime_root",
    "static_allocation",
    "user_declared",
]
