"""Shared C-runtime manifest, source marker, and catalog generation."""

from __future__ import annotations

import re
import tomllib
from copy import copy
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import Any

from . import GeneratedArtifact, GeneratedSourceError, GeneratedSourceStyle
from . import simd
from .intrinsic_effects import IntrinsicEffectManifest
from .manifest_fields import ManifestFields


class RuntimeManifestError(ValueError):
    """The shared runtime manifest or one of its source assets is invalid."""


@dataclass(frozen=True, slots=True)
class ProviderSignature:
    """The lowered ABI, independent of parameter spelling or declaration order."""

    name: str
    result: str
    parameters: tuple[str, ...]

    def describe(self) -> str:
        return f"{self.result} {self.name}({', '.join(self.parameters)})"


@dataclass(frozen=True, slots=True)
class RuntimeSourceSection:
    """One runtime helper body, ready for either compiler catalog."""

    name: str
    source: str
    bindings: tuple[ProviderSignature, ...] = ()


class RuntimeSourceMarker:
    """Parse the version-one runtime-helper section format."""

    _BEGIN = "/* btrc-runtime-helper:begin "
    _END = "/* btrc-runtime-helper:end "
    _COMMENT = re.compile(r"/\*.*?\*/|//[^\n]*(?:\n|$)", re.DOTALL)
    _IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")

    def parse(self, asset: Path) -> tuple[RuntimeSourceSection, ...]:
        data = asset.read_bytes()
        if b"\x00" in data or b"\r" in data:
            raise RuntimeManifestError(f"runtime asset must be NUL-free UTF-8 with LF endings: {asset}")
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as error:
            raise RuntimeManifestError(f"runtime asset is not UTF-8: {asset}") from error

        sections: list[RuntimeSourceSection] = []
        cursor = 0
        while True:
            begin = text.find(self._BEGIN, cursor)
            if begin < 0:
                self._validate_outside(text[cursor:], asset)
                break
            self._validate_outside(text[cursor:begin], asset)
            begin_line_end = text.find("\n", begin)
            if begin_line_end < 0:
                raise RuntimeManifestError(f"unterminated begin marker in {asset}")
            begin_line = text[begin:begin_line_end]
            if not begin_line.endswith(" */"):
                raise RuntimeManifestError(f"malformed begin marker in {asset}: {begin_line!r}")
            name = begin_line[len(self._BEGIN) : -3]
            if not self._IDENTIFIER.fullmatch(name):
                raise RuntimeManifestError(f"invalid helper marker name in {asset}: {name!r}")

            payload_start = begin_line_end + 1
            end_marker = f"{self._END}{name} */"
            end = text.find(end_marker, payload_start)
            if end < 0:
                raise RuntimeManifestError(f"missing end marker for {name} in {asset}")
            nested = text.find(self._BEGIN, payload_start, end)
            if nested >= 0:
                raise RuntimeManifestError(f"nested helper marker before {name} ends in {asset}")
            delimited_payload = text[payload_start:end]
            if not delimited_payload.endswith("\n"):
                raise RuntimeManifestError(f"helper {name} lacks its separator LF in {asset}")
            sections.append(RuntimeSourceSection(name=name, source=delimited_payload[:-1]))

            marker_end = end + len(end_marker)
            if marker_end < len(text) and text[marker_end] != "\n":
                raise RuntimeManifestError(f"end marker for {name} is not line-delimited in {asset}")
            cursor = marker_end + (1 if marker_end < len(text) else 0)

        names = [section.name for section in sections]
        if len(names) != len(set(names)):
            raise RuntimeManifestError(f"duplicate helper marker in {asset}")
        return tuple(sections)

    def _validate_outside(self, text: str, asset: Path) -> None:
        if self._COMMENT.sub("", text).strip():
            raise RuntimeManifestError(f"C behavior outside helper sections in {asset}")


class RuntimeVariant:
    """Resolve the runtime's build-variant conditionals for one variant.

    The runtime sources hold three variants of the string and ARC runtime: the
    threaded default, the single-threaded full runtime (`BTRC_SINGLE_THREADED`
    without `BTRC_BATCH_FAST_RUNTIME`, selected automatically for provably
    single-threaded whole programs), and the single-threaded batch runtime
    selected by `--batch-runtime` (`BTRC_SINGLE_THREADED` with
    `BTRC_BATCH_FAST_RUNTIME`). The catalog stores each helper with those
    conditionals already decided: the emitted C carries the variant it runs
    and none of the others. Every other conditional is kept, with the
    variant's terms folded out of a mixed condition.
    """

    MACROS = ("BTRC_SINGLE_THREADED", "BTRC_BATCH_FAST_RUNTIME")
    _DIRECTIVE = re.compile(r"[ \t]*#[ \t]*(if|ifdef|ifndef|elif|else|endif)\b(.*)\Z")
    _TOKEN = re.compile(r"\s*(defined|&&|\|\||!(?!=)|\(|\)|[A-Za-z_][A-Za-z0-9_]*|[^\s()!&|]+|.)")

    def __init__(self, batch: bool = False, *, single_threaded: bool | None = None) -> None:
        is_single = batch if single_threaded is None else single_threaded
        self._defined = {
            "BTRC_SINGLE_THREADED": is_single,
            "BTRC_BATCH_FAST_RUNTIME": batch,
        }

    def resolve(self, source: str, context: str) -> str:
        # Each frame: [kept, taking, taken]. A kept frame's directives stay in
        # the output; a decided frame keeps the lines of its one taken branch.
        frames: list[list[bool]] = []
        out: list[str] = []
        for line in source.split("\n"):
            match = self._DIRECTIVE.match(line)
            active = all(frame[1] for frame in frames)
            if match is None:
                if active:
                    out.append(line)
                continue
            keyword, rest = match.group(1), match.group(2)
            if keyword in ("if", "ifdef", "ifndef"):
                condition = self._condition(keyword, rest, context)
                if condition is None or not active:
                    frames.append([True, True, True])
                    if active:
                        out.append(line)
                elif isinstance(condition, bool):
                    frames.append([False, condition, condition])
                else:
                    frames.append([True, True, True])
                    out.append(f"#if {condition}")
                continue
            if not frames:
                raise RuntimeManifestError(f"unbalanced #{keyword} in {context}")
            frame = frames[-1]
            outer = all(enclosing[1] for enclosing in frames[:-1])
            if keyword == "endif":
                frames.pop()
                if frame[0] and outer:
                    out.append(line)
            elif keyword == "else":
                if frame[0]:
                    frame[1] = True
                    if outer:
                        out.append(line)
                else:
                    frame[1] = not frame[2]
                    frame[2] = True
            else:
                condition = self._condition("if", rest, context)
                if frame[0]:
                    if condition is not None and not isinstance(condition, str):
                        raise RuntimeManifestError(f"#elif on a build variant after a kept #if in {context}")
                    if outer:
                        out.append(line if condition is None else f"#elif {condition}")
                elif frame[2]:
                    frame[1] = False
                elif condition is None or isinstance(condition, str):
                    # The first branch that is still open becomes the #if.
                    text = rest.strip() if condition is None else condition
                    frame[0], frame[1], frame[2] = True, True, True
                    if outer:
                        out.append(f"#if {text}")
                else:
                    frame[1] = condition
                    frame[2] = condition
        if frames:
            raise RuntimeManifestError(f"unterminated conditional in {context}")
        return "\n".join(out)

    def _condition(self, keyword: str, rest: str, context: str) -> bool | str | None:
        """The condition decided for this variant: a bool, folded text, or None when it names no variant macro."""

        text = rest.split("/*", 1)[0].split("//", 1)[0].strip()
        if not any(re.search(rf"\b{macro}\b", text) for macro in self.MACROS):
            return None
        if keyword != "if":
            if text not in self._defined:
                raise RuntimeManifestError(f"malformed #{keyword} {text} in {context}")
            return self._defined[text] if keyword == "ifdef" else not self._defined[text]
        tokens = [token for token in self._TOKEN.findall(text) if token.strip()]
        value, position = self._or(tokens, 0, context)
        if position != len(tokens):
            raise RuntimeManifestError(f"cannot fold the build-variant condition {text!r} in {context}")
        return value

    def _or(self, tokens: list[str], position: int, context: str) -> tuple[bool | str, int]:
        terms: list[bool | str] = []
        value, position = self._and(tokens, position, context)
        terms.append(value)
        while position < len(tokens) and tokens[position] == "||":
            value, position = self._and(tokens, position + 1, context)
            terms.append(value)
        if any(term is True for term in terms):
            return True, position
        kept = [term for term in terms if term is not False]
        if not kept:
            return False, position
        return (kept[0] if len(kept) == 1 else " || ".join(self._grouped(term, "||") for term in kept)), position

    def _and(self, tokens: list[str], position: int, context: str) -> tuple[bool | str, int]:
        terms: list[bool | str] = []
        value, position = self._unary(tokens, position, context)
        terms.append(value)
        while position < len(tokens) and tokens[position] == "&&":
            value, position = self._unary(tokens, position + 1, context)
            terms.append(value)
        if any(term is False for term in terms):
            return False, position
        kept = [term for term in terms if term is not True]
        if not kept:
            return True, position
        return (kept[0] if len(kept) == 1 else " && ".join(self._grouped(term, "&&") for term in kept)), position

    def _unary(self, tokens: list[str], position: int, context: str) -> tuple[bool | str, int]:
        if position >= len(tokens):
            raise RuntimeManifestError(f"truncated build-variant condition in {context}")
        token = tokens[position]
        if token == "!":
            value, position = self._unary(tokens, position + 1, context)
            return (not value if isinstance(value, bool) else f"!{self._grouped(value, '!')}"), position
        if token == "(":
            value, position = self._or(tokens, position + 1, context)
            if position >= len(tokens) or tokens[position] != ")":
                raise RuntimeManifestError(f"unbalanced build-variant condition in {context}")
            return value, position + 1
        if token == "defined":
            if tokens[position + 1 : position + 2] == ["("] and tokens[position + 3 : position + 4] == [")"]:
                name, position = tokens[position + 2], position + 4
            else:
                name, position = tokens[position + 1], position + 2
            return self._defined.get(name, f"defined({name})"), position
        if token in self.MACROS:
            raise RuntimeManifestError(f"a build-variant macro is tested only with defined() in {context}")
        if token in ("&&", "||", ")"):
            raise RuntimeManifestError(f"malformed build-variant condition in {context}")
        return token, position + 1

    @staticmethod
    def _grouped(term: bool | str, operator: str) -> str:
        assert isinstance(term, str)
        simple = re.fullmatch(r"!?defined\([A-Za-z_][A-Za-z0-9_]*\)|!?[A-Za-z0-9_]+", term)
        if (
            simple
            or (operator == "||" and "||" not in term)
            or (operator == "&&" and "||" not in term and "&&" in term)
        ):
            return term
        return f"({term})"


@dataclass(frozen=True, slots=True)
class RuntimeCallFeatureSpec:
    prefix: str
    macro: str


@dataclass(frozen=True, slots=True)
class RuntimeHeaderFeatureSpec:
    header: str
    macro: str


@dataclass(frozen=True, slots=True)
class FreestandingRuntimeSpec:
    header: str
    header_source: str
    calls: tuple[str, ...]
    objects: tuple[str, ...]
    types: tuple[str, ...]
    literals: tuple[str, ...]
    call_features: tuple[RuntimeCallFeatureSpec, ...]
    header_features: tuple[RuntimeHeaderFeatureSpec, ...]


@dataclass(frozen=True, slots=True)
class RuntimeHelperSpec:
    name: str
    category: str
    asset: str
    source: str
    dependencies: tuple[str, ...]
    headers: tuple[str, ...]
    provided_types: tuple[str, ...]
    provided_objects: tuple[str, ...]
    source_visible: bool
    python_order: int | None
    btrc_order: int | None
    realtime_effect: str
    # None when the row does not spell the key: the helper reaches no raise.
    # An empty tuple reaches one and contains it.
    error_effect: tuple[str, ...] | None = None
    # `source` with the build-variant conditionals decided: the threaded
    # default, the single-threaded full runtime, and the batch runtime.
    threaded_source: str = ""
    single_threaded_source: str = ""
    batch_source: str = ""
    # Dependencies needed by single-threaded variants; None when identical to `dependencies`.
    single_threaded_dependencies: tuple[str, ...] | None = None

    def order_for(self, catalog: str) -> int | None:
        if catalog == "python":
            return self.python_order
        if catalog == "btrc":
            return self.btrc_order
        raise RuntimeManifestError(f"unknown runtime catalog: {catalog}")


@dataclass(frozen=True, slots=True)
class RuntimeObjectLibrariesSpec:
    """The system libraries one external object needs on some operating systems."""

    operating_systems: tuple[str, ...]
    names: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class RuntimeExternalObjectSpec:
    """A runtime C source compiled as its own translation unit and linked whole.

    Its declarations asset holds SDK-free helper sections that emitted units
    paste; a unit that retains any of them selects this object
    (docs/design/windows-os-services.md, "Selection unit"). The compilers never
    read this row: the build drivers do, through ``RuntimeObjects``.
    """

    source: str
    declarations: str
    helpers: tuple[str, ...]
    libraries: tuple[RuntimeObjectLibrariesSpec, ...]
    dependencies: tuple[str, ...] = ()

    def libraries_for(self, operating_system: str) -> tuple[str, ...]:
        return tuple(
            name
            for libraries in self.libraries
            if operating_system in libraries.operating_systems
            for name in libraries.names
        )


@dataclass(frozen=True, slots=True)
class RuntimeManifest:
    """Validated authoritative runtime specification and extracted payloads."""

    _FIELDS = ManifestFields(RuntimeManifestError)

    schema_version: int
    marker_version: int
    freestanding: FreestandingRuntimeSpec
    helpers: tuple[RuntimeHelperSpec, ...]
    external_objects: tuple[RuntimeExternalObjectSpec, ...] = ()

    _ROOT_KEYS = frozenset(
        {
            "schema_version",
            "marker_version",
            "freestanding_header",
            "freestanding",
            "runtime_call_features",
            "header_features",
            "helpers",
            "external_objects",
        }
    )
    _EXTERNAL_OBJECT_KEYS = frozenset({"source", "declarations", "libraries", "dependencies"})
    _OBJECT_LIBRARY_KEYS = frozenset({"os", "names"})
    _OPERATING_SYSTEMS = frozenset({"android", "ios", "linux", "macos", "windows"})
    # Declaration assets: their sections are pasted like helpers, but they only
    # declare what one external object defines.
    _DECLARATION_ASSETS = ("windows_os.h", "windows_daemon_image.h")
    _FREESTANDING_KEYS = frozenset({"calls", "objects", "types", "literals"})
    _CALL_FEATURE_KEYS = frozenset({"prefix", "macro"})
    _HEADER_FEATURE_KEYS = frozenset({"header", "macro"})
    _HELPER_KEYS = frozenset(
        {
            "name",
            "category",
            "asset",
            "dependencies",
            "headers",
            "provided_types",
            "provided_objects",
            "source_visible",
            "realtime_effect",
            "variant",
            "platform",
            "error_effect",
            "order",
        }
    )
    _OPTIONAL_HELPER_KEYS = frozenset(
        {"provided_types", "provided_objects", "realtime_effect", "variant", "platform", "error_effect"}
    )
    _PLATFORM_GUARDS = {
        "apple": "defined(__APPLE__)",
        "linux": "defined(__linux__)",
        "linux_desktop": "defined(__linux__) && !defined(__ANDROID__)",
        "unix": "!defined(_WIN32)",
        "windows": "defined(_WIN32)",
    }
    # What a helper can do to the calling thread's pending error
    # (docs/design/error-return-exceptions.md, section 2.2). "raise": it can
    # return with the flag set, so a call to it is followed by a guard.
    _ERROR_EFFECTS = frozenset({"raise"})
    _ERROR_RAISE = "__btrc_error_raise"
    _ARC_DRAIN = "__btrc_arc_drain"
    # The macro one runtime tests while it serves both exception lowerings, and
    # the row whose section gives it its default.
    _REALTIME_EFFECTS = frozenset(
        {
            "safe",
            "allocation",
            "arc",
            "exceptions",
            "strings",
            "collections",
            "locks",
            "logging",
            "blocking",
            "io",
            "runtime",
            "unknown",
        }
    )
    _CATALOGS = ("python", "btrc")
    _ASSETS = (
        "arc.c",
        "core.c",
        "cycles.c",
        "mutex.c",
        "os.c",
        "process.c",
        "strings.c",
        "Bootstrap.btrc",
        "Allocation.btrc",
        "StringRegistry.btrc",
        "StringPrimitives.btrc",
        "OwnedStrings.btrc",
        "ArcMetadata.btrc",
        "GpuScalar.btrc",
        "GpuValues.btrc",
        "ProcessPolicy.btrc",
        "Utf8.btrc",
        "OsPolicy.btrc",
        "ArcWeak.btrc",
        "ErrorPolicy.btrc",
        "ValueHash.btrc",
        "CycleOwners.btrc",
        "ThreadPolicy.btrc",
        "MutexPolicy.btrc",
        "CyclePolicy.btrc",
        "CycleGraph.btrc",
        "threads.c",
        "errors.c",
        "gpu.c",
        "windows_os.h",
        "windows_daemon_image.h",
    )
    _IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
    # A function definition: a parameter list followed by a body.
    _DEFINITION = re.compile(r"\)\s*\{")
    _C_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
    _C_NON_CODE = re.compile(
        r"/\*.*?\*/|//(?:\\\n|[^\n])*(?:\n|$)|\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'",
        re.DOTALL,
    )

    @classmethod
    def _provider_imports(cls, asset: str, helpers: list[dict[str, Any]]) -> tuple[str, ...]:
        """A provider may only bind to helpers on its manifest boundary."""
        local: set[str] = set()
        dependencies: set[str] = set()
        for row in helpers:
            if isinstance(row, dict) and row.get("asset") == asset:
                local.add(cls._FIELDS.string(row, "name", asset))
                dependencies.update(cls._string_tuple(row, "dependencies", asset))
        # Layout providers establish the ABI but have no callable import.
        layouts = {row["name"] for row in helpers if isinstance(row, dict) and row.get("provided_types") and "name" in row}
        return tuple(sorted(name.removeprefix("__btrc_") for name in dependencies - local - layouts))

    @classmethod
    def load(cls, manifest_path: Path, *, bootstrap_header: bytes | None = None) -> RuntimeManifest:
        try:
            manifest_data = manifest_path.read_bytes()
            if b"\x00" in manifest_data or b"\r" in manifest_data:
                raise RuntimeManifestError(f"runtime manifest must be NUL-free UTF-8 with LF endings: {manifest_path}")
            document = tomllib.loads(manifest_data.decode("utf-8"))
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
            raise RuntimeManifestError(f"cannot read runtime manifest {manifest_path}: {error}") from error
        cls._FIELDS.require_keys(document, cls._ROOT_KEYS, "runtime manifest")
        schema_version = cls._FIELDS.integer(document, "schema_version", "runtime manifest")
        marker_version = cls._FIELDS.integer(document, "marker_version", "runtime manifest")
        if schema_version != 3 or marker_version != 1:
            raise RuntimeManifestError(
                f"unsupported runtime manifest versions: schema={schema_version}, marker={marker_version}"
            )

        asset_root = manifest_path.parent
        freestanding_table = cls._FIELDS.table(document, "freestanding", "runtime manifest")
        cls._FIELDS.require_keys(freestanding_table, cls._FREESTANDING_KEYS, "freestanding")
        header = cls._FIELDS.string(document, "freestanding_header", "runtime manifest")
        if Path(header).name != header or not header.endswith(".h"):
            raise RuntimeManifestError(f"invalid freestanding header path: {header!r}")
        header_path = asset_root / header
        try:
            header_data = header_path.read_bytes()
            if b"\x00" in header_data or b"\r" in header_data:
                raise RuntimeManifestError(f"freestanding header must be NUL-free UTF-8 with LF endings: {header_path}")
            # A freestanding compilation publishes one relocatable header.
            # During regeneration, use the new provider in the same transaction.
            include = b'#include "Bootstrap.h"'
            if include in header_data:
                if bootstrap_header is None:
                    bootstrap_header = (asset_root / "Bootstrap.h").read_bytes()
                if not bootstrap_header or b"\x00" in bootstrap_header or b"\r" in bootstrap_header:
                    raise RuntimeManifestError("invalid bootstrap provider header")
                header_data = header_data.replace(include, bootstrap_header.rstrip(b"\n"))
            header_source = header_data.decode("utf-8")
        except (OSError, UnicodeDecodeError) as error:
            raise RuntimeManifestError(f"cannot read freestanding header {header_path}: {error}") from error

        call_features = cls._call_features(document.get("runtime_call_features", []))
        header_features = cls._header_features(document.get("header_features", []))
        freestanding = FreestandingRuntimeSpec(
            header=header,
            header_source=header_source,
            calls=cls._string_tuple(freestanding_table, "calls", "freestanding"),
            objects=cls._string_tuple(freestanding_table, "objects", "freestanding"),
            types=cls._string_tuple(freestanding_table, "types", "freestanding"),
            literals=cls._string_tuple(freestanding_table, "literals", "freestanding"),
            call_features=call_features,
            header_features=header_features,
        )

        helper_tables = document.get("helpers")
        if not isinstance(helper_tables, list) or not helper_tables:
            raise RuntimeManifestError("runtime manifest helpers must be a non-empty array of tables")
        marker = RuntimeSourceMarker()
        sections_by_asset: dict[str, tuple[RuntimeSourceSection, ...]] = {}
        sources: dict[str, tuple[str, str]] = {}
        contracts: dict[str, tuple[str, ProviderSignature]] = {}
        for asset_name in cls._ASSETS:
            asset_path = cls._resolve_asset_path(asset_root, asset_name)
            if not asset_path.is_file():
                raise RuntimeManifestError(f"missing runtime asset: {asset_path}")
            if asset_path.suffix == ".btrc":
                imports = cls._provider_imports(asset_name, helper_tables)
                # The freestanding provider also serves hosted programs. Only
                # emit the leaves explicitly requested by the hosted manifest.
                selected = None
                if asset_name == "Bootstrap.btrc":
                    selected = frozenset(
                        cls._FIELDS.string(row, "name", asset_name)
                        for row in helper_tables if isinstance(row, dict) and row.get("asset") == asset_name
                    )
                # The real path proves the provider lives in the SDK runtime tree.
                # That, not this generator, is what admits runtime primitives.
                sections = _hosted_sections(
                    str(asset_path.resolve()), asset_path.read_text(encoding="utf-8"), imports, selected
                )
            else:
                sections = marker.parse(asset_path)
            sections_by_asset[asset_name] = sections
            for section in sections:
                # An imported helper is compiled separately. Reject drift here,
                # before C promotions can hide a stale width or pointer type.
                for signature in section.bindings:
                    owner, previous = contracts.setdefault(signature.name, (asset_name, signature))
                    if previous != signature:
                        raise RuntimeManifestError(
                            f"runtime provider ABI mismatch for {signature.name}: "
                            f"{owner} has {previous.describe()}, {asset_name} has {signature.describe()}"
                        )
                if section.name in sources:
                    previous_asset = sources[section.name][0]
                    raise RuntimeManifestError(
                        f"helper {section.name} appears in both {previous_asset} and {asset_name}"
                    )
                sources[section.name] = (asset_name, section.source)

        helpers: list[RuntimeHelperSpec] = []
        expected_asset_order: dict[str, list[str]] = {asset: [] for asset in cls._ASSETS}
        for index, raw_helper in enumerate(helper_tables):
            context = f"helpers[{index}]"
            if not isinstance(raw_helper, dict):
                raise RuntimeManifestError(f"{context} must be a table")
            cls._FIELDS.require_keys(
                raw_helper,
                cls._HELPER_KEYS,
                context,
                required=cls._HELPER_KEYS - cls._OPTIONAL_HELPER_KEYS,
            )
            name = cls._FIELDS.string(raw_helper, "name", context)
            category = cls._FIELDS.string(raw_helper, "category", context)
            asset = cls._FIELDS.string(raw_helper, "asset", context)
            if not cls._IDENTIFIER.fullmatch(name):
                raise RuntimeManifestError(f"{context}.name is not a C identifier: {name!r}")
            if not cls._IDENTIFIER.fullmatch(category):
                raise RuntimeManifestError(f"{context}.category is not an identifier: {category!r}")
            if asset not in cls._ASSETS:
                raise RuntimeManifestError(f"{context}.asset is not a supported runtime asset: {asset!r}")
            source_entry = sources.get(name)
            if source_entry is None:
                raise RuntimeManifestError(f"missing source marker for helper {name}")
            if source_entry[0] != asset:
                raise RuntimeManifestError(
                    f"helper {name} declares asset {asset}, but its marker is in {source_entry[0]}"
                )
            # Select complete helpers here. Conditional branches within a
            # native helper still use the same variant resolver.
            if "variant" in raw_helper:
                variant = cls._FIELDS.string(raw_helper, "variant", context)
                guard = {
                    "batch": "#ifdef BTRC_BATCH_FAST_RUNTIME",
                    "standard": "#ifndef BTRC_BATCH_FAST_RUNTIME",
                    "biased": "#ifdef __BTRC_ARC_BIASED",
                }.get(variant)
                if guard is None:
                    raise RuntimeManifestError(f"{context}.variant requires batch, standard or biased")
                source_entry = (asset, f"{guard}\n{source_entry[1]}\n#endif")
            if "platform" in raw_helper:
                platform = cls._FIELDS.string(raw_helper, "platform", context)
                guard = cls._PLATFORM_GUARDS.get(platform)
                if guard is None or raw_helper.get("source_visible"):
                    raise RuntimeManifestError(f"{context}.platform requires a private helper and a known platform")
                source_entry = (asset, f"#if {guard}\n{source_entry[1]}\n#endif")
            if asset in ("gpu.c", "GpuValues.btrc"):
                source_entry = (asset, simd.specialize(name, source_entry[1]))
            order = cls._FIELDS.table(raw_helper, "order", context)
            cls._FIELDS.require_keys(
                order,
                frozenset(cls._CATALOGS),
                f"{context}.order",
                required=frozenset(),
            )
            if not order:
                raise RuntimeManifestError(f"{context}.order must name at least one compiler catalog")
            python_order = cls._optional_order(order, "python", context)
            btrc_order = cls._optional_order(order, "btrc", context)
            source_visible = raw_helper.get("source_visible")
            if type(source_visible) is not bool:
                raise RuntimeManifestError(f"{context}.source_visible must be a boolean")
            realtime_effect = raw_helper.get("realtime_effect", "unknown")
            if not isinstance(realtime_effect, str) or realtime_effect not in cls._REALTIME_EFFECTS:
                raise RuntimeManifestError(f"{context}.realtime_effect is invalid")
            error_effect = None
            if "error_effect" in raw_helper:
                error_effect = cls._string_tuple(raw_helper, "error_effect", context)
                unknown_effects = sorted(set(error_effect) - cls._ERROR_EFFECTS)
                if unknown_effects:
                    raise RuntimeManifestError(f"{context}.error_effect is invalid: {', '.join(unknown_effects)}")
            dependencies = cls._string_tuple(raw_helper, "dependencies", context)
            headers = cls._string_tuple(raw_helper, "headers", context)
            provided_types = cls._provided_identifiers(
                raw_helper,
                "provided_types",
                source_entry[1],
                context,
            )
            provided_objects = cls._provided_identifiers(
                raw_helper,
                "provided_objects",
                source_entry[1],
                context,
            )
            helpers.append(
                RuntimeHelperSpec(
                    name=name,
                    category=category,
                    asset=asset,
                    source=source_entry[1],
                    dependencies=dependencies,
                    headers=headers,
                    provided_types=provided_types,
                    provided_objects=provided_objects,
                    source_visible=source_visible,
                    python_order=python_order,
                    btrc_order=btrc_order,
                    realtime_effect=realtime_effect,
                    error_effect=error_effect,
                    threaded_source=RuntimeVariant(batch=False).resolve(source_entry[1], context),
                    single_threaded_source=RuntimeVariant(single_threaded=True, batch=False).resolve(
                        source_entry[1], context
                    ),
                    batch_source=RuntimeVariant(batch=True).resolve(source_entry[1], context),
                )
            )
            expected_asset_order[asset].append(name)

        # Compiler-owned SIMD operations share the value ABI. Append them in
        # the same order to both catalogs before dependency/effect validation.
        python_end = sum(helper.python_order is not None for helper in helpers)
        btrc_end = sum(helper.btrc_order is not None for helper in helpers)
        for index, emitted in enumerate(simd.helpers()):
            helpers.append(
                RuntimeHelperSpec(
                    name=emitted.name,
                    category="gpu",
                    asset="gpu.c",
                    source=emitted.source,
                    dependencies=emitted.dependencies,
                    headers=emitted.headers,
                    provided_types=emitted.provided_types,
                    provided_objects=(),
                    source_visible=False,
                    python_order=python_end + index,
                    btrc_order=btrc_end + index,
                    realtime_effect="safe",
                    threaded_source=emitted.source,
                    single_threaded_source=emitted.source,
                    batch_source=emitted.source,
                )
            )

        helpers = _with_runtime_primitives(helpers)
        manifest = cls(
            schema_version=schema_version,
            marker_version=marker_version,
            freestanding=freestanding,
            helpers=tuple(helpers),
            external_objects=cls._external_objects(document.get("external_objects", []), asset_root, helpers),
        )
        manifest._validate(sections_by_asset, expected_asset_order)
        return replace(manifest, helpers=cls._with_single_threaded_dependencies(manifest.helpers))

    @staticmethod
    def _resolve_asset_path(asset_root: Path, asset_name: str) -> Path:
        direct = asset_root / asset_name
        if direct.is_file():
            return direct
        if asset_root.name == "core":
            win32 = asset_root.parent / "windows-win32" / asset_name
            if win32.is_file():
                return win32
        return direct

    @classmethod
    def _external_objects(
        cls, value: Any, asset_root: Path, helpers: list[RuntimeHelperSpec]
    ) -> tuple[RuntimeExternalObjectSpec, ...]:
        if not isinstance(value, list):
            raise RuntimeManifestError("external_objects must be an array of tables")
        objects: list[RuntimeExternalObjectSpec] = []
        for index, table in enumerate(value):
            context = f"external_objects[{index}]"
            if not isinstance(table, dict):
                raise RuntimeManifestError(f"{context} must be a table")
            cls._FIELDS.require_keys(
                table,
                cls._EXTERNAL_OBJECT_KEYS,
                context,
                required=cls._EXTERNAL_OBJECT_KEYS - {"dependencies"},
            )
            source = cls._FIELDS.string(table, "source", context)
            declarations = cls._FIELDS.string(table, "declarations", context)
            if Path(source).name != source or not source.endswith(".c") or source in cls._ASSETS:
                raise RuntimeManifestError(f"{context}.source must name a separate runtime C file: {source!r}")
            if declarations not in cls._DECLARATION_ASSETS:
                raise RuntimeManifestError(f"{context}.declarations is not a declaration asset: {declarations!r}")
            try:
                text = cls._resolve_asset_path(asset_root, source).read_bytes().decode("utf-8")
            except (OSError, UnicodeDecodeError) as error:
                raise RuntimeManifestError(f"cannot read external runtime object {source}: {error}") from error
            if f'#include "{declarations}"' not in text:
                raise RuntimeManifestError(f"{source} must include its declarations {declarations}")
            members = tuple(helper.name for helper in helpers if helper.asset == declarations)
            if not members:
                raise RuntimeManifestError(f"{context}.declarations declares no helper")
            for helper in helpers:
                if helper.asset == declarations and cls._DEFINITION.search(cls._C_NON_CODE.sub(" ", helper.source)):
                    raise RuntimeManifestError(f"declaration section {helper.name} defines a function")
            raw_libraries = table.get("libraries")
            if not isinstance(raw_libraries, list):
                raise RuntimeManifestError(f"{context}.libraries must be an array of tables")
            libraries: list[RuntimeObjectLibrariesSpec] = []
            for library_index, entry in enumerate(raw_libraries):
                library_context = f"{context}.libraries[{library_index}]"
                if not isinstance(entry, dict):
                    raise RuntimeManifestError(f"{library_context} must be a table")
                cls._FIELDS.require_keys(entry, cls._OBJECT_LIBRARY_KEYS, library_context)
                systems = cls._string_tuple(entry, "os", library_context)
                unknown = sorted(set(systems) - cls._OPERATING_SYSTEMS)
                if unknown:
                    raise RuntimeManifestError(f"{library_context}.os names unknown systems: {unknown!r}")
                names = cls._string_tuple(entry, "names", library_context)
                invalid = [name for name in names if not cls._IDENTIFIER.fullmatch(name)]
                if invalid:
                    raise RuntimeManifestError(f"{library_context}.names are not library names: {invalid!r}")
                libraries.append(RuntimeObjectLibrariesSpec(operating_systems=systems, names=names))
            objects.append(
                RuntimeExternalObjectSpec(
                    source=source,
                    declarations=declarations,
                    helpers=members,
                    libraries=tuple(libraries),
                    dependencies=cls._optional_string_tuple(table, "dependencies", context),
                )
            )
        sources = [external.source for external in objects]
        cls._unique(tuple(sources), "external object sources")
        for external in objects:
            unknown = sorted(set(external.dependencies) - set(sources))
            if unknown:
                raise RuntimeManifestError(f"external object {external.source} names unknown dependencies: {unknown!r}")
        declared = [external.declarations for external in objects]
        if sorted(declared) != sorted(set(declared)) or set(declared) != set(cls._DECLARATION_ASSETS):
            raise RuntimeManifestError("every declaration asset belongs to exactly one external object")
        return tuple(objects)

    def helpers_for(self, catalog: str) -> tuple[RuntimeHelperSpec, ...]:
        if catalog not in self._CATALOGS:
            raise RuntimeManifestError(f"unknown runtime catalog: {catalog}")
        members = [helper for helper in self.helpers if helper.order_for(catalog) is not None]
        return tuple(sorted(members, key=lambda helper: helper.order_for(catalog)))

    def _validate(
        self,
        sections_by_asset: dict[str, tuple[RuntimeSourceSection, ...]],
        expected_asset_order: dict[str, list[str]],
    ) -> None:
        names = [helper.name for helper in self.helpers]
        if len(names) != len(set(names)):
            raise RuntimeManifestError("runtime helper names must be unique")
        type_providers = {
            provided_type: helper.name for helper in self.helpers for provided_type in helper.provided_types
        }
        provided_type_count = sum(len(helper.provided_types) for helper in self.helpers)
        if len(type_providers) != provided_type_count:
            raise RuntimeManifestError("runtime provided types must have exactly one provider")
        object_providers = {
            provided_object: helper.name for helper in self.helpers for provided_object in helper.provided_objects
        }
        provided_object_count = sum(len(helper.provided_objects) for helper in self.helpers)
        if len(object_providers) != provided_object_count:
            raise RuntimeManifestError("runtime provided objects must have exactly one provider")
        known = set(names)
        helpers_by_name = {helper.name: helper for helper in self.helpers}
        for helper in self.helpers:
            self._unique(helper.dependencies, f"helper {helper.name} dependencies")
            self._unique(helper.headers, f"helper {helper.name} headers")
            unknown = set(helper.dependencies) - known
            if unknown:
                raise RuntimeManifestError(
                    f"helper {helper.name} has unknown dependencies: {', '.join(sorted(unknown))}"
                )
        for helper in self.helpers:
            code = self._C_NON_CODE.sub(" ", helper.source)
            tokens = set(self._C_IDENTIFIER.findall(code))
            references = tokens & known
            references.update(type_providers[token] for token in tokens if token in type_providers)
            references.update(object_providers[token] for token in tokens if token in object_providers)
            references.discard(helper.name)
            reachable: set[str] = set()
            worklist = list(helper.dependencies)
            while worklist:
                dependency = worklist.pop()
                if dependency in reachable:
                    continue
                reachable.add(dependency)
                worklist.extend(helpers_by_name[dependency].dependencies)
            missing = references - reachable
            if missing:
                raise RuntimeManifestError(
                    f"helper {helper.name} source references helpers outside its declared dependency closure: "
                    f"{', '.join(sorted(missing))}"
                )
        self._validate_error_effects(helpers_by_name)
        for asset, sections in sections_by_asset.items():
            actual = [section.name for section in sections]
            expected = expected_asset_order[asset]
            if actual != expected:
                raise RuntimeManifestError(
                    f"helper marker order for {asset} differs from manifest: expected {expected!r}, got {actual!r}"
                )
        for catalog in self._CATALOGS:
            helpers = self.helpers_for(catalog)
            orders = [helper.order_for(catalog) for helper in helpers]
            if orders != list(range(len(helpers))):
                raise RuntimeManifestError(f"{catalog} helper order must be unique and dense from zero")
            members = {helper.name for helper in helpers}
            for helper in helpers:
                unavailable = set(helper.dependencies) - members
                if unavailable:
                    raise RuntimeManifestError(
                        f"{catalog} helper {helper.name} depends on unavailable helpers: "
                        f"{', '.join(sorted(unavailable))}"
                    )
            self._validate_acyclic(catalog, helpers)
            # Each compiler materializes a selection in catalog order, so that
            # order must define every dependency before its dependents.
            defined: set[str] = set()
            for helper in helpers:
                later = [dependency for dependency in helper.dependencies if dependency not in defined]
                defined.add(helper.name)
                if later:
                    raise RuntimeManifestError(
                        f"{catalog} helper {helper.name} is ordered before its dependencies: {', '.join(later)}"
                    )
        # One canonical order: the btrc catalog is the Python catalog restricted
        # to its members, so both compilers emit a shared selection identically.
        btrc_members = {helper.name for helper in self.helpers_for("btrc")}
        restricted = [helper.name for helper in self.helpers_for("python") if helper.name in btrc_members]
        if restricted != [helper.name for helper in self.helpers_for("btrc")]:
            raise RuntimeManifestError("btrc helper order must be the python helper order restricted to its members")
        self._unique(self.freestanding.calls, "freestanding calls")
        self._unique(self.freestanding.objects, "freestanding objects")
        self._unique(self.freestanding.types, "freestanding types")
        self._unique(self.freestanding.literals, "freestanding literals")
        self._unique(
            tuple(feature.prefix for feature in self.freestanding.call_features),
            "runtime call prefixes",
        )
        self._unique(
            tuple(feature.header for feature in self.freestanding.header_features),
            "runtime feature headers",
        )

    @classmethod
    def _with_single_threaded_dependencies(
        cls,
        helpers: tuple[RuntimeHelperSpec, ...],
    ) -> tuple[RuntimeHelperSpec, ...]:
        """Drop threaded-only direct dependencies unused in single-threaded variants.

        A declared dependency is dropped from a helper's single-threaded closure
        only when its symbols are referenced in ``threaded_source``, absent from
        both ``single_threaded_source`` and ``batch_source``, and not relied upon
        transitively by any helper in either single-threaded variant.
        """
        by_name = {helper.name: helper for helper in helpers}

        def tokens_of(source: str) -> set[str]:
            return set(cls._C_IDENTIFIER.findall(cls._C_NON_CODE.sub(" ", source)))

        def closure_of(deps_map: dict[str, tuple[str, ...] | list[str]], root: str) -> set[str]:
            seen: set[str] = set()
            worklist = list(deps_map[root])
            while worklist:
                dep = worklist.pop()
                if dep in seen:
                    continue
                seen.add(dep)
                worklist.extend(deps_map[dep])
            return seen

        def exported_symbols(helper: RuntimeHelperSpec) -> set[str]:
            symbols = {helper.name, *helper.provided_types, *helper.provided_objects}
            # Hosted btrc sections each define one function or an explicit
            # set of types. A call to a shared dependency (e.g. runtime_fatal)
            # does not make that dependency a symbol of the caller.
            if helper.asset.endswith(".btrc") and helper.asset != "Bootstrap.btrc":
                return symbols
            # Native sections may also contain private macros and functions.
            return symbols | {
                token
                for token in tokens_of(helper.source)
                if token.startswith(("__btrc_", "btrc_", "__BTRC_", "BTRC_"))
            }

        dep_symbols = {helper.name: exported_symbols(helper) for helper in helpers}
        threaded_tokens = {helper.name: tokens_of(helper.threaded_source) for helper in helpers}
        single_tokens = {
            helper.name: tokens_of(helper.single_threaded_source) | tokens_of(helper.batch_source) for helper in helpers
        }
        full_deps: dict[str, tuple[str, ...] | list[str]] = {helper.name: helper.dependencies for helper in helpers}
        full_closures = {helper.name: closure_of(full_deps, helper.name) for helper in helpers}

        variant_deps: dict[str, list[str]] = {}
        for helper in helpers:
            if helper.single_threaded_source == helper.threaded_source:
                variant_deps[helper.name] = list(helper.dependencies)
            else:
                variant_deps[helper.name] = [
                    dep
                    for dep in helper.dependencies
                    if not (
                        (dep_symbols[dep] & threaded_tokens[helper.name])
                        and not (dep_symbols[dep] & single_tokens[helper.name])
                    )
                ]

        changed = True
        while changed:
            changed = False
            for helper in helpers:
                variant_closure = closure_of(variant_deps, helper.name)
                missing = full_closures[helper.name] - variant_closure
                needed = {dep for dep in missing if dep_symbols[dep] & single_tokens[helper.name]}
                if not needed:
                    continue
                for node in (helper.name, *full_closures[helper.name]):
                    for original_dep in by_name[node].dependencies:
                        if original_dep in variant_deps[node]:
                            continue
                        if original_dep in needed or (full_closures[original_dep] & needed):
                            variant_deps[node].append(original_dep)
                            changed = True

        result: list[RuntimeHelperSpec] = []
        for helper in helpers:
            kept = set(variant_deps[helper.name])
            pruned = tuple(dep for dep in helper.dependencies if dep in kept)
            result.append(
                replace(
                    helper,
                    single_threaded_dependencies=None if pruned == helper.dependencies else pruned,
                )
            )
        return tuple(result)

    @classmethod
    def _validate_error_effects(cls, helpers_by_name: dict[str, RuntimeHelperSpec]) -> None:
        """``error_effect`` is spelled by exactly the rows that reach the raise.

        A row reaches the raise when it is ``__btrc_error_raise`` or the raise is
        in its dependency closure. The drain reaches none: a release, a flush and
        a poll cannot raise, so no row in the drain's closure spells an effect.
        """

        def closure(name: str) -> set[str]:
            reachable: set[str] = set()
            worklist = list(helpers_by_name[name].dependencies)
            while worklist:
                dependency = worklist.pop()
                if dependency in reachable:
                    continue
                reachable.add(dependency)
                worklist.extend(helpers_by_name[dependency].dependencies)
            return reachable

        if cls._ARC_DRAIN in helpers_by_name:
            for name in sorted({cls._ARC_DRAIN} | closure(cls._ARC_DRAIN)):
                if name == cls._ERROR_RAISE or helpers_by_name[name].error_effect is not None:
                    raise RuntimeManifestError(
                        f"{cls._ARC_DRAIN} reaches {cls._ERROR_RAISE} through {name}: a release cannot raise"
                    )
        for helper in helpers_by_name.values():
            reaches = helper.name == cls._ERROR_RAISE or cls._ERROR_RAISE in closure(helper.name)
            if reaches and helper.error_effect is None:
                raise RuntimeManifestError(
                    f"helper {helper.name} reaches {cls._ERROR_RAISE} and declares no error_effect"
                )
            if helper.error_effect is not None and not reaches:
                raise RuntimeManifestError(
                    f"helper {helper.name} declares an error_effect and does not reach {cls._ERROR_RAISE}"
                )

    @classmethod
    def _validate_acyclic(cls, catalog: str, helpers: tuple[RuntimeHelperSpec, ...]) -> None:
        index = {helper.name: helper for helper in helpers}
        state: dict[str, int] = {}

        def visit(name: str, path: tuple[str, ...]) -> None:
            current = state.get(name, 0)
            if current == 2:
                return
            if current == 1:
                raise RuntimeManifestError(f"{catalog} runtime dependency cycle: {' -> '.join((*path, name))}")
            state[name] = 1
            for dependency in index[name].dependencies:
                visit(dependency, (*path, name))
            state[name] = 2

        for helper in helpers:
            visit(helper.name, ())

    @classmethod
    def _call_features(cls, value: Any) -> tuple[RuntimeCallFeatureSpec, ...]:
        if not isinstance(value, list):
            raise RuntimeManifestError("runtime_call_features must be an array of tables")
        features: list[RuntimeCallFeatureSpec] = []
        for index, item in enumerate(value):
            context = f"runtime_call_features[{index}]"
            if not isinstance(item, dict):
                raise RuntimeManifestError(f"{context} must be a table")
            cls._FIELDS.require_keys(item, cls._CALL_FEATURE_KEYS, context)
            features.append(
                RuntimeCallFeatureSpec(
                    prefix=cls._FIELDS.string(item, "prefix", context),
                    macro=cls._FIELDS.string(item, "macro", context),
                )
            )
        return tuple(features)

    @classmethod
    def _header_features(cls, value: Any) -> tuple[RuntimeHeaderFeatureSpec, ...]:
        if not isinstance(value, list):
            raise RuntimeManifestError("header_features must be an array of tables")
        features: list[RuntimeHeaderFeatureSpec] = []
        for index, item in enumerate(value):
            context = f"header_features[{index}]"
            if not isinstance(item, dict):
                raise RuntimeManifestError(f"{context} must be a table")
            cls._FIELDS.require_keys(item, cls._HEADER_FEATURE_KEYS, context)
            features.append(
                RuntimeHeaderFeatureSpec(
                    header=cls._FIELDS.string(item, "header", context),
                    macro=cls._FIELDS.string(item, "macro", context),
                )
            )
        return tuple(features)

    @classmethod
    def _optional_order(cls, order: dict[str, Any], catalog: str, context: str) -> int | None:
        if catalog not in order:
            return None
        value = order[catalog]
        if type(value) is not int or value < 0:
            raise RuntimeManifestError(f"{context}.order.{catalog} must be a non-negative integer")
        return value

    @classmethod
    def _string_tuple(cls, table: dict[str, Any], key: str, context: str) -> tuple[str, ...]:
        value = table.get(key)
        if not isinstance(value, list) or any(not isinstance(item, str) or not item for item in value):
            raise RuntimeManifestError(f"{context}.{key} must be an array of non-empty strings")
        result = tuple(value)
        cls._unique(result, f"{context}.{key}")
        return result

    @classmethod
    def _optional_string_tuple(cls, table: dict[str, Any], key: str, context: str) -> tuple[str, ...]:
        if key not in table:
            return ()
        return cls._string_tuple(table, key, context)

    @classmethod
    def _provided_identifiers(
        cls,
        table: dict[str, Any],
        key: str,
        source: str,
        context: str,
    ) -> tuple[str, ...]:
        identifiers = cls._optional_string_tuple(table, key, context)
        invalid = [identifier for identifier in identifiers if not cls._IDENTIFIER.fullmatch(identifier)]
        if invalid:
            raise RuntimeManifestError(f"{context}.{key} contains non-C identifiers: {', '.join(invalid)}")
        absent = [identifier for identifier in identifiers if not re.search(rf"\b{re.escape(identifier)}\b", source)]
        if absent:
            raise RuntimeManifestError(f"{context}.{key} are absent from helper source: {', '.join(absent)}")
        return identifiers

    @staticmethod
    def _unique(values: tuple[str, ...], context: str) -> None:
        if len(values) != len(set(values)):
            raise RuntimeManifestError(f"{context} must not contain duplicates")


# The btrc declarations own the ABI. A target may replace any whole capability
# at link time without taking responsibility for the rest of the runtime.
_BOOTSTRAP_GROUPS = {
    "MEMORY": ("memset", "memcpy", "memmove", "memcmp"),
    "STRINGS": ("strlen", "strcmp", "strncmp", "strcpy", "strncpy", "strchr", "strstr"),
    "CTYPE": ("isspace", "isdigit", "isalpha", "tolower", "toupper"),
    "ALLOCATOR": ("btrcBoundedSize", "btrcArenaReserve", "btrcArenaResize"),
    "NUMBERS": (
        "btrcParseReal", "btrcPut", "btrcPad", "btrcDigits", "btrcEmitInteger",
        "btrcReadDecimal", "btrcNextField", "btrcResolveWidth", "btrcEmitText", "btrcFinishFormat",
        "btrcNormalize", "btrcNextDigit", "btrcSignificantDigits", "btrcEmitExponent",
        "btrcEmitFixed", "btrcEmitMagnitude", "btrcEmitReal",
    ),
}


def _with_runtime_primitives(helpers: list[RuntimeHelperSpec]) -> list[RuntimeHelperSpec]:
    """Publish the typed runtime primitives right after the ARC layout they read.

    Both compilers lower a provider's ObjectRef, TypeRef, FieldSlot,
    NativeBlock and ThreadLocal operations to these names. A provider helper
    that uses one depends on this helper without spelling it in the manifest.
    """
    from src.compiler.python.runtime import primitives

    anchors = [helper for helper in helpers if helper.name in primitives.CATALOG_DEPENDENCIES]
    if len(anchors) != len(primitives.CATALOG_DEPENDENCIES) or any(
        helper.python_order is None or helper.btrc_order is None for helper in anchors
    ):
        raise RuntimeManifestError(
            f"{primitives.CATALOG_HELPER} requires {', '.join(primitives.CATALOG_DEPENDENCIES)} in both catalogs"
        )
    python_after = max(helper.python_order for helper in anchors)
    btrc_after = max(helper.btrc_order for helper in anchors)

    def shifted(order: int | None, after: int) -> int | None:
        return order + 1 if order is not None and order > after else order

    result = []
    for helper in helpers:
        dependencies = helper.dependencies
        if (
            helper.asset.endswith(".btrc")
            and "__btrc_rt_" in helper.source
            and primitives.CATALOG_HELPER not in dependencies
        ):
            dependencies = (*dependencies, primitives.CATALOG_HELPER)
        result.append(
            replace(
                helper,
                dependencies=dependencies,
                python_order=shifted(helper.python_order, python_after),
                btrc_order=shifted(helper.btrc_order, btrc_after),
            )
        )
    result.append(
        RuntimeHelperSpec(
            name=primitives.CATALOG_HELPER,
            category="arc",
            asset="cycles.c",
            source=primitives.CATALOG_SOURCE,
            dependencies=primitives.CATALOG_DEPENDENCIES,
            headers=primitives.CATALOG_HEADERS,
            provided_types=("__btrc_rt_field_slot", "__btrc_rt_block_header"),
            provided_objects=(),
            source_visible=False,
            python_order=python_after + 1,
            btrc_order=btrc_after + 1,
            realtime_effect="unknown",
            threaded_source=primitives.CATALOG_SOURCE,
            single_threaded_source=primitives.CATALOG_SOURCE,
            batch_source=primitives.CATALOG_SOURCE,
        )
    )
    return result


def _compile_provider(source: str, filename: str, imports: tuple[str, ...] = ()):
    """Validate a restricted btrc provider before publishing any runtime helpers.

    This is an ordinary ``--bootstrap-runtime`` compile. The generator has no
    private ABI mode: a provider under the SDK runtime tree gets the typed
    runtime primitives from its path, and every other provider gets none.
    """
    from src.compiler.python import Compiler, CompilerOptions

    result = Compiler().compile(
        source,
        filename,
        CompilerOptions(bootstrap_runtime=True, runtime_imports=imports),
    )
    if not result.successful or not result.c_source:
        details = "\n".join(f"{d.line}:{d.col}: {d.message}" for d in result.diagnostics)
        raise GeneratedSourceError(f"cannot compile {filename}: {details or result.failure}")
    return result.ir_module


@lru_cache(maxsize=len(RuntimeManifest._ASSETS))
def _hosted_sections(
    filename: str, source: str, imports: tuple[str, ...], selected: frozenset[str] | None = None
) -> tuple[RuntimeSourceSection, ...]:
    """Expose each function separately so programs pay only for reachable helpers."""
    from src.compiler.python.backend.c_emitter import CEmitter
    from src.compiler.python.ir.nodes import IRCall, IRModule

    module = _compile_provider(source, filename, imports)
    # Only the runtime may introduce reserved names. Bind direct calls after
    # checking the provider, leaving parameters, literals and local names alone.
    bindings = {
        fn.name: ProviderSignature(
            "__btrc_" + fn.name, fn.return_type.text, tuple(parameter.c_type.text for parameter in fn.params)
        )
        for fn in module.function_decls
    }
    # An application and several runtime providers can all instantiate the
    # same Span. Its private layout must not redeclare an application type.
    # Qualify only the compiler-owned record identifiers, never user text.
    structural = {
        record.name: f"__btrc_{Path(filename).stem}_{record.name}"
        for record in module.struct_defs
        if record.is_structural or CEmitter.is_structural_type_name(record.name)
    }

    def qualify(text: str) -> str:
        if not structural:
            return text
        return re.sub(
            f"{RuntimeManifest._C_NON_CODE.pattern}|{RuntimeManifest._C_IDENTIFIER.pattern}",
            lambda match: structural.get(match[0], match[0]), text, flags=re.DOTALL,
        )

    unit = copy(module)
    unit.function_defs = []
    sections = []
    # Lock-free proofs belong only to variants using these atomics. Keep
    # them out of shared record layouts and the application's enum namespace.
    proofs = [enum for enum in module.enum_defs if enum.atomic_payload]
    if proofs:
        prefix = f"__btrc_{Path(filename).stem}_"
        for proof in proofs:
            for value in proof.values:
                value.name = prefix + value.name.removeprefix("__btrc_")
        checks = IRModule(enum_defs=proofs)
        checks.record_type_declaration_plan(proofs)
        assertions = CEmitter().emit(checks, validated=True)
        sections.append(RuntimeSourceSection(prefix + "atomics", assertions[assertions.index("enum {"):].strip()))
    declarations = CEmitter().emit(unit, validated=True)
    if module.global_decls and selected is None:
        # ThreadLocal<T> storage is the only file-scope state a provider can
        # declare. Its functions name it, so it needs its own section.
        storage = "\n".join(f"static {item.c_type.text} {item.name};" for item in module.global_decls)
        sections.append(RuntimeSourceSection(f"__btrc_{Path(filename).stem}_thread_locals", qualify(storage)))
    if module.struct_defs and selected is None:
        # Share the provider's own record layout with its native callers.
        # Leave prototypes and includes to the runtime dependency resolver.
        records = copy(unit)
        records.function_decls = []
        if proofs:
            records.enum_defs = [enum for enum in records.enum_defs if not enum.atomic_payload]
            records.record_type_declaration_plan(
                [item for item in records.ordered_type_declarations if item not in proofs]
            )
        layout = CEmitter().emit(records, validated=True)
        first = layout.find("typedef struct ")
        if first < 0:
            raise GeneratedSourceError(f"{filename}: missing provider record declarations")
        sections.append(RuntimeSourceSection(f"__btrc_{Path(filename).stem}_types", qualify(layout[first:].strip())))
    for fn in module.function_defs:
        name = bindings[fn.name].name
        if selected is not None and name not in selected:
            continue
        used = {fn.name: bindings[fn.name]}
        for node in fn.body.walk():
            if isinstance(node, IRCall) and isinstance(node.callee, str) and node.callee in bindings:
                target = bindings[node.callee]
                if node.callee in imports:
                    used[node.callee] = target
                node.callee = target.name
        unit.function_defs = [replace(fn, name=name)]
        emitted = CEmitter().emit(unit, validated=True)
        if not emitted.startswith(declarations):
            raise GeneratedSourceError(
                f"{filename}: inconsistent declarations for {name}"
            )
        body = "static inline " + emitted[len(declarations) :].strip()
        sections.append(RuntimeSourceSection(name, qualify(body), tuple(used.values())))
    return tuple(sections)


def bootstrap_provider(repository_root: Path) -> GeneratedArtifact:
    """Compile the target-independent leaf routines before rendering either runtime catalog."""
    from src.compiler.python.backend.c_emitter import CEmitter

    source = PurePosixPath("src/runtime/core/Bootstrap.btrc")
    path = repository_root / source
    module = _compile_provider(path.read_text(encoding="utf-8"), str(path))
    functions = {fn.name: fn for fn in module.function_defs}
    names = [name for group in _BOOTSTRAP_GROUPS.values() for name in group]
    if len(names) != len(set(names)) or set(names) != functions.keys():
        raise GeneratedSourceError(f"{source}: assign each bootstrap definition to exactly one capability")

    # Emit prototypes once, even for a target providing every definition.
    # Each group uses the same verified module and the same declarations.
    # Keep the validated type order. dataclasses.replace resets the
    # non-init layout plan and would leave only forward declarations.
    unit = copy(module)
    unit.function_defs = []
    declarations = CEmitter().emit(unit, validated=True)
    lines = [declarations.rstrip(), "", "#ifdef BTRC_FREESTANDING_IMPL"]
    for capability, members in _BOOTSTRAP_GROUPS.items():
        unit.function_defs = [functions[name] for name in members]
        emitted = CEmitter().emit(unit, validated=True)
        if not emitted.startswith(declarations):
            raise GeneratedSourceError(f"{source}: inconsistent declarations for {capability}")
        lines.extend((f"#ifndef BTRC_RT_EXTERNAL_{capability}", emitted[len(declarations):].strip(), "#endif"))
    lines.append("#endif")
    return GeneratedArtifact(source.with_suffix(".h"), ("\n".join(lines) + "\n").encode("utf-8"))


class RuntimeCatalogGenerator:
    """Render compiler-specific immutable runtime catalog data."""

    _PYTHON_PATH = PurePosixPath("src/compiler/python/runtime/generated.py")
    _BTRC_PATH = PurePosixPath("src/compiler/btrc/generated/runtime/Catalog.btrc")
    _PYTHON_STRING_CHUNK = 72
    _BTRC_STRING_CHUNK_BYTES = 1024

    def __init__(
        self,
        manifest: RuntimeManifest,
        intrinsic_effects: IntrinsicEffectManifest,
    ):
        self._manifest = manifest
        self._intrinsic_effects = intrinsic_effects

    def artifacts(self) -> tuple[GeneratedArtifact, ...]:
        return (
            GeneratedArtifact(self._PYTHON_PATH, self._render_python().encode("utf-8")),
            GeneratedArtifact(
                self._BTRC_PATH,
                GeneratedSourceStyle.format_btrc(self._render_btrc(), self._BTRC_PATH),
            ),
        )

    def _render_python(self) -> str:
        lines = [
            '"""Generated shared runtime data. Do not edit by hand."""',
            "",
            "from typing import NamedTuple",
            "",
            "",
            "class GeneratedRuntimeHelperRow(NamedTuple):",
            "    category: str",
            "    name: str",
            "    c_source: str",
            "    depends_on: tuple[str, ...]",
            "    required_headers: tuple[str, ...]",
            "    provided_types: tuple[str, ...]",
            "    provided_objects: tuple[str, ...]",
            "    source_visible: bool",
            "    realtime_effect: str",
            "    error_effect: tuple[str, ...] = ()",
            "    # The single-threaded batch runtime's source; None when it is c_source.",
            "    batch_c_source: str | None = None",
            "    # The single-threaded full runtime's source; None when it is c_source.",
            "    single_threaded_c_source: str | None = None",
            "    # Single-threaded variant dependencies; None when identical to depends_on.",
            "    single_threaded_depends_on: tuple[str, ...] | None = None",
            "",
            "",
            "class GeneratedIntrinsicEffectRow(NamedTuple):",
            "    receiver: str",
            "    method: str",
            "    realtime_effect: str",
            "    c_callee: str | None",
            "    provenance: str",
            "",
            "",
            "RUNTIME_HELPER_ROWS: tuple[GeneratedRuntimeHelperRow, ...] = (",
        ]
        for helper in self._manifest.helpers_for("python"):
            lines.extend(
                [
                    "    GeneratedRuntimeHelperRow(",
                    f"        category={helper.category!r},",
                    f"        name={helper.name!r},",
                    "        c_source=(",
                ]
            )
            lines.extend(self._python_string_lines(helper.threaded_source, 12))
            lines.extend(
                [
                    "        ),",
                    f"        depends_on={helper.dependencies!r},",
                    f"        required_headers={helper.headers!r},",
                    f"        provided_types={helper.provided_types!r},",
                    f"        provided_objects={helper.provided_objects!r},",
                    f"        source_visible={helper.source_visible!r},",
                    f"        realtime_effect={helper.realtime_effect!r},",
                    *([f"        error_effect={helper.error_effect!r},"] if helper.error_effect else []),
                    *(
                        [
                            "        batch_c_source=(",
                            *self._python_string_lines(helper.batch_source, 12),
                            "        ),",
                        ]
                        if helper.batch_source != helper.threaded_source
                        else []
                    ),
                    *(
                        [
                            "        single_threaded_c_source=(",
                            *self._python_string_lines(helper.single_threaded_source, 12),
                            "        ),",
                        ]
                        if helper.single_threaded_source != helper.threaded_source
                        else []
                    ),
                    *(
                        [f"        single_threaded_depends_on={helper.single_threaded_dependencies!r},"]
                        if helper.single_threaded_dependencies is not None
                        else []
                    ),
                    "    ),",
                ]
            )
        lines.extend([")", ""])
        lines.append("INTRINSIC_EFFECT_ROWS: tuple[GeneratedIntrinsicEffectRow, ...] = (")
        for method in self._intrinsic_effects.methods:
            lines.append(
                "    GeneratedIntrinsicEffectRow("
                f"{method.receiver!r}, {method.method!r}, {method.realtime_effect!r}, "
                f"{method.c_callee!r}, {method.provenance!r}),"
            )
        lines.extend([")", ""])
        GeneratedSourceStyle.append_python_tuple(lines, "C_RUNTIME_CALLS", self._manifest.freestanding.calls)
        GeneratedSourceStyle.append_python_tuple(lines, "C_RUNTIME_OBJECTS", self._manifest.freestanding.objects)
        GeneratedSourceStyle.append_python_tuple(lines, "C_RUNTIME_TYPES", self._manifest.freestanding.types)
        GeneratedSourceStyle.append_python_tuple(lines, "C_RUNTIME_LITERALS", self._manifest.freestanding.literals)
        self._append_python_pairs(
            lines,
            "RUNTIME_CALL_FEATURES",
            tuple((feature.prefix, feature.macro) for feature in self._manifest.freestanding.call_features),
        )
        self._append_python_pairs(
            lines,
            "HEADER_FEATURES",
            tuple((feature.header, feature.macro) for feature in self._manifest.freestanding.header_features),
        )
        lines.extend(
            [
                "RUNTIME_HEADER = (",
                *self._python_string_lines(self._manifest.freestanding.header_source, 4),
                ")",
                "",
            ]
        )
        return "\n".join(lines)

    def _render_btrc(self) -> str:
        lines = [
            "/* Generated shared runtime data. Do not edit by hand. */",
            "",
            "import Library.Core.Collections.Vector;",
            "",
            "class GeneratedRuntimeHelperRow {",
            "    public string category;",
            "    public string name;",
            "    public Vector<string> sourceChunks;",
            "    public Vector<string>? dependencies;",
            "    public Vector<string>? headers;",
            "    public Vector<string>? providedTypes;",
            "    public Vector<string>? providedObjects;",
            "    public bool sourceVisible;",
            "    public string realtimeEffect;",
            "    public Vector<string>? errorEffect;",
            "    public Vector<string>? batchSourceChunks;",
            "    public Vector<string>? singleThreadedSourceChunks;",
            "    public Vector<string>? singleThreadedDependencies;",
            "",
            "    public GeneratedRuntimeHelperRow(",
            "            string category,",
            "            string name,",
            "            Vector<string> sourceChunks,",
            "            Vector<string>? dependencies,",
            "            Vector<string>? headers,",
            "            Vector<string>? providedTypes,",
            "            Vector<string>? providedObjects,",
            "            bool sourceVisible,",
            "            string realtimeEffect,",
            "            Vector<string>? errorEffect,",
            "            Vector<string>? batchSourceChunks,",
            "            Vector<string>? singleThreadedSourceChunks = null,",
            "            Vector<string>? singleThreadedDependencies = null) {",
            "        self.category = category;",
            "        self.name = name;",
            "        self.sourceChunks = sourceChunks;",
            "        self.dependencies = dependencies;",
            "        self.headers = headers;",
            "        self.providedTypes = providedTypes;",
            "        self.providedObjects = providedObjects;",
            "        self.sourceVisible = sourceVisible;",
            "        self.realtimeEffect = realtimeEffect;",
            "        self.errorEffect = errorEffect;",
            "        self.batchSourceChunks = batchSourceChunks;",
            "        self.singleThreadedSourceChunks = singleThreadedSourceChunks;",
            "        self.singleThreadedDependencies = singleThreadedDependencies;",
            "    }",
            "}",
            "",
            "class GeneratedIntrinsicEffectRow {",
            "    public string receiver;",
            "    public string method;",
            "    public string realtimeEffect;",
            "    public string cCallee;",
            "    public string provenance;",
            "",
            "    public GeneratedIntrinsicEffectRow(",
            "            string receiver, string method, string realtimeEffect,",
            "            string cCallee, string provenance) {",
            "        self.receiver = receiver;",
            "        self.method = method;",
            "        self.realtimeEffect = realtimeEffect;",
            "        self.cCallee = cCallee;",
            "        self.provenance = provenance;",
            "    }",
            "}",
            "",
            "class GeneratedRuntimeCatalogData {",
            "    public Vector<GeneratedRuntimeHelperRow> rows;",
            "    public Vector<GeneratedIntrinsicEffectRow> intrinsicEffects;",
            "",
            "    public GeneratedRuntimeCatalogData() {",
            "        self.rows = [];",
        ]
        # One constructor holding every row compiled into a single C function of
        # tens of thousands of lines, and a C optimizer's cost grows superlinearly
        # with function size. The rows and their order are unchanged; they are just
        # spread across methods small enough to stay in the linear regime.
        blocks: list[list[str]] = []
        for helper in self._manifest.helpers_for("btrc"):
            block = [
                "        self.rows.push(GeneratedRuntimeHelperRow(",
                f"            {GeneratedSourceStyle.btrc_string(helper.category)},",
                f"            {GeneratedSourceStyle.btrc_string(helper.name)},",
                "            [",
            ]
            for chunk in self._btrc_chunks(helper.threaded_source):
                block.append(f"                {GeneratedSourceStyle.btrc_string(chunk)},")
            block.extend(
                [
                    "            ],",
                    f"            {self._btrc_vector(helper.dependencies)},",
                    f"            {self._btrc_vector(helper.headers)},",
                    f"            {self._btrc_vector(helper.provided_types)},",
                    f"            {self._btrc_vector(helper.provided_objects)},",
                    f"            {'true' if helper.source_visible else 'false'},",
                    f"            {GeneratedSourceStyle.btrc_string(helper.realtime_effect)},",
                    f"            {self._btrc_vector(helper.error_effect or ())},",
                ]
            )
            has_single = helper.single_threaded_source != helper.threaded_source
            has_single_deps = helper.single_threaded_dependencies is not None
            if helper.batch_source == helper.threaded_source:
                block.append("            null," if (has_single or has_single_deps) else "            null));")
            else:
                block.append("            [")
                for chunk in self._btrc_chunks(helper.batch_source):
                    block.append(f"                {GeneratedSourceStyle.btrc_string(chunk)},")
                block.append("            ]," if (has_single or has_single_deps) else "            ]));")
            if has_single:
                block.append("            [")
                for chunk in self._btrc_chunks(helper.single_threaded_source):
                    block.append(f"                {GeneratedSourceStyle.btrc_string(chunk)},")
                block.append("            ]," if has_single_deps else "            ]));")
            elif has_single_deps:
                block.append("            null,")
            if has_single_deps:
                assert helper.single_threaded_dependencies is not None
                block.append(f"            {self._btrc_vector(helper.single_threaded_dependencies)}));")
            blocks.append(block)
        methods: list[str] = []
        for start in range(0, len(blocks), self.BTRC_ROWS_PER_METHOD):
            name = f"pushRows{start // self.BTRC_ROWS_PER_METHOD}"
            lines.append(f"        self.{name}();")
            methods.append(f"    private void {name}() {{")
            for block in blocks[start : start + self.BTRC_ROWS_PER_METHOD]:
                methods.extend(block)
            methods.extend(["    }", ""])
        lines.append("        self.intrinsicEffects = [];")
        for method in self._intrinsic_effects.methods:
            lines.append(
                "        self.intrinsicEffects.push(GeneratedIntrinsicEffectRow("
                f"{GeneratedSourceStyle.btrc_string(method.receiver)}, {GeneratedSourceStyle.btrc_string(method.method)}, "
                f"{GeneratedSourceStyle.btrc_string(method.realtime_effect)}, "
                f"{GeneratedSourceStyle.btrc_string(method.c_callee or '')}, "
                f"{GeneratedSourceStyle.btrc_string(method.provenance)}));"
            )
        lines.extend(["    }", ""])
        lines.extend(methods)
        lines.extend(["}", ""])
        return "\n".join(lines)

    BTRC_ROWS_PER_METHOD = 8

    def _python_string_lines(self, value: str, indent: int) -> list[str]:
        prefix = " " * indent
        if not value:
            return [f'{prefix}""']
        return [
            f"{prefix}{value[index : index + self._PYTHON_STRING_CHUNK]!r}"
            for index in range(0, len(value), self._PYTHON_STRING_CHUNK)
        ]

    @staticmethod
    def _append_python_pairs(lines: list[str], name: str, values: tuple[tuple[str, str], ...]) -> None:
        lines.append(f"{name}: tuple[tuple[str, str], ...] = (")
        lines.extend(f"    ({left!r}, {right!r})," for left, right in values)
        lines.extend([")", ""])

    def _btrc_chunks(self, value: str) -> tuple[str, ...]:
        chunks: list[str] = []
        current: list[str] = []
        current_bytes = 0
        for character in value:
            width = len(character.encode("utf-8"))
            if current and current_bytes + width > self._BTRC_STRING_CHUNK_BYTES:
                chunks.append("".join(current))
                current = []
                current_bytes = 0
            current.append(character)
            current_bytes += width
        if current or not chunks:
            chunks.append("".join(current))
        return tuple(chunks)

    @classmethod
    def _btrc_vector(cls, values: tuple[str, ...]) -> str:
        if not values:
            return "null"
        return "[" + ", ".join(GeneratedSourceStyle.btrc_string(value) for value in values) + "]"
