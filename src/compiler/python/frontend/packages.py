"""Reproducible, invocation-scoped package resolution for btrc.

A package is a directory containing a ``btrc.toml`` manifest and modules under
``src/`` (or at its root). Dependencies are declared by path or Git and pinned
in ``btrc.lock``. Resolving a source file returns an immutable
``ResolvedPackages`` value; no package selection is installed in process or
task-global state.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import tomllib
from collections import deque
from collections.abc import Iterable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, replace
from types import MappingProxyType

from ..abi.generated import HOSTED_FUNCTION_ROWS, TARGET_ENVIRONMENTS, TARGET_ROWS, GeneratedTargetRow
from ..abi.hosted import TargetRepository, TargetSelectionError
from .protected import protected_source


class IncludeResolutionError(Exception):
    """Include/import resolution failed before lexing."""


class LockfileError(ValueError):
    """A present lockfile is corrupt or violates its declared schema."""


class LockfileVersionError(LockfileError):
    """A lockfile was written by an unsupported schema version."""


LOCK_SCHEMA = 2
PACKAGE_GRAPH_LOCK_SCHEMA = 3
PACKAGE_MANIFEST_VERSION = 1
NATIVE_LINK_PLAN_SCHEMA = 5

_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_UNIT_NAME = re.compile(r"^unit-[A-Za-z0-9][A-Za-z0-9_-]*$")
_MODULE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$")
_NATIVE_NAME = re.compile(r"^[A-Za-z0-9_.+-]+$")
_NATIVE_SYMBOL = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:::[A-Za-z_][A-Za-z0-9_]*)*$")
_OBJECTIVE_C_SYMBOL = re.compile(
    r"^[+-]\[[A-Za-z_][A-Za-z0-9_]* (?:[A-Za-z_][A-Za-z0-9_]*|(?:[A-Za-z_][A-Za-z0-9_]*:)+)\]$"
)
# A Java binding selects a class by its dotted binary name, a method or
# constructor by its JNI descriptor, and a field by its type descriptor, so an
# overload is never guessed (native-interop-ownership.md section 2.3).
_JAVA_CLASS = r"[A-Za-z_$][A-Za-z0-9_$]*(?:\.[A-Za-z_$][A-Za-z0-9_$]*)*"
_JAVA_FIELD_DESCRIPTOR = r"\[*(?:[ZBCSIJFD]|L[A-Za-z_$][A-Za-z0-9_$]*(?:/[A-Za-z_$][A-Za-z0-9_$]*)*;)"
_JAVA_SYMBOL = re.compile(
    rf"^{_JAVA_CLASS}"
    rf"(?:\.<init>\((?:{_JAVA_FIELD_DESCRIPTOR})*\)V"
    rf"|\.[A-Za-z_$][A-Za-z0-9_$]*\((?:{_JAVA_FIELD_DESCRIPTOR})*\)(?:V|{_JAVA_FIELD_DESCRIPTOR})"
    rf"|\.[A-Za-z_$][A-Za-z0-9_$]*:{_JAVA_FIELD_DESCRIPTOR})?$"
)
_JAVA_BINDING_FIELDS = frozenset({"module", "language", "symbols", "os", "arch", "env", "natives", "classes"})
# A Java natives registration names each method relative to its class, by
# name and JNI descriptor; a constructor is never native.
_JAVA_NATIVE_METHOD = re.compile(
    rf"^[A-Za-z_$][A-Za-z0-9_$]*\((?:{_JAVA_FIELD_DESCRIPTOR})*\)(?:V|{_JAVA_FIELD_DESCRIPTOR})$"
)
_JAVA_NATIVES_FIELDS = frozenset({"name", "interface", "methods", "executor", "failure", "cancellation"})
# A natives registration may also name array parameters ("<method>.argument<N>")
# whose borrowed span is writable.
_JAVA_NATIVES_OPTIONAL_FIELDS = frozenset({"writable-arrays"})
_JAVA_ARGUMENT_INDEX = re.compile(r"^(?:0|[1-9][0-9]*)$")
# Per-class options of a Java binding: the `main` executor, and a generated
# JavaWeak resource for the class.
_JAVA_CLASS_FIELDS = frozenset({"executor", "weak"})
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_GIT_COMMIT = re.compile(r"^[0-9a-f]{40}$")
# Manifest os/arch/env predicates range over every targets.toml row
# (platform-target-contract.md §5).
_PREDICATE_OPERATING_SYSTEMS = frozenset(row.operating_system for row in TARGET_ROWS)
_PREDICATE_ARCHITECTURES = frozenset(row.architecture for row in TARGET_ROWS)
_PREDICATE_ENVIRONMENTS = frozenset(TARGET_ENVIRONMENTS)
_SOURCE_STANDARDS = MappingProxyType(
    {
        "c": frozenset({"c11"}),
        "c++": frozenset({"c++17", "c++20"}),
        "objective-c": frozenset({"c11"}),
        "objective-c++": frozenset({"c++17", "c++20"}),
    }
)
# Native sources may also be Windows resource scripts, which the builder
# compiles itself (src/runtime/link_plan/windows_resources.py). No binding,
# generated unit or toolkit module is written in rc.
_NATIVE_SOURCE_STANDARDS = MappingProxyType({**_SOURCE_STANDARDS, "rc": frozenset({"win32"})})


class PackageFileStore:
    """Own bounded metadata reads and atomic package-state publication."""

    def open_regular_binary(self, path: str, *, follow_symlinks: bool = False):
        flags = (
            os.O_RDONLY
            | getattr(os, "O_BINARY", 0)
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_NOINHERIT", 0)
            | getattr(os, "O_NONBLOCK", 0)
        )
        if not follow_symlinks:
            flags |= getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(path, flags)
        try:
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                os.close(descriptor)
                descriptor = -1
                return None
            file = os.fdopen(descriptor, "rb")
            descriptor = -1
            return file
        finally:
            if descriptor >= 0:
                with suppress(OSError):
                    os.close(descriptor)

    def read_json(self, path: str):
        """Read one regular JSON file, letting the OS bound what fits."""

        try:
            file = self.open_regular_binary(path)
            if file is None:
                return None
            with file:
                encoded = file.read()
            return json.loads(encoded.decode("utf-8"), parse_constant=self._reject_json_constant)
        except OSError, MemoryError, UnicodeError, ValueError, TypeError, RecursionError:
            return None

    def write_json(self, path: str, payload, *, file_mode: int | None = None) -> None:
        encoded = json.dumps(
            payload,
            allow_nan=False,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )
        self.write_text(path, encoded, file_mode=file_mode)

    def write_text(self, path: str, encoded: str, *, file_mode: int | None = None) -> None:
        directory = os.path.dirname(path) or "."
        os.makedirs(directory, exist_ok=True)
        descriptor, temporary_path = tempfile.mkstemp(prefix=".btrc-package-", dir=directory)
        try:
            if file_mode is not None:
                fchmod = getattr(os, "fchmod", None)
                if fchmod is not None:
                    fchmod(descriptor, file_mode)
                else:
                    os.chmod(temporary_path, file_mode)
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as file:
                descriptor = -1
                file.write(encoded)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary_path, path)
            self._sync_parent(path)
        finally:
            if descriptor >= 0:
                with suppress(OSError):
                    os.close(descriptor)
            with suppress(FileNotFoundError):
                os.remove(temporary_path)

    @staticmethod
    def _sync_parent(path: str) -> None:
        directory = os.path.dirname(os.path.abspath(path))
        flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0)
        try:
            descriptor = os.open(directory, flags)
        except OSError:
            return
        try:
            with suppress(OSError):
                os.fsync(descriptor)
        finally:
            with suppress(OSError):
                os.close(descriptor)

    @staticmethod
    def _reject_json_constant(value: str):
        raise ValueError(f"invalid JSON constant: {value}")


@dataclass(frozen=True, order=True)
class PackageTarget:
    """One selected target row, as the frontend's value.

    An omitted environment is the operating system's default, so
    ``PackageTarget("linux", "x86_64")`` is the ``linux-x86_64`` row. Every
    value names a row of ``targets.toml``; parsing and host inference belong
    to ``TargetRepository``.
    """

    operating_system: str
    architecture: str
    environment: str | None = None

    def __post_init__(self) -> None:
        if self.environment is None:
            object.__setattr__(self, "environment", TargetRepository.default_environment(self.operating_system))
        if TargetRepository.row(self.operating_system, self.architecture, self.environment) is None:
            spelled = "-".join(part for part in (self.operating_system, self.architecture, self.environment) if part)
            raise TargetSelectionError(TargetRepository.unsupported_message(spelled))

    @classmethod
    def from_row(cls, row: GeneratedTargetRow) -> PackageTarget:
        return cls(row.operating_system, row.architecture, row.environment)

    @classmethod
    def parse(cls, value: str | None) -> PackageTarget:
        """The target ``value`` names, or the host's when it is ``None``."""

        if value is None:
            row = TargetRepository.host()
            if row is None:
                raise TargetSelectionError(TargetRepository.UNKNOWN_HOST_MESSAGE)
            return cls.from_row(row)
        return cls.from_row(TargetRepository.parse(value))

    @classmethod
    def coerce(cls, value: str | PackageTarget | None) -> PackageTarget:
        """One target from either spelling, inferring the host when unset."""
        return value if isinstance(value, PackageTarget) else cls.parse(value)

    @property
    def row(self) -> GeneratedTargetRow:
        row = TargetRepository.row(self.operating_system, self.architecture, self.environment or "")
        assert row is not None
        return row

    @property
    def label(self) -> str:
        return self.row.label


@dataclass(frozen=True)
class TargetSelector:
    """One manifest os/arch/env predicate over the rows of targets.toml.

    An empty value array matches every value, so the empty selector selects
    every row. Two selectors overlap when some row satisfies both.
    """

    operating_systems: tuple[str, ...] = ()
    architectures: tuple[str, ...] = ()
    environments: tuple[str, ...] = ()

    def selects(self, operating_system: str, architecture: str, environment: str) -> bool:
        return (
            (not self.operating_systems or operating_system in self.operating_systems)
            and (not self.architectures or architecture in self.architectures)
            and (not self.environments or environment in self.environments)
        )

    def selected_for(self, target: PackageTarget) -> bool:
        return self.selects(target.operating_system, target.architecture, target.environment or "")

    def rows(self) -> tuple[GeneratedTargetRow, ...]:
        return tuple(
            row for row in TARGET_ROWS if self.selects(row.operating_system, row.architecture, row.environment)
        )

    def overlaps(self, other: TargetSelector) -> bool:
        return any(other.selects(row.operating_system, row.architecture, row.environment) for row in self.rows())


@dataclass(frozen=True, order=True)
class NativeAuxiliaryExecutable:
    """A leaf executable selected by a retained runtime capability."""

    kind: str
    protocol: int
    requires: tuple[str, ...]

    def retained(self, helpers: Iterable[str]) -> bool:
        return not set(self.requires).isdisjoint(helpers)


@dataclass(frozen=True, order=True)
class NativeToolkit:
    """A shim toolkit module: a shared library built beside the executable and loaded at run time."""

    language: str
    standard: str
    sources: tuple[str, ...]
    pkg_config: tuple[str, ...]
    libraries: tuple[str, ...]


@dataclass(frozen=True, order=True)
class NativeDeclaration:
    """One validated native manifest declaration before target filtering."""

    kind: str
    package: str
    value: str
    detail: str = ""
    language: str = ""
    standard: str = ""
    operating_systems: tuple[str, ...] = ()
    architectures: tuple[str, ...] = ()
    modules: tuple[str, ...] = ()
    environments: tuple[str, ...] = ()
    auxiliary: NativeAuxiliaryExecutable | None = None
    toolkit: NativeToolkit | None = None
    abi_atomics: tuple[str, ...] = ()
    abi_aliases: tuple[str, ...] = ()
    abi_source: str = ""

    @property
    def selector(self) -> TargetSelector:
        return TargetSelector(self.operating_systems, self.architectures, self.environments)

    def selected_for(self, target: PackageTarget) -> bool:
        return self.selector.selected_for(target)

    def same_identity(self, other: NativeDeclaration) -> bool:
        """Whether two declarations repeat a requirement in the same scope."""

        # Independent modules can each request the same framework. The plan
        # lists it once after selecting the modules the program loaded.
        if (
            self.kind == other.kind == "framework"
            and self.value == other.value
            and self.modules
            and other.modules
            and set(self.modules).isdisjoint(other.modules)
        ):
            return False

        return (
            self.kind,
            self.package,
            self.value,
            self.detail,
            self.language,
            self.standard,
            self.operating_systems,
            self.architectures,
            self.environments,
            self.auxiliary,
            self.toolkit,
        ) == (
            other.kind,
            other.package,
            other.value,
            other.detail,
            other.language,
            other.standard,
            other.operating_systems,
            other.architectures,
            other.environments,
            other.auxiliary,
            other.toolkit,
        )


@dataclass(frozen=True)
class ModuleProvider:
    """One target-selected source dependency of an ordinary package module."""

    module: str
    implementation: str
    operating_systems: tuple[str, ...]
    architectures: tuple[str, ...]
    environments: tuple[str, ...] = ()

    @property
    def selector(self) -> TargetSelector:
        return TargetSelector(self.operating_systems, self.architectures, self.environments)

    def selected_for(self, target: PackageTarget) -> bool:
        return self.selector.selected_for(target)

    def overlaps(self, other: ModuleProvider) -> bool:
        return self.module == other.module and self.selector.overlaps(other.selector)


@dataclass(frozen=True)
class NativeCallbackTable:
    """A unique SDK record of callbacks that BTRC implements through one receiver."""

    name: str
    interface: str
    context: str
    context_index: int
    methods: tuple[tuple[str, str], ...]
    label: str = ""
    reopen: str = ""
    release: str = ""
    executor: str = "caller"


@dataclass(frozen=True)
class NativeDispatchTable:
    """An SDK-owned function table that BTRC calls through its object's unique owner.

    `table` is the object field holding the table pointer. `context` names the
    object field passed at `context-index`; empty passes the object itself.
    `release` names the slot final owner cleanup runs once instead of a
    top-level release function.
    """

    table: str
    context_index: int
    methods: tuple[tuple[str, str], ...]
    context: str = ""
    release: str = ""


@dataclass(frozen=True)
class NativeResourceBinding:
    """Missing ownership facts for one header-declared native resource.

    A `com` resource is a COM interface record: AddRef and Release are slots 1
    and 2 of its `lpVtbl` table, `iid` names the selected `IID` global that
    QueryInterface asks for, and `base` names the selected interface its table
    extends (native-interop-ownership.md section 2.4).
    """

    name: str
    ownership: str
    retain: str
    release: str
    release_consumption: str = ""
    cleanup_status: str = ""
    type_query: str = ""
    type_tag: str = ""
    storage: str = ""
    alias: str = ""
    constructor: str = ""
    owner: str = ""
    methods: tuple[str, ...] = ()
    table: NativeCallbackTable | None = None
    dispatch: NativeDispatchTable | None = None
    iid: str = ""
    base: str = ""
    release_executor: str = ""


@dataclass(frozen=True)
class NativeComSinkBinding:
    """A generated COM sink: the `com` resource it implements and the source's Advise and Unadvise.

    `name` is the factory and `interface` the BTRC handler interface; the
    factory takes the source, the handler and a CallbackScope, and returns the
    registration (native-interop-ownership.md section 2.4, M2).
    """

    resource: str
    name: str
    interface: str
    register: str
    unregister: str
    activation_failure: str


@dataclass(frozen=True)
class NativeJavaNativesBinding:
    """A Java class's native methods, bound to a BTRC receiver through RegisterNatives.

    `owner` is the class's BTRC name and `class_name` its dotted binary name;
    `methods` names each native by name and JNI descriptor. `name` is the
    factory, which takes the receiver and a CallbackScope and returns the
    registration, and `interface` the generated receiver interface
    (native-interop-ownership.md section 2.3, "Java -> btrc").
    """

    owner: str
    class_name: str
    name: str
    interface: str
    methods: tuple[str, ...]
    failure: str
    executor: str = "caller"
    # "<method>.argument<N>": array parameters whose borrowed span is writable.
    writable_arrays: tuple[str, ...] = ()


@dataclass(frozen=True)
class NativeJavaClassBinding:
    """Options for one selected Java class, keyed by its BTRC name.

    `executor` is "main" when every call into the class must run on the main
    Looper's thread, or "" for any thread; `weak` generates the class's
    JavaWeak resource, `JavaWeak<owner>` (native-interop-ownership.md 2.3).
    """

    owner: str
    class_name: str
    executor: str = ""
    weak: bool = False


@dataclass(frozen=True)
class NativeInitializerBinding:
    """Initialize one zeroed inline resource, optionally retaining copied bytes."""

    function: str
    resource: str
    parameter: str
    result: str
    success: str
    copied_input: str = ""
    length: str = ""
    status_field: str = ""


@dataclass(frozen=True)
class NativeRealtimeCallbackBinding:
    """A stored SDK callback record with registration-bound native operations."""

    name: str
    record: str
    size: str
    owner: str
    invocation: str
    operations: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class NativeCallbackBinding:
    """Foreign lifetime and context facts for a typed receiver projection."""

    parameter: str
    contexts: tuple[str, ...]
    context_indices: tuple[int, ...]
    interface: str
    lifetime: str
    failure: str
    executor: str
    unregister: str = ""
    activation_failure: str = ""
    methods: tuple[str, ...] = ()
    slot_getter: str = ""
    action_setter: str = ""
    action_getter: str = ""
    owned_arguments: tuple[int, ...] = ()
    field: str = ""
    realtime: NativeRealtimeCallbackBinding | None = None
    scope: str = ""
    # Stored C registrations: the integer statuses that mean success, and the
    # registration arguments the unregister call receives again.
    registration_status: str = ""
    unregister_status: str = ""
    captured_handles: tuple[str, ...] = ()
    # Control actions (UIKit addTarget:action:forControlEvents:): the selector
    # parameter the compiler fills with its own action.
    action_parameter: str = ""
    # Instance-scoped instantiated adapters: the selected method after which
    # the generated object releases its receiver.
    terminal: str = ""
    # Subclass adapters ("<designated initializer>.self"): the SDK class the
    # generated class extends, and the superclass methods it answers.
    superclass: str = ""
    overrides: tuple[str, ...] = ()
    method_names: tuple[tuple[str, str], ...] = ()
    super_admission: tuple[tuple[str, str, str, bool | None, str], ...] = ()
    blocking: str = ""


@dataclass(frozen=True)
class NativeStringViewBinding:
    """Borrowed byte-counted native text copied into an ordinary BTRC string."""

    name: str
    data: str
    length: str
    null_length: str


@dataclass(frozen=True)
class NativeVariadicBinding:
    """One fixed C variadic tail, bound to an SDK opcode constant or to the whole function."""

    parameter: str
    value: str
    arguments: tuple[str, ...]


@dataclass(frozen=True)
class NativeResourceOutputBinding:
    """Named, sized erased RC output projection alongside the raw SDK entry."""

    resource: str
    size_parameter: str
    alias: str


@dataclass(frozen=True)
class NativeRecordPropertyBinding:
    """A selector returning an SDK record with conditionally owned references."""

    alias: str
    result: str
    record: str
    output: str
    size_parameter: str
    selector: str
    owned_flag: str
    present_flags: tuple[str, ...]
    present_values: tuple[str, ...]


@dataclass(frozen=True)
class NativeRecordSnapshotBinding:
    """Owning values copied from checked field paths of an admitted resource."""

    result: str
    owner: str
    name: str
    fields: tuple[tuple[str, str], ...]
    byte_plane: tuple[str, str, str, str, str] = ()
    guard: tuple[str, str] = ()
    strings: tuple[tuple[str, str], ...] = ()
    byte_span: tuple[str, str, str] = ()


@dataclass(frozen=True)
class NativeEnumBinding:
    """Selected C constants grouped under one immutable BTRC namespace class."""

    name: str
    symbols: tuple[str, ...]
    strip_prefix: str = ""
    style: str = "preserve"
    rename: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class NativeMacroWrapperBinding:
    """Thin typed C adapter around a function-like C preprocessor macro."""

    name: str
    macro: str
    params: tuple[str, ...]
    returns: str
    realtime_safe: bool = False


@dataclass(frozen=True)
class NativeVtableBinding:
    """Typed C function-pointer struct vtable projected as checked static operations."""

    name: str
    struct_name: str
    table_field: str = ""
    self_index: int = -1
    methods: tuple[str, ...] = ()
    realtime_safe: tuple[str, ...] = ()
    rename: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class NativeTextOutputBinding:
    """A caller text buffer ("function.buffer:capacity") returned as a string."""

    key: str
    wide: bool
    length: str = "nul"
    grow: bool = False


@dataclass(frozen=True)
class NativeStatusBinding:
    """How one status-returning function reports success and failure."""

    function: str
    success: str
    error: str
    failure: str


@dataclass(frozen=True)
class NativeBinding:
    """A header import owned by one BTRC module, not a handwritten ABI."""

    package: str
    module: str
    header: str
    language: str
    standard: str
    symbols: tuple[str, ...]
    operating_systems: tuple[str, ...] = ()
    architectures: tuple[str, ...] = ()
    read_only_borrows: tuple[str, ...] = ()
    spans: tuple[str, ...] = ()
    realtime_safe: tuple[str, ...] = ()
    owned_records: tuple[str, ...] = ()
    record_inputs: tuple[str, ...] = ()
    object_fields: tuple[tuple[str, str], ...] = ()
    resources: tuple[NativeResourceBinding, ...] = ()
    owned_results: tuple[str, ...] = ()
    borrowed_parameters: tuple[str, ...] = ()
    callbacks: tuple[NativeCallbackBinding, ...] = ()
    main_thread_globals: tuple[str, ...] = ()
    string_views: tuple[NativeStringViewBinding, ...] = ()
    record_outputs: tuple[str, ...] = ()
    owned_output_fields: tuple[str, ...] = ()
    null_output_fields: tuple[str, ...] = ()
    borrowed_results: tuple[tuple[str, str], ...] = ()
    static_globals: tuple[str, ...] = ()
    resource_parameters: tuple[tuple[str, str], ...] = ()
    resource_results: tuple[tuple[str, str], ...] = ()
    owned_outputs: tuple[tuple[str, str], ...] = ()
    variadic_calls: tuple[NativeVariadicBinding, ...] = ()
    output_offsets: tuple[tuple[str, str, str, str], ...] = ()
    copied_results: tuple[tuple[str, str, str, str, tuple[str, ...]], ...] = ()
    owned_output_resources: tuple[tuple[str, NativeResourceOutputBinding], ...] = ()
    record_snapshots: tuple[NativeRecordSnapshotBinding, ...] = ()
    record_properties: tuple[NativeRecordPropertyBinding, ...] = ()
    initializers: tuple[NativeInitializerBinding, ...] = ()
    copied_inputs: tuple[tuple[str, str, str], ...] = ()
    environments: tuple[str, ...] = ()
    # Raw record-pointer handles (typedef, release) that one selected lifetime
    # operation releases directly, beside managed resources sharing that name.
    unmanaged_handles: tuple[tuple[str, str], ...] = ()
    # Dispatched COM methods ("<R>.<method>") whose failing HRESULT throws, and
    # owned outputs whose result class carries an HRESULT status.
    status_results: tuple[tuple[str, str], ...] = ()
    owned_output_statuses: tuple[tuple[str, str], ...] = ()
    # Dispatched COM [out] strings ("<R>.<method>.<parameter>") copied into BTRC
    # strings, with the allocator's free function, and generated COM sinks.
    copied_outputs: tuple[tuple[str, str], ...] = ()
    com_sinks: tuple[NativeComSinkBinding, ...] = ()
    # Java natives registrations, by their class's BTRC name.
    java_natives: tuple[NativeJavaNativesBinding, ...] = ()
    # Per-class options of a Java binding (executor, weak), by BTRC name.
    java_classes: tuple[NativeJavaClassBinding, ...] = ()
    # Objective-C NSError** parameters ("<method>.<parameter>") whose non-nil
    # error throws after the call (F1).
    error_outputs: tuple[str, ...] = ()
    strip_prefix: str = ""
    rename: tuple[tuple[str, str], ...] = ()
    enums: tuple[NativeEnumBinding, ...] = ()
    macro_wrappers: tuple[NativeMacroWrapperBinding, ...] = ()
    vtables: tuple[NativeVtableBinding, ...] = ()
    sdk_projection: str = ""
    # Safe C projections ("Safe C projections" in package-manifest.md).
    # span-parameters and byte-span-parameters share the spans mapping above
    # and record which of the two keys named each "function.pointer".
    span_kinds: tuple[tuple[str, str], ...] = ()
    output_parameters: tuple[str, ...] = ()
    text_parameters: tuple[str, ...] = ()
    wide_text_parameters: tuple[str, ...] = ()
    text_outputs: tuple[NativeTextOutputBinding, ...] = ()
    statuses: tuple[NativeStatusBinding, ...] = ()

    @staticmethod
    def cache_root(environment: Mapping[str, str]) -> str:
        """Share immutable SDK inputs and validated header sessions with the module store."""
        return (
            environment.get("BTRC_MODULE_CACHE_DIR")
            or environment.get("BTRC_CACHE_DIR")
            or os.path.join(environment.get("HOME", ""), ".cache", "btrc")
        )

    def prepare_header(self) -> None:
        """Only selected bindings materialize their immutable SDK input."""
        if not self.sdk_projection:
            return
        store = PackageFileStore()
        with suppress(FileNotFoundError):
            stream = store.open_regular_binary(self.header)
            if stream is not None:
                with stream:
                    if stream.read(len(self.sdk_projection) + 1) == self.sdk_projection.encode("ascii"):
                        return
        store.write_text(self.header, self.sdk_projection, file_mode=0o600)

    @property
    def selector(self) -> TargetSelector:
        return TargetSelector(self.operating_systems, self.architectures, self.environments)

    def selected_for(self, target: PackageTarget) -> bool:
        return self.selector.selected_for(target)

    def overlaps(self, other: NativeBinding) -> bool:
        return (
            self.module == other.module
            and bool(set(self.symbols) & set(other.symbols))
            and self.selector.overlaps(other.selector)
        )


@dataclass(frozen=True)
class PackageNode:
    """One package identity with dependency-local aliases."""

    name: str
    root: str
    dependencies: Mapping[str, str]
    source: Mapping[str, str]
    manifest_hash: str
    native: tuple[NativeDeclaration, ...] = ()
    bindings: tuple[NativeBinding, ...] = ()
    exported_modules: tuple[str, ...] = ()
    dsp_only: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "dependencies", MappingProxyType(dict(self.dependencies)))
        object.__setattr__(self, "source", MappingProxyType(dict(self.source)))


@dataclass(frozen=True)
class NativeGeneratedUnit:
    """Compiler-emitted adapter text, never a file inside a source package."""

    name: str
    language: str
    standard: str
    memory_management: str
    source: str

    def as_dict(self) -> dict[str, str]:
        return {
            "name": self.name,
            "language": self.language,
            "standard": self.standard,
            "memory-management": self.memory_management,
            "source": self.source,
        }


@dataclass(frozen=True)
class NativeLinkPlan:
    """Canonical, target-filtered native build requirements."""

    target: PackageTarget
    packages: tuple[PackageNode, ...] = ()
    declarations: tuple[NativeDeclaration, ...] = ()
    generated_units: tuple[NativeGeneratedUnit, ...] = ()
    # Ordered absolute paths of secondary compiler outputs (emitted-units).
    emitted_units: tuple[str, ...] = ()
    # SHA-256 of each secondary output's text, in `emitted_units` order, so
    # the plan changes whenever any unit of the program does.
    emitted_unit_digests: tuple[str, ...] = ()
    # The validated sysroot's identity (NativeSysroot) when the compile read
    # native headers through one, else empty. The plan never holds the path.
    sysroot_identity: str = ""
    retained_runtime_helpers: tuple[str, ...] = ()
    stdlib_archive: str = ""
    # The C symbols the program's @export functions define, sorted; a shared
    # library build makes exactly these visible.
    exports: tuple[str, ...] = ()
    # None leaves the original link policy in place. An empty tuple means the
    # modular compiler proved no additional public data needs retention.
    module_roots: tuple[str, ...] | None = None

    @property
    def bindings(self) -> tuple[NativeBinding, ...]:
        """Compiler-only imports; these are not linker units or link-plan records."""
        return tuple(
            binding
            for package in sorted(self.packages, key=lambda package: package.name)
            for binding in package.bindings
            if binding.selected_for(self.target)
        )

    def input_paths(self) -> tuple[str, ...]:
        """Known package/native inputs that generated output must not replace."""
        paths = {
            os.path.join(package.root, filename)
            for package in self.packages
            for filename in ("btrc.toml", "btrc.lock", "btrc.headers")
        }
        paths.update(
            item.value
            for item in self.declarations
            if item.kind in {"source", "header", "auxiliary-executable"} and item.selected_for(self.target)
        )
        paths.update(
            source
            for item in self.declarations
            if item.toolkit is not None and item.selected_for(self.target)
            for source in item.toolkit.sources
        )
        # A Java binding reads class files through the Java class reader, not a header.
        paths.update(binding.header for binding in self.bindings if binding.language != "java")
        return tuple(sorted(paths))

    @classmethod
    def empty(cls, target: PackageTarget | None = None) -> NativeLinkPlan:
        return cls(target or PackageTarget.parse(None))

    @property
    def linker_language(self) -> str:
        return (
            "c++"
            if any(unit.language in {"c++", "objective-c++"} for unit in self.generated_units)
            or any(
                item.selected_for(self.target) and item.kind == "source" and item.language in {"c++", "objective-c++"}
                for item in self.declarations
            )
            else "c"
        )

    @staticmethod
    def _path_record(item: NativeDeclaration) -> dict[str, str]:
        record = {"package": item.package, "path": item.value}
        if item.kind == "header" and item.detail:
            record["consumer"] = item.detail
        return record

    @classmethod
    def _name_records(cls, selected: tuple[NativeDeclaration, ...], kind: str) -> list[dict[str, str]]:
        """One record per package and name: a package may name a framework or library for several module sets."""
        found = {(item.package, item.value) for item in selected if item.kind == kind}
        return [{"name": name, "package": package} for package, name in sorted(found)]

    def target_record(self) -> dict[str, str]:
        """The schema-5 target identity: the selected row, never a host fact."""
        row = self.target.row
        return {
            "arch": row.architecture,
            "environment": row.environment,
            "label": row.label,
            "minimum": row.minimum_version,
            "os": row.operating_system,
            "triple": row.triple,
        }

    def preprocessor_definitions(self) -> tuple[tuple[str, str], ...]:
        """Selected package definitions, with the same bare -D semantics as C."""
        definitions: dict[str, str] = {}
        for item in self.declarations:
            if item.kind != "define" or not item.selected_for(self.target):
                continue
            value = item.detail or "1"
            if item.value in definitions and definitions[item.value] != value:
                raise IncludeResolutionError(f"conflicting native definitions for {item.value!r}")
            definitions[item.value] = value
        return tuple(sorted(definitions.items()))

    def toolchain_record(self) -> dict:
        """The row's clang target arguments and sysroot identity, with no path."""
        row = self.target.row
        return {
            "sysroot": {"identity": self.sysroot_identity, "kind": row.sysroot_kind, "name": row.sysroot_name},
            "target-arguments": list(row.target_arguments),
        }

    def as_dict(self) -> dict:
        """The frozen schema-5 plan (platform-target-contract.md section 4.1)."""
        selected = tuple(item for item in self.declarations if item.selected_for(self.target))
        sources = [
            {
                "language": item.language,
                "package": item.package,
                "path": item.value,
                "standard": item.standard,
            }
            for item in selected
            if item.kind == "source"
        ]
        # One package may declare a definition once for each set of modules that needs it; the plan names it once.
        defines = sorted({(item.package, item.value, item.detail) for item in selected if item.kind == "define"})
        result = {
            "defines": [{"name": name, "package": package, "value": value} for package, name, value in defines],
            "frameworks": self._name_records(selected, "framework"),
            "headers": sorted(
                (self._path_record(item) for item in selected if item.kind == "header"),
                key=lambda item: (item["package"], item["path"], item.get("consumer", "")),
            ),
            "include-directories": sorted(
                (self._path_record(item) for item in selected if item.kind == "include-directory"),
                key=lambda item: (item["package"], item["path"]),
            ),
            "linker-language": self.linker_language,
            "packages": [
                {
                    "dependencies": dict(sorted(package.dependencies.items())),
                    "name": package.name,
                    "root": package.root,
                }
                for package in sorted(self.packages, key=lambda package: package.name)
            ],
            "pkg-config": self._name_records(selected, "pkg-config"),
            "schema": NATIVE_LINK_PLAN_SCHEMA,
            "target": self.target_record(),
            "toolchain": self.toolchain_record(),
            "units": sorted(sources, key=lambda item: (item["package"], item["path"], item["language"])),
        }
        # System libraries the program links (`-l<name>`), present exactly when
        # a selected package declares one, so plans without them are unchanged.
        libraries = self._name_records(selected, "library")
        if libraries:
            result["libraries"] = libraries
        auxiliaries = []
        for item in selected:
            auxiliary = item.auxiliary
            if auxiliary is not None and auxiliary.retained(self.retained_runtime_helpers):
                with open(item.value, "rb") as source:
                    digest = hashlib.file_digest(source, "sha256").hexdigest()
                auxiliaries.append(
                    {
                        "abi": self.target.label,
                        "kind": auxiliary.kind,
                        "package": item.package,
                        "path": item.value,
                        "protocol": auxiliary.protocol,
                        "sha256": digest,
                    }
                )
        if auxiliaries:
            if len(auxiliaries) != 1:
                raise IncludeResolutionError("a consumer must select exactly one daemon supervisor executable")
            result["auxiliary-executables"] = auxiliaries
        # Shim toolkit modules (docs/design/native-and-themed-ui.md, 8.1),
        # present exactly when a selected package declares one.
        toolkits = sorted(
            (
                {
                    "language": item.toolkit.language,
                    "libraries": list(item.toolkit.libraries),
                    "name": item.value,
                    "package": item.package,
                    "pkg-config": list(item.toolkit.pkg_config),
                    "sources": list(item.toolkit.sources),
                    "standard": item.toolkit.standard,
                }
                for item in selected
                if item.toolkit is not None
            ),
            key=lambda record: record["name"],
        )
        if len({record["name"] for record in toolkits}) != len(toolkits):
            raise IncludeResolutionError("a program must select each toolkit module once")
        if toolkits:
            result["toolkits"] = toolkits
        headers = sorted(
            (item for item in selected if item.kind == "abi-header"),
            key=lambda item: (item.package, item.value),
        )
        if headers:
            result["generated-headers"] = [
                {"name": item.value, "package": item.package, "source": item.abi_source} for item in headers
            ]
        if self.generated_units:
            result["generated-units"] = [
                unit.as_dict() for unit in sorted(self.generated_units, key=lambda unit: unit.name)
            ]
        if self.emitted_units:
            result["emitted-units"] = list(self.emitted_units)
            result["emitted-unit-digests"] = list(self.emitted_unit_digests)
            if self.module_roots is not None:
                result["module-roots"] = list(self.module_roots)
        if self.stdlib_archive:
            result["stdlib-archive"] = self.stdlib_archive
        if self.exports:
            result["exports"] = list(self.exports)
        return result

    def canonical_json(self) -> str:
        return (
            json.dumps(
                self.as_dict(),
                allow_nan=False,
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
            )
            + "\n"
        )

    @staticmethod
    def output_prefix(prefix: str) -> str:
        """Resolve the destination directory without following the output file.

        Resolve a complete output name first: prefixes ending in '/', '.' or
        '..' name files only after their unit suffix has been appended.
        """
        suffix = ".unit-1.c"
        directory, filename = os.path.split(prefix + suffix)
        return os.path.join(os.path.realpath(directory or "."), filename).removesuffix(suffix)

    @staticmethod
    def numbered_unit_names(count: int) -> tuple[str, ...]:
        return tuple(f"unit-{index}" for index in range(1, count + 1))

    def with_emitted_units(
        self, prefix: str | None, units: int | Sequence[str], sources: Sequence[str] = ()
    ) -> NativeLinkPlan:
        """Name secondary outputs independently of the primary C destination.

        `units` is a count of numbered units or the units' explicit names;
        each is written as <prefix>.<name>.c. `sources` are the units' texts
        in the same order, whose digests the plan records.
        """
        if type(units) is int:
            if units < 0:
                raise ValueError("emitted units require a nonnegative count and an output prefix")
            names = self.numbered_unit_names(units)
        else:
            names = tuple(units)
            if any(not _UNIT_NAME.fullmatch(name) for name in names) or len(set(names)) != len(names):
                raise ValueError("emitted unit names must be distinct portable file-name components")
        if names and not prefix:
            raise ValueError("emitted units require a nonnegative count and an output prefix")
        if len(sources) != len(names):
            raise ValueError("emitted units require one source text per unit")
        absolute_prefix = self.output_prefix(prefix) if names else ""
        return replace(
            self,
            emitted_units=tuple(f"{absolute_prefix}.{name}.c" for name in names),
            emitted_unit_digests=tuple(self.unit_digest(source) for source in sources),
        )

    def with_sysroot_identity(self, identity: str) -> NativeLinkPlan:
        """This plan recording the sysroot its native headers were read through."""
        return replace(self, sysroot_identity=identity)

    @staticmethod
    def unit_digest(source: str) -> str:
        """The SHA-256 of one emitted unit's text, as the plan records it."""
        return hashlib.sha256(source.encode("utf-8")).hexdigest()

    @classmethod
    def module_fragment(cls, name: str, source: str, kept: bool) -> str:
        """A module's emitted-unit contribution, independent of output location."""
        if not _UNIT_NAME.fullmatch(name):
            raise ValueError("module fragment requires a portable unit name")
        return (
            json.dumps(
                {"kept": kept, "name": name, "schema": 1, "sha256": cls.unit_digest(source)},
                sort_keys=True,
                separators=(",", ":"),
            )
            + "\n"
        )

    @classmethod
    def cached_unit_names(cls, serialized: str, units_prefix: str | None, count: int) -> tuple[str, ...] | None:
        """Recover a cached generation's unit names from its stored link plan.

        Every emitted path must be <prefix>.<name>.c under the current prefix
        and there must be exactly `count` of them; anything else is a miss.
        """
        try:
            document = json.loads(serialized)
        except ValueError, RecursionError:
            return None
        paths = document.get("emitted-units", []) if isinstance(document, dict) else None
        if not isinstance(paths, list) or len(paths) != count:
            return None
        if not paths:
            return ()
        if not units_prefix:
            return None
        head = cls.output_prefix(units_prefix) + "."
        names = []
        for path in paths:
            if not isinstance(path, str) or not path.startswith(head) or not path.endswith(".c"):
                return None
            name = path[len(head) : -2]
            if not _UNIT_NAME.fullmatch(name):
                return None
            names.append(name)
        return tuple(names) if len(set(names)) == len(names) else None

    def with_cached_artifacts(
        self,
        serialized: str,
        emitted_units: int | Sequence[str],
        units_prefix: str | None = None,
        unit_sources: Sequence[str] = (),
    ) -> NativeLinkPlan | None:
        """Restore generated adapters only when all resolved plan facts match."""
        if type(emitted_units) is int and emitted_units < 0:
            return None
        try:
            document = json.loads(serialized)
            if not isinstance(document, dict):
                return None
            records = document.get("generated-units", [])
            if not isinstance(records, list):
                return None
            units = []
            for record in records:
                if (
                    not isinstance(record, dict)
                    or set(record) != {"name", "language", "standard", "memory-management", "source"}
                    or not all(isinstance(value, str) and value and "\0" not in value for value in record.values())
                ):
                    return None
                language = record["language"]
                memory = "arc" if language.startswith("objective-c") else "raii" if language == "c++" else "manual"
                if (
                    not _IDENTIFIER.fullmatch(record["name"])
                    or record["standard"] not in _SOURCE_STANDARDS.get(language, ())
                    or record["memory-management"] != memory
                ):
                    return None
                units.append(
                    NativeGeneratedUnit(record["name"], language, record["standard"], memory, record["source"])
                )
            if len({unit.name for unit in units}) != len(units):
                return None
            auxiliaries = document.get("auxiliary-executables", [])
            if not isinstance(auxiliaries, list) or any(not isinstance(row, dict) for row in auxiliaries):
                return None
            retained = tuple(
                sorted(
                    {
                        helper
                        for item in self.declarations
                        if item.auxiliary is not None
                        and item.selected_for(self.target)
                        and any(row.get("path") == item.value for row in auxiliaries)
                        for helper in item.auxiliary.requires
                    }
                )
            )
            exports = document.get("exports", [])
            if not isinstance(exports, list) or any(not isinstance(name, str) for name in exports):
                return None
            roots = None
            if "module-roots" in document:
                names = document["module-roots"]
                if (
                    not isinstance(names, list)
                    or not all(isinstance(name, str) and _IDENTIFIER.fullmatch(name) for name in names)
                    or names != sorted(set(names))
                ):
                    return None
                roots = tuple(names)
            restored = replace(
                self,
                generated_units=tuple(units),
                retained_runtime_helpers=retained,
                exports=tuple(exports),
                module_roots=roots,
            ).with_emitted_units(units_prefix, emitted_units, unit_sources)
            # Canonical equality rejects unknown/duplicate fields, wrong unit
            # count, stale package roots/flags/target, and changed schema/order.
            return restored if restored.canonical_json() == serialized else None
        except ValueError, RecursionError:
            return None

    @staticmethod
    def _source_identity(path: str) -> str:
        return os.path.normcase(os.path.realpath(os.path.abspath(path)))

    @classmethod
    def reached_packages(cls, packages: Sequence[PackageNode], sources: Iterable[str]) -> frozenset[str]:
        """Names of the packages whose root owns one of the sources (deepest root wins)."""

        source_identities = frozenset(cls._source_identity(path) for path in sources)
        package_roots = {package.name: cls._source_identity(package.root) for package in packages}
        reached: set[str] = set()
        for source in source_identities:
            owners = []
            for package in packages:
                try:
                    if os.path.commonpath((source, package_roots[package.name])) == package_roots[package.name]:
                        owners.append(package)
                except ValueError:
                    continue
            owner = max(owners, key=lambda package: len(package_roots[package.name]), default=None)
            if owner is not None:
                reached.add(owner.name)
        return frozenset(reached)

    def _project_headers(
        self,
        declarations: tuple[NativeDeclaration, ...],
        reached: frozenset[str],
    ) -> tuple[list[NativeDeclaration], set[tuple[str, str]]]:
        """Resolve direct header requests without activating the owner's language or native modules."""
        requested = sorted(d for d in declarations if d.kind == "header-import" and d.selected_for(self.target))
        if not requested:
            return [], set()
        packages = {p.name: p for p in self.packages}
        consumers = {
            d.package for d in declarations if d.kind == "source" and d.language != "rc" and d.selected_for(self.target)
        }
        headers: list[NativeDeclaration] = []
        edges: set[tuple[str, str]] = set()
        directories: dict[tuple[str, str], set[str]] = {}
        published = {
            (d.value if d.kind == "include-directory" else os.path.dirname(d.value)): ""
            for d in declarations
            if d.kind in {"header", "include-directory"} and d.selected_for(self.target)
        }
        names: set[tuple[str, str]] = set()
        for request in requested:
            consumer, alias, relative = request.package, request.detail, request.value
            context = f"native header '{consumer}:{alias}/{relative}'"
            owner = packages.get(packages[consumer].dependencies.get(alias, ""))
            if owner is None:
                raise ValueError(f"{context} requires a direct package dependency")
            if consumer not in consumers:
                raise ValueError(f"{context} requires a selected native source")
            if (
                owner.name in reached
                or owner.dependencies
                or owner.bindings
                or owner.exported_modules
                or any(d.kind != "header" or d.modules for d in owner.native)
            ):
                raise ValueError(f"{context} requires a header-only dependency")
            path = os.path.join(owner.root, *relative.split("/"))
            if os.path.realpath(path) != path or sum(
                d.value == path and d.selected_for(self.target) for d in owner.native
            ) != 1:
                raise ValueError(f"{context} requires exactly one selected owner declaration")
            basename = os.path.basename(path)
            key = basename.lower() if self.target.operating_system in {"windows", "macos", "ios"} else basename
            directory = os.path.dirname(path)
            parent = directory
            while parent != owner.root:
                if os.path.dirname(parent) == parent or os.path.exists(os.path.join(parent, "btrc.toml")):
                    raise ValueError(f"{context} crosses a nested package boundary")
                parent = os.path.dirname(parent)
            if (consumer, key) in names or published.setdefault(directory, owner.name) != owner.name:
                raise ValueError(f"{context} has ambiguous ownership")
            names.add((consumer, key))
            directories.setdefault((consumer, directory), set()).add(basename)
            edges.add((consumer, alias))
            headers.append(NativeDeclaration("header", owner.name, path, consumer))
        # A scoped include directory must not expose undeclared siblings.
        for (consumer, directory), allowed in directories.items():
            if set(os.listdir(directory)) != allowed:
                raise ValueError(f"native header directory '{directory}' is not isolated for '{consumer}'")
        return headers, edges

    def for_sources(self, sources: Iterable[str]) -> NativeLinkPlan:
        """Project this resolved package graph to loaded source owners."""

        sources = tuple(sources)
        source_identities = frozenset(self._source_identity(path) for path in sources)
        reached_packages = self.reached_packages(self.packages, sources)
        declarations = tuple(
            declaration
            for declaration in self.declarations
            if declaration.package in reached_packages
            and (
                not declaration.modules
                or any(self._source_identity(module) in source_identities for module in declaration.modules)
            )
        )
        try:
            headers, edges = self._project_headers(declarations, reached_packages)
        except (OSError, ValueError) as error:
            raise IncludeResolutionError(str(error)) from error
        owners = {header.package for header in headers}

        packages = tuple(
            PackageNode(
                package.name,
                package.root,
                {
                    alias: target
                    for alias, target in package.dependencies.items()
                    if target in reached_packages or (package.name, alias) in edges
                },
                package.source,
                package.manifest_hash,
                package.native,
                tuple(
                    binding
                    for binding in package.bindings
                    if self._source_identity(binding.module) in source_identities
                ),
            )
            for package in self.packages
            if package.name in reached_packages or package.name in owners
        )
        declarations = tuple(d for d in declarations if d.kind != "header-import") + tuple(headers)
        return NativeLinkPlan(self.target, packages, declarations, self.generated_units)

    STDLIB_PACKAGE_PREFIX = "btrc_stdlib_"

    def with_stdlib(self, stdlib_directory: str, sources: Iterable[str]) -> NativeLinkPlan:
        """Compose compiler-owned native metadata through the ordinary manifest graph.

        Each owned package keeps native metadata beside its modules. Only
        reached packages contribute declarations to the selected plan.
        """
        root = os.path.realpath(stdlib_directory)
        path = os.path.join(root, "btrc.toml")
        if not os.path.exists(path):
            return self
        sources = tuple(sources)
        try:
            packages = self._stdlib_packages(root, path, sources)
        except (OSError, ValueError) as error:
            raise IncludeResolutionError(f"stdlib native manifest: {error}") from error
        native = tuple(declaration for package in packages for declaration in package.native)
        selected = NativeLinkPlan(self.target, tuple(packages), native).for_sources(sources)
        if not selected.declarations and not selected.bindings:
            return self
        known = {package.name: package for package in packages}
        for existing in self.packages:
            if not existing.name.startswith(self.STDLIB_PACKAGE_PREFIX):
                continue
            package = known.get(existing.name)
            if (
                package is not None
                and self._source_identity(existing.root) == self._source_identity(package.root)
                and existing.manifest_hash == package.manifest_hash
            ):
                continue
            raise IncludeResolutionError(
                f"package identity {existing.name!r} is reserved for compiler-owned stdlib runtimes"
            )
        selected_names = {package.name for package in selected.packages}
        existing_stdlib = {
            package.name: package for package in self.packages if package.name.startswith(self.STDLIB_PACKAGE_PREFIX)
        }
        preserved_packages = tuple(
            package for package in self.packages if not package.name.startswith(self.STDLIB_PACKAGE_PREFIX)
        )
        stdlib_packages = tuple(
            package
            for package in selected.packages
            if package.name in selected_names or package.name in existing_stdlib
        ) + tuple(package for name, package in existing_stdlib.items() if name not in selected_names)
        preserved_declarations = tuple(
            declaration
            for declaration in self.declarations
            if not declaration.package.startswith(self.STDLIB_PACKAGE_PREFIX)
        )
        stdlib_declarations = tuple(
            declaration for declaration in selected.declarations if declaration.package in selected_names
        ) + tuple(
            declaration
            for declaration in self.declarations
            if declaration.package in existing_stdlib and declaration.package not in selected_names
        )
        return NativeLinkPlan(
            self.target,
            preserved_packages + stdlib_packages,
            preserved_declarations + stdlib_declarations,
            self.generated_units,
        )

    def _stdlib_packages(self, root: str, path: str, sources: Iterable[str]) -> tuple[PackageNode, ...]:
        """Finish native metadata only for owners of the program's sources."""
        validator = PackageManifestValidator()
        composition = StdlibComposition.load(root)
        # Direct Library.* lookups also accept nested facades. Their nearest
        # manifest must be owned, even when discovery used a cached index.
        if any(group.path == path and "children" in group.manifest["package"] for group in composition):
            owners = {os.path.normcase(group.path) for group in composition}
            policy = PackageImportPolicy()
            prefix = os.path.normcase(root) + os.sep
            sources = tuple(sources)
            for source in sources:
                if self._source_identity(source).startswith(prefix) and policy.manifest_of(source) not in owners:
                    raise ValueError(f"stdlib source {source!r} belongs to an unowned package")
        packages = [group.node() for group in composition]
        reached = self.reached_packages(packages, sources)
        for index, group in enumerate(composition):
            if group.name in reached:
                packages[index] = replace(
                    packages[index],
                    native=validator.native(group.manifest, group.root, group.name, group.path),
                    bindings=validator.bindings(group.manifest, group.root, group.name, group.path),
                )
        return tuple(packages)


@dataclass(frozen=True)
class ResolvedPackages:
    """Immutable dependency universe governing one compiler invocation."""

    manifest_path: str | None
    entries: Mapping[str, Mapping[str, str]]
    nodes: Mapping[str, PackageNode] | None = None
    root_package: str = ""
    native_plan: NativeLinkPlan | None = None

    def __post_init__(self) -> None:
        frozen = {name: MappingProxyType(dict(entry)) for name, entry in self.entries.items()}
        object.__setattr__(self, "entries", MappingProxyType(frozen))
        object.__setattr__(self, "nodes", MappingProxyType(dict(self.nodes or {})))
        if self.native_plan is None:
            object.__setattr__(self, "native_plan", NativeLinkPlan.empty())

    @classmethod
    def empty(cls, target: PackageTarget | None = None) -> ResolvedPackages:
        return cls(manifest_path=None, entries={}, native_plan=NativeLinkPlan.empty(target))

    def exported_module_files(self) -> frozenset[str]:
        """Return canonical realpaths of every module exported by any resolved package manifest."""
        files: set[str] = set()
        for package in (self.nodes or {}).values():
            for path in package.exported_modules:
                files.add(os.path.normcase(os.path.realpath(path)))
        return frozenset(files)

    def dsp_only_roots(self) -> tuple[tuple[str, str], ...]:
        """Return ``(package_name, canonical_root)`` pairs for all resolved ``dsp_only = true`` packages."""
        roots: list[tuple[str, str]] = []
        for package in (self.nodes or {}).values():
            if package.dsp_only:
                roots.append((package.name, os.path.normcase(os.path.realpath(package.root))))
        roots.sort(key=lambda item: (-len(item[1]), item[0]))
        return tuple(roots)

    def dsp_only_package_for(self, source_path: str | None) -> str | None:
        """Return the owning ``dsp_only = true`` package name for ``source_path``, or ``None``."""
        owner = self._owner_for(source_path)
        if owner is not None and owner.dsp_only:
            return owner.name
        return None

    def _owner_for(self, source_path: str | None) -> PackageNode | None:
        if not source_path or not self.nodes:
            return None
        source = os.path.realpath(source_path)
        matches = []
        for package in self.nodes.values():
            try:
                if os.path.commonpath((source, package.root)) == package.root:
                    matches.append(package)
            except ValueError:
                continue
        return max(matches, key=lambda package: len(package.root), default=None)

    def paths_for_import(self, spec: str, source_path: str | None = None) -> tuple[str, ...]:
        """Resolve a package import, or return empty when its head is local."""

        spec = spec.strip()
        head, _, rest = spec.partition(".")
        owner = self._owner_for(source_path)
        target = owner.dependencies.get(head) if owner is not None else None
        node = self.nodes.get(target) if target is not None else None
        package = self.entries.get(head) if node is None else {"path": node.root}
        if package is None:
            return ()
        root = package["path"]
        module = rest if rest else (node.name if node is not None else head)
        relative = module.replace(".", "/")
        for candidate in (
            os.path.join(root, "src", relative + ".btrc"),
            os.path.join(root, relative + ".btrc"),
        ):
            if os.path.exists(candidate):
                return (os.path.abspath(candidate),)
        raise IncludeResolutionError(
            f"package import '{spec}' not found in dependency '{head}'\n  package root: {root}"
        )


class PackageImportPolicy:
    """Invocation-local package boundaries, checked before import de-duplication."""

    def __init__(self, target: PackageTarget | None = None) -> None:
        self._target = target
        self._owners: dict[str, str | None] = {}
        self._exports: dict[str, tuple[str, frozenset[str] | None]] = {}
        self._providers: dict[str, dict[str, list[ModuleProvider]]] = {}
        self._executables: dict[str, frozenset[str]] = {}

    def executable_entry(self, target: str) -> bool:
        """Executable classification applies even to same-package import edges."""
        identity = os.path.normcase(os.path.realpath(target))
        manifest_path = self._manifest_for(identity)
        if manifest_path is None:
            return False
        if manifest_path not in self._executables:
            try:
                manifest = PackageManifestReader().read(manifest_path)
                entries = ()
                if "manifest-version" in manifest:
                    entries = PackageManifestValidator().auxiliary_entries(manifest, manifest_path)
                self._executables[manifest_path] = frozenset(os.path.normcase(item.value) for item in entries)
            except (OSError, ValueError) as error:
                raise IncludeResolutionError(str(error)) from error
        return identity in self._executables[manifest_path]

    def provider_for(self, source: str) -> tuple[str, ...]:
        identity = os.path.normcase(os.path.realpath(source))
        manifest_path = self._manifest_for(identity)
        if manifest_path is None:
            return ()
        if manifest_path not in self._providers:
            try:
                manifest = PackageManifestReader().read(manifest_path)
                providers: dict[str, list[ModuleProvider]] = {}
                if "manifest-version" in manifest:
                    validator = PackageManifestValidator()
                    validator.validate_identity(manifest, manifest_path)
                    for provider in validator.providers(manifest, manifest_path):
                        providers.setdefault(os.path.normcase(provider.module), []).append(provider)
                self._providers[manifest_path] = providers
            except (OSError, ValueError) as error:
                raise IncludeResolutionError(str(error)) from error
        candidates = self._providers[manifest_path].get(identity, ())
        if not candidates:
            return ()
        if self._target is None:
            raise IncludeResolutionError(f"module {source!r} requires a compilation target for provider selection")
        for provider in candidates:
            if provider.selected_for(self._target):
                return (provider.implementation,)
        raise IncludeResolutionError(f"module {source!r} has no provider for target {self._target.label}")

    def _manifest_for(self, source: str) -> str | None:
        directory = os.path.dirname(os.path.normcase(os.path.abspath(source)))
        visited = []
        while directory not in self._owners:
            visited.append(directory)
            candidate = os.path.join(directory, "btrc.toml")
            if os.path.exists(candidate):
                self._owners[directory] = os.path.normcase(os.path.realpath(candidate))
                break
            parent = os.path.dirname(directory)
            if parent == directory:
                self._owners[directory] = None
                break
            directory = parent
        owner = self._owners[directory]
        for path in visited:
            self._owners[path] = owner
        return owner

    def check(self, source: str, target: str) -> None:
        self._check_owner(source, target)
        canonical_source, canonical_target = os.path.realpath(source), os.path.realpath(target)
        if source != canonical_source or target != canonical_target:
            self._check_owner(canonical_source, canonical_target)

    def _check_owner(self, source: str, target: str) -> None:
        if self.executable_entry(target):
            raise IncludeResolutionError(f"executable entry {target!r} cannot be imported")
        name = self._private_owner(source, target)
        if name is not None:
            raise IncludeResolutionError(f"module {target!r} is private to package {name!r}; import an exported module")

    def manifest_of(self, source: str) -> str | None:
        """The manifest of the package that owns `source`, or None outside any package."""

        return self._manifest_for(os.path.realpath(source))

    def manifest_name(self, manifest_path: str) -> str:
        """The package name a manifest declares, or "" when it declares none."""

        try:
            manifest = PackageManifestReader().read(manifest_path)
            if "manifest-version" not in manifest:
                return ""
            return PackageManifestValidator().validate_identity(manifest, manifest_path)
        except (OSError, ValueError) as error:
            raise IncludeResolutionError(str(error)) from error

    def permits_reference(self, source: str, target: str) -> bool:
        """Transitive imports do not re-export private implementation names."""

        return (
            not self.executable_entry(target)
            and self._private_owner(source, target) is None
            and self._private_owner(os.path.realpath(source), os.path.realpath(target)) is None
        )

    def _private_owner(self, source: str, target: str) -> str | None:
        manifest_path = self._manifest_for(target)
        if manifest_path is None or manifest_path == self._manifest_for(source):
            return
        if manifest_path not in self._exports:
            try:
                manifest = PackageManifestReader().read(manifest_path)
                if "manifest-version" not in manifest:
                    self._exports[manifest_path] = ("", None)
                else:
                    validator = PackageManifestValidator()
                    name = validator.validate_identity(manifest, manifest_path)
                    exports = validator.exported_modules(manifest, manifest_path)
                    self._exports[manifest_path] = (
                        name,
                        None if exports is None else frozenset(os.path.normcase(path) for path in exports),
                    )
            except (OSError, ValueError) as error:
                raise IncludeResolutionError(str(error)) from error
        name, exports = self._exports[manifest_path]
        if exports is not None and os.path.normcase(os.path.realpath(target)) not in exports:
            return name
        return None


class PackageManifestReader:
    """Own UTF-8 TOML reads for package resolution."""

    def __init__(
        self,
        *,
        file_store: PackageFileStore | None = None,
    ) -> None:
        self.file_store = file_store or PackageFileStore()

    def read_document(self, path: str) -> tuple[dict, bytes]:
        """Load and parse one manifest while retaining the exact hashed bytes."""
        manifest_file = self.file_store.open_regular_binary(
            path,
            follow_symlinks=True,
        )
        if manifest_file is None:
            raise ValueError(f"package manifest '{path}' is not a regular file")
        try:
            with manifest_file:
                encoded = manifest_file.read()
        except (OSError, MemoryError) as error:
            raise ValueError(f"cannot read package manifest '{path}': {error}") from error
        try:
            text = encoded.decode("utf-8")
        except UnicodeDecodeError as error:
            raise ValueError(f"package manifest '{path}' is not valid UTF-8 at byte {error.start}") from error
        try:
            manifest = tomllib.loads(text)
        except (tomllib.TOMLDecodeError, RecursionError) as error:
            raise ValueError(f"cannot parse package manifest '{path}': {error}") from error
        if not isinstance(manifest, dict):
            raise ValueError(f"package manifest '{path}' must contain a TOML table")
        return manifest, encoded

    def read(self, path: str) -> dict:
        """Load one regular manifest without unbounded input allocation."""

        manifest, _ = self.read_document(path)
        return manifest


class PackageManifestValidator:
    """Validate the closed version-1 manifest model."""

    _RUNTIME_FUNCTIONS = frozenset(row.name for row in HOSTED_FUNCTION_ROWS if row.origin == "runtime")
    _BUILD_TOP_LEVEL_FIELDS = frozenset(
        {"workspace", "defaults", "build", "bin", "lib", "tests", "checks", "task", "bundle", "update"}
    )
    _TOP_LEVEL_FIELDS = frozenset({"manifest-version", "package", "dependencies", "native"}) | _BUILD_TOP_LEVEL_FIELDS
    _NATIVE_FIELDS = frozenset(
        {
            "sources",
            "headers",
            "abi-headers",
            "include-directories",
            "defines",
            "frameworks",
            "pkg-config",
            "libraries",
            "bindings",
            "auxiliary-executables",
            "toolkits",
        }
    )
    # The plan kind of each named native requirement.
    _NAMED_KINDS = MappingProxyType({"frameworks": "framework", "pkg-config": "pkg-config", "libraries": "library"})

    @staticmethod
    def _reject_unknown(value: Mapping, allowed: frozenset[str], context: str) -> None:
        unknown = sorted(set(value) - allowed)
        if unknown:
            raise ValueError(f"{context} contains unexpected field {unknown[0]!r}")

    @staticmethod
    def _identifier(value, context: str) -> str:
        if not isinstance(value, str) or _IDENTIFIER.fullmatch(value) is None:
            raise ValueError(f"{context} must be an ASCII identifier")
        return value

    @staticmethod
    def _target_values(entry: Mapping, field: str, allowed: frozenset[str], context: str) -> tuple[str, ...]:
        value = entry.get(field, [])
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise ValueError(f"{context}.{field} must be an array of strings")
        if len(set(value)) != len(value):
            raise ValueError(f"{context}.{field} contains a duplicate value")
        invalid = sorted(set(value) - allowed)
        if invalid:
            raise ValueError(f"{context}.{field} contains unsupported value {invalid[0]!r}")
        return tuple(sorted(value))

    @classmethod
    def _target_selector(cls, entry: Mapping, context: str) -> TargetSelector:
        return TargetSelector(
            cls._target_values(entry, "os", _PREDICATE_OPERATING_SYSTEMS, context),
            cls._target_values(entry, "arch", _PREDICATE_ARCHITECTURES, context),
            cls._target_values(entry, "env", _PREDICATE_ENVIRONMENTS, context),
        )

    @staticmethod
    def _require_platform_directories(modules: Iterable[str], selector: TargetSelector, context: str) -> None:
        """A module under a platform directory selects exactly that platform."""
        for module in modules:
            for segment in module.split(".")[:-1]:
                platform = segment.lower()
                if platform in _PREDICATE_OPERATING_SYSTEMS and selector.operating_systems != (platform,):
                    raise ValueError(
                        f'{context}: module {module!r} lives under {segment}/ and must select os = ["{platform}"]'
                    )

    @staticmethod
    def _inside_path(root: str, relative, context: str, *, directory: bool) -> str:
        if not isinstance(relative, str) or not relative or os.path.isabs(relative):
            raise ValueError(f"{context} must be a non-empty package-relative path")
        root = os.path.realpath(root)
        candidate = os.path.realpath(os.path.join(root, relative))
        try:
            inside = os.path.commonpath((root, candidate)) == root
        except ValueError:
            inside = False
        if not inside:
            raise ValueError(f"{context} escapes package root {root!r}")
        present = os.path.isdir(candidate) if directory else os.path.isfile(candidate)
        if not present:
            kind = "directory" if directory else "file"
            raise ValueError(f"{context} does not name a {kind}: {relative!r}")
        return candidate

    @staticmethod
    def _module_paths(
        root: str, entry: Mapping, context: str, *, field: str = "modules", allow_empty: bool = False
    ) -> tuple[str, ...]:
        if field not in entry:
            return ()
        modules = entry[field]
        if not isinstance(modules, list) or not all(isinstance(module, str) for module in modules):
            raise ValueError(f"{context}.{field} must be an array of strings")
        if not modules and not allow_empty:
            raise ValueError(f"{context}.{field} must not be empty")
        if len(set(modules)) != len(modules):
            raise ValueError(f"{context}.{field} contains a duplicate value")
        resolved = []
        canonical_root = os.path.realpath(root)
        for module in sorted(modules):
            if _MODULE_NAME.fullmatch(module) is None:
                raise ValueError(f"{context}.{field} contains invalid module {module!r}")
            relative = module.replace(".", os.sep) + ".btrc"
            candidates = (os.path.join(root, "src", relative), os.path.join(root, relative))
            selected = next((candidate for candidate in candidates if os.path.isfile(candidate)), None)
            if selected is None:
                raise ValueError(f"{context}.{field} names unknown module {module!r}")
            canonical = os.path.realpath(selected)
            try:
                inside = os.path.commonpath((canonical_root, canonical)) == canonical_root
            except ValueError:
                inside = False
            if not inside:
                raise ValueError(f"{context}.{field} module {module!r} escapes package root {canonical_root!r}")
            resolved.append(canonical)
        return tuple(resolved)

    def validate_identity(self, manifest: Mapping, path: str) -> str:
        self._reject_unknown(manifest, self._TOP_LEVEL_FIELDS, f"package manifest {path!r}")
        if manifest.get("manifest-version") != PACKAGE_MANIFEST_VERSION:
            raise ValueError(
                f"package manifest {path!r} must declare integer manifest-version = {PACKAGE_MANIFEST_VERSION}"
            )
        package = manifest.get("package")
        if not isinstance(package, dict):
            raise ValueError(f"package manifest {path!r} must contain a [package] table")
        self._reject_unknown(
            package,
            frozenset({"name", "exports", "providers", "prelude", "dsp_only", "children"}),
            f"package manifest {path!r} [package]",
        )
        for build_section in self._BUILD_TOP_LEVEL_FIELDS:
            if build_section in manifest and not isinstance(manifest[build_section], (dict, list)):
                raise ValueError(f"package manifest {path!r} [{build_section}] must be a table")
        exports = self.exported_modules(manifest, path)
        self.prelude_modules(manifest, path)
        for child in self.children(manifest, path):
            child_dir = os.path.normcase(os.path.join(os.path.realpath(os.path.dirname(path)), child)) + os.sep
            for module in exports or ():
                if os.path.normcase(module).startswith(child_dir):
                    raise ValueError(f"package manifest {path!r} cannot export child module {module!r}")
        self.providers(manifest, path)
        is_dsp_only = self.dsp_only(manifest, path)
        name = self._identifier(package.get("name"), f"package manifest {path!r} package.name")
        if is_dsp_only:
            native = manifest.get("native")
            if isinstance(native, dict) and any(bool(v) for v in native.values()):
                raise ValueError(
                    f"E_DSP_PACKAGE_NATIVE: package '{name}' has dsp_only = true and cannot declare [native] shims in {path!r}"
                )
        return name

    def children(self, manifest: Mapping, path: str) -> tuple[str, ...]:
        """Each child names an immediate package directory. It grants no import access."""
        values = manifest.get("package", {}).get("children", [])
        context = f"package manifest {path!r} package.children"
        if not isinstance(values, list):
            raise ValueError(f"{context} must be an array of strings")
        seen = set()
        for value in values:
            name = self._identifier(value, context)
            if name in seen:
                raise ValueError(f"{context} duplicates child {name!r}")
            seen.add(name)
        return tuple(values)

    def dsp_only(self, manifest: Mapping, path: str) -> bool:
        package = manifest.get("package", {})
        if "dsp_only" not in package:
            return False
        value = package["dsp_only"]
        if type(value) is not bool:
            raise ValueError(f"package manifest {path!r} package.dsp_only must be a boolean")
        return value

    def providers(self, manifest: Mapping, path: str) -> tuple[ModuleProvider, ...]:
        entries = manifest.get("package", {}).get("providers", [])
        if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
            raise ValueError(f"package manifest {path!r} package.providers must be an array of tables")
        providers = []
        root = os.path.dirname(path)
        for entry in entries:
            context = f"package manifest {path!r} package.providers"
            self._reject_unknown(entry, frozenset({"module", "implementation", "os", "arch", "env"}), context)
            paths = []
            for field in ("module", "implementation"):
                value = entry.get(field)
                if not isinstance(value, str) or _MODULE_NAME.fullmatch(value) is None:
                    raise ValueError(f"{context}.{field} must be a dotted module name")
                paths.append(self._module_paths(root, {"modules": [value]}, context)[0])
            if paths[0] == paths[1]:
                raise ValueError(f"{context} cannot select its own module as implementation")
            selector = self._target_selector(entry, context)
            self._require_platform_directories((entry["implementation"],), selector, context)
            provider = ModuleProvider(
                *paths,
                selector.operating_systems,
                selector.architectures,
                selector.environments,
            )
            if any(provider.overlaps(previous) for previous in providers):
                raise ValueError(f"{context} overlaps a provider for the same module and target")
            providers.append(provider)
        return tuple(providers)

    def auxiliary_entries(self, manifest: Mapping, path: str) -> tuple[NativeDeclaration, ...]:
        native = manifest.get("native", {})
        if not isinstance(native, dict):
            raise ValueError(f"package manifest {path!r} [native] must be a table")
        entries = native.get("auxiliary-executables", [])
        if entries == []:
            return ()
        return self.native(
            {"native": {"auxiliary-executables": entries}},
            os.path.dirname(path),
            manifest.get("package", {}).get("name", ""),
            path,
        )

    def exported_modules(self, manifest: Mapping, path: str) -> tuple[str, ...] | None:
        package = manifest.get("package", {})
        if "exports" not in package:
            return None
        exports = self._module_paths(
            os.path.dirname(path), package, f"package manifest {path!r} package", field="exports", allow_empty=True
        )
        if set(exports) & {item.value for item in self.auxiliary_entries(manifest, path)}:
            raise ValueError(f"package manifest {path!r} cannot export an executable entry")
        return exports

    def prelude_modules(self, manifest: Mapping, path: str) -> tuple[str, ...]:
        package = manifest.get("package", {})
        if "prelude" not in package:
            return ()
        return self._module_paths(
            os.path.dirname(path), package, f"package manifest {path!r} package", field="prelude", allow_empty=True
        )

    def dependencies(self, manifest: Mapping, path: str) -> dict[str, Mapping]:
        dependencies = manifest.get("dependencies", {})
        if not isinstance(dependencies, dict):
            raise ValueError(f"package manifest {path!r} [dependencies] must be a table")
        validated = {}
        for alias, specification in dependencies.items():
            self._identifier(alias, f"package manifest {path!r} dependency alias")
            if not isinstance(specification, dict):
                raise ValueError(f"dependency {alias!r} in {path!r} must be an inline table")
            source_fields = set(specification) & {"path", "git"}
            if len(source_fields) != 1:
                raise ValueError(f"dependency {alias!r} in {path!r} must specify exactly one of path or git")
            if "path" in specification:
                self._reject_unknown(specification, frozenset({"path"}), f"dependency {alias!r} in {path!r}")
                value = specification["path"]
                if not isinstance(value, str) or not value:
                    raise ValueError(f"dependency {alias!r} in {path!r} path must be non-empty text")
                if os.path.isabs(value):
                    raise ValueError(f"dependency {alias!r} in {path!r} path must be relative")
            else:
                self._reject_unknown(
                    specification,
                    frozenset({"git", "rev", "tag", "branch"}),
                    f"dependency {alias!r} in {path!r}",
                )
                if not isinstance(specification["git"], str) or not specification["git"]:
                    raise ValueError(f"dependency {alias!r} in {path!r} git must be non-empty text")
                refs = [field for field in ("rev", "tag", "branch") if field in specification]
                if len(refs) > 1:
                    raise ValueError(f"dependency {alias!r} in {path!r} may specify only one Git ref")
                if refs and (not isinstance(specification[refs[0]], str) or not specification[refs[0]]):
                    raise ValueError(f"dependency {alias!r} in {path!r} Git ref must be non-empty text")
            validated[alias] = specification
        return validated

    def native(self, manifest: Mapping, root: str, package: str, path: str) -> tuple[NativeDeclaration, ...]:
        native = manifest.get("native", {})
        if not isinstance(native, dict):
            raise ValueError(f"package manifest {path!r} [native] must be a table")
        self._reject_unknown(native, self._NATIVE_FIELDS, f"package manifest {path!r} [native]")
        declarations: list[NativeDeclaration] = []
        for field in sorted(self._NATIVE_FIELDS - {"bindings"}):
            entries = native.get(field, [])
            if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
                raise ValueError(f"package manifest {path!r} native.{field} must be an array of tables")
            for index, entry in enumerate(entries):
                context = f"package manifest {path!r} native.{field}[{index}]"
                selector = self._target_selector(entry, context)
                operating_systems = selector.operating_systems
                architectures = selector.architectures
                modules = self._module_paths(root, entry, context)
                self._require_platform_directories(entry.get("modules", []), selector, context)
                predicate_fields = frozenset({"os", "arch", "env", "modules"})
                if field == "auxiliary-executables":
                    self._reject_unknown(entry, predicate_fields | {"path", "kind", "protocol", "requires"}, context)
                    if entry.get("kind") != "windows-daemon-supervisor":
                        raise ValueError(f"{context}.kind must be windows-daemon-supervisor")
                    if operating_systems != ("windows",):
                        raise ValueError(f'{context} must select os = ["windows"]')
                    protocol = entry.get("protocol")
                    if type(protocol) is not int or protocol != 1:
                        raise ValueError(f"{context}.protocol must be integer 1")
                    requires = entry.get("requires")
                    if (
                        not isinstance(requires, list)
                        or not requires
                        or not all(isinstance(name, str) and _IDENTIFIER.fullmatch(name) for name in requires)
                        or len(set(requires)) != len(requires)
                    ):
                        raise ValueError(f"{context}.requires must be distinct runtime helper names")
                    for name in requires:
                        if name not in self._RUNTIME_FUNCTIONS:
                            raise ValueError(f"{context}.requires names unknown runtime helper {name!r}")
                    value = self._inside_path(root, entry.get("path"), f"{context}.path", directory=False)
                    if not value.endswith(".btrc"):
                        raise ValueError(f"{context}.path must name a BTRC executable source")
                    owner = os.path.dirname(value)
                    while owner != os.path.realpath(root):
                        if os.path.exists(os.path.join(owner, "btrc.toml")):
                            raise ValueError(f"{context}.path must belong to the declaring package")
                        owner = os.path.dirname(owner)
                    declaration = NativeDeclaration(
                        "auxiliary-executable",
                        package,
                        value,
                        operating_systems=operating_systems,
                        architectures=architectures,
                        modules=modules,
                        environments=selector.environments,
                        auxiliary=NativeAuxiliaryExecutable(entry["kind"], protocol, tuple(sorted(requires))),
                    )
                elif field == "abi-headers":
                    self._reject_unknown(entry, predicate_fields | {"name", "source", "atomics", "aliases"}, context)
                    name = self._identifier(entry.get("name"), f"{context}.name")
                    source = entry.get("source")
                    if not isinstance(source, str) or not _MODULE_NAME.fullmatch(source):
                        raise ValueError(f"{context}.source must name an imported module")
                    for key in ("atomics", "aliases"):
                        values = entry.get(key, [])
                        if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
                            raise ValueError(f"{context}.{key} must be an array of strings")
                    declaration = NativeDeclaration(
                        "abi-header", package, name, source,
                        operating_systems=operating_systems, architectures=architectures,
                        modules=modules, environments=selector.environments,
                        abi_atomics=tuple(entry.get("atomics", ())), abi_aliases=tuple(entry.get("aliases", ())),
                    )
                elif field == "toolkits":
                    declaration = self._toolkit(root, package, entry, selector, modules, context)
                elif field == "sources":
                    self._reject_unknown(
                        entry,
                        predicate_fields | {"path", "language", "standard"},
                        context,
                    )
                    language = entry.get("language")
                    standard = entry.get("standard")
                    if language not in _NATIVE_SOURCE_STANDARDS:
                        raise ValueError(f"{context}.language is unsupported")
                    if standard not in _NATIVE_SOURCE_STANDARDS[language]:
                        raise ValueError(f"{context}.standard is unsupported for {language}")
                    if language == "rc" and operating_systems != ("windows",):
                        raise ValueError(f'{context} in rc must select os = ["windows"]')
                    value = self._inside_path(root, entry.get("path"), f"{context}.path", directory=False)
                    declaration = NativeDeclaration(
                        "source",
                        package,
                        value,
                        language=language,
                        standard=standard,
                        operating_systems=operating_systems,
                        architectures=architectures,
                        modules=modules,
                        environments=selector.environments,
                    )
                elif field == "headers" and "dependency" in entry:
                    self._reject_unknown(entry, predicate_fields | {"path", "dependency"}, context)
                    alias = self._identifier(entry["dependency"], f"{context}.dependency")
                    relative = entry.get("path")
                    if (
                        not isinstance(relative, str)
                        or "\\" in relative
                        or ":" in relative
                        or any(part in {"", ".", ".."} for part in relative.split("/"))
                        or not relative.lower().endswith((".h", ".hh", ".hpp", ".hxx", ".inc"))
                    ):
                        raise ValueError(f"{context}.path must name a portable dependency header")
                    declaration = NativeDeclaration(
                        "header-import",
                        package,
                        relative,
                        alias,
                        operating_systems=operating_systems,
                        architectures=architectures,
                        modules=modules,
                        environments=selector.environments,
                    )
                elif field in {"headers", "include-directories"}:
                    self._reject_unknown(entry, predicate_fields | {"path"}, context)
                    kind = "header" if field == "headers" else "include-directory"
                    value = self._inside_path(
                        root,
                        entry.get("path"),
                        f"{context}.path",
                        directory=field == "include-directories",
                    )
                    declaration = NativeDeclaration(
                        kind,
                        package,
                        value,
                        operating_systems=operating_systems,
                        architectures=architectures,
                        modules=modules,
                        environments=selector.environments,
                    )
                elif field == "defines":
                    self._reject_unknown(entry, predicate_fields | {"name", "value"}, context)
                    name = self._identifier(entry.get("name"), f"{context}.name")
                    value = entry.get("value")
                    if not isinstance(value, str):
                        raise ValueError(f"{context}.value must be text")
                    declaration = NativeDeclaration(
                        "define",
                        package,
                        name,
                        detail=value,
                        operating_systems=operating_systems,
                        architectures=architectures,
                        modules=modules,
                        environments=selector.environments,
                    )
                else:
                    self._reject_unknown(entry, predicate_fields | {"name"}, context)
                    name = entry.get("name")
                    if not isinstance(name, str) or _NATIVE_NAME.fullmatch(name) is None:
                        raise ValueError(f"{context}.name contains unsupported characters")
                    declaration = NativeDeclaration(
                        self._NAMED_KINDS[field],
                        package,
                        name,
                        operating_systems=operating_systems,
                        architectures=architectures,
                        modules=modules,
                        environments=selector.environments,
                    )
                if any(declaration.same_identity(existing) for existing in declarations):
                    raise ValueError(f"{context} duplicates an earlier native declaration")
                declarations.append(declaration)
        return tuple(sorted(declarations))

    _TOOLKIT_NAME = re.compile(r"^[a-z0-9]{1,32}$")
    _TOOLKIT_SYSTEMS = frozenset({"linux", "windows"})

    def _toolkit(
        self,
        root: str,
        package: str,
        entry: Mapping,
        selector: TargetSelector,
        modules: tuple[str, ...],
        context: str,
    ) -> NativeDeclaration:
        """A `[[native.toolkits]]` entry: a shim toolkit module for Linux or Windows."""
        self._reject_unknown(
            entry,
            frozenset(
                {"os", "arch", "env", "modules", "name", "language", "standard", "sources", "pkg-config", "libraries"}
            ),
            context,
        )
        name = entry.get("name")
        if not isinstance(name, str) or self._TOOLKIT_NAME.fullmatch(name) is None:
            raise ValueError(f"{context}.name must be 1 to 32 lowercase letters and digits")
        if not selector.operating_systems or not set(selector.operating_systems) <= self._TOOLKIT_SYSTEMS:
            raise ValueError(f"{context} must select os from linux and windows")
        language = entry.get("language")
        standard = entry.get("standard")
        if language not in {"c", "c++"}:
            raise ValueError(f"{context}.language must be c or c++")
        if standard not in _SOURCE_STANDARDS[language]:
            raise ValueError(f"{context}.standard is unsupported for {language}")
        sources = entry.get("sources")
        if not isinstance(sources, list) or not sources:
            raise ValueError(f"{context}.sources must name the module's sources")
        paths = tuple(
            self._inside_path(root, source, f"{context}.sources[{index}]", directory=False)
            for index, source in enumerate(sources)
        )
        if len(set(paths)) != len(paths):
            raise ValueError(f"{context}.sources must be distinct")
        named = []
        for field in ("pkg-config", "libraries"):
            values = entry.get(field, [])
            if (
                not isinstance(values, list)
                or not all(isinstance(value, str) and _NATIVE_NAME.fullmatch(value) for value in values)
                or len(set(values)) != len(values)
            ):
                raise ValueError(f"{context}.{field} must be distinct names")
            named.append(tuple(sorted(values)))
        return NativeDeclaration(
            "toolkit",
            package,
            name,
            language=language,
            standard=standard,
            operating_systems=selector.operating_systems,
            architectures=selector.architectures,
            modules=modules,
            environments=selector.environments,
            toolkit=NativeToolkit(language, standard, tuple(sorted(paths)), named[0], named[1]),
        )

    def _unmanaged_handle_bindings(self, value, symbols, resources, context, language):
        """Raw handles whose selected lifetime operation BTRC may call directly.

        A Core Foundation run-loop timer held in plain data is released with
        CFRelease while other bindings manage CF objects through the same
        function. Only a call passing exactly such a handle is admitted; the
        operation stays reserved everywhere else.
        """
        location = f"{context}.unmanaged-handles"
        if not isinstance(value, dict):
            raise ValueError(f"{location} must map selected handle typedefs to their release")
        if value and language != "c":
            raise ValueError(f"{location} requires a C binding")
        managed = {resource.name for resource in resources}
        handles = []
        for handle, facts in sorted(value.items()):
            where = f"{location}.{handle}"
            if not isinstance(facts, dict):
                raise ValueError(f"{where} must declare its release")
            self._reject_unknown(facts, frozenset({"release"}), where)
            release = facts.get("release")
            if (
                handle not in symbols
                or handle in managed
                or not isinstance(release, str)
                or release not in symbols
                or release == handle
            ):
                raise ValueError(
                    f"{where} requires a selected record-pointer typedef that is not a resource and a selected release"
                )
            handles.append((handle, release))
        return tuple(handles)

    def _callback_bindings(self, values, symbols, context, language) -> tuple[NativeCallbackBinding, ...]:
        if not isinstance(values, dict):
            raise ValueError(f"{context}.callbacks must map function.parameter names to callback facts")
        callbacks = []
        for parameter, value in sorted(values.items()):
            self._resource_functions([parameter], symbols, context, "callbacks", parameters=True)
            location = f"{context}.callbacks.{parameter}"
            if not isinstance(value, dict):
                raise ValueError(f"{location} must be a callback declaration")
            self._reject_unknown(
                value,
                frozenset(
                    {
                        "context",
                        "context-index",
                        "interface",
                        "lifetime",
                        "failure",
                        "executor",
                        "unregister",
                        "activation-failure",
                        "cancellation",
                        "methods",
                        "method-names",
                        "super-admission",
                        "slot-getter",
                        "action-setter",
                        "action-getter",
                        "action-parameter",
                        "owned-arguments",
                        "field",
                        "name",
                        "record",
                        "size",
                        "owner",
                        "invocation",
                        "operations",
                        "scope",
                        "registration-status",
                        "unregister-status",
                        "captured-handles",
                        "terminal",
                        "superclass",
                        "overrides",
                        "blocking",
                    }
                ),
                location,
            )
            has_context = "context" in value or "context-index" in value
            context_names = value.get("context", [])
            if not isinstance(context_names, list):
                context_names = [context_names]
            context_names = tuple(sorted(self._identifier(name, f"{location}.context") for name in context_names))
            interface = self._identifier(value.get("interface"), f"{location}.interface")
            indices = value.get("context-index", [])
            if not isinstance(indices, list):
                indices = [indices]
            if any(type(index) is not int or index < 0 or index > 999999999 for index in indices):
                raise ValueError(f"{location}.context-index must be a nonnegative native parameter index")
            if (
                len(context_names) != len(indices)
                or len(set(context_names)) != len(context_names)
                or len(set(indices)) != len(indices)
                or ((has_context or language == "c") and not indices)
            ):
                raise ValueError(f"{location}: context/context-index require equally sized nonempty distinct slots")
            lifetime = value.get("lifetime")
            if lifetime not in {"call", "stored", "one-shot", "instantiated"}:
                raise ValueError(f"{location}.lifetime requires call, stored, one-shot or instantiated")
            scope = value.get("scope", "")
            terminal = value.get("terminal", "")
            superclass = value.get("superclass", "")
            overrides = value.get("overrides", [])
            # A subclass adapter maps the implicit self of its superclass's
            # designated initializer: BTRC creates the instance there.
            subclass = parameter.rsplit(".", 1)[1] == "self"
            admission = value.get("super-admission", {})
            if "super-admission" in value:
                if not isinstance(admission, dict) or not admission:
                    raise ValueError(f"{location}.super-admission requires a nonempty method table")
                if lifetime != "instantiated" or not subclass or scope != "instance":
                    raise ValueError(f"{location}.super-admission requires a designated-initializer instance adapter")
                if value.get("cancellation") != "entry-barrier":
                    raise ValueError(f"{location}.super-admission requires cancellation entry-barrier")
                if any(key in value for key in ("methods", "terminal", "method-names")):
                    raise ValueError(f"{location}.super-admission cannot combine methods, terminal or method-names")
                if (
                    not isinstance(overrides, list)
                    or any(not isinstance(method, str) for method in overrides)
                    or set(admission) != set(overrides)
                ):
                    raise ValueError(f"{location}.super-admission must map every override exactly once")
                names = set()
                for hooks in admission.values():
                    if (
                        not isinstance(hooks, dict)
                        or not {"before", "after"} <= set(hooks)
                        or set(hooks) - {"before", "after", "refused-result", "before-arguments"}
                    ):
                        raise ValueError(f"{location}.super-admission requires before and after names")
                    if "refused-result" in hooks and type(hooks["refused-result"]) is not bool:
                        raise ValueError(f"{location}.super-admission refused-result must be a bool")
                    if hooks.get("before-arguments", "all") not in ("all", "none"):
                        raise ValueError(f"{location}.super-admission before-arguments must be all or none")
                    for name in (hooks["before"], hooks["after"]):
                        self._identifier(name, f"{location}.super-admission")
                        if name in names:
                            raise ValueError(f"{location}.super-admission hook names must be distinct")
                        names.add(name)
            if ("superclass" in value or "overrides" in value) and lifetime != "instantiated":
                raise ValueError(f"{location}: superclass and overrides require an instantiated adapter")
            if lifetime == "instantiated":
                # The SDK creates the adapter from a class name (UIApplicationMain)
                # or a class (a scene configuration); the binding only names the
                # protocol methods it answers.
                if language != "objective-c" or has_context:
                    raise ValueError(
                        f"{location}: instantiated adapters require an Objective-C binding without context"
                    )
                if scope not in {"process", "instance"}:
                    raise ValueError(f"{location}.scope requires process or instance")
                if subclass:
                    if "superclass" not in value:
                        raise ValueError(f"{location}: an initializer's self parameter requires superclass")
                    if scope != "instance":
                        raise ValueError(f"{location}: subclass adapters require scope instance")
                # The forms the SDK instantiates (a class name, a Class) may
                # extend an SDK class too, such as a UIResponder app delegate.
                if "overrides" in value and "superclass" not in value:
                    raise ValueError(f"{location}: overrides require superclass")
                if "superclass" in value:
                    superclass = self._identifier(superclass, f"{location}.superclass")
                if "overrides" in value and (
                    not isinstance(overrides, list)
                    or not overrides
                    or any(not isinstance(method, str) or method not in symbols for method in overrides)
                ):
                    raise ValueError(f"{location}.overrides must name selected native methods")
                if len(set(overrides)) != len(overrides):
                    raise ValueError(f"{location}.overrides contains a duplicate value")
                if any(
                    key in value and not (key == "cancellation" and admission)
                    for key in (
                        "unregister",
                        "activation-failure",
                        "cancellation",
                        "slot-getter",
                        "action-setter",
                        "action-getter",
                        "action-parameter",
                        "owned-arguments",
                        "field",
                    )
                ):
                    raise ValueError(
                        f"{location}: instantiated adapters take only methods, scope, terminal, failure and executor"
                    )
                # A subclass adapter may answer only superclass methods.
                methods = value.get("methods", [] if subclass and overrides else None)
                if (
                    not isinstance(methods, list)
                    or (not methods and not (subclass and overrides))
                    or any(not isinstance(method, str) or method not in symbols for method in methods)
                ):
                    raise ValueError(f"{location}.methods must name selected native methods")
                if len(set(methods)) != len(methods):
                    raise ValueError(f"{location}.methods contains duplicate methods")
                if set(methods) & set(overrides):
                    raise ValueError(f"{location}: methods and overrides must be distinct")
                # An instance-scoped adapter releases its receiver after the
                # terminal method; a process root is never released. A subclass
                # instance without one releases it at dealloc.
                if scope == "instance" and "terminal" not in value and not subclass:
                    raise ValueError(f"{location}: instance-scoped instantiated adapters require terminal")
                if scope == "process" and "terminal" in value:
                    raise ValueError(f"{location}.terminal requires scope instance")
                if "terminal" in value and terminal not in (*methods, *overrides):
                    raise ValueError(f"{location}.terminal must name one of methods")
            elif "scope" in value or "terminal" in value:
                raise ValueError(f"{location}: scope and terminal require an instantiated adapter")
            realtime = self._realtime_callback_binding(value, symbols, location, language, lifetime)
            callback_field = self._identifier(value["field"], f"{location}.field") if "field" in value else ""
            if callback_field and (language != "c" or (lifetime != "one-shot" and realtime is None)):
                raise ValueError(f"{location}.field requires a C one-shot callback")
            stored_c = lifetime == "stored" and language == "c" and realtime is None
            if len(indices) > 1 and not callback_field and not stored_c:
                raise ValueError(f"{location}: multiple context slots require a callback field")
            owned_arguments = value.get("owned-arguments", [])
            if "owned-arguments" in value and (language != "c" or lifetime != "one-shot"):
                raise ValueError(f"{location}.owned-arguments requires a C one-shot callback")
            if (
                not isinstance(owned_arguments, list)
                or any(type(index) is not int or index < 0 or index > 999999999 for index in owned_arguments)
                or len(set(owned_arguments)) != len(owned_arguments)
            ):
                raise ValueError(f"{location}.owned-arguments requires distinct nonnegative native parameter indices")
            unregister = value.get("unregister", "")
            activation_failure = value.get("activation-failure", "")
            methods = value.get("methods", [])
            slot_getter = value.get("slot-getter", "")
            action_setter = value.get("action-setter", "")
            action_getter = value.get("action-getter", "")
            action = "action-setter" in value or "action-getter" in value
            action_parameter = value.get("action-parameter", "")
            control_action = "action-parameter" in value
            if control_action:
                # The control keeps every target it is given and calls the
                # compiler's selector; the unregister call names the same pair.
                if lifetime != "stored" or language != "objective-c" or has_context:
                    raise ValueError(f"{location}: control actions require a stored Objective-C callback")
                if action or "methods" in value or "slot-getter" in value:
                    raise ValueError(f"{location}: control actions take no methods, slot-getter or action accessors")
                action_parameter = self._identifier(action_parameter, f"{location}.action-parameter")
                if unregister == parameter.rsplit(".", 1)[0] or activation_failure != "abort":
                    raise ValueError(
                        f"{location}: control actions require a separate unregister and activation-failure abort"
                    )
            if lifetime != "instantiated" and ("methods" in value or "slot-getter" in value or action):
                if lifetime != "stored" or language != "objective-c" or has_context:
                    raise ValueError(f"{location}: delegate methods require a stored Objective-C callback")
                if action:
                    if "methods" in value or any(
                        not isinstance(operation, str) or operation not in symbols
                        for operation in (action_setter, action_getter)
                    ):
                        raise ValueError(
                            f"{location}: actions require selected action-setter/action-getter and no methods"
                        )
                elif (
                    not isinstance(methods, list)
                    or not methods
                    or any(not isinstance(method, str) or method not in symbols for method in methods)
                ):
                    raise ValueError(f"{location}.methods must name selected native methods")
                if len(set(methods)) != len(methods):
                    raise ValueError(f"{location}.methods contains duplicate methods")
                if not isinstance(slot_getter, str) or slot_getter not in symbols:
                    raise ValueError(f"{location}.slot-getter must name a selected native method")
                if unregister != parameter.rsplit(".", 1)[0] or activation_failure != "abort":
                    raise ValueError(
                        f"{location}: delegate cancellation requires its setter and activation-failure abort"
                    )
            if lifetime == "stored":
                if language not in {"objective-c", "c"} and realtime is None:
                    raise ValueError(f"{location}: stored callbacks require C functions or Objective-C blocks")
                if not isinstance(unregister, str) or unregister not in symbols:
                    raise ValueError(f"{location}.unregister must name a selected native method")
                if not isinstance(activation_failure, str) or activation_failure not in {"unpublished", "abort"}:
                    raise ValueError(f"{location}.activation-failure requires unpublished or abort")
                if value.get("cancellation") != "entry-barrier":
                    raise ValueError(f"{location}.cancellation requires entry-barrier")
            elif lifetime == "one-shot":
                if "unregister" in value or (language == "objective-c" and has_context):
                    raise ValueError(f"{location}: one-shot requires an Objective-C block without unregister/context")
                if not isinstance(activation_failure, str) or activation_failure not in {"unpublished", "abort"}:
                    raise ValueError(f"{location}.activation-failure requires unpublished or abort")
                if value.get("cancellation") != "abandon":
                    raise ValueError(f"{location}: one-shot cancellation requires abandon")
            elif lifetime != "instantiated" and any(
                key in value for key in ("unregister", "activation-failure", "cancellation")
            ):
                raise ValueError(f"{location}: cancellation facts require a stored callback")
            statuses = {"nonzero", "positive", "nonnegative", "zero"}
            registration_status = value.get("registration-status", "")
            unregister_status = value.get("unregister-status", "")
            captured_handles = value.get("captured-handles", [])
            if not stored_c and any(key in value for key in ("registration-status", "unregister-status")):
                raise ValueError(f"{location}: registration and unregister facts require a stored C registration")
            if not stored_c and not control_action and "captured-handles" in value:
                raise ValueError(f"{location}: captured-handles requires a stored C registration or control action")
            if stored_c or control_action:
                if (registration_status and registration_status not in statuses) or (
                    unregister_status and unregister_status not in statuses
                ):
                    raise ValueError(f"{location}: statuses require nonzero, positive, nonnegative or zero")
                if (
                    not isinstance(captured_handles, list)
                    or len(set(captured_handles)) != len(captured_handles)
                    or any(
                        not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name)
                        for name in captured_handles
                    )
                ):
                    raise ValueError(f"{location}.captured-handles must list distinct registration parameters")
                if stored_c and not has_context:
                    raise ValueError(f"{location}: a stored C registration requires its context slots")
            if value.get("failure") != "abort":
                raise ValueError(f"{location}.failure currently requires abort")
            # A stored Objective-C block may be bound to the main thread, as a
            # main-queue notification observer is (native-interop-ownership.md
            # section 1, rules 3 and 4): registration and every entry are
            # checked there, and a final holder release elsewhere is posted to it.
            main_block = (
                value.get("executor") == "main"
                and lifetime == "stored"
                and language == "objective-c"
                and not has_context
                and not control_action
                and not action
                and "methods" not in value
                and "slot-getter" not in value
            )
            if value.get("executor") != "caller" and realtime is None and not main_block:
                raise ValueError(
                    f"{location}.executor currently requires caller, or main for a stored Objective-C block"
                )
            if interface in symbols:
                raise ValueError(f"{location}.interface conflicts with another imported name")
            method_names = value.get("method-names", {})
            if not isinstance(method_names, dict):
                raise ValueError(f"{location}.method-names must be a table")
            if "method-names" in value:
                if language != "objective-c" or not (methods or overrides):
                    raise ValueError(f"{location}.method-names requires Objective-C methods or overrides")
                for symbol, name in method_names.items():
                    if symbol not in methods and symbol not in overrides:
                        raise ValueError(f"{location}.method-names must name selected callback methods or overrides")
                    self._identifier(name, f"{location}.method-names")
            blocking = self._callback_blocking(value, location)
            callbacks.append(
                NativeCallbackBinding(
                    parameter,
                    context_names,
                    tuple(sorted(indices)),
                    interface,
                    lifetime,
                    "abort",
                    value["executor"],
                    unregister,
                    activation_failure,
                    tuple(sorted(methods)),
                    slot_getter,
                    action_setter,
                    action_getter,
                    tuple(sorted(owned_arguments)),
                    callback_field,
                    realtime,
                    scope,
                    registration_status,
                    unregister_status,
                    tuple(captured_handles),
                    action_parameter,
                    terminal,
                    superclass,
                    tuple(sorted(overrides)) if isinstance(overrides, list) else (),
                    tuple(sorted(method_names.items())),
                    tuple(
                        (
                            symbol,
                            hooks["before"],
                            hooks["after"],
                            hooks.get("refused-result"),
                            hooks.get("before-arguments", "all"),
                        )
                        for symbol, hooks in sorted(admission.items())
                    ),
                    blocking,
                )
            )
        return tuple(callbacks)

    _CALLBACK_BLOCKING_CATEGORIES = MappingProxyType(
        {
            "blocking_io": "blocking_io",
            "gpu_wait": "gpu_wait",
            "thread_wait": "thread_wait",
            "heavy_compute": "heavy_compute",
            "process_spawn": "process_spawn",
            "io": "blocking_io",
            "gpuWait": "gpu_wait",
            "threadWait": "thread_wait",
            "compute": "heavy_compute",
            "spawn": "process_spawn",
        }
    )

    @classmethod
    def _callback_blocking(cls, value: Mapping[str, object], location: str) -> str:
        if "blocking" not in value:
            return ""
        raw = value["blocking"]
        if isinstance(raw, str):
            items = [raw]
        elif isinstance(raw, list) and raw and all(isinstance(item, str) for item in raw):
            items = raw
        else:
            raise ValueError(f"{location}.blocking requires one or more of: io, gpuWait, threadWait, compute, spawn")
        categories: list[str] = []
        for item in items:
            mapped = cls._CALLBACK_BLOCKING_CATEGORIES.get(item, "")
            if not mapped:
                raise ValueError(
                    f"{location}.blocking requires one or more of: io, gpuWait, threadWait, compute, spawn"
                )
            if mapped in categories:
                raise ValueError(f"{location}.blocking contains a duplicate category")
            categories.append(mapped)
        return ",".join(categories)

    def _realtime_callback_binding(self, value, symbols, location, language, lifetime):
        fields = {"name", "record", "size", "owner", "invocation", "operations"}
        if value.get("executor") != "realtime":
            if fields.intersection(value):
                raise ValueError(f"{location}: callback operation facts require executor realtime")
            return None
        if (
            language != "c"
            or lifetime != "stored"
            or not fields.issubset(value)
            or not value.get("field")
            or value.get("activation-failure") != "abort"
            or any(
                key in value
                for key in (
                    "methods",
                    "slot-getter",
                    "action-setter",
                    "action-getter",
                    "action-parameter",
                    "owned-arguments",
                    "blocking",
                )
            )
        ):
            raise ValueError(
                f"{location}: realtime requires a stored C callback record, owner, invocation and operations"
            )
        selected = {field: self._identifier(value[field], f"{location}.{field}") for field in fields - {"operations"}}
        if (
            selected["record"] not in symbols
            or selected["name"] in symbols
            or selected["invocation"] in symbols
            or len({selected["name"], selected["invocation"], value.get("interface")}) != 3
            or selected["size"] == selected["owner"]
        ):
            raise ValueError(f"{location}: realtime callback names or selected record conflict")
        operations = value["operations"]
        if not isinstance(operations, dict) or not operations:
            raise ValueError(f"{location}.operations requires named selected function.parameter pairs")
        for name, parameter in operations.items():
            self._identifier(name, f"{location}.operations")
            self._resource_functions([parameter], symbols, location, "operations", parameters=True)
        return NativeRealtimeCallbackBinding(**selected, operations=tuple(sorted(operations.items())))

    def _string_view_bindings(self, values, symbols, context, language):
        if not isinstance(values, dict) or (values and language != "c"):
            raise ValueError(f"{context}.string-views must map selected C records to text facts")
        bindings = []
        for name, value in sorted(values.items()):
            self._identifier(name, f"{context}.string-views")
            if name not in symbols or not isinstance(value, dict):
                raise ValueError(f"{context}.string-views must map selected C records to text facts")
            location = f"{context}.string-views.{name}"
            self._reject_unknown(value, frozenset({"data", "length", "null-length"}), location)
            data = self._identifier(value.get("data"), f"{location}.data")
            length = self._identifier(value.get("length"), f"{location}.length")
            if data == length or value.get("null-length") not in {"zero", "zero-or-max"}:
                raise ValueError(
                    f"{location}: string views require distinct fields and null-length zero or zero-or-max"
                )
            bindings.append(NativeStringViewBinding(name, data, length, value["null-length"]))
        return tuple(bindings)

    def _resource_bindings(self, values, symbols, context, language="c") -> tuple[NativeResourceBinding, ...]:
        if not isinstance(values, dict):
            raise ValueError(f"{context}.resources must map selected typedefs to ownership declarations")
        resources = []
        operations = set()
        aliases = set()
        for name, value in sorted(values.items()):
            if language == "c++":
                location = f"{context}.resources.{name}"
                if name not in symbols or not _NATIVE_SYMBOL.fullmatch(name) or not isinstance(value, dict):
                    raise ValueError(f"{location}: C++ resources require selected SDK classes")
                ownership = value.get("ownership")
                required = {"name", "ownership", "methods"}
                required |= {"constructor", "release"} if ownership == "unique" else {"owner"}
                if ownership not in {"unique", "owner-bound-value"} or set(value) != required:
                    raise ValueError(
                        f"{location}: C++ resources require unique/default/delete or owner-bound-value facts"
                    )
                alias = self._identifier(value["name"], f"{location}.name")
                if alias in aliases or alias in symbols:
                    raise ValueError(f"{location}: C++ resource aliases must be distinct")
                methods = value["methods"]
                if (
                    not isinstance(methods, list)
                    or any(
                        not isinstance(method, str)
                        or not _IDENTIFIER.fullmatch(method.removesuffix("()"))
                        or method.removesuffix("()") in {"create", "close"}
                        for method in methods
                    )
                    or len(methods) != len({method.removesuffix("()") for method in methods})
                ):
                    raise ValueError(f"{location}.methods requires distinct unambiguous public method names")
                constructor, release, owner = (
                    value.get("constructor", ""),
                    value.get("release", ""),
                    value.get("owner", ""),
                )
                if ownership == "unique" and (constructor != "default" or release != "delete"):
                    raise ValueError(f"{location}: C++ unique construction/destruction requires default/delete")
                if ownership == "owner-bound-value" and (
                    not isinstance(owner, str)
                    or owner == name
                    or owner not in values
                    or not isinstance(values[owner], dict)
                    or values[owner].get("ownership") != "unique"
                ):
                    raise ValueError(f"{location}: owner-bound values require a selected unique originating document")
                aliases.add(alias)
                resources.append(
                    NativeResourceBinding(
                        name,
                        ownership,
                        "",
                        release,
                        alias=alias,
                        constructor=constructor,
                        owner=owner,
                        methods=tuple(sorted(methods)),
                    )
                )
                continue
            if (
                name not in symbols
                or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) is None
                or not isinstance(value, dict)
            ):
                raise ValueError(f"{context}.resources must map selected typedefs to ownership declarations")
            location = f"{context}.resources.{name}"
            self._reject_unknown(
                value,
                frozenset(
                    {
                        "ownership",
                        "retain",
                        "release",
                        "release-consumption",
                        "cleanup-status",
                        "type-query",
                        "type-tag",
                        "storage",
                        "table",
                        "dispatch",
                        "iid",
                        "base",
                        "release-executor",
                    }
                ),
                location,
            )
            ownership = value.get("ownership")
            if ownership not in {"reference-counted", "unique", "com"}:
                raise ValueError(f"{location}.ownership requires reference-counted, unique or com")
            if ownership == "com":
                resources.append(self._com_resource(name, value, values, symbols, location))
                continue
            if "iid" in value or "base" in value:
                raise ValueError(f"{location}: iid and base require a com resource")
            self._release_executor(value, location, ownership)
            if ownership == "unique" and "retain" in value:
                raise ValueError(f"{location}: unique resources must not declare retain")
            storage = value.get("storage", "")
            if "storage" in value and (storage != "inline" or ownership != "unique"):
                raise ValueError(f"{location}: storage requires inline unique ownership")
            consumption = value.get("release-consumption", "")
            cleanup = value.get("cleanup-status", "")
            if storage and consumption == "success-or-indeterminate":
                raise ValueError(f"{location}: inline storage does not support indeterminate destruction")
            if "release-consumption" in value or "cleanup-status" in value:
                if ownership != "unique" or (consumption, cleanup) not in {
                    ("always", "discard"),
                    ("success-or-indeterminate", "abort"),
                }:
                    raise ValueError(
                        f"{location}: status release requires unique and matching release-consumption/cleanup-status: always/discard or success-or-indeterminate/abort"
                    )
            retain, release = value.get("retain", ""), value.get("release")
            dispatch = self._dispatch_table(value, location, ownership, storage) if "dispatch" in value else None
            if dispatch is not None and dispatch.release:
                # The table's own release slot is the destructor.
                if "release" in value or consumption:
                    raise ValueError(f"{location}: a dispatch release slot replaces the resource release function")
                release = ""
            for operation in (
                ()
                if dispatch is not None and dispatch.release
                else (release,)
                if ownership == "unique"
                else (retain, release)
            ):
                if (
                    not isinstance(operation, str)
                    or operation not in symbols
                    or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", operation) is None
                ):
                    raise ValueError(f"{location}: retain/release must name selected functions")
                operations.add(operation)
            if retain == release and release:
                raise ValueError(f"{location}: lifetime operations must be distinct")
            query, tag = value.get("type-query", ""), value.get("type-tag", "")
            if "type-query" in value or "type-tag" in value:
                if ownership != "reference-counted" or query not in symbols or tag not in symbols or query == tag:
                    raise ValueError(
                        f"{location}: type-query/type-tag require distinct selected functions on a reference-counted resource"
                    )
            table = self._callback_table(value, symbols, location, ownership, storage) if "table" in value else None
            if table is not None and dispatch is not None:
                raise ValueError(f"{location}: a resource either implements a table or dispatches through one")
            resources.append(
                NativeResourceBinding(
                    name,
                    ownership,
                    retain,
                    release,
                    consumption,
                    cleanup,
                    query,
                    tag,
                    storage,
                    table=table,
                    dispatch=dispatch,
                )
            )
        if operations.intersection(values):
            raise ValueError(f"{context}: lifetime operations must be distinct from resource types")
        return tuple(resources)

    # The closed executor vocabulary (native-interop-ownership.md section 1, rule 3).
    _RELEASE_EXECUTORS = frozenset({"caller", "main", "main-context", "apartment", "any"})

    def _release_executor(self, value, location, ownership):
        """A resource's final-release executor: today only a COM interface declares one, `apartment`."""
        executor = value.get("release-executor", "")
        if "release-executor" in value and executor not in self._RELEASE_EXECUTORS:
            raise ValueError(f"{location}.release-executor must be caller, main, main-context, apartment or any")
        if ("release-executor" in value or ownership == "com") and (ownership != "com" or executor != "apartment"):
            raise ValueError(f"{location}.release-executor currently requires apartment on a com resource")
        return executor

    def _com_resource(self, name, value, values, symbols, location):
        """A COM interface record whose AddRef, Release and QueryInterface are its lpVtbl slots 0-2."""
        if set(value) - {"ownership", "iid", "base", "release-executor", "dispatch"}:
            raise ValueError(f"{location}: com resources take AddRef, Release and QueryInterface from lpVtbl")
        iid = value.get("iid")
        if not isinstance(iid, str) or _IDENTIFIER.fullmatch(iid) is None or iid not in symbols:
            raise ValueError(f"{location}: com resources require a selected iid")
        base = value.get("base", "")
        if "base" in value and (
            not isinstance(base, str)
            or base == name
            or not isinstance(values.get(base), dict)
            or values[base].get("ownership") != "com"
        ):
            raise ValueError(f"{location}: com base requires another com resource of the binding")
        visited, current = {name}, base
        while current:
            if current in visited:
                raise ValueError(f"{location}: com base chain must not be cyclic")
            visited.add(current)
            following = values[current].get("base", "")
            current = following if isinstance(following, str) and isinstance(values.get(following), dict) else ""
        executor = self._release_executor(value, location, "com")
        dispatch = self._dispatch_table(value, location, "com", "") if "dispatch" in value else None
        return NativeResourceBinding(
            name, "com", "", "", dispatch=dispatch, iid=iid, base=base, release_executor=executor
        )

    def _dispatch_table(self, value, location, ownership, storage):
        dispatch = value["dispatch"]
        location = f"{location}.dispatch"
        if ownership not in {"unique", "com"} or storage or not isinstance(dispatch, dict):
            raise ValueError(f"{location} requires a unique pointer resource and a dispatch declaration")
        self._reject_unknown(
            dispatch,
            frozenset({"table", "context", "context-index", "executor", "failure", "methods", "release"}),
            location,
        )
        for key in ("table", "methods", "executor", "failure"):
            if key not in dispatch:
                raise ValueError(f"{location} requires table, methods, executor and failure")
        table = self._identifier(dispatch["table"], f"{location}.table")
        index = dispatch.get("context-index", 0)
        if type(index) is not int or index < 0 or index > 999999999:
            raise ValueError(f"{location}.context-index must be a nonnegative native parameter index")
        # A COM method runs on its apartment's thread; a C table on its creating thread.
        executor = "apartment" if ownership == "com" else "caller"
        if dispatch["executor"] != executor:
            raise ValueError(f"{location}.executor currently requires {executor}")
        if dispatch["failure"] != "abort":
            raise ValueError(f"{location}.failure currently requires abort")
        methods = dispatch["methods"]
        if not isinstance(methods, dict) or not methods:
            raise ValueError(f"{location}.methods must map BTRC method names to table slots")
        projected = tuple(
            (self._identifier(method, f"{location}.methods"), self._identifier(slot, f"{location}.methods.{method}"))
            for method, slot in sorted(methods.items())
        )
        reserved = {"sameObject"} if ownership == "com" else {"close", "isOpen"}
        if any(method in reserved for method, _ in projected):
            raise ValueError(f"{location}.methods cannot shadow resource operations")
        context = self._identifier(dispatch["context"], f"{location}.context") if "context" in dispatch else ""
        release = self._identifier(dispatch["release"], f"{location}.release") if "release" in dispatch else ""
        if ownership == "com":
            if table != "lpVtbl":
                raise ValueError(f"{location}: com dispatch requires table = lpVtbl")
            if context or release or index != 0:
                raise ValueError(f"{location}: com dispatch passes the object first and releases through Release")
            if any(slot in {"QueryInterface", "AddRef", "Release"} for _, slot in projected):
                raise ValueError(f"{location}: com dispatch cannot map the IUnknown slots")
        slots = [slot for _, slot in projected] + ([release] if release else [])
        if len(set(slots)) != len(slots):
            raise ValueError(f"{location}: method and release slots must be distinct")
        if context and context == table:
            raise ValueError(f"{location}: the context and table fields must be distinct")
        return NativeDispatchTable(table, index, projected, context, release)

    @staticmethod
    def _dispatched_method(name, resources):
        """Whether `name` is "<R>.<method>", a mapped method of a dispatching COM resource."""
        resource, _, method = name.partition(".")
        return any(
            candidate.name == resource
            and candidate.ownership == "com"
            and candidate.dispatch is not None
            and method in dict(candidate.dispatch.methods)
            for candidate in resources
        )

    def _status_result_bindings(self, values, resources, context):
        """Dispatched COM methods whose failing HRESULT throws (F1)."""
        if not isinstance(values, dict):
            raise ValueError(f"{context}.status-results must map dispatched methods to status kinds")
        for name, kind in sorted(values.items()):
            if not isinstance(name, str) or not self._dispatched_method(name, resources):
                raise ValueError(f"{context}.status-results currently requires a dispatched com method R.method")
            if kind != "hresult":
                raise ValueError(f"{context}.status-results kind must be hresult")
        return tuple(sorted(values.items()))

    # The COM allocators a copied output may name, each freeing what it allocated.
    _COM_ALLOCATORS = frozenset({"SysFreeString", "CoTaskMemFree"})

    def _copied_output_bindings(self, values, resources, symbols, status_results, context):
        """UTF-16 strings a dispatched COM method returns through an [out] slot.

        Each `"<R>.<method>.<parameter>"` names a BSTR (`free = "SysFreeString"`)
        or CoTaskMemAlloc string (`free = "CoTaskMemFree"`) that the adapter
        copies into a BTRC string and frees itself. The method reports failure
        through status-results (native-interop-ownership.md section 2.4).
        """
        if not isinstance(values, dict):
            raise ValueError(f"{context}.copied-outputs must map dispatched method parameters to copies")
        copies = []
        methods = set()
        for parameter, value in sorted(values.items()):
            method, _, output = parameter.rpartition(".")
            if (
                parameter.count(".") != 2
                or _IDENTIFIER.fullmatch(output) is None
                or not self._dispatched_method(method, resources)
            ):
                raise ValueError(
                    f"{context}.copied-outputs currently requires a dispatched com method R.method.parameter"
                )
            if not isinstance(value, dict) or set(value) != {"encoding", "free"}:
                raise ValueError(f"{context}.copied-outputs requires exactly encoding and free")
            if value["encoding"] != "utf-16":
                raise ValueError(f"{context}.copied-outputs encoding must be utf-16")
            free = value["free"]
            if free not in self._COM_ALLOCATORS:
                raise ValueError(f"{context}.copied-outputs free must be SysFreeString or CoTaskMemFree")
            if free not in symbols:
                raise ValueError(f"{context}.copied-outputs free {free} must be a selected function")
            if method in methods:
                raise ValueError(f"{context}.copied-outputs requires one output per method")
            if method not in dict(status_results):
                raise ValueError(f"{context}.copied-outputs requires status-results on its method")
            methods.add(method)
            copies.append((parameter, free))
        return tuple(copies)

    _COM_SINK_FIELDS = frozenset(
        {"name", "interface", "register", "unregister", "executor", "failure", "activation-failure", "cancellation"}
    )

    def _com_sink_bindings(self, values, resources, symbols, context):
        """BTRC receivers behind generated COM sinks (native-interop-ownership.md section 2.4, M2).

        The key names a selected `com` resource: the sink answers its IID and
        its bases', checked against its own table. `register` and `unregister`
        are the source's dispatched Advise and Unadvise methods.
        """
        if not isinstance(values, dict):
            raise ValueError(f"{context}.com-sinks must map com resources to sink declarations")
        named = {resource.name: resource for resource in resources}
        sinks = []
        identifiers = set()
        declared = set()
        for name, value in sorted(values.items()):
            location = f"{context}.com-sinks.{name}"
            resource = named.get(name)
            if resource is None or resource.ownership != "com":
                raise ValueError(f"{location}: com-sinks requires a com resource of the binding")
            if not isinstance(value, dict):
                raise ValueError(f"{location} must be a sink declaration")
            self._reject_unknown(value, self._COM_SINK_FIELDS, location)
            missing = sorted(self._COM_SINK_FIELDS - set(value))
            if missing:
                raise ValueError(f"{location} requires {missing[0]}")
            factory = self._identifier(value["name"], f"{location}.name")
            interface = self._identifier(value["interface"], f"{location}.interface")
            if factory == interface or {factory, interface} & (set(symbols) | identifiers):
                raise ValueError(f"{location}: the factory and interface names must be distinct from selected symbols")
            identifiers.update((factory, interface))
            register, unregister = value["register"], value["unregister"]
            if (
                not isinstance(register, str)
                or not isinstance(unregister, str)
                or not self._dispatched_method(register, resources)
                or not self._dispatched_method(unregister, resources)
                or register.partition(".")[0] != unregister.partition(".")[0]
                or register == unregister
            ):
                raise ValueError(
                    f"{location}: register and unregister require two methods of one dispatching com resource"
                )
            if value["executor"] != "apartment":
                raise ValueError(f"{location}.executor currently requires apartment")
            if value["failure"] != "abort":
                raise ValueError(f"{location}.failure currently requires abort")
            if value["activation-failure"] not in {"unpublished", "abort"}:
                raise ValueError(f"{location}.activation-failure requires unpublished or abort")
            if value["cancellation"] != "entry-barrier":
                raise ValueError(f"{location}.cancellation requires entry-barrier")
            # QueryInterface answers IID_IUnknown, the sink's IID and its bases'.
            if "IID_IUnknown" not in symbols:
                raise ValueError(f"{location}: a com sink answers IID_IUnknown, which the binding must select")
            # Each sink is the only one answering its own IID, and its chain
            # names each IID once.
            chain, current = [], resource
            while current is not None:
                if current.iid in chain or (current is resource and current.iid in declared):
                    raise ValueError(f"{location}: duplicate sink IID {current.iid}")
                chain.append(current.iid)
                current = named.get(current.base) if current.base else None
            declared.add(resource.iid)
            sinks.append(
                NativeComSinkBinding(name, factory, interface, register, unregister, value["activation-failure"])
            )
        return tuple(sinks)

    def _callback_table(self, value, symbols, location, ownership, storage):
        table = value["table"]
        location = f"{location}.table"
        if ownership != "unique" or storage or not isinstance(table, dict):
            raise ValueError(f"{location} requires a unique pointer resource and a table declaration")
        self._reject_unknown(
            table,
            frozenset(
                {
                    "name",
                    "interface",
                    "context",
                    "context-index",
                    "executor",
                    "failure",
                    "methods",
                    "label",
                    "reopen",
                    "release",
                }
            ),
            location,
        )
        for key in ("name", "interface", "context", "methods", "executor", "failure"):
            if key not in table:
                raise ValueError(f"{location} requires name, interface, context, methods, executor and failure")
        name = self._identifier(table["name"], f"{location}.name")
        interface = self._identifier(table["interface"], f"{location}.interface")
        context = self._identifier(table["context"], f"{location}.context")
        index = table.get("context-index", 0)
        if type(index) is not int or index < 0 or index > 999999999:
            raise ValueError(f"{location}.context-index must be a nonnegative native parameter index")
        executor = table["executor"]
        if executor not in {"caller", "any"}:
            raise ValueError(f"{location}.executor currently requires caller or any")
        if table["failure"] != "abort":
            raise ValueError(f"{location}.failure currently requires abort")
        methods = table["methods"]
        if not isinstance(methods, dict) or not methods:
            raise ValueError(f"{location}.methods must map BTRC method names to callback fields")
        projected = tuple(
            (self._identifier(method, f"{location}.methods"), self._identifier(field, f"{location}.methods.{method}"))
            for method, field in sorted(methods.items())
        )
        optional = {
            key: self._identifier(table[key], f"{location}.{key}") if key in table else ""
            for key in ("label", "reopen", "release")
        }
        fields = [context, *(field for _, field in projected), *(field for field in optional.values() if field)]
        if len(set(fields)) != len(fields):
            raise ValueError(f"{location}: context, method, label, reopen and release fields must be distinct")
        if optional["reopen"] and not optional["label"]:
            raise ValueError(f"{location}.reopen requires a label field to answer")
        if name in symbols or interface in symbols or name == interface:
            raise ValueError(f"{location}: name and interface must be distinct from selected symbols")
        if any(method in {"close", "isOpen"} for method, _ in projected):
            raise ValueError(f"{location}.methods cannot shadow resource operations")
        return NativeCallbackTable(name, interface, context, index, projected, **optional, executor=executor)

    def _initializer_bindings(self, values, binding, context):
        if not isinstance(values, dict):
            raise ValueError(f"{context}.initializers requires selected function tables")
        resources = {resource.name: resource for resource in binding.resources}
        results, owners, projections = set(), set(), []
        for function, value in sorted(values.items()):
            self._resource_functions([function], binding.symbols, context, "initializers")
            if binding.language == "c++":
                if not isinstance(value, dict) or set(value) != {
                    "resource",
                    "result",
                    "success",
                    "status-field",
                    "failure",
                }:
                    raise ValueError("C++ initializer requires resource, result, success, status-field and failure")
                resource, result, success = value["resource"], value["result"], value["success"]
                self._identifier(result, "C++ initializer result")
                self._identifier(value["status-field"], "C++ initializer status-field")
                if (
                    not isinstance(resource, str)
                    or resource not in resources
                    or resources[resource].ownership != "unique"
                    or not function.startswith(resource + "::")
                    or value["failure"] != "destroy"
                ):
                    raise ValueError("C++ initializer requires its unique SDK receiver and failure = destroy")
                if (
                    not isinstance(success, str)
                    or success not in binding.symbols
                    or resource in owners
                    or result in results
                    or result in binding.symbols
                    or result in {item.alias for item in resources.values()}
                ):
                    raise ValueError(
                        "C++ initializer requires one factory per owner, a distinct result and selected success constant"
                    )
                if function.removeprefix(resource + "::") in {
                    method.removesuffix("()") for method in resources[resource].methods
                }:
                    raise ValueError("C++ initialization cannot also expose an instance mutation method")
                projections.append(
                    NativeInitializerBinding(
                        function, resource, "", result, success, status_field=value["status-field"]
                    )
                )
                results.add(result)
                owners.add(resource)
                continue
            if not isinstance(value, dict) or set(value) - {"copied-inputs"} not in (
                {"resource", "parameter", "result", "success", "failure"},
                {"resource", "parameter", "result", "success-nonzero", "failure"},
            ):
                raise ValueError(f"{context}.initializers requires resource, parameter, result, success and failure")
            for field in ("resource", "parameter", "result"):
                self._identifier(value[field], f"{context}.initializers.{field}")
            resource, parameter, result = (value[field] for field in ("resource", "parameter", "result"))
            success = value.get("success", "")
            if "success" in value:
                self._identifier(success, f"{context}.initializers.success")
            elif value["success-nonzero"] is not True:
                raise ValueError("initializer success-nonzero requires true")
            if resource not in resources or resources[resource].storage != "inline" or binding.language != "c":
                raise ValueError("initializers requires a declared inline C resource")
            if value["failure"] != "rolled-back":
                raise ValueError("initializers requires fully rolled-back SDK failure")
            if (
                result in results
                or result in binding.symbols
                or resource in owners
                or (success and success not in binding.symbols)
            ):
                raise ValueError(
                    "initializers requires one initializer per resource, a distinct result and selected success constant"
                )
            if (
                function in {entry.split(".", 1)[0] for entry, _ in binding.owned_outputs}
                or function in binding.owned_results
            ):
                raise ValueError("initializers cannot combine other owned outputs/results")
            copies = value.get("copied-inputs", {})
            if not isinstance(copies, dict) or len(copies) > 1:
                raise ValueError("initializers currently supports at most one immutable copied input")
            copied_input, length = "", ""
            for copied_input, copy in copies.items():
                self._identifier(copied_input, "initializer copied input")
                if not isinstance(copy, dict) or set(copy) != {"length"}:
                    raise ValueError("initializer copied-inputs requires only length")
                length = copy["length"]
                self._identifier(length, "initializer copied input length")
                if len({parameter, copied_input, length}) != 3:
                    raise ValueError("initializer storage, copied input and length must be distinct")
            results.add(result)
            owners.add(resource)
            projections.append(
                NativeInitializerBinding(function, resource, parameter, result, success, copied_input, length)
            )
        if binding.language == "c++":
            if {resource.name for resource in resources.values() if resource.ownership == "unique"} != owners:
                raise ValueError("every C++ unique resource requires one checked initialization factory")
        elif {resource.name for resource in resources.values() if resource.storage} != owners:
            raise ValueError("every inline resource requires one checked initializer")
        return tuple(projections)

    def _copied_input_bindings(self, values, binding, context):
        if not isinstance(values, dict):
            raise ValueError("copied-inputs requires selected function.parameter tables")
        owners, copies = set(), []
        for parameter, shape in sorted(values.items()):
            self._resource_functions([parameter], binding.symbols, context, "copied-inputs", parameters=True)
            if (
                not isinstance(shape, dict)
                or set(shape) != {"owner", "length", "assignment"}
                or shape["assignment"] != "once"
            ):
                raise ValueError("copied-inputs requires owner, length and assignment = once")
            owner, length = shape["owner"], shape["length"]
            self._identifier(owner, "copied-inputs owner")
            self._identifier(length, "copied-inputs length")
            function, input_name = parameter.split(".", 1)
            if (
                len({owner, length, input_name}) != 3
                or f"{function}.{owner}" not in binding.borrowed_parameters
                or parameter not in binding.read_only_borrows
            ):
                raise ValueError(
                    "copied-inputs requires distinct declared resource-owner and read-only byte parameters"
                )
            if function in owners:
                raise ValueError("copied-inputs requires one copied span per SDK setter")
            owners.add(function)
            copies.append((parameter, owner, length))
        return tuple(copies)

    def _resource_functions(self, values, symbols, context, field, *, parameters=False) -> tuple[str, ...]:
        if not isinstance(values, list) or not all(isinstance(value, str) for value in values):
            raise ValueError(f"{context}.{field} must be an array of selected names")
        for value in values:
            parts = value.split(".")
            if (
                len(parts) != (2 if parameters else 1)
                or parts[0] not in symbols
                or (parameters and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", parts[1]) is None)
            ):
                raise ValueError(
                    f"{context}.{field} must name selected {'function.parameter pairs' if parameters else 'functions'}"
                )
        if len(set(values)) != len(values):
            raise ValueError(f"{context}.{field} contains a duplicate value")
        return tuple(sorted(values))

    def _owned_output_bindings(self, values, symbols, context, resources=()):
        if not isinstance(values, dict):
            raise ValueError(f"{context}.owned-outputs must map function.parameter names to result classes")
        outputs = []
        functions = set()
        results = set()
        for parameter, value in sorted(values.items()):
            # A dispatched COM method's output is named "<R>.<method>.<parameter>".
            method, _, output = parameter.rpartition(".")
            if not (
                parameter.count(".") == 2
                and _IDENTIFIER.fullmatch(output)
                and self._dispatched_method(method, resources)
            ):
                self._resource_functions([parameter], symbols, context, "owned-outputs", parameters=True)
            if not isinstance(value, dict) or set(value) not in (
                {"result"},
                {"result", "status"},
                {"result", "resource", "size", "name"},
            ):
                raise ValueError(f"{context}.owned-outputs requires only a result class; adoption is unconditional")
            if "status" in value and value["status"] != "hresult":
                raise ValueError(f"{context}.owned-outputs status must be hresult")
            result = value["result"]
            self._identifier(result, f"{context}.owned-outputs result")
            function = method
            if function in functions or result in results or result in symbols:
                raise ValueError(
                    f"{context}.owned-outputs requires one output per function and distinct result classes"
                )
            functions.add(function)
            results.add(result)
            outputs.append((parameter, result))
        return tuple(outputs)

    def _owned_output_resource_bindings(self, values, binding, context):
        projections = []
        aliases = set()
        resources = {resource.name: resource for resource in binding.resources}
        output_names = dict(binding.owned_outputs)
        for parameter, value in sorted(values.items()):
            if "resource" not in value:
                continue
            for field in ("resource", "size", "name"):
                self._identifier(value[field], f"{context}.owned-outputs.{parameter}.{field}")
            resource, size, alias = value["resource"], value["size"], value["name"]
            if resource not in resources or resources[resource].ownership != "reference-counted":
                raise ValueError("erased owned-outputs requires a declared reference-counted resource")
            if (
                alias in binding.symbols
                or alias in aliases
                or alias in output_names.values()
                or size == parameter.split(".", 1)[1]
            ):
                raise ValueError("erased owned-outputs requires distinct alias, result and output parameters")
            if any(offset[0].split(".", 1)[0] == parameter.split(".", 1)[0] for offset in binding.output_offsets):
                raise ValueError("erased owned-outputs cannot combine output-offsets")
            aliases.add(alias)
            projections.append((parameter, NativeResourceOutputBinding(resource, size, alias)))
        return tuple(projections)

    def _copied_result_bindings(self, values, symbols, context):
        if not isinstance(values, dict):
            raise ValueError(f"{context}.copied-results requires function mappings")
        results = []
        for function, value in sorted(values.items()):
            self._resource_functions([function], symbols, context, "copied-results")
            if not isinstance(value, dict) or value.get("kind") not in {"string", "bytes"}:
                raise ValueError(f"{context}.copied-results kind requires string or bytes")
            kind = value["kind"]
            owner = value.get("owner", "")
            if owner:
                self._identifier(owner, f"{context}.copied-results owner")
            if kind == "string":
                if (set(value) != {"kind", "owner"} or not owner) and (
                    set(value) != {"kind", "lifetime"} or value.get("lifetime") != "static"
                ):
                    raise ValueError(f"{context}.copied-results string requires an owner or explicit static lifetime")
                results.append((function, kind, owner, "", ()))
                continue
            if (
                set(value) != {"kind", "owner", "length-function", "length-arguments", "length-preserves-result"}
                or not owner
                or value.get("length-preserves-result") is not True
            ):
                raise ValueError(f"{context}.copied-results bytes requires owner and length-preserves-result = true")
            length_function = value["length-function"]
            self._resource_functions([length_function], symbols, context, "copied-results length-function")
            arguments = value["length-arguments"]
            if not isinstance(arguments, list) or not arguments:
                raise ValueError(f"{context}.copied-results length-arguments requires parameter names")
            for argument in arguments:
                self._identifier(argument, f"{context}.copied-results length argument")
            results.append((function, kind, owner, length_function, tuple(arguments)))
        return tuple(results)

    def _output_offset_bindings(self, values, symbols, outputs, context):
        if not isinstance(values, dict):
            raise ValueError(f"{context}.output-offsets must map function.parameter paths to bounded offsets")
        offsets = []
        functions = set()
        owners = {parameter.split(".", 1)[0] for parameter, _ in outputs}
        for parameter, value in sorted(values.items()):
            self._resource_functions([parameter], symbols, context, "output-offsets", parameters=True)
            if not isinstance(value, dict) or set(value) != {"input", "length", "field"}:
                raise ValueError(f"{context}.output-offsets requires input, length, and field")
            for key in ("input", "length", "field"):
                self._identifier(value[key], f"{context}.output-offsets {key}")
            function, output = parameter.split(".", 1)
            if function not in owners or function in functions:
                raise ValueError(f"{context}.output-offsets requires one offset alongside an owned output")
            if len({output, value["input"], value["length"]}) != 3 or value["field"] in {"status", "value"}:
                raise ValueError(f"{context}.output-offsets requires distinct parameters and a fresh result field")
            functions.add(function)
            offsets.append((parameter, value["input"], value["length"], value["field"]))
        return tuple(offsets)

    def _variadic_bindings(self, values, symbols, context, language):
        if not isinstance(values, dict) or (values and language != "c"):
            raise ValueError(f"{context}.variadic-calls requires selected C call shapes")
        calls = []
        functions = set()
        promoted = {"int", "unsigned int", "long", "unsigned long", "long long", "unsigned long long", "double"}
        pointees = promoted | {"char", "signed char", "unsigned char", "short", "unsigned short", "float"}
        for parameter, value in sorted(values.items()):
            # `function.selector` binds an opcode constant; a bare `function`
            # fixes one tail for every call and keeps the selector visible.
            whole = "." not in parameter
            self._resource_functions([parameter], symbols, context, "variadic-calls", parameters=not whole)
            if not isinstance(value, dict) or set(value) != ({"arguments"} if whole else {"value", "arguments"}):
                raise ValueError(
                    f"{context}.variadic-calls requires "
                    + ("only arguments for a whole function" if whole else "value and arguments")
                )
            constant = "" if whole else value["value"]
            arguments = value["arguments"]
            if not whole and (not isinstance(constant, str) or constant not in symbols):
                raise ValueError(f"{context}.variadic-calls value must name a selected SDK constant")
            if (
                not isinstance(arguments, list)
                or not arguments
                or any(not isinstance(argument, str) for argument in arguments)
            ):
                raise ValueError(f"{context}.variadic-calls arguments must be a nonempty native scalar type list")
            for argument in arguments:
                pointee = argument[:-1].removeprefix("const ") if argument.endswith("*") else ""
                if argument not in promoted and pointee not in pointees:
                    raise ValueError(f"{context}.variadic-calls requires promoted scalars or scalar pointers")
            function = parameter.split(".", 1)[0]
            if function in functions:
                raise ValueError(f"{context}.variadic-calls selects exactly one shape per function")
            functions.add(function)
            calls.append(NativeVariadicBinding(parameter, constant, tuple(arguments)))
        return tuple(calls)

    def _record_property_bindings(self, values, binding):
        if not isinstance(values, dict) or (values and binding.language != "c"):
            raise ValueError("record-properties requires named C projections")
        names = set(binding.symbols)
        rows = []
        required = {"output", "size", "selector", "record", "result", "owned-flag"}

        def path(value, count):
            parts = value.split(".") if isinstance(value, str) else []
            if len(parts) != count:
                raise ValueError("invalid record-properties path")
            for part in parts:
                self._identifier(part, "record-properties")
            return parts

        for alias, row in sorted(values.items()):
            if not isinstance(row, dict) or not required <= row.keys() <= required | {"present-flags", "present-values"}:
                raise ValueError("invalid record-properties fields")
            for name in (alias, row["result"], row["record"], row["size"]):
                self._identifier(name, "record-properties")
            if alias in names or row["result"] in names or alias == row["result"] or row["record"] not in binding.symbols:
                raise ValueError("record-properties requires a selected record and distinct alias and result")
            names.update((alias, row["result"]))
            function, output = path(row["output"], 2)
            selector, constant = path(row["selector"], 2)
            _, flag = path(row["owned-flag"], 2)
            if not {function, constant, flag}.issubset(binding.symbols) or len({output, selector, row["size"]}) != 3:
                raise ValueError("record-properties requires selected constants and distinct SDK parameters")
            guards = set()
            for key in ("present-flags", "present-values"):
                if not isinstance(row.get(key, []), list):
                    raise ValueError("record-properties presence guards require arrays")
                for rule in row.get(key, ()):
                    field, _, guard = path(rule, 3)
                    if field in guards or guard not in binding.symbols:
                        raise ValueError("record-properties requires distinct fields and selected guard constants")
                    guards.add(field)
            if not guards:
                raise ValueError("record-properties requires reference presence guards")
            rows.append(
                NativeRecordPropertyBinding(
                    alias, row["result"], row["record"], row["output"], row["size"], row["selector"], row["owned-flag"],
                    tuple(sorted(row.get("present-flags", ()))), tuple(sorted(row.get("present-values", ()))),
                )
            )
        return tuple(rows)

    def _record_snapshot_bindings(self, values, binding, context):
        if not isinstance(values, dict):
            raise ValueError(f"{context}.record-snapshots must be a table")
        if values and binding.language != "c":
            raise ValueError(f"{context}.record-snapshots requires C")
        resources = {resource.name for resource in binding.resources}
        names = set(binding.symbols)
        snapshots = []
        for result, value in sorted(values.items()):
            if not _IDENTIFIER.fullmatch(result) or result in names or not isinstance(value, dict):
                raise ValueError(f"{context}.record-snapshots requires distinct result class names")
            if not {"owner", "name", "fields"} <= value.keys() or value.keys() - {
                "owner",
                "name",
                "fields",
                "byte-plane",
                "guard",
                "strings",
                "byte-span",
            }:
                raise ValueError(f"{context}.record-snapshots requires owner, name, fields and optional byte-plane")
            owner, name, fields = value["owner"], value["name"], value["fields"]
            if (
                not isinstance(owner, str)
                or owner not in resources
                or not isinstance(name, str)
                or not _IDENTIFIER.fullmatch(name)
                or name in names
                or name == result
            ):
                raise ValueError(f"{context}.record-snapshots requires a selected resource and distinct function name")
            if not isinstance(fields, dict) or any(
                not _IDENTIFIER.fullmatch(alias) or not isinstance(path, str) or not _MODULE_NAME.fullmatch(path)
                for alias, path in fields.items()
            ):
                raise ValueError(f"{context}.record-snapshots fields must map aliases to dotted SDK field paths")
            plane = value.get("byte-plane", {})
            if not isinstance(plane, dict) or (
                "byte-plane" in value and set(plane) != {"field", "pointer", "width", "rows", "pitch"}
            ):
                raise ValueError(
                    f"{context}.record-snapshots byte-plane requires field, pointer, width, rows and pitch"
                )
            if plane and (
                any(not isinstance(item, str) for item in plane.values())
                or not _IDENTIFIER.fullmatch(plane["field"])
                or plane["field"] in fields
                or any(not _MODULE_NAME.fullmatch(plane[key]) for key in ("pointer", "width", "rows", "pitch"))
            ):
                raise ValueError(
                    f"{context}.record-snapshots byte-plane requires a distinct field and dotted SDK paths"
                )
            guard = value.get("guard", {})
            if not isinstance(guard, dict) or ("guard" in value and set(guard) != {"field", "equals"}):
                raise ValueError(f"{context}.record-snapshots guard requires field and equals")
            if guard and (
                not isinstance(guard["field"], str)
                or not _MODULE_NAME.fullmatch(guard["field"])
                or guard["equals"] not in binding.symbols
            ):
                raise ValueError(f"{context}.record-snapshots guard requires an SDK path and selected constant")
            strings = value.get("strings", {})
            if not isinstance(strings, dict) or any(
                not _IDENTIFIER.fullmatch(alias)
                or alias in fields
                or not isinstance(path, str)
                or not _MODULE_NAME.fullmatch(path)
                for alias, path in strings.items()
            ):
                raise ValueError(f"{context}.record-snapshots strings requires distinct aliases and SDK paths")
            span = value.get("byte-span", {})
            if not isinstance(span, dict) or ("byte-span" in value and set(span) != {"field", "pointer", "length"}):
                raise ValueError(f"{context}.record-snapshots byte-span requires field, pointer and length")
            if span and (
                plane
                or any(not isinstance(item, str) for item in span.values())
                or not _IDENTIFIER.fullmatch(span["field"])
                or span["field"] in fields
                or span["field"] in strings
                or any(not _MODULE_NAME.fullmatch(span[key]) for key in ("pointer", "length"))
            ):
                raise ValueError(
                    f"{context}.record-snapshots byte-span requires a distinct byte field and cannot combine byte-plane"
                )
            if plane and plane["field"] in strings:
                raise ValueError(f"{context}.record-snapshots requires distinct copied fields")
            if not fields and not plane and not strings and not span:
                raise ValueError(f"{context}.record-snapshots requires copied fields")
            names.update((name, result))
            snapshots.append(
                NativeRecordSnapshotBinding(
                    result,
                    owner,
                    name,
                    tuple(sorted(fields.items())),
                    tuple(plane[key] for key in ("field", "pointer", "width", "rows", "pitch")) if plane else (),
                    tuple(guard[key] for key in ("field", "equals")) if guard else (),
                    tuple(sorted(strings.items())),
                    tuple(span[key] for key in ("field", "pointer", "length")) if span else (),
                )
            )
        return tuple(snapshots)

    def _java_binding(self, entry: Mapping, root: str, package: str, context: str) -> NativeBinding:
        """A class-file binding: no header, standard or C ownership map, and never a source-unit language.

        Its symbols name classes, or members by JNI descriptor; the Java class
        reader supplies their semantics (native-interop-ownership.md section 2.3).
        """
        if "header" in entry or "standard" in entry:
            raise ValueError(f"{context}: Java bindings take no header or standard")
        self._reject_unknown(entry, _JAVA_BINDING_FIELDS, context)
        module = entry.get("module")
        if not isinstance(module, str) or _MODULE_NAME.fullmatch(module) is None:
            raise ValueError(f"{context}.module must be a dotted module name")
        (module_path,) = self._module_paths(root, {"modules": [module]}, context)
        selector = self._target_selector(entry, context)
        self._require_platform_directories((module,), selector, context)
        symbols = entry.get("symbols")
        if (
            not isinstance(symbols, list)
            or not symbols
            or not all(isinstance(symbol, str) and _JAVA_SYMBOL.fullmatch(symbol) for symbol in symbols)
        ):
            raise ValueError(f"{context}.symbols must name Java classes, or members by JNI descriptor")
        if len(set(symbols)) != len(symbols):
            raise ValueError(f"{context}.symbols contains a duplicate value")
        classes = {}
        for symbol in symbols:
            if "(" not in symbol and ":" not in symbol:
                classes[symbol.rsplit(".", 1)[-1]] = symbol
        identifiers = set()
        natives = self._java_natives(entry.get("natives", {}), classes, identifiers, context)
        return NativeBinding(
            package,
            module_path,
            "",
            "java",
            "",
            tuple(sorted(symbols)),
            selector.operating_systems,
            selector.architectures,
            environments=selector.environments,
            java_natives=natives,
            java_classes=self._java_classes(entry.get("classes", {}), classes, identifiers, context),
        )

    def _java_classes(self, values, classes, identifiers, context):
        """Per-class options, keyed by the BTRC name of a class the binding selects.

        `executor = "main"` makes every call into the class check that it runs
        on the main Looper's thread; `weak = true` generates the class's
        JavaWeak resource, named JavaWeak<Class> (native-interop-ownership.md
        section 2.3, "Executors" and "Global refs").
        """
        if not isinstance(values, dict):
            raise ValueError(f"{context}.classes must map selected Java classes to class options")
        options = []
        for owner, value in sorted(values.items()):
            location = f"{context}.classes.{owner}"
            if owner not in classes:
                raise ValueError(f"{location}: classes requires a Java class the binding selects")
            if not isinstance(value, dict):
                raise ValueError(f"{location} must be a table of class options")
            self._reject_unknown(value, _JAVA_CLASS_FIELDS, location)
            if not value:
                raise ValueError(f"{location} requires executor or weak")
            executor = value.get("executor", "")
            if "executor" in value and executor != "main":
                raise ValueError(f"{location}.executor requires main")
            weak = value.get("weak", False)
            if not isinstance(weak, bool):
                raise ValueError(f"{location}.weak must be true or false")
            if weak and (f"JavaWeak{owner}" in classes or f"JavaWeak{owner}" in identifiers):
                raise ValueError(
                    f"{location}: the weak reference class JavaWeak{owner} must be distinct "
                    "from selected classes and natives"
                )
            options.append(NativeJavaClassBinding(owner, classes[owner], executor, weak))
        return tuple(options)

    def _java_natives(self, values, classes, identifiers, context):
        """Java natives registrations, keyed by the BTRC name of a class the binding selects.

        Each names its factory, its generated receiver interface and the
        class's native methods by name and JNI descriptor. The executor is the
        registering thread (`caller`) or the main Looper's (`main`); a BTRC
        exception escaping a native either becomes a Java RuntimeException
        (`throw`) or terminates (`abort`). Cancellation is an entry barrier.
        `writable-arrays` names the array parameters whose borrowed span is
        writable (native-interop-ownership.md section 2.3, "Java -> btrc").
        """
        if not isinstance(values, dict):
            raise ValueError(f"{context}.natives must map selected Java classes to native registrations")
        registrations = []
        for owner, value in sorted(values.items()):
            location = f"{context}.natives.{owner}"
            if owner not in classes:
                raise ValueError(f"{location}: natives requires a Java class the binding selects")
            if not isinstance(value, dict):
                raise ValueError(f"{location} must be a native registration")
            self._reject_unknown(value, _JAVA_NATIVES_FIELDS | _JAVA_NATIVES_OPTIONAL_FIELDS, location)
            missing = sorted(_JAVA_NATIVES_FIELDS - set(value))
            if missing:
                raise ValueError(f"{location} requires {missing[0]}")
            factory = self._identifier(value["name"], f"{location}.name")
            interface = self._identifier(value["interface"], f"{location}.interface")
            if factory == interface or {factory, interface} & (set(classes) | identifiers):
                raise ValueError(
                    f"{location}: the factory and interface names must be distinct from selected classes and other natives"
                )
            identifiers.update((factory, interface))
            methods = value["methods"]
            if (
                not isinstance(methods, list)
                or not methods
                or not all(isinstance(method, str) and _JAVA_NATIVE_METHOD.fullmatch(method) for method in methods)
            ):
                raise ValueError(f"{location}.methods must name methods by JNI descriptor")
            for index, method in enumerate(methods):
                if method in methods[:index]:
                    raise ValueError(f"{location}.methods registers {method} twice")
            if value["executor"] not in {"caller", "main"}:
                raise ValueError(f"{location}.executor requires caller or main")
            if value["failure"] not in {"throw", "abort"}:
                raise ValueError(f"{location}.failure requires throw or abort")
            if value["cancellation"] != "entry-barrier":
                raise ValueError(f"{location}.cancellation requires entry-barrier")
            writable = value.get("writable-arrays", [])
            if not isinstance(writable, list) or not all(
                isinstance(parameter, str)
                and (parts := parameter.rpartition(".argument"))[1]
                and parts[0] in methods
                and _JAVA_ARGUMENT_INDEX.fullmatch(parts[2])
                for parameter in writable
            ):
                raise ValueError(
                    f"{location}.writable-arrays must name array parameters of its methods as <method>.argument<N>"
                )
            if len(set(writable)) != len(writable):
                raise ValueError(f"{location}.writable-arrays contains a duplicate value")
            registrations.append(
                NativeJavaNativesBinding(
                    owner,
                    classes[owner],
                    factory,
                    interface,
                    tuple(methods),
                    value["failure"],
                    value["executor"],
                    tuple(writable),
                )
            )
        return tuple(registrations)

    def bindings(self, manifest: Mapping, root: str, package: str, path: str) -> tuple[NativeBinding, ...]:
        entries = manifest.get("native", {}).get("bindings", [])
        if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
            raise ValueError(f"package manifest {path!r} native.bindings must be an array of tables")
        bindings: list[NativeBinding] = []
        for index, entry in enumerate(entries):
            context = f"package manifest {path!r} native.bindings[{index}]"
            if entry.get("language") == "java":
                binding = self._java_binding(entry, root, package, context)
                if any(binding.overlaps(previous) for previous in bindings):
                    raise ValueError(f"{context} overlaps a native binding for the same module and target")
                bindings.append(binding)
                continue
            self._reject_unknown(
                entry,
                frozenset(
                    {
                        "module",
                        "header",
                        "sdk-header",
                        "constants",
                        "symbols",
                        "language",
                        "standard",
                        "os",
                        "arch",
                        "env",
                        "read-only-borrows",
                        "spans",
                        "span-parameters",
                        "byte-span-parameters",
                        "output-parameters",
                        "text-parameters",
                        "wide-text-parameters",
                        "text-outputs",
                        "wide-text-outputs",
                        "status",
                        "realtime-safe",
                        "owned-records",
                        "record-snapshots",
                        "record-properties",
                        "record-inputs",
                        "object-fields",
                        "resources",
                        "owned-results",
                        "owned-outputs",
                        "status-results",
                        "copied-outputs",
                        "com-sinks",
                        "variadic-calls",
                        "output-offsets",
                        "copied-results",
                        "initializers",
                        "copied-inputs",
                        "borrowed-results",
                        "borrowed-parameters",
                        "callbacks",
                        "main-thread-globals",
                        "static-globals",
                        "resource-parameters",
                        "resource-results",
                        "string-views",
                        "record-outputs",
                        "owned-output-fields",
                        "null-output-fields",
                        "unmanaged-handles",
                        "error-outputs",
                        "strip-prefix",
                        "rename",
                        "enums",
                        "macro-wrappers",
                        "vtables",
                    }
                ),
                context,
            )
            module = entry.get("module")
            if not isinstance(module, str) or _MODULE_NAME.fullmatch(module) is None:
                raise ValueError(f"{context}.module must be a dotted module name")
            (module_path,) = self._module_paths(root, {"modules": [module]}, context)
            selector = self._target_selector(entry, context)
            self._require_platform_directories((module,), selector, context)
            projection = ""
            if "sdk-header" in entry:
                if "header" in entry:
                    raise ValueError(f"{context} cannot combine header and sdk-header")
                projection = self._sdk_projection(entry, context)
                cache = NativeBinding.cache_root(os.environ)
                key = hashlib.sha256(projection.encode("ascii")).hexdigest()
                header = os.path.join(os.path.abspath(cache), "native-projections-v1", key + ".h")
            else:
                if "constants" in entry:
                    raise ValueError(f"{context}.constants requires sdk-header")
                header = self._inside_path(root, entry.get("header"), f"{context}.header", directory=False)
            symbols = entry.get("symbols", [])
            if projection and isinstance(symbols, list):
                symbols = [*symbols, *entry.get("constants", {})]
            if (
                not isinstance(symbols, list)
                or not symbols
                or not all(
                    isinstance(symbol, str)
                    and (
                        _NATIVE_SYMBOL.fullmatch(symbol)
                        or (
                            entry.get("language") in ("objective-c", "objective-c++")
                            and _OBJECTIVE_C_SYMBOL.fullmatch(symbol)
                        )
                    )
                    for symbol in symbols
                )
            ):
                raise ValueError(f"{context}.symbols must be a non-empty array of qualified native names")
            if len(set(symbols)) != len(symbols):
                raise ValueError(f"{context}.symbols contains a duplicate value")
            language = entry.get("language")
            standard = entry.get("standard")
            if not isinstance(language, str) or language not in _SOURCE_STANDARDS:
                raise ValueError(f"{context}.language is unsupported")
            if not isinstance(standard, str) or standard not in _SOURCE_STANDARDS[language]:
                raise ValueError(f"{context}.standard is unsupported for {language}")
            borrows = entry.get("read-only-borrows", [])
            if not isinstance(borrows, list) or not all(
                isinstance(value, str)
                and value.count(".") == 1
                and value.rsplit(".", 1)[0] in symbols
                and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value.rsplit(".", 1)[1])
                for value in borrows
            ):
                raise ValueError(f"{context}.read-only-borrows must be an array of selected function.parameter pairs")
            if len(set(borrows)) != len(borrows):
                raise ValueError(f"{context}.read-only-borrows contains a duplicate value")
            spans: list[str] = []
            span_kinds: list[tuple[str, str]] = []
            seen_span_ptrs: set[str] = set()
            # span-parameters and byte-span-parameters are the documented forms;
            # spans keeps its meaning and its messages.
            for span_key, span_kind in (("spans", ""), ("span-parameters", "span"), ("byte-span-parameters", "bytes")):
                values = entry.get(span_key, [])
                malformed = f"{context}.{span_key} must be an array of selected function.pointer:length pairs"
                if not isinstance(values, list):
                    raise ValueError(malformed)
                for value in values:
                    if not isinstance(value, str) or value.count(".") != 1:
                        raise ValueError(malformed)
                    fn_name, rest = value.split(".", 1)
                    if rest.count(":") != 1:
                        raise ValueError(malformed)
                    ptr_name, len_name = rest.split(":", 1)
                    if (
                        fn_name not in symbols
                        or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", ptr_name) is None
                        or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", len_name) is None
                        or ptr_name == len_name
                    ):
                        raise ValueError(malformed)
                    ptr_key = f"{fn_name}.{ptr_name}"
                    if ptr_key in seen_span_ptrs:
                        raise ValueError(f"{context}.{span_key} contains a duplicate pointer mapping")
                    seen_span_ptrs.add(ptr_key)
                    spans.append(value)
                    if span_kind:
                        span_kinds.append((ptr_key, span_kind))
                if values and language != "c":
                    raise ValueError(f"{context}.{span_key} currently requires a C binding")
            realtime = entry.get("realtime-safe", [])
            if not isinstance(realtime, list) or not all(
                isinstance(value, str) and value in symbols for value in realtime
            ):
                raise ValueError(f"{context}.realtime-safe must be an array of selected function names")
            if len(set(realtime)) != len(realtime):
                raise ValueError(f"{context}.realtime-safe contains a duplicate value")
            records = entry.get("owned-records", [])
            if (
                not isinstance(records, list)
                or not all(
                    isinstance(value, str)
                    and value in symbols
                    and (
                        bool(_NATIVE_SYMBOL.fullmatch(value))
                        if language == "c++"
                        else bool(_IDENTIFIER.fullmatch(value))
                    )
                    for value in records
                )
                or len(set(records)) != len(records)
            ):
                raise ValueError(f"{context}.owned-records must name distinct selected records")
            inputs = entry.get("record-inputs", [])
            if (
                not isinstance(inputs, list)
                or not all(
                    isinstance(value, str)
                    and value.count(".") == 1
                    and value.split(".")[0] in symbols
                    and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value.split(".")[1])
                    for value in inputs
                )
                or len(set(inputs)) != len(inputs)
            ):
                raise ValueError(f"{context}.record-inputs must name distinct selected function.parameter pairs")
            object_fields = entry.get("object-fields", {})
            if not isinstance(object_fields, dict) or not all(
                isinstance(key, str)
                and key.count(".") == 1
                and key.split(".")[0] in records
                and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key.split(".")[1])
                and isinstance(value, str)
                and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*\??", value)
                for key, value in object_fields.items()
            ):
                raise ValueError(f"{context}.object-fields must map selected record.field names to object types")
            if (records and language not in {"c", "c++"}) or ((inputs or object_fields) and language != "c"):
                raise ValueError(f"{context}: record input projections currently require a C binding")
            resources = self._resource_bindings(entry.get("resources", {}), symbols, context, language)
            unmanaged_handles = self._unmanaged_handle_bindings(
                entry.get("unmanaged-handles", {}), symbols, resources, context, language
            )
            owned_results = self._resource_functions(entry.get("owned-results", []), symbols, context, "owned-results")
            borrowed_parameters = self._resource_functions(
                entry.get("borrowed-parameters", []), symbols, context, "borrowed-parameters", parameters=True
            )
            borrowed_results = entry.get("borrowed-results", {})
            if not isinstance(borrowed_results, dict) or not all(
                isinstance(function, str)
                and function in symbols
                and isinstance(owner, str)
                and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", owner)
                and f"{function}.{owner}" in borrowed_parameters
                for function, owner in borrowed_results.items()
            ):
                raise ValueError(
                    f"{context}.borrowed-results must map selected functions to declared borrowed owner parameters"
                )
            if set(borrowed_results) & set(owned_results):
                raise ValueError(f"{context}: owned-results and borrowed-results must be distinct")
            resource_projections = []
            for field, parameters in (("resource-parameters", True), ("resource-results", False)):
                mappings = entry.get(field, {})
                if not isinstance(mappings, dict) or any(
                    not isinstance(value, str)
                    or (
                        _IDENTIFIER.fullmatch(value) is None
                        if language == "objective-c"
                        else value not in {resource.name for resource in resources}
                    )
                    for value in mappings.values()
                ):
                    raise ValueError(f"{context}.{field} must map selected native positions to declared resources")
                self._resource_functions(list(mappings), symbols, context, field, parameters=parameters)
                resource_projections.append(tuple(sorted(mappings.items())))
            callbacks = self._callback_bindings(entry.get("callbacks", {}), symbols, context, language)
            outputs = self._resource_functions(
                entry.get("record-outputs", []), symbols, context, "record-outputs", parameters=True
            )
            if outputs and language != "c":
                raise ValueError("record-outputs currently requires C")
            if set(outputs) & set(inputs):
                raise ValueError("record input/output parameters must be distinct")
            output_fields = []
            for field in ("owned-output-fields", "null-output-fields"):
                values = entry.get(field, [])
                if (
                    not isinstance(values, list)
                    or any(
                        not isinstance(value, str)
                        or value.count(".") != 2
                        or value.rsplit(".", 1)[0] not in outputs
                        or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value.rsplit(".", 1)[1]) is None
                        for value in values
                    )
                    or len(set(values)) != len(values)
                ):
                    raise ValueError(f"{context}.{field} requires distinct declared function.parameter.field names")
                output_fields.append(tuple(sorted(values)))
            if set(output_fields[0]) & set(output_fields[1]):
                raise ValueError("owned/null output fields must be distinct")
            if callbacks and language not in {"c", "objective-c"}:
                raise ValueError(f"{context}: callback mappings currently require C or Objective-C")
            if resources or owned_results or borrowed_parameters or borrowed_results:
                if language not in {"c", "c++"}:
                    raise ValueError(f"{context}: resource bindings require C or C++")
                if language == "c++" and (owned_results or borrowed_parameters or borrowed_results):
                    raise ValueError(f"{context}: C++ resource methods carry ownership through their receiver")
                if not resources:
                    raise ValueError(f"{context}: resource ownership requires declared resources")
                operations = {operation for resource in resources for operation in (resource.retain, resource.release)}
                if operations.intersection(owned_results) or any(
                    value.split(".")[0] in operations for value in borrowed_parameters
                ):
                    raise ValueError(f"{context}: resource lifetime operations are reserved")
            releases = {release for _, release in unmanaged_handles}
            if releases.intersection(owned_results) or any(
                value.split(".")[0] in releases for value in borrowed_parameters
            ):
                raise ValueError(f"{context}: resource lifetime operations are reserved")
            main_thread_globals = entry.get("main-thread-globals", [])
            if (
                not isinstance(main_thread_globals, list)
                or any(not isinstance(name, str) or name not in symbols for name in main_thread_globals)
                or len(set(main_thread_globals)) != len(main_thread_globals)
                or (main_thread_globals and language != "objective-c")
            ):
                raise ValueError(
                    f"{context}.main-thread-globals must name distinct selected Objective-C object globals"
                )
            binding = NativeBinding(
                package,
                module_path,
                header,
                language,
                standard,
                tuple(sorted(symbols)),
                selector.operating_systems,
                selector.architectures,
                tuple(sorted(borrows)),
                tuple(sorted(spans)),
                tuple(sorted(realtime)),
                tuple(sorted(records)),
                tuple(sorted(inputs)),
                tuple(sorted(object_fields.items())),
                resources,
                owned_results,
                borrowed_parameters,
                callbacks,
                tuple(sorted(main_thread_globals)),
                self._string_view_bindings(entry.get("string-views", {}), symbols, context, language),
                outputs,
                *output_fields,
                tuple(sorted(borrowed_results.items())),
                self._resource_functions(entry.get("static-globals", []), symbols, context, "static-globals"),
                *resource_projections,
                self._owned_output_bindings(entry.get("owned-outputs", {}), symbols, context, resources),
            )
            if binding.owned_outputs and (language != "c" or not resources):
                raise ValueError(f"{context}: owned-outputs requires declared C resources")
            status_results = self._status_result_bindings(entry.get("status-results", {}), resources, context)
            if {key.rpartition(".")[0] for key, _ in binding.owned_outputs} & {name for name, _ in status_results}:
                raise ValueError(f"{context}: a method declares one status form, status-results or owned-outputs")
            copied_outputs = self._copied_output_bindings(
                entry.get("copied-outputs", {}), resources, symbols, status_results, context
            )
            if {key.rpartition(".")[0] for key, _ in binding.owned_outputs} & {
                key.rpartition(".")[0] for key, _ in copied_outputs
            }:
                raise ValueError(f"{context}: a method adopts at most one [out] value")
            binding = replace(
                binding,
                status_results=status_results,
                owned_output_statuses=tuple(
                    sorted(
                        (key, value["status"])
                        for key, value in entry.get("owned-outputs", {}).items()
                        if isinstance(value, dict) and "status" in value
                    )
                ),
                copied_outputs=copied_outputs,
                com_sinks=self._com_sink_bindings(entry.get("com-sinks", {}), resources, symbols, context),
            )
            binding = replace(
                binding,
                variadic_calls=self._variadic_bindings(entry.get("variadic-calls", {}), symbols, context, language),
            )
            binding = replace(
                binding,
                output_offsets=self._output_offset_bindings(
                    entry.get("output-offsets", {}), symbols, binding.owned_outputs, context
                ),
                copied_results=self._copied_result_bindings(
                    entry.get("copied-results", {}),
                    symbols
                    + [
                        f"{resource.name}::{method.removesuffix('()')}"
                        for resource in resources
                        if language == "c++"
                        for method in resource.methods
                    ],
                    context,
                ),
            )
            if binding.copied_results and language not in {"c", "c++"}:
                raise ValueError(f"{context}: copied-results requires C functions or C++ methods")
            if language == "c++" and any(
                kind != "string"
                or owner != "self"
                or function
                not in {
                    f"{resource.name}::{method.removesuffix('()')}"
                    for resource in resources
                    for method in resource.methods
                }
                for function, kind, owner, _, _ in binding.copied_results
            ):
                raise ValueError("C++ copied-results requires selected instance strings with owner = self")
            binding = replace(
                binding,
                owned_output_resources=self._owned_output_resource_bindings(
                    entry.get("owned-outputs", {}), binding, context
                ),
            )
            binding = replace(
                binding,
                record_snapshots=self._record_snapshot_bindings(entry.get("record-snapshots", {}), binding, context),
                record_properties=self._record_property_bindings(entry.get("record-properties", {}), binding),
            )
            binding = replace(
                binding, initializers=self._initializer_bindings(entry.get("initializers", {}), binding, context)
            )
            binding = replace(
                binding, copied_inputs=self._copied_input_bindings(entry.get("copied-inputs", {}), binding, context)
            )
            if binding.static_globals and (language != "c" or not resources):
                raise ValueError(f"{context}: static-globals requires declared C resources")
            error_outputs = self._resource_functions(
                entry.get("error-outputs", []), symbols, context, "error-outputs", parameters=True
            )
            if error_outputs and language != "objective-c":
                raise ValueError(f"{context}: error-outputs require an Objective-C binding")
            strip_prefix = self._strip_prefix_binding(entry, context, language)
            rename_map = self._rename_bindings(entry.get("rename", {}), symbols, context, language)
            enums = self._enum_bindings(entry.get("enums", {}), symbols, rename_map, context, language)
            macro_wrappers = self._macro_wrapper_bindings(
                entry.get("macro-wrappers", {}),
                symbols,
                rename_map,
                enums,
                context,
                language,
            )
            vtables = self._vtable_bindings(
                entry.get("vtables", {}),
                symbols,
                rename_map,
                enums,
                macro_wrappers,
                context,
                language,
            )
            binding = replace(
                binding,
                environments=selector.environments,
                unmanaged_handles=unmanaged_handles,
                error_outputs=error_outputs,
                strip_prefix=strip_prefix,
                rename=rename_map,
                enums=enums,
                macro_wrappers=macro_wrappers,
                vtables=vtables,
                sdk_projection=projection,
                span_kinds=tuple(sorted(span_kinds)),
                **self._safe_projection_bindings(entry, symbols, realtime, spans, context, language),
            )
            if any(binding.overlaps(previous) for previous in bindings):
                raise ValueError(f"{context} overlaps a native binding for the same module and target")
            bindings.append(binding)
        return tuple(
            sorted(
                bindings,
                key=lambda binding: (
                    binding.module,
                    binding.header,
                    binding.symbols,
                    binding.operating_systems,
                    binding.architectures,
                    binding.environments,
                ),
            )
        )

    _STATUS_SUCCESS = ("zero", "nonzero", "nonnegative", "nonnull", "valid-handle", "hresult-ok", "true")
    _STATUS_ERROR = ("errno", "last-error", "return", "none")
    _STATUS_FAILURE = ("throw", "optional")

    def _safe_projection_bindings(self, entry, symbols, realtime, spans, context, language) -> dict:
        """Validate the safe C projection keys of one C binding.

        Each entry names an exact selected ``function.parameter``. A parameter
        takes at most one projection, including the span keys; the header
        types are checked when the binding is imported.
        """
        claimed: dict[str, str] = {}

        def claim(position: str, key: str) -> None:
            if position in claimed:
                raise ValueError(f"{context}: {position} is named by both {claimed[position]} and {key}")
            claimed[position] = key

        for value in spans:
            function, rest = value.split(".", 1)
            pointer, length = rest.split(":", 1)
            claimed.setdefault(f"{function}.{pointer}", "a span key")
            claimed.setdefault(f"{function}.{length}", "a span key")
        lists = {}
        for key in ("output-parameters", "text-parameters", "wide-text-parameters"):
            values = entry.get(key, [])
            if not isinstance(values, list) or not all(
                isinstance(value, str)
                and value.count(".") == 1
                and value.split(".")[0] in symbols
                and _IDENTIFIER.fullmatch(value.split(".")[1])
                for value in values
            ):
                raise ValueError(f"{context}.{key} must be an array of selected function.parameter pairs")
            if len(set(values)) != len(values):
                raise ValueError(f"{context}.{key} contains a duplicate value")
            if values and language != "c":
                raise ValueError(f"{context}.{key} currently requires a C binding")
            for value in values:
                claim(value, key)
            lists[key] = tuple(sorted(values))
        text_outputs = []
        text_functions: set[str] = set()
        for key, wide in (("text-outputs", False), ("wide-text-outputs", True)):
            raw = entry.get(key, [])
            if isinstance(raw, list):
                items = [(value, {}) for value in raw]
            elif isinstance(raw, dict):
                items = sorted(raw.items(), key=lambda item: str(item[0]))
            else:
                raise ValueError(f"{context}.{key} must be an array or table of selected function.buffer:capacity pairs")
            if items and language != "c":
                raise ValueError(f"{context}.{key} currently requires a C binding")
            for value, options in items:
                pair = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_]*)\.([A-Za-z_][A-Za-z0-9_]*):([A-Za-z_][A-Za-z0-9_]*)", str(value))
                if not isinstance(value, str) or pair is None or pair.group(1) not in symbols or pair.group(2) == pair.group(3):
                    raise ValueError(
                        f"{context}.{key} must be an array or table of selected function.buffer:capacity pairs"
                    )
                function, buffer, capacity = pair.groups()
                if not isinstance(options, dict) or set(options) - {"length", "grow"}:
                    raise ValueError(f'{context}.{key}."{value}" accepts only length and grow')
                length = options.get("length", "nul")
                grow = options.get("grow", False)
                parameter = (
                    length.split(".", 1)[1]
                    if isinstance(length, str) and length.count(".") == 1 and length.split(".")[0] == function
                    else ""
                )
                if not isinstance(length, str) or (
                    length not in ("return", "nul") and not (parameter and _IDENTIFIER.fullmatch(parameter))
                ):
                    raise ValueError(
                        f'{context}.{key}."{value}".length must be "return", "nul" or "{function}.<parameter>"'
                    )
                if not isinstance(grow, bool):
                    raise ValueError(f'{context}.{key}."{value}".grow must be a boolean')
                if grow and length == "nul":
                    raise ValueError(f'{context}.{key}."{value}" grow needs a reported length, "return" or a parameter')
                if parameter == buffer:
                    raise ValueError(f'{context}.{key}."{value}".length cannot name the buffer')
                if function in text_functions:
                    raise ValueError(f"{context}: {function} declares more than one text output")
                if function in realtime:
                    raise ValueError(f"{context}: text output of realtime-safe {function} would allocate a string")
                text_functions.add(function)
                claim(f"{function}.{buffer}", key)
                claim(f"{function}.{capacity}", key)
                if parameter and parameter != capacity:
                    claim(f"{function}.{parameter}", key)
                text_outputs.append(NativeTextOutputBinding(value, wide, length, grow))
        statuses = []
        raw = entry.get("status", {})
        if not isinstance(raw, dict):
            raise ValueError(f"{context}.status must map selected functions to status tables")
        if raw and language != "c":
            raise ValueError(f"{context}.status currently requires a C binding")
        for function, value in sorted(raw.items()):
            if function not in symbols or not isinstance(value, dict):
                raise ValueError(f"{context}.status must map selected functions to status tables")
            if "success" not in value or set(value) - {"success", "error", "failure"}:
                raise ValueError(f"{context}.status.{function} requires success and accepts only error and failure")
            success = value["success"]
            error = value.get("error", "return" if success == "hresult-ok" else "none")
            failure = value.get("failure", "throw")
            for name, given, allowed in (
                ("success", success, self._STATUS_SUCCESS),
                ("error", error, self._STATUS_ERROR),
                ("failure", failure, self._STATUS_FAILURE),
            ):
                if given not in allowed:
                    raise ValueError(
                        f"{context}.status.{function}.{name} must be one of " + ", ".join(f'"{item}"' for item in allowed)
                    )
            if failure == "throw" and function in realtime:
                raise ValueError(f'{context}.status.{function}: a realtime-safe call cannot throw; use failure = "optional"')
            statuses.append(NativeStatusBinding(function, success, error, failure))
        return {
            "output_parameters": lists["output-parameters"],
            "text_parameters": lists["text-parameters"],
            "wide_text_parameters": lists["wide-text-parameters"],
            "text_outputs": tuple(sorted(text_outputs, key=lambda output: output.key)),
            "statuses": tuple(statuses),
        }

    @staticmethod
    def _sdk_projection(entry: dict, context: str) -> str:
        """Only header names and identifiers cross this boundary, never C expressions."""
        name = entry["sdk-header"]
        if not isinstance(name, str) or not all(
            re.fullmatch(r"[A-Za-z0-9_+.-]+", part) and part not in (".", "..") for part in name.split("/")
        ):
            raise ValueError(f"{context}.sdk-header must be a relative SDK include name")
        constants = entry.get("constants", {})
        if not isinstance(constants, dict):
            raise ValueError(f"{context}.constants must be a table")
        lines = ["#pragma once", f"#include <{name}>"]
        for alias, value in sorted(constants.items()):
            parts = value.split(":") if isinstance(value, str) else []
            if len(parts) != 2 or not all(_IDENTIFIER.fullmatch(key) for key in (alias, *parts)):
                raise ValueError(f"{context}.constants must map identifiers to TYPE:NAME")
            # Direct integer macros use symbols and rename, preserving their SDK type.
            lines.append(f"static const {parts[0]} {alias} = {parts[1]};")
        return "\n".join(lines) + "\n"

    @staticmethod
    def _strip_prefix_binding(entry: dict, context: str, language: str) -> str:
        if "strip-prefix" not in entry:
            return ""
        raw = entry["strip-prefix"]
        if language != "c":
            raise ValueError(f"{context}.strip-prefix requires a C binding")
        if not isinstance(raw, str) or _IDENTIFIER.fullmatch(raw) is None:
            raise ValueError(f"{context}.strip-prefix must be a non-empty identifier prefix")
        return raw

    @staticmethod
    def _rename_bindings(raw, symbols: list[str], context: str, language: str) -> tuple[tuple[str, str], ...]:
        if raw == {}:
            return ()
        if language != "c":
            raise ValueError(f"{context}.rename requires a C binding")
        if not isinstance(raw, dict):
            raise ValueError(f"{context}.rename must map selected symbols to ASCII identifiers")
        seen_targets: set[str] = set()
        items: list[tuple[str, str]] = []
        for source_name, target_name in sorted(raw.items()):
            if (
                not isinstance(source_name, str)
                or source_name not in symbols
                or not isinstance(target_name, str)
                or _IDENTIFIER.fullmatch(target_name) is None
            ):
                raise ValueError(f"{context}.rename must map selected symbols to ASCII identifiers")
            if target_name in seen_targets:
                raise ValueError(f"{context}.rename contains a duplicate target name")
            seen_targets.add(target_name)
            items.append((source_name, target_name))
        return tuple(items)

    def _enum_bindings(
        self,
        raw,
        symbols: list[str],
        rename_map: tuple[tuple[str, str], ...],
        context: str,
        language: str,
    ) -> tuple[NativeEnumBinding, ...]:
        if raw == {}:
            return ()
        if language != "c":
            raise ValueError(f"{context}.enums requires a C binding")
        if not isinstance(raw, dict):
            raise ValueError(f"{context}.enums must map namespace names to constant tables")
        rename_sources = {source for source, _ in rename_map}
        rename_targets = {target for _, target in rename_map}
        claimed_symbols: set[str] = set()
        result: list[NativeEnumBinding] = []
        for ns_name, spec in sorted(raw.items()):
            location = f"{context}.enums.{ns_name}"
            if not isinstance(ns_name, str) or _IDENTIFIER.fullmatch(ns_name) is None or not isinstance(spec, dict):
                raise ValueError(f"{context}.enums must map ASCII namespace names to constant tables")
            if ns_name in symbols or ns_name in rename_targets:
                raise ValueError(f"{location} conflicts with another imported name")
            self._reject_unknown(spec, frozenset({"symbols", "strip-prefix", "style", "rename"}), location)
            ns_symbols = spec.get("symbols")
            if (
                not isinstance(ns_symbols, list)
                or not ns_symbols
                or any(not isinstance(item, str) or item not in symbols for item in ns_symbols)
                or len(set(ns_symbols)) != len(ns_symbols)
            ):
                raise ValueError(f"{location}.symbols must name distinct selected symbols")
            for sym in ns_symbols:
                if sym in claimed_symbols:
                    raise ValueError(f"{context}.enums: symbol '{sym}' belongs to multiple namespaces")
                if sym in rename_sources:
                    raise ValueError(f"{context}.enums: symbol '{sym}' cannot also appear in top-level rename")
                claimed_symbols.add(sym)
            if "strip-prefix" in spec:
                ns_strip = spec["strip-prefix"]
                if not isinstance(ns_strip, str) or _IDENTIFIER.fullmatch(ns_strip) is None:
                    raise ValueError(f"{location}.strip-prefix must be a non-empty identifier prefix")
            else:
                ns_strip = ""
            style = spec.get("style", "preserve")
            if not isinstance(style, str) or style not in {"preserve", "camelCase"}:
                raise ValueError(f"{location}.style must be 'preserve' or 'camelCase'")
            ns_rename_raw = spec.get("rename", {})
            if not isinstance(ns_rename_raw, dict):
                raise ValueError(f"{location}.rename must map namespace symbols to ASCII identifiers")
            ns_rename_items: list[tuple[str, str]] = []
            for src_sym, dst_name in sorted(ns_rename_raw.items()):
                if (
                    not isinstance(src_sym, str)
                    or src_sym not in ns_symbols
                    or not isinstance(dst_name, str)
                    or _IDENTIFIER.fullmatch(dst_name) is None
                ):
                    raise ValueError(f"{location}.rename must map namespace symbols to ASCII identifiers")
                ns_rename_items.append((src_sym, dst_name))
            result.append(
                NativeEnumBinding(
                    name=ns_name,
                    symbols=tuple(sorted(ns_symbols)),
                    strip_prefix=ns_strip,
                    style=style,
                    rename=tuple(ns_rename_items),
                )
            )
        return tuple(result)

    def _macro_wrapper_bindings(
        self,
        raw,
        symbols: list[str],
        rename_map: tuple[tuple[str, str], ...],
        enums: tuple[NativeEnumBinding, ...],
        context: str,
        language: str,
    ) -> tuple[NativeMacroWrapperBinding, ...]:
        if raw == {}:
            return ()
        if language != "c":
            raise ValueError(f"{context}.macro-wrappers requires a C binding")
        if not isinstance(raw, dict):
            raise ValueError(f"{context}.macro-wrappers must map wrapper names to macro tables")
        occupied = set(symbols) | {target for _, target in rename_map} | {enum.name for enum in enums}
        result: list[NativeMacroWrapperBinding] = []
        for wrapper_name, spec in sorted(raw.items()):
            location = f"{context}.macro-wrappers.{wrapper_name}"
            if (
                not isinstance(wrapper_name, str)
                or _IDENTIFIER.fullmatch(wrapper_name) is None
                or not isinstance(spec, dict)
            ):
                raise ValueError(f"{context}.macro-wrappers must map ASCII names to macro tables")
            if wrapper_name in occupied:
                raise ValueError(f"{location} conflicts with another imported name")
            occupied.add(wrapper_name)
            self._reject_unknown(spec, frozenset({"macro", "params", "returns", "realtime-safe"}), location)
            macro = spec.get("macro")
            if not isinstance(macro, str) or _IDENTIFIER.fullmatch(macro) is None:
                raise ValueError(f"{location}.macro must be an ASCII identifier")
            returns = spec.get("returns")
            if not isinstance(returns, str) or not returns.strip():
                raise ValueError(f"{location}.returns must be a non-empty C type spelling")
            params = spec.get("params", [])
            if not isinstance(params, list) or any(not isinstance(item, str) or not item.strip() for item in params):
                raise ValueError(f"{location}.params must be an array of '<type> <name>' strings")
            rt_safe = spec.get("realtime-safe", False)
            if not isinstance(rt_safe, bool):
                raise ValueError(f"{location}.realtime-safe must be true or false")
            result.append(
                NativeMacroWrapperBinding(
                    name=wrapper_name,
                    macro=macro,
                    params=tuple(item.strip() for item in params),
                    returns=returns.strip(),
                    realtime_safe=rt_safe,
                )
            )
        return tuple(result)

    def _vtable_bindings(
        self,
        raw,
        symbols: list[str],
        rename_map: tuple[tuple[str, str], ...],
        enums: tuple[NativeEnumBinding, ...],
        macro_wrappers: tuple[NativeMacroWrapperBinding, ...],
        context: str,
        language: str,
    ) -> tuple[NativeVtableBinding, ...]:
        if raw == {}:
            return ()
        if language != "c":
            raise ValueError(f"{context}.vtables requires a C binding")
        if not isinstance(raw, dict):
            raise ValueError(f"{context}.vtables must map ASCII names to vtable tables")
        occupied = (
            set(symbols)
            | {target for _, target in rename_map}
            | {enum.name for enum in enums}
            | {wrapper.name for wrapper in macro_wrappers}
        )
        result: list[NativeVtableBinding] = []
        for ops_name, spec in sorted(raw.items()):
            location = f"{context}.vtables.{ops_name}"
            if not isinstance(ops_name, str) or _IDENTIFIER.fullmatch(ops_name) is None or not isinstance(spec, dict):
                raise ValueError(f"{context}.vtables must map ASCII names to vtable tables")
            if ops_name in occupied:
                raise ValueError(f"{location} conflicts with another imported name")
            occupied.add(ops_name)
            self._reject_unknown(
                spec,
                frozenset({"struct", "table-field", "self-index", "methods", "realtime-safe", "rename"}),
                location,
            )
            struct_name = spec.get("struct")
            if (
                not isinstance(struct_name, str)
                or _IDENTIFIER.fullmatch(struct_name) is None
                or struct_name not in symbols
            ):
                raise ValueError(f"{location}.struct must name a selected C struct or typedef")
            if "table-field" in spec:
                table_field = spec["table-field"]
                if not isinstance(table_field, str) or _IDENTIFIER.fullmatch(table_field) is None:
                    raise ValueError(f"{location}.table-field must be an ASCII identifier")
            else:
                table_field = ""
            if "self-index" in spec:
                self_index = spec["self-index"]
                if isinstance(self_index, bool) or not isinstance(self_index, int) or self_index < 0:
                    raise ValueError(f"{location}.self-index must be a non-negative integer")
            else:
                self_index = -1
            methods_raw = spec.get("methods", [])
            if "methods" in spec and (
                not isinstance(methods_raw, list)
                or not methods_raw
                or any(not isinstance(item, str) or _IDENTIFIER.fullmatch(item) is None for item in methods_raw)
                or len(set(methods_raw)) != len(methods_raw)
            ):
                raise ValueError(f"{location}.methods must name distinct ASCII slot identifiers")
            methods = tuple(methods_raw)
            rt_raw = spec.get("realtime-safe", [])
            if (
                not isinstance(rt_raw, list)
                or any(not isinstance(item, str) or _IDENTIFIER.fullmatch(item) is None for item in rt_raw)
                or len(set(rt_raw)) != len(rt_raw)
            ):
                raise ValueError(f"{location}.realtime-safe must name distinct ASCII slot identifiers")
            if methods and any(item not in methods for item in rt_raw):
                raise ValueError(f"{location}.realtime-safe must name listed methods")
            rt_slots = tuple(sorted(rt_raw))
            vt_rename_raw = spec.get("rename", {})
            if not isinstance(vt_rename_raw, dict):
                raise ValueError(f"{location}.rename must map slot names to ASCII identifiers")
            vt_rename_items: list[tuple[str, str]] = []
            seen_targets: set[str] = set()
            for src_slot, dst_name in sorted(vt_rename_raw.items()):
                if (
                    not isinstance(src_slot, str)
                    or _IDENTIFIER.fullmatch(src_slot) is None
                    or not isinstance(dst_name, str)
                    or _IDENTIFIER.fullmatch(dst_name) is None
                    or (methods and src_slot not in methods)
                ):
                    raise ValueError(f"{location}.rename must map slot names to ASCII identifiers")
                if dst_name in seen_targets:
                    raise ValueError(f"{location}.rename contains a duplicate target name")
                seen_targets.add(dst_name)
                vt_rename_items.append((src_slot, dst_name))
            result.append(
                NativeVtableBinding(
                    name=ops_name,
                    struct_name=struct_name,
                    table_field=table_field,
                    self_index=self_index,
                    methods=methods,
                    realtime_safe=rt_slots,
                    rename=tuple(vt_rename_items),
                )
            )
        return tuple(result)


@dataclass(frozen=True)
class StdlibPackage:
    """One owned package, with only its actual build dependencies resolved."""

    root: str
    path: str
    name: str
    manifest: dict
    encoded: bytes
    dependencies: dict[str, str]

    def node(self) -> PackageNode:
        return PackageNode(
            self.name,
            self.root,
            self.dependencies,
            {"path": self.root},
            hashlib.sha256(self.encoded).hexdigest(),
            (),
            (),
        )


class StdlibComposition:
    """Discover ownership first, then order packages by real dependency edges."""

    @staticmethod
    def load(root: str, *, require_stdlib: bool = True) -> tuple[StdlibPackage, ...]:
        root = os.path.realpath(root)
        reader = PackageManifestReader()
        validator = PackageManifestValidator()
        pending = deque([root])
        packages: dict[str, StdlibPackage] = {}
        roots: dict[str, str] = {}
        composed = False
        while pending:
            directory = pending.popleft()
            key = os.path.normcase(directory)
            if key in packages:
                if composed:
                    raise ValueError(f"duplicate stdlib child ownership of {directory!r}")
                continue
            path = os.path.join(directory, "btrc.toml")
            manifest, encoded = reader.read_document(path)
            name = validator.validate_identity(manifest, path)
            if directory == root:
                composed = "children" in manifest["package"]
                if (composed or require_stdlib) and name != "btrc_stdlib_runtime":
                    raise ValueError("stdlib manifest must declare btrc_stdlib_runtime")
            elif (composed or require_stdlib) and not name.startswith(NativeLinkPlan.STDLIB_PACKAGE_PREFIX):
                raise ValueError(f"stdlib group {directory!r} must declare a btrc_stdlib_ package identity")
            if name in roots:
                raise ValueError(f"duplicate stdlib package identity {name!r} in {roots[name]!r} and {directory!r}")
            roots[name] = directory
            for child in manifest["package"].get("children", ()):
                target = os.path.join(directory, child)
                if os.path.islink(target) or os.path.islink(os.path.join(target, "btrc.toml")):
                    raise ValueError(f"stdlib child {target!r} must be a direct, non-symlink package")
                if not os.path.isfile(os.path.join(target, "btrc.toml")):
                    raise ValueError(f"stdlib child {target!r} is missing btrc.toml")
                pending.append(target)
            targets = {}
            for alias, specification in validator.dependencies(manifest, path).items():
                if "path" not in specification:
                    raise ValueError(f"stdlib dependency {alias!r} must be a path package inside the stdlib")
                target = os.path.realpath(os.path.join(directory, specification["path"]))
                if os.path.commonpath((root, target)) != root or target == root:
                    raise ValueError(f"stdlib dependency {alias!r} must stay inside the stdlib tree")
                targets[alias] = target
                if not composed:
                    pending.append(target)
            packages[key] = StdlibPackage(directory, path, name, manifest, encoded, targets)

        ordered: dict[str, StdlibPackage] = {}
        visiting: set[str] = set()

        def visit(package: StdlibPackage) -> str:
            if package.root in visiting:
                raise ValueError(f"stdlib package dependency cycle through {package.path!r}")
            if package.root not in ordered:
                visiting.add(package.root)
                dependencies = {}
                for alias, target in package.dependencies.items():
                    provider = packages.get(os.path.normcase(target))
                    if provider is None:
                        raise ValueError(
                            f"stdlib dependency {alias!r} in {package.path!r} targets unowned package {target!r}"
                        )
                    dependencies[alias] = visit(provider)
                visiting.remove(package.root)
                ordered[package.root] = replace(package, dependencies=dependencies)
            return package.name

        for package in packages.values():
            visit(package)
        return tuple(ordered.values())


class PackageUniverse:
    """Own manifest discovery, lockfile policy, and dependency materialization."""

    def __init__(
        self,
        git_dependencies: GitDependencyCache | None = None,
        *,
        manifest_reader: PackageManifestReader | None = None,
        file_store: PackageFileStore | None = None,
        manifest_validator: PackageManifestValidator | None = None,
    ) -> None:
        owned_store = file_store
        if owned_store is None and git_dependencies is not None:
            owned_store = git_dependencies.file_store
        if owned_store is None and manifest_reader is not None:
            owned_store = manifest_reader.file_store
        self.file_store = owned_store or PackageFileStore()
        if git_dependencies is not None and git_dependencies.file_store is not self.file_store:
            raise ValueError("PackageUniverse and Git cache must share one file store")
        if manifest_reader is not None and manifest_reader.file_store is not self.file_store:
            raise ValueError("PackageUniverse and manifest reader must share one file store")
        self.git_dependencies = git_dependencies or GitDependencyCache(file_store=self.file_store)
        self.manifest_reader = manifest_reader or PackageManifestReader(file_store=self.file_store)
        self.manifest_validator = manifest_validator or PackageManifestValidator()

    @staticmethod
    def find_manifest(start_directory: str) -> str | None:
        """Walk upward from a directory to the nearest ``btrc.toml``."""

        directory = os.path.abspath(start_directory)
        while True:
            candidate = os.path.join(directory, "btrc.toml")
            if os.path.exists(candidate):
                return candidate
            parent = os.path.dirname(directory)
            if parent == directory:
                return None
            directory = parent

    def resolve_for(
        self,
        input_path: str,
        *,
        refresh: bool = False,
        target: str | PackageTarget | None = None,
    ) -> ResolvedPackages:
        """Resolve the dependencies governing one input file."""

        selected_target = PackageTarget.coerce(target)
        manifest = self.find_manifest(os.path.dirname(os.path.abspath(input_path)))
        if manifest is None:
            return ResolvedPackages.empty(selected_target)
        try:
            return self.resolve_manifest(manifest, refresh=refresh, target=target)
        except (subprocess.SubprocessError, ValueError, OSError) as error:
            detail = (getattr(error, "stderr", None) or "").strip()
            message = f"package resolution failed: {error}"
            if detail:
                message = f"{message}\n  {detail}"
            raise IncludeResolutionError(message) from error

    def resolve_manifest(
        self,
        manifest_path: str,
        *,
        refresh: bool = False,
        target: str | PackageTarget | None = None,
    ) -> ResolvedPackages:
        """Resolve one manifest, using its lock when current."""

        manifest_path = os.path.abspath(manifest_path)
        manifest_directory = os.path.dirname(manifest_path)
        lock_path = os.path.join(manifest_directory, "btrc.lock")
        manifest = self.manifest_reader.read(manifest_path)
        selected_target = PackageTarget.coerce(target)
        if "manifest-version" in manifest:
            return self._resolve_version_one(
                manifest_path,
                manifest,
                selected_target,
                refresh=refresh,
            )
        dependencies = manifest.get("dependencies", {})
        if not isinstance(dependencies, dict):
            raise ValueError("manifest 'dependencies' must be a table")
        dependencies_hash = self.dependencies_hash(dependencies)

        if not refresh and os.path.exists(lock_path):
            locked = self._load_lock(
                lock_path,
                dependencies_hash,
                manifest_directory,
            )
            if locked is not None:
                return ResolvedPackages(manifest_path, locked, native_plan=NativeLinkPlan.empty(selected_target))

        resolved = {
            name: self._resolve_dependency(
                name,
                specification,
                manifest_directory,
                refresh=refresh,
            )
            for name, specification in dependencies.items()
        }
        self._write_lock(
            lock_path,
            dependencies_hash,
            resolved,
            manifest_directory,
        )
        return ResolvedPackages(manifest_path, resolved, native_plan=NativeLinkPlan.empty(selected_target))

    def _strict_lock(self, path: str) -> dict | None:
        if not os.path.exists(path):
            return None
        lock = self.file_store.read_json(path)
        if not isinstance(lock, dict):
            raise LockfileError(f"cannot parse strict package lock {path!r} as UTF-8 JSON")
        schema = lock.get("schema")
        if schema in (1, LOCK_SCHEMA):
            return None
        if schema != PACKAGE_GRAPH_LOCK_SCHEMA:
            raise LockfileVersionError(
                f"unsupported btrc.lock schema {schema!r} in {path!r} "
                f"(this compiler supports schema {PACKAGE_GRAPH_LOCK_SCHEMA} for version-1 manifests)"
            )
        if set(lock) != {"manifest-hash", "packages", "root", "schema"}:
            raise LockfileError(f"invalid schema-{PACKAGE_GRAPH_LOCK_SCHEMA} lockfile {path!r}: unexpected fields")
        if (
            not isinstance(lock["manifest-hash"], str)
            or _SHA256.fullmatch(lock["manifest-hash"]) is None
            or not isinstance(lock["root"], str)
            or _IDENTIFIER.fullmatch(lock["root"]) is None
            or not isinstance(lock["packages"], list)
        ):
            raise LockfileError(f"invalid schema-{PACKAGE_GRAPH_LOCK_SCHEMA} lockfile {path!r}")
        names: set[str] = set()
        dependency_targets: list[str] = []
        for entry in lock["packages"]:
            if not isinstance(entry, dict) or set(entry) != {
                "dependencies",
                "manifest-hash",
                "name",
                "source",
            }:
                raise LockfileError(f"invalid schema-{PACKAGE_GRAPH_LOCK_SCHEMA} package in {path!r}")
            if (
                not isinstance(entry["name"], str)
                or not isinstance(entry["manifest-hash"], str)
                or not isinstance(entry["dependencies"], dict)
                or not isinstance(entry["source"], dict)
            ):
                raise LockfileError(f"invalid schema-{PACKAGE_GRAPH_LOCK_SCHEMA} package in {path!r}")
            name = entry["name"]
            dependencies = entry["dependencies"]
            source = entry["source"]
            valid_dependencies = all(
                isinstance(alias, str)
                and _IDENTIFIER.fullmatch(alias) is not None
                and isinstance(target, str)
                and _IDENTIFIER.fullmatch(target) is not None
                for alias, target in dependencies.items()
            )
            valid_path_source = (
                set(source) == {"path"}
                and isinstance(source["path"], str)
                and bool(source["path"])
                and not os.path.isabs(source["path"])
            )
            valid_git_source = (
                set(source) == {"commit", "git", "rev"}
                and isinstance(source["commit"], str)
                and _GIT_COMMIT.fullmatch(source["commit"]) is not None
                and isinstance(source["git"], str)
                and bool(source["git"])
                and isinstance(source["rev"], str)
                and bool(source["rev"])
                and not source["rev"].startswith("-")
            )
            if (
                _IDENTIFIER.fullmatch(name) is None
                or name in names
                or _SHA256.fullmatch(entry["manifest-hash"]) is None
                or not valid_dependencies
                or not (valid_path_source or valid_git_source)
            ):
                raise LockfileError(f"invalid schema-{PACKAGE_GRAPH_LOCK_SCHEMA} package in {path!r}")
            names.add(name)
            dependency_targets.extend(dependencies.values())
        if lock["root"] not in names or any(target not in names for target in dependency_targets):
            raise LockfileError(f"invalid schema-{PACKAGE_GRAPH_LOCK_SCHEMA} package graph in {path!r}")
        return lock

    @staticmethod
    def _pinned_commits(lock: dict | None) -> dict[tuple[str, str], str]:
        pinned = {}
        for package in () if lock is None else lock["packages"]:
            source = package["source"]
            if set(source) == {"commit", "git", "rev"}:
                pinned[(source["git"], source["rev"])] = source["commit"]
        return pinned

    def _strict_dependency_source(
        self,
        alias: str,
        specification: Mapping,
        manifest_directory: str,
        pinned: Mapping[tuple[str, str], str],
        *,
        refresh: bool,
    ) -> tuple[str, dict[str, str]]:
        if "path" in specification:
            root = os.path.realpath(os.path.join(manifest_directory, specification["path"]))
            if not os.path.isdir(root):
                manifest = os.path.join(manifest_directory, "btrc.toml")
                raise ValueError(
                    f"path dependency {alias!r} does not name a directory: {specification['path']!r}; "
                    f"every program under {manifest} resolves all the dependencies it declares, imported or not"
                )
            return root, {"path": root}
        revision = next(
            (specification[field] for field in ("rev", "tag", "branch") if field in specification),
            "HEAD",
        )
        pinned_commit = None if refresh else pinned.get((specification["git"], revision))
        root = self.git_dependencies.resolve(
            alias,
            specification["git"],
            revision,
            refresh=refresh,
            pinned_commit=pinned_commit,
        )
        return os.path.realpath(root), {
            "commit": self.git_dependencies.resolved_commit(root),
            "git": specification["git"],
            "rev": revision,
        }

    @staticmethod
    def _locked_route(lock_root: str, route: str | None, dependency_root: str, declared: str) -> str:
        """Where a path dependency lies, as its manifest says it, from the package that holds the lock.

        The lock is tracked, so it reads the same in every checkout and in a
        build that places a copy where a checkout has a link: links are not
        resolved, and the text is the declared path joined to the declaring
        package's own. ``..`` steps back over a directory but never over a
        link, whose parent is not where the link lies. A package is still
        identified by its resolved directory; this is only how the lock names
        it. A dependency declared by an absolute path, or by a package the
        lock does not name by a path of its own (one fetched from git), has
        no such text and keeps the route from the lock to where it resolved.
        """

        if route is None or os.path.isabs(declared):
            return os.path.relpath(dependency_root, lock_root)
        parts = [] if route == os.curdir else route.split(os.sep)
        spelled = declared.replace(os.altsep, os.sep) if os.altsep else declared
        for part in spelled.split(os.sep):
            if part in ("", os.curdir):
                continue
            behind = part == os.pardir and parts and parts[-1] != os.pardir
            if behind and not os.path.islink(os.path.join(lock_root, *parts)):
                parts.pop()
            else:
                parts.append(part)
        return os.sep.join(parts) or os.curdir

    def _resolve_strict_node(
        self,
        root: str,
        source: Mapping[str, str],
        nodes_by_root: dict[str, PackageNode],
        roots_by_name: dict[str, str],
        visiting: list[str],
        pinned: Mapping[tuple[str, str], str],
        *,
        refresh: bool,
        lock_root: str | None = None,
    ) -> str:
        """Resolve one package and what it depends on; `source` is how the lock names it.

        A path package's `source` path is its route from `lock_root`, the
        package the lock belongs to (the first call's own root).
        """

        root = os.path.realpath(root)
        lock_root = root if lock_root is None else lock_root
        if root in nodes_by_root:
            return nodes_by_root[root].name
        if root in visiting:
            start = visiting.index(root)
            cycle_roots = visiting[start:] + [root]
            cycle = " -> ".join(os.path.basename(path) or path for path in cycle_roots)
            raise ValueError(f"package dependency cycle: {cycle}")
        manifest_path = os.path.join(root, "btrc.toml")
        if not os.path.isfile(manifest_path):
            raise ValueError(f"package dependency root {root!r} is missing btrc.toml")
        manifest, manifest_bytes = self.manifest_reader.read_document(manifest_path)
        name = self.manifest_validator.validate_identity(manifest, manifest_path)
        previous_root = roots_by_name.get(name)
        if previous_root is not None and previous_root != root:
            raise ValueError(f"package name {name!r} resolves to both {previous_root!r} and {root!r}")
        roots_by_name[name] = root
        visiting.append(root)
        aliases = {}
        for alias, specification in sorted(self.manifest_validator.dependencies(manifest, manifest_path).items()):
            dependency_root, dependency_source = self._strict_dependency_source(
                alias,
                specification,
                root,
                pinned,
                refresh=refresh,
            )
            if "path" in dependency_source:
                dependency_source = {
                    "path": self._locked_route(lock_root, source.get("path"), dependency_root, specification["path"])
                }
            aliases[alias] = self._resolve_strict_node(
                dependency_root,
                dependency_source,
                nodes_by_root,
                roots_by_name,
                visiting,
                pinned,
                refresh=refresh,
                lock_root=lock_root,
            )
        visiting.pop()
        manifest_hash = hashlib.sha256(manifest_bytes).hexdigest()
        node = PackageNode(
            name=name,
            root=root,
            dependencies=aliases,
            source=source,
            manifest_hash=manifest_hash,
            native=self.manifest_validator.native(manifest, root, name, manifest_path),
            bindings=self.manifest_validator.bindings(manifest, root, name, manifest_path),
            exported_modules=self.manifest_validator.exported_modules(manifest, manifest_path) or (),
            dsp_only=self.manifest_validator.dsp_only(manifest, manifest_path),
        )
        nodes_by_root[root] = node
        return name

    @staticmethod
    def _strict_lock_payload(
        root: str,
        root_package: str,
        nodes: Mapping[str, PackageNode],
    ) -> dict:
        packages = []
        for package in sorted(nodes.values(), key=lambda item: item.name):
            source = dict(package.source)
            # A path package carries its route from the lock's package already; an absolute one is another
            # caller's resolved directory.
            if "path" in source and os.path.isabs(source["path"]):
                source["path"] = os.path.relpath(source["path"], root)
            packages.append(
                {
                    "dependencies": dict(sorted(package.dependencies.items())),
                    "manifest-hash": package.manifest_hash,
                    "name": package.name,
                    "source": source,
                }
            )
        graph_hash = hashlib.sha256(
            json.dumps(packages, allow_nan=False, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        return {
            "manifest-hash": graph_hash,
            "packages": packages,
            "root": root_package,
            "schema": PACKAGE_GRAPH_LOCK_SCHEMA,
        }

    def _covered_by_enclosing_lock(self, root: str) -> bool:
        """Whether a package further up already locks this one as a path package.

        Such a package is one node of the enclosing graph, as a stdlib group is
        under the stdlib root. That lock covers it, so resolving the package on
        its own publishes no second lock beside its manifest.
        """

        directory = os.path.dirname(root)
        while True:
            if os.path.isfile(os.path.join(directory, "btrc.toml")):
                lock = self._strict_lock(os.path.join(directory, "btrc.lock"))
                for package in () if lock is None else lock["packages"]:
                    path = package["source"].get("path")
                    if path is not None and os.path.realpath(os.path.join(directory, path)) == root:
                        return True
            parent = os.path.dirname(directory)
            if parent == directory:
                return False
            directory = parent

    def _resolve_version_one(
        self,
        manifest_path: str,
        manifest: Mapping,
        target: PackageTarget,
        *,
        refresh: bool,
    ) -> ResolvedPackages:
        root = os.path.realpath(os.path.dirname(manifest_path))
        lock_path = os.path.join(root, "btrc.lock")
        lock = self._strict_lock(lock_path)
        nodes_by_root: dict[str, PackageNode] = {}
        root_package = self._resolve_strict_node(
            root,
            {"path": os.curdir},
            nodes_by_root,
            {},
            [],
            self._pinned_commits(lock),
            refresh=refresh,
        )
        nodes = {node.name: node for node in nodes_by_root.values()}
        # SDK providers enter through the compiler's standard-library plan
        # later. A dependency alias cannot grant that privilege to an app.
        if any(node.native or node.bindings for node in nodes.values()) and protected_source(
            manifest_path, applications_only=True
        ):
            raise ValueError("application packages cannot declare native bindings or providers")
        # The stdlib lock inventories all owned packages. Import resolution and
        # native selection still see only the root's actual dependency closure.
        lock_nodes = nodes
        if root_package == "btrc_stdlib_runtime" and "children" in manifest["package"]:
            lock_nodes = {package.name: package.node() for package in StdlibComposition.load(root)}
        payload = self._strict_lock_payload(root, root_package, lock_nodes)
        if lock != payload and (os.path.exists(lock_path) or not self._covered_by_enclosing_lock(root)):
            self.file_store.write_json(lock_path, payload, file_mode=0o644)
        root_node = nodes[root_package]
        entries = {alias: {"path": nodes[package].root} for alias, package in root_node.dependencies.items()}
        declarations = tuple(
            declaration
            for package in sorted(nodes.values(), key=lambda item: item.name)
            for declaration in package.native
        )
        return ResolvedPackages(
            manifest_path,
            entries,
            nodes=nodes,
            root_package=root_package,
            native_plan=NativeLinkPlan(target, tuple(nodes.values()), declarations),
        )

    @staticmethod
    def dependencies_hash(dependencies: Mapping) -> str:
        """Return the lock staleness stamp for a dependency table."""

        canonical = json.dumps(dependencies, sort_keys=True, default=str)
        return hashlib.sha256(canonical.encode()).hexdigest()[:16]

    def _resolve_dependency(
        self,
        name: str,
        specification,
        manifest_directory: str,
        *,
        refresh: bool = False,
    ) -> dict[str, str]:
        if isinstance(specification, str):
            if not specification:
                raise ValueError(f"dependency '{name}' has an empty path")
            path = specification
            if not os.path.isabs(path):
                path = os.path.normpath(os.path.join(manifest_directory, path))
            return {"path": path}
        if not isinstance(specification, dict):
            raise ValueError(f"dependency '{name}' must be a path string or dependency table")
        if "path" in specification:
            path = specification["path"]
            if not isinstance(path, str) or not path:
                raise ValueError(f"dependency '{name}' must specify a non-empty path")
            if not os.path.isabs(path):
                path = os.path.normpath(os.path.join(manifest_directory, path))
            return {"path": path}
        if "git" in specification:
            revision = specification.get("rev") or specification.get("tag") or specification.get("branch") or "HEAD"
            path = self.git_dependencies.resolve(
                name,
                specification["git"],
                revision,
                refresh=refresh,
            )
            return {
                "commit": self.git_dependencies.resolved_commit(path),
                "git": specification["git"],
                "path": path,
                "rev": revision,
            }
        raise ValueError(f"dependency '{name}' must specify a path or git source")

    def _load_lock(
        self,
        lock_path: str,
        dependencies_hash: str,
        manifest_directory: str,
    ) -> dict[str, dict[str, str]] | None:
        """Return a schema-v2 resolution, or ``None`` for stale data."""

        lock = self.file_store.read_json(lock_path)
        if lock is None:
            if not os.path.exists(lock_path):
                return None
            raise LockfileError(f"cannot parse '{lock_path}' as a bounded UTF-8 JSON lockfile")
        if not isinstance(lock, dict):
            raise LockfileError(f"invalid '{lock_path}': lockfile root must be an object")
        schema = lock.get("schema")
        if schema is None:
            if set(lock) <= {"manifest_hash", "packages"} and "packages" in lock:
                return None
            raise LockfileError(f"invalid legacy lockfile '{lock_path}'")
        if schema != LOCK_SCHEMA:
            if schema == 1:
                return None
            raise LockfileVersionError(
                f"unsupported btrc.lock schema {schema!r} in '{lock_path}' "
                f"(this compiler supports schema {LOCK_SCHEMA})"
            )
        if set(lock) != {"manifest_hash", "packages", "schema"}:
            raise LockfileError(f"invalid schema-{LOCK_SCHEMA} lockfile '{lock_path}': unexpected fields")
        if not isinstance(lock["manifest_hash"], str):
            raise LockfileError(f"invalid schema-{LOCK_SCHEMA} lockfile '{lock_path}': manifest hash must be text")
        if lock["manifest_hash"] != dependencies_hash:
            return None
        locked_packages = lock["packages"]
        if not isinstance(locked_packages, dict):
            raise LockfileError(f"invalid schema-{LOCK_SCHEMA} lockfile '{lock_path}': packages must be an object")
        self._validate_locked_packages(locked_packages, lock_path)

        packages: dict[str, dict[str, str]] = {}
        for name, value in locked_packages.items():
            entry = dict(value)
            if "git" in entry:
                entry["commit"] = entry["commit"].lower()
                entry["path"] = self.git_dependencies.resolve(
                    name,
                    entry["git"],
                    entry["rev"],
                    pinned_commit=entry["commit"],
                )
            elif not os.path.isabs(entry["path"]):
                entry["path"] = os.path.normpath(os.path.join(manifest_directory, entry["path"]))
            packages[name] = entry
        return packages

    def _validate_locked_packages(
        self,
        locked_packages: dict,
        lock_path: str,
    ) -> None:
        for name, entry in locked_packages.items():
            if not isinstance(name, str) or not name or not isinstance(entry, dict):
                raise LockfileError(f"invalid schema-{LOCK_SCHEMA} package entry in '{lock_path}'")
            if "git" in entry:
                valid = (
                    set(entry) == {"commit", "git", "rev"}
                    and isinstance(entry["git"], str)
                    and bool(entry["git"])
                    and isinstance(entry["rev"], str)
                    and bool(entry["rev"])
                    and not entry["rev"].startswith("-")
                    and self.git_dependencies.is_commit_sha(entry["commit"])
                )
                if not valid:
                    raise LockfileError(f"invalid locked Git dependency '{name}' in '{lock_path}'")
            elif not (set(entry) == {"path"} and isinstance(entry["path"], str) and bool(entry["path"])):
                raise LockfileError(f"invalid locked path dependency '{name}' in '{lock_path}'")

    def _write_lock(
        self,
        lock_path: str,
        dependencies_hash: str,
        resolved: Mapping[str, Mapping[str, str]],
        manifest_directory: str,
    ) -> None:
        """Atomically record portable paths and immutable Git resolutions."""

        packages = {}
        for name, entry in resolved.items():
            if "git" in entry:
                packages[name] = {
                    "commit": entry["commit"],
                    "git": entry["git"],
                    "rev": entry["rev"],
                }
            else:
                packages[name] = {"path": os.path.relpath(entry["path"], manifest_directory)}
        self.file_store.write_json(
            lock_path,
            {
                "manifest_hash": dependencies_hash,
                "packages": packages,
                "schema": LOCK_SCHEMA,
            },
            file_mode=0o644,
        )


class GitDependencyCache:
    """Own Git execution, ref pinning, and immutable checkout publication."""

    REF_RECORD_SCHEMA = 1
    GIT_TIMEOUT_SECONDS = 300

    def __init__(
        self,
        cache_directory: str | None = None,
        *,
        file_store: PackageFileStore | None = None,
    ) -> None:
        self._configured_cache_directory = cache_directory
        self.file_store = file_store or PackageFileStore()

    def resolve(
        self,
        name: str,
        url: str,
        revision: str,
        refresh: bool = False,
        *,
        pinned_commit: str | None = None,
    ) -> str:
        """Return an immutable checkout for ``url`` at an exact commit."""

        self._validate_source(name, url, revision)
        immutable_commit = pinned_commit or (revision if self.is_commit_sha(revision) else None)
        if immutable_commit is not None:
            if not isinstance(immutable_commit, str):
                raise ValueError(f"git dependency '{name}' has an invalid pinned commit")
            commit = immutable_commit.lower()
            if not self.is_commit_sha(commit):
                raise ValueError(f"git dependency '{name}' has an invalid pinned commit")
            return self._ensure_commit_checkout(
                name,
                url,
                revision,
                commit,
            )

        record_path = self._ref_record_path(name, url, revision)
        if not refresh:
            record = self.file_store.read_json(record_path)
            if self._valid_ref_record(record, name, url, revision):
                return self._ensure_commit_checkout(
                    name,
                    url,
                    revision,
                    record["commit"],
                )

        checkout, commit = self._clone_requested_ref(name, url, revision)
        self._publish_ref_record(record_path, name, url, revision, commit)
        return checkout

    def resolved_commit(self, checkout: str) -> str:
        """Read and validate the exact commit checked out at ``checkout``."""

        commit = self._git(["-C", checkout, "rev-parse", "--verify", "HEAD"]).stdout.strip().lower()
        if not self.is_commit_sha(commit):
            raise ValueError(f"git checkout '{checkout}' did not resolve to a full commit SHA")
        return commit

    def cache_identity(self, name: str, url: str, revision: str) -> str:
        """Return collision-resistant identity over the exact source tuple."""

        digest = hashlib.sha256()
        for part in (name, url, revision):
            encoded = part.encode("utf-8")
            digest.update(len(encoded).to_bytes(8, "big"))
            digest.update(encoded)
        return digest.hexdigest()

    def is_commit_sha(self, value: str) -> bool:
        """Return whether value is a complete SHA-1 or SHA-256 object id."""

        return (
            isinstance(value, str)
            and len(value) in (40, 64)
            and all(character in "0123456789abcdef" for character in value.lower())
        )

    def _validate_source(self, name: str, url: str, revision: str) -> None:
        if not isinstance(name, str) or not name:
            raise ValueError("git dependency name must be a non-empty string")
        if not isinstance(url, str) or not url:
            raise ValueError(f"git dependency '{name}' must specify a non-empty URL")
        if not isinstance(revision, str) or not revision or revision.startswith("-"):
            raise ValueError(f"git dependency '{name}' has an invalid revision")

    def _cache_directory(self) -> str:
        directory = self._configured_cache_directory or os.environ.get("BTRC_PKG_CACHE")
        directory = directory or os.path.expanduser("~/.btrc/pkgs")
        os.makedirs(directory, exist_ok=True)
        return directory

    def _safe_label(self, name: str, revision: str) -> str:
        label = "".join(
            character if character.isalnum() or character in "-._" else "_" for character in f"{name}-{revision}"
        )
        return (label or "dependency")[:64]

    def _ref_record_path(self, name: str, url: str, revision: str) -> str:
        identity = self.cache_identity(name, url, revision)
        return os.path.join(
            self._cache_directory(),
            f".{self._safe_label(name, revision)}-{identity}.ref.json",
        )

    def _checkout_path(
        self,
        name: str,
        url: str,
        revision: str,
        commit: str,
    ) -> str:
        identity = self.cache_identity(name, url, revision)
        return os.path.join(
            self._cache_directory(),
            f"{self._safe_label(name, revision)}-{identity}-{commit}",
        )

    def _valid_ref_record(
        self,
        record,
        name: str,
        url: str,
        revision: str,
    ) -> bool:
        return (
            isinstance(record, dict)
            and set(record) == {"commit", "git", "name", "rev", "schema"}
            and record["schema"] == self.REF_RECORD_SCHEMA
            and record["name"] == name
            and record["git"] == url
            and record["rev"] == revision
            and self.is_commit_sha(record["commit"])
        )

    def _publish_ref_record(
        self,
        path: str,
        name: str,
        url: str,
        revision: str,
        commit: str,
    ) -> None:
        self.file_store.write_json(
            path,
            {
                "commit": commit,
                "git": url,
                "name": name,
                "rev": revision,
                "schema": self.REF_RECORD_SCHEMA,
            },
        )

    def _clone_requested_ref(
        self,
        name: str,
        url: str,
        revision: str,
    ) -> tuple[str, str]:
        temporary = self._clone_to_temporary(name, url, revision)
        try:
            self._checkout(temporary, revision)
            commit = self.resolved_commit(temporary)
            destination = self._checkout_path(name, url, revision, commit)
            return self._publish_checkout(temporary, destination, commit), commit
        finally:
            shutil.rmtree(temporary, ignore_errors=True)

    def _ensure_commit_checkout(
        self,
        name: str,
        url: str,
        revision: str,
        commit: str,
    ) -> str:
        destination = self._checkout_path(name, url, revision, commit)
        if self._checkout_matches(destination, commit):
            return os.path.abspath(destination)
        self._remove_cache_entry(destination)
        temporary = self._clone_to_temporary(name, url, revision)
        try:
            self._checkout(temporary, commit)
            actual = self.resolved_commit(temporary)
            if actual != commit:
                raise ValueError(f"git dependency '{name}' resolved pinned commit {commit} to {actual}")
            return self._publish_checkout(temporary, destination, commit)
        finally:
            shutil.rmtree(temporary, ignore_errors=True)

    def _clone_to_temporary(self, name: str, url: str, revision: str) -> str:
        prefix = f".{self._safe_label(name, revision)}-{self.cache_identity(name, url, revision)[:16]}-"
        temporary = tempfile.mkdtemp(
            prefix=prefix,
            dir=self._cache_directory(),
        )
        try:
            self._git(["clone", "--quiet", "--", url, temporary])
        except BaseException:
            shutil.rmtree(temporary, ignore_errors=True)
            raise
        return temporary

    def _publish_checkout(
        self,
        temporary: str,
        destination: str,
        commit: str,
    ) -> str:
        try:
            os.rename(temporary, destination)
        except OSError:
            if not self._checkout_matches(destination, commit):
                raise
        return os.path.abspath(destination)

    def _checkout_matches(self, path: str, commit: str) -> bool:
        if not os.path.isdir(os.path.join(path, ".git")):
            return False
        try:
            return self.resolved_commit(path) == commit
        except OSError, ValueError, subprocess.CalledProcessError:
            return False

    def _remove_cache_entry(self, path: str) -> None:
        if not os.path.lexists(path):
            return
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path)
        else:
            os.remove(path)

    def _git(self, arguments: list[str]) -> subprocess.CompletedProcess:
        return self._run_git(arguments, check=True)

    def _run_git(
        self,
        arguments: list[str],
        *,
        check: bool,
    ) -> subprocess.CompletedProcess:
        """Run Git noninteractively with a finite network bound."""

        environment = os.environ.copy()
        environment["GIT_TERMINAL_PROMPT"] = "0"
        environment["GCM_INTERACTIVE"] = "Never"
        return subprocess.run(
            ["git", *arguments],
            check=check,
            capture_output=True,
            text=True,
            timeout=self.GIT_TIMEOUT_SECONDS,
            env=environment,
        )

    def _checkout(self, destination: str, revision: str) -> None:
        for target in (f"origin/{revision}", revision):
            result = self._run_git(
                ["-C", destination, "checkout", "--quiet", "--detach", target],
                check=False,
            )
            if result.returncode == 0:
                return
        raise subprocess.CalledProcessError(
            result.returncode,
            result.args,
            output=result.stdout,
            stderr=result.stderr,
        )


__all__ = (
    "LOCK_SCHEMA",
    "GitDependencyCache",
    "IncludeResolutionError",
    "LockfileError",
    "LockfileVersionError",
    "PackageFileStore",
    "PackageManifestReader",
    "PackageUniverse",
    "ResolvedPackages",
)
