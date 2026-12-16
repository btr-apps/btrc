"""Validate and realize one compiler-emitted native link plan.

The adapter is intentionally narrower than a general build-command surface:
it accepts no free-form compiler or linker flags, never invokes a shell, and
compiles only the generated C file plus units enumerated by the canonical plan.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from functools import cache as memoize
from functools import partial
from io import BytesIO
from pathlib import Path
from types import MappingProxyType
from typing import ClassVar

from src.compiler.python.abi.generated import TARGET_ROWS, GeneratedTargetRow
from src.compiler.python.abi.hosted import TargetRepository
from src.compiler.python.artifacts.package_archive import PackageArchiveError, PackageArtifactRepository
from src.compiler.python.artifacts.publication import (
    ArtifactPublisher,
    ArtifactStorage,
    PublishedArtifact,
    StagedPublicationPolicy,
)
from src.runtime.link_plan.daemon_supervisor import SupervisorImage
from src.runtime.link_plan.direct_records import (
    CacheProbe,
    DirectCandidate,
    DirectRecords,
    HeaderNames,
    SharedQueries,
    compile_inputs,
)
from src.runtime.link_plan.hot_units import HotUnits
from src.runtime.link_plan.plan_json import MAX_PLAN_BYTES, SHA256_DIGEST, NativePlanError, PlanJson
from src.runtime.link_plan.retained import RetainedGenerations, copy_object
from src.runtime.link_plan.windows_resources import ResourceScriptError, WindowsResources

# What Asyncify may save of one suspended call stack on the Web. Emscripten's
# default of 4096 bytes traps ("unreachable") as soon as a program with a
# large frame waits on the browser; Library.Media.DSP's parity program needs
# more than that default at its first GPU wait.
WEB_ASYNCIFY_STACK_BYTES = 262144
# Schema 5's root fields (platform-target-contract.md section 4.1). Its
# optional generated-headers, generated-units, emitted-units and emitted-unit-digests are present
# exactly when non-empty.
ROOT_FIELDS = frozenset(
    {
        "defines",
        "frameworks",
        "headers",
        "include-directories",
        "linker-language",
        "packages",
        "pkg-config",
        "schema",
        "target",
        "toolchain",
        "units",
    }
)
# Schemas 1, 2 and 4 carry no toolchain and only {arch, os} as their target;
# they build only on the host row they name.
LEGACY_ROOT_FIELDS = ROOT_FIELDS - {"toolchain"}
PLAN_SCHEMAS = (1, 2, 4, 5)
TARGET_FIELDS = frozenset({"arch", "environment", "label", "minimum", "os", "triple"})
LEGACY_TARGET_FIELDS = frozenset({"arch", "os"})
TARGET_ROWS_BY_LABEL = MappingProxyType({row.label: row for row in TARGET_ROWS})
# Rows whose executables are Mach-O: Darwin debug maps and link receipts apply.
APPLE_OPERATING_SYSTEMS = frozenset({"macos", "ios"})
C_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
SOURCE_STANDARDS = {
    "c": frozenset({"c11"}),
    "c++": frozenset({"c++17", "c++20"}),
    "objective-c": frozenset({"c11"}),
    "objective-c++": frozenset({"c++17", "c++20"}),
}
SOURCE_DRIVERS = {
    "c": "cc",
    "c++": "cxx",
    "objective-c": "cc",
    "objective-c++": "cxx",
}
SOURCE_LANGUAGE_ARGUMENTS = {
    "c": ("-x", "c"),
    "c++": ("-x", "c++"),
    "objective-c": ("-x", "objective-c"),
    "objective-c++": ("-x", "objective-c++"),
}
# A plan's units may also be Windows resource scripts, which the builder
# compiles itself (windows_resources.py) and nothing else is written in.
UNIT_STANDARDS = {**SOURCE_STANDARDS, "rc": frozenset({"win32"})}
NATIVE_NAME = re.compile(r"^[A-Za-z0-9_.+-]+$")
DEFINE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


@dataclass(frozen=True, slots=True)
class ModularSections:
    """Keep modular application roots while the linker discards unused library code."""

    compile_flags: tuple[str, ...] = ()
    link_flags: tuple[str, ...] = ()

    @classmethod
    def for_output(cls, plan: NativeBuildPlan, output_kind: str) -> ModularSections:
        # A library's clients are unknown. Only a final executable with the
        # compiler's complete root set can discard unreferenced definitions.
        if output_kind != "executable" or plan.module_roots is None:
            return cls()
        roots = sorted(set(plan.module_roots).union(plan.exports))
        if plan.operating_system in APPLE_OPERATING_SYSTEMS:
            # Mach-O already divides generated code and data by symbol.
            return cls(link_flags=("-Wl,-dead_strip", *(f"-Wl,-u,_{name}" for name in roots)))
        sections = ("-ffunction-sections", "-fdata-sections")
        if plan.row.sysroot_kind == "windows-sdk":
            return cls(sections, ("-Wl,/OPT:REF", *(f"-Wl,/INCLUDE:{name}" for name in roots)))
        if plan.operating_system in {"android", "linux", "windows"}:
            # GCC, clang and Zig's Linux and MinGW drivers all accept -u.
            return cls(sections, ("-Wl,--gc-sections", *(f"-Wl,-u,{name}" for name in roots)))
        return cls()


class SharedExports:
    """What makes a shared library's @export functions its only visible symbols.

    Apple's linker takes each symbol on the command line and ELF linkers take
    a version script; both then hide every other global, the runtime's and the
    packages' included. A Windows DLL exports exactly the functions the
    generated C marks dllexport, which also turns off MinGW's auto-export.
    """

    @staticmethod
    def link_flags(plan: NativeBuildPlan, apple: bool, scratch: Path) -> list[str]:
        if not plan.exports or plan.operating_system == "windows":
            return []
        if plan.operating_system == "web":
            raise NativePlanError("a Web side module cannot export C symbols with @export")
        if apple:
            return [f"-Wl,-exported_symbol,_{name}" for name in plan.exports]
        script = scratch / "exports.map"
        script.write_text("{\n  global:\n" + "".join(f"    {name};\n" for name in plan.exports) + "  local: *;\n};\n")
        return [f"-Wl,--version-script={script}"]


# Where tools write scratch files, never what they produce. Each `nix
# develop` shell draws new ones, so they must not decide cache identities;
# nor does btrc's phase-timing switch, which no compiler or reader reads.
_SCRATCH_ENVIRONMENT = frozenset({"TMPDIR", "TMP", "TEMP", "TEMPDIR", "NIX_BUILD_TOP", "BTRC_TIMING"})


def _stable_environment() -> dict[str, str]:
    """The process environment without per-shell scratch locations."""
    return {name: value for name, value in os.environ.items() if name not in _SCRATCH_ENVIRONMENT}


class PlanPaths:
    """Filesystem shape checks for plan and build inputs."""

    @staticmethod
    def regular_file(path: str, context: str) -> Path:
        candidate = Path(path)
        if not candidate.is_absolute():
            raise NativePlanError(f"{context} must be absolute: {path!r}")
        try:
            metadata = candidate.lstat()
        except OSError as error:
            raise NativePlanError(f"{context} is unavailable: {path!r}: {error}") from error
        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
            raise NativePlanError(f"{context} must be a real regular file: {path!r}")
        return candidate

    @staticmethod
    def real_directory(path: str, context: str) -> Path:
        candidate = Path(path)
        if not candidate.is_absolute():
            raise NativePlanError(f"{context} must be absolute: {path!r}")
        try:
            metadata = candidate.lstat()
        except OSError as error:
            raise NativePlanError(f"{context} is unavailable: {path!r}: {error}") from error
        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
            raise NativePlanError(f"{context} must be a real directory: {path!r}")
        return candidate

    @staticmethod
    def inside(path: Path, root: Path, context: str) -> None:
        try:
            resolved_path = path.resolve(strict=True)
            resolved_root = root.resolve(strict=True)
            contained = os.path.commonpath((resolved_path, resolved_root)) == str(resolved_root)
        except OSError, ValueError:
            contained = False
        if not contained:
            raise NativePlanError(f"{context} escapes package root {root}")


@dataclass(frozen=True, slots=True)
class NativeUnit:
    language: str
    package: str
    path: Path
    standard: str


@dataclass(frozen=True, slots=True)
class NativeGeneratedHeader:
    package: str
    name: str
    source: str

    @property
    def filename(self) -> str:
        # Both components are identifiers. Numeric package directories would
        # change an unaffected consumer's include paths when a peer is added.
        return f"abi-{self.package}/{self.name}.h"


@dataclass(frozen=True, slots=True)
class NativeGeneratedUnit:
    name: str
    language: str
    standard: str
    memory_management: str
    source: str


@dataclass(frozen=True, slots=True)
class NativeAuxiliaryExecutable:
    path: Path
    package: str
    abi: str
    protocol: int
    sha256: str

    def validate_source(self) -> None:
        source = PlanPaths.regular_file(str(self.path), "auxiliary executable source")
        with source.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if digest != self.sha256:
            raise NativePlanError("auxiliary executable source changed; regenerate the consumer plan")


@dataclass(frozen=True, slots=True)
class NativeToolkitModule:
    """A shim toolkit module the plan builds beside the executable
    (docs/design/native-and-themed-ui.md, section 8.1)."""

    name: str
    package: str
    language: str
    standard: str
    sources: tuple[Path, ...]
    pkg_config: tuple[str, ...]
    libraries: tuple[str, ...]

    def filename(self, operating_system: str) -> str:
        """The file the dispatcher looks for: btrc-toolkit-NAME.dll or libbtrc-toolkit-NAME.so."""
        return f"btrc-toolkit-{self.name}.dll" if operating_system == "windows" else f"libbtrc-toolkit-{self.name}.so"


@dataclass(frozen=True, slots=True)
class NativeBuildPlan:
    """Validated fields needed by the build adapter."""

    row: GeneratedTargetRow
    linker_language: str
    include_directories: tuple[Path, ...]
    defines: tuple[tuple[str, str], ...]
    frameworks: tuple[str, ...]
    pkg_config: tuple[str, ...]
    units: tuple[NativeUnit, ...]
    generated_units: tuple[NativeGeneratedUnit, ...] = ()
    # Schemas 4 and 5 name the ordered output paths of secondary units.
    emitted_units: int = 0
    emitted_paths: tuple[Path, ...] = ()
    # The sysroot the compile read native headers through (schema 5), or "".
    sysroot_identity: str = ""
    schema: int = 5
    # System libraries the executable links (schema 5's optional `libraries`).
    libraries: tuple[str, ...] = ()
    auxiliary: NativeAuxiliaryExecutable | None = None
    # Precompiled stdlib archive directory when linked via --stdlib DIR.
    stdlib_archive: Path | None = None
    # The C symbols a shared library makes visible (@export), sorted.
    exports: tuple[str, ...] = ()
    toolkits: tuple[NativeToolkitModule, ...] = ()
    # Package-scoped `(package, name, value)` view of `defines` so native C/C++/ObjC
    # sources and toolkits only receive their own package's `[[native.defines]]`.
    package_defines: tuple[tuple[str, str, str], ...] = ()
    # An absent list preserves the link policy of older and packed programs.
    module_roots: tuple[str, ...] | None = None
    # Header-only packages contribute search paths to their direct consumers alone.
    provider_headers: tuple[tuple[str, Path], ...] = ()
    generated_headers: tuple[NativeGeneratedHeader, ...] = ()

    def provider_includes(self, package: str) -> list[str]:
        return list(dict.fromkeys(f"-I{path.parent}" for consumer, path in self.provider_headers if consumer == package))

    @property
    def operating_system(self) -> str:
        return self.row.operating_system

    @property
    def architecture(self) -> str:
        return self.row.architecture

    @property
    def label(self) -> str:
        """The canonical label of the plan's target row."""
        return self.row.label


class NativePlanReader:
    """Own bounded canonical JSON reads and closed schema validation."""

    @contextlib.contextmanager
    def generation(self, path: Path, generated: Path) -> Iterator[NativeBuildPlan]:
        """Lock requested and resolved output directories through the native build.

        Release all locks before expanding the sorted set, then resolve and read
        again: a publisher may move outputs or retarget an alias between attempts.
        Only generated inputs permit leaf symlinks; package inputs stay no-follow.
        This coordinates cooperating publishers, not arbitrary filesystem writers.
        """
        publication = ArtifactPublisher()
        try:
            directories = {path.parent.resolve(strict=True), generated.parent.resolve(strict=True)}
            for _ in range(8):
                with publication.read_directories(tuple(directories)):
                    bindings = {
                        source: self._generated_target(source, context)
                        for source, context in ((path, "native link plan"), (generated, "generated C input"))
                    }
                    required = self._binding_directories(bindings)
                    if required <= directories:
                        # Never read plan bytes before its physical directory is
                        # locked and checked for an interrupted publication.
                        plan = self.read(bindings[path])
                        for source in self.emitted_sources(plan):
                            bindings[source] = self._generated_target(source, "emitted translation unit")
                        required.update(self._binding_directories(bindings))
                        if required <= directories and all(
                            self._generated_target(source, "generated input") == target
                            for source, target in bindings.items()
                        ):
                            yield plan
                            return
                directories.update(required)
        except (OSError, RuntimeError, ValueError) as error:
            if isinstance(error, NativePlanError):
                raise
            raise NativePlanError(str(error)) from error
        raise NativePlanError("native link plan keeps changing its source directories; retry the build")

    def _binding_directories(self, bindings: Mapping[Path, Path]) -> set[Path]:
        return {path.parent.resolve(strict=True) for pair in bindings.items() for path in pair}

    def _generated_target(self, path: Path, context: str) -> Path:
        if not path.is_absolute():
            raise NativePlanError(f"{context} must be absolute: {str(path)!r}")
        try:
            target = path.resolve(strict=True)
        except (OSError, RuntimeError) as error:
            raise NativePlanError(f"{context} is unavailable: {str(path)!r}: {error}") from error
        return PlanPaths.regular_file(str(target), context)

    def generated_input(self, path: str, context: str) -> Path:
        """Validate the target while retaining quoted-include and debug paths."""
        candidate = Path(path)
        self._generated_target(candidate, context)
        return candidate

    def emitted_sources(self, plan: NativeBuildPlan) -> tuple[Path, ...]:
        """Return the ordered schema-4 secondary-unit paths."""
        return plan.emitted_paths

    def read(self, path: Path) -> NativeBuildPlan:
        """Inspect a plan; use generation() to keep build inputs stable."""
        encoded = PlanJson.read_regular(path)
        try:
            payload = json.loads(
                encoded.decode("utf-8"),
                object_pairs_hook=PlanJson.unique_object,
                parse_constant=PlanJson.reject_constant,
            )
        except (UnicodeError, json.JSONDecodeError, RecursionError) as error:
            raise NativePlanError(f"cannot parse native link plan {path}: {error}") from error
        schema = payload.get("schema") if isinstance(payload, dict) else None
        if isinstance(payload, dict) and (type(schema) is not int or schema not in PLAN_SCHEMAS):
            raise NativePlanError("native link plan schema must be integer 1, 2, 4 or 5")
        fields = LEGACY_ROOT_FIELDS
        if schema == 2:
            fields = LEGACY_ROOT_FIELDS | {"generated-units"}
        elif schema == 4:
            # Adapter units remain optional alongside secondary C outputs, and
            # so do the units' digests, which older compilers did not write.
            fields = LEGACY_ROOT_FIELDS | {"emitted-units"}
            if isinstance(payload, dict) and "generated-units" in payload:
                fields = fields | {"generated-units"}
            if isinstance(payload, dict) and "emitted-unit-digests" in payload:
                fields = fields | {"emitted-unit-digests"}
        elif schema == 5:
            # Adapter units and secondary outputs keep their schema 2 and 4
            # meanings: each is present exactly when non-empty.
            fields = ROOT_FIELDS
            if isinstance(payload, dict):
                fields = fields | (
                    {
                        "generated-headers",
                        "generated-units",
                        "emitted-units",
                        "emitted-unit-digests",
                        "module-roots",
                        "libraries",
                        "auxiliary-executables",
                        "stdlib-archive",
                        "exports",
                        "toolkits",
                    }
                    & payload.keys()
                )
        root = PlanJson.exact_mapping(payload, fields, "native link plan")
        canonical = json.dumps(root, allow_nan=False, ensure_ascii=False, separators=(",", ":"), sort_keys=True) + "\n"
        if encoded != canonical.encode("utf-8"):
            raise NativePlanError("native link plan must use canonical JSON")
        return self._validate(root)

    def _validate(self, root: dict[str, object]) -> NativeBuildPlan:
        # Schema 3 (a bare emitted-unit count) was never written by either compiler.
        schema = root["schema"]
        if type(schema) is not int or schema not in PLAN_SCHEMAS:
            raise NativePlanError("native link plan schema must be integer 1, 2, 4 or 5")
        if schema == 5:
            row = self._target_row(root["target"])
            sysroot_identity = self._toolchain(root["toolchain"], row)
            if "emitted-unit-digests" in root and "emitted-units" not in root:
                raise NativePlanError("native link plan emitted-unit-digests requires emitted-units")
        else:
            row = self._legacy_target_row(root["target"])
            sysroot_identity = ""

        package_roots, edges = self._packages(root["packages"])
        headers = self._path_records(root["headers"], "headers", package_roots, directory=False, scoped=schema == 5)
        directories = self._path_records(
            root["include-directories"],
            "include-directories",
            package_roots,
            directory=True,
        )
        include_directories = tuple(path for _, path, _ in directories)
        package_defines = self._defines(root["defines"], package_roots)
        defines = tuple((name, detail) for _, name, detail in package_defines)
        frameworks = self._name_records(root["frameworks"], "frameworks", package_roots)
        if frameworks and not row.frameworks:
            raise NativePlanError(f"native link plan frameworks require a macos or ios target, not {row.label}")
        pkg_config = self._name_records(root["pkg-config"], "pkg-config", package_roots)
        # A mobile app, WebAssembly target and an MSVC SDK build have no pkg-config search path.
        if pkg_config and (row.operating_system in {"ios", "android", "web"} or row.sysroot_kind == "windows-sdk"):
            raise NativePlanError(f"native link plan pkg-config is unavailable for {row.label}")
        # System libraries (schema 5), present exactly when non-empty.
        libraries = self._name_records(root["libraries"], "libraries", package_roots) if "libraries" in root else ()
        if "libraries" in root and not libraries:
            raise NativePlanError("native link plan libraries must not be empty")
        units = self._units(root["units"], package_roots)
        if row.operating_system != "windows" and any(unit.language == "rc" for unit in units):
            raise NativePlanError(f"native link plan rc units require a windows target, not {row.label}")
        generated_units = (
            self._generated_units(root["generated-units"]) if schema >= 2 and "generated-units" in root else ()
        )
        emitted_units = 0
        emitted_paths = ()
        if schema in (4, 5) and "emitted-units" in root:
            records = PlanJson.array(root["emitted-units"], "native link plan emitted-units")
            if not records:
                raise NativePlanError("native link plan emitted-units must not be empty")
            if "emitted-unit-digests" in root:
                # Each unit's SHA-256, so the plan changes whenever any unit
                # of the program does.
                digests = PlanJson.array(root["emitted-unit-digests"], "native link plan emitted-unit-digests")
                if len(digests) != len(records) or not all(
                    isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest) for digest in digests
                ):
                    raise NativePlanError(
                        "native link plan emitted-unit-digests must give one SHA-256 per emitted unit"
                    )
            emitted_paths = tuple(
                self.generated_input(PlanJson.text(path, "emitted unit path"), f"emitted translation unit {index}")
                for index, path in enumerate(records, 1)
            )
            identities = [(path.stat().st_dev, path.stat().st_ino) for path in emitted_paths]
            if len(set(identities)) != len(identities):
                raise NativePlanError("native link plan emitted-units must name distinct files")
            emitted_units = len(emitted_paths)
        module_roots = None
        if "module-roots" in root:
            if not emitted_units or "emitted-unit-digests" not in root:
                raise NativePlanError("native link plan module-roots requires emitted-units and their digests")
            module_roots = tuple(
                PlanJson.text(symbol, "native link plan module root")
                for symbol in PlanJson.array(root["module-roots"], "native link plan module-roots")
            )
            if list(module_roots) != sorted(set(module_roots)) or not all(
                C_IDENTIFIER.fullmatch(symbol) for symbol in module_roots
            ):
                raise NativePlanError("native link plan module-roots must be sorted, distinct C identifiers")
        linker_language = PlanJson.text(root["linker-language"], "native link plan linker-language")
        expected_linker = (
            "c++" if any(unit.language in {"c++", "objective-c++"} for unit in (*units, *generated_units)) else "c"
        )
        if linker_language != expected_linker:
            raise NativePlanError(
                f"native link plan linker-language must be {expected_linker!r} for its selected units"
            )
        return NativeBuildPlan(
            row,
            linker_language,
            include_directories,
            defines,
            frameworks,
            pkg_config,
            units,
            generated_units,
            emitted_units,
            emitted_paths,
            sysroot_identity,
            schema,
            libraries,
            self._auxiliary(root["auxiliary-executables"], package_roots, row)
            if "auxiliary-executables" in root
            else None,
            PlanPaths.real_directory(
                PlanJson.text(root["stdlib-archive"], "native link plan stdlib-archive"), "stdlib archive directory"
            )
            if "stdlib-archive" in root
            else None,
            self._exports(root["exports"]) if "exports" in root else (),
            self._toolkits(root["toolkits"], package_roots, row) if "toolkits" in root else (),
            package_defines,
            module_roots,
            self._provider_headers(headers, package_roots, edges, units, include_directories, row.operating_system),
            self._generated_headers(root["generated-headers"], units, headers) if "generated-headers" in root else (),
        )

    def _toolkits(
        self, value: object, roots: Mapping[str, Path], row: GeneratedTargetRow
    ) -> tuple[NativeToolkitModule, ...]:
        """Shim toolkit modules: present exactly when non-empty, sorted by name, Linux and Windows only."""
        records = PlanJson.array(value, "native link plan toolkits")
        if not records:
            raise NativePlanError("native link plan toolkits must not be empty")
        if row.operating_system not in {"linux", "windows"}:
            raise NativePlanError(f"native link plan toolkits require a linux or windows target, not {row.label}")
        result = []
        for index, raw in enumerate(records):
            where = f"native link plan toolkits[{index}]"
            record = PlanJson.exact_mapping(
                raw,
                frozenset({"language", "libraries", "name", "package", "pkg-config", "sources", "standard"}),
                where,
            )
            name = PlanJson.text(record["name"], f"{where}.name")
            package = PlanJson.text(record["package"], f"{where}.package")
            language = PlanJson.text(record["language"], f"{where}.language")
            standard = PlanJson.text(record["standard"], f"{where}.standard")
            if re.fullmatch(r"[a-z0-9]{1,32}", name) is None or package not in roots:
                raise NativePlanError(f"{where} is invalid")
            if language not in {"c", "c++"} or standard not in SOURCE_STANDARDS[language]:
                raise NativePlanError(f"{where} has unsupported language or standard")
            sources = []
            for position, path in enumerate(PlanJson.array(record["sources"], f"{where}.sources")):
                source = PlanPaths.regular_file(PlanJson.text(path, f"{where}.sources[{position}]"), f"{where}.sources")
                PlanPaths.inside(source, roots[package], f"{where}.sources[{position}]")
                sources.append(source)
            named = []
            for key in ("pkg-config", "libraries"):
                values = [
                    PlanJson.text(item, f"{where}.{key}") for item in PlanJson.array(record[key], f"{where}.{key}")
                ]
                if values != sorted(set(values)) or not all(NATIVE_NAME.fullmatch(item) for item in values):
                    raise NativePlanError(f"{where}.{key} must be sorted, unique names")
                named.append(tuple(values))
            if not sources or [str(path) for path in sources] != sorted({str(path) for path in sources}):
                raise NativePlanError(f"{where}.sources must be sorted, unique and not empty")
            if named[0] and row.sysroot_kind == "windows-sdk":
                raise NativePlanError(f"{where} pkg-config is unavailable for {row.label}")
            result.append(NativeToolkitModule(name, package, language, standard, tuple(sources), named[0], named[1]))
        if [module.name for module in result] != sorted({module.name for module in result}):
            raise NativePlanError("native link plan toolkits must be sorted by unique name")
        return tuple(result)

    @staticmethod
    def _exports(value: object) -> tuple[str, ...]:
        names = tuple(PlanJson.text(name, "native link plan export") for name in PlanJson.array(value, "exports"))
        if not names or list(names) != sorted(set(names)) or not all(C_IDENTIFIER.fullmatch(name) for name in names):
            raise NativePlanError("native link plan exports must be sorted, distinct C identifiers")
        return names

    def _auxiliary(
        self, value: object, roots: Mapping[str, Path], row: GeneratedTargetRow
    ) -> NativeAuxiliaryExecutable:
        entries = PlanJson.array(value, "auxiliary-executables")
        if len(entries) != 1 or row.operating_system != "windows":
            raise NativePlanError("a Windows consumer must select exactly one auxiliary executable")
        entry = PlanJson.exact_mapping(
            entries[0], frozenset({"abi", "kind", "package", "path", "protocol", "sha256"}), "auxiliary executable"
        )
        if entry["kind"] != "windows-daemon-supervisor" or type(entry["protocol"]) is not int or entry["protocol"] != 1:
            raise NativePlanError("auxiliary executable requires windows-daemon-supervisor protocol 1")
        if entry["abi"] != row.label:
            raise NativePlanError("auxiliary executable ABI must equal the consumer target")
        package = PlanJson.text(entry["package"], "auxiliary package")
        if package not in roots:
            raise NativePlanError("auxiliary executable names an unknown package")
        path = PlanPaths.regular_file(PlanJson.text(entry["path"], "auxiliary path"), "auxiliary path")
        PlanPaths.inside(path, roots[package], "auxiliary path")
        if path.suffix != ".btrc":
            raise NativePlanError("auxiliary executable must name a BTRC source")
        owner = path.resolve().parent
        root = roots[package].resolve()
        while owner != root:
            if (owner / "btrc.toml").exists():
                raise NativePlanError("auxiliary executable is owned by a nested package")
            owner = owner.parent
        digest = PlanJson.text(entry["sha256"], "auxiliary source digest")
        if not SHA256_DIGEST.fullmatch(digest):
            raise NativePlanError("auxiliary source digest must be SHA-256")
        result = NativeAuxiliaryExecutable(path, package, row.label, entry["protocol"], digest)
        result.validate_source()
        return result

    def _target_row(self, value: object) -> GeneratedTargetRow:
        """The schema-5 target, which must equal its targets.toml row exactly."""
        target = PlanJson.exact_mapping(value, TARGET_FIELDS, "native link plan target")
        for name in sorted(TARGET_FIELDS):
            PlanJson.text(
                target[name], f"native link plan target.{name}", allow_empty=name in {"environment", "minimum"}
            )
        label = target["label"]
        row = TARGET_ROWS_BY_LABEL.get(label)
        if row is None:
            raise NativePlanError(f"unsupported native link plan target {label}")
        expected = {
            "arch": row.architecture,
            "environment": row.environment,
            "label": row.label,
            "minimum": row.minimum_version,
            "os": row.operating_system,
            "triple": row.triple,
        }
        if target != expected:
            raise NativePlanError(f"native link plan target does not match the {label} row of targets.toml")
        return row

    def _toolchain(self, value: object, row: GeneratedTargetRow) -> str:
        """The plan's sysroot identity, after its toolchain matches the row."""
        toolchain = PlanJson.exact_mapping(
            value, frozenset({"sysroot", "target-arguments"}), "native link plan toolchain"
        )
        sysroot = PlanJson.exact_mapping(
            toolchain["sysroot"], frozenset({"identity", "kind", "name"}), "native link plan toolchain.sysroot"
        )
        identity = PlanJson.text(sysroot["identity"], "native link plan toolchain.sysroot.identity", allow_empty=True)
        if identity and not SHA256_DIGEST.fullmatch(identity):
            raise NativePlanError("native link plan toolchain.sysroot.identity must be empty or one SHA-256")
        kind = PlanJson.text(sysroot["kind"], "native link plan toolchain.sysroot.kind")
        name = PlanJson.text(sysroot["name"], "native link plan toolchain.sysroot.name", allow_empty=True)
        if (kind, name) != (row.sysroot_kind, row.sysroot_name):
            raise NativePlanError(f"native link plan toolchain.sysroot does not match the {row.label} row")
        arguments = [
            PlanJson.text(argument, "native link plan toolchain.target-arguments")
            for argument in PlanJson.array(toolchain["target-arguments"], "native link plan toolchain.target-arguments")
        ]
        if arguments != list(row.target_arguments):
            raise NativePlanError(f"native link plan toolchain.target-arguments must be the {row.label} row's")
        return identity

    def _legacy_target_row(self, value: object) -> GeneratedTargetRow:
        """A schema 1, 2 or 4 plan's row, which only that row's host may build."""
        target = PlanJson.exact_mapping(value, LEGACY_TARGET_FIELDS, "native link plan target")
        operating_system = PlanJson.text(target["os"], "native link plan target.os")
        architecture = PlanJson.text(target["arch"], "native link plan target.arch")
        row = TargetRepository.row(
            operating_system, architecture, TargetRepository.default_environment(operating_system)
        )
        host = TargetRepository.host()
        if row is None or not row.compiler_host or row != host:
            raise NativePlanError(
                f"legacy native link plan for {operating_system}-{architecture} cannot be built on host "
                f"{host.label if host is not None else 'that no target row names'}; regenerate it as schema 5"
            )
        return row

    @staticmethod
    def _generated_headers(
        value: object, units: Sequence[NativeUnit], headers: Sequence[tuple[str, Path, str]]
    ) -> tuple[NativeGeneratedHeader, ...]:
        consumers = {unit.package for unit in units if unit.language != "rc"}
        claimed = {((consumer or owner).lower(), path.name.lower()) for owner, path, consumer in headers}
        result = []
        for raw in PlanJson.array(value, "native link plan generated-headers"):
            record = PlanJson.exact_mapping(raw, frozenset({"package", "name", "source"}), "generated header")
            package = PlanJson.text(record["package"], "generated header package")
            name = PlanJson.text(record["name"], "generated header name")
            source = PlanJson.text(record["source"], "generated header source")
            if package not in consumers or not DEFINE_NAME.fullmatch(package) or not DEFINE_NAME.fullmatch(name):
                raise NativePlanError("generated header requires an identifier and a native consumer")
            key = (package.lower(), name.lower() + ".h")
            if key in claimed or any(p != package and p.lower() == package.lower() for p in consumers):
                raise NativePlanError(f"ambiguous generated header {name}.h for {package}")
            claimed.add(key)
            result.append(NativeGeneratedHeader(package, name, source))
        if not result or result != sorted(result, key=lambda item: (item.package, item.name)):
            raise NativePlanError("generated headers must be nonempty and ordered by package and name")
        return tuple(result)

    def _generated_units(self, value: object) -> tuple[NativeGeneratedUnit, ...]:
        units = []
        names = []
        for raw in PlanJson.array(value, "native link plan generated-units"):
            record = PlanJson.exact_mapping(
                raw, frozenset({"name", "language", "standard", "memory-management", "source"}), "generated unit"
            )
            name = PlanJson.text(record["name"], "generated unit name")
            language = PlanJson.text(record["language"], "generated unit language")
            standard = PlanJson.text(record["standard"], "generated unit standard")
            memory = PlanJson.text(record["memory-management"], "generated unit memory-management")
            source = PlanJson.text(record["source"], "generated unit source")
            if not DEFINE_NAME.fullmatch(name):
                raise NativePlanError("generated unit name must be an identifier")
            if language not in SOURCE_STANDARDS or standard not in SOURCE_STANDARDS[language]:
                raise NativePlanError("generated unit has unsupported language or standard")
            expected_memory = "arc" if language.startswith("objective-c") else "raii" if language == "c++" else "manual"
            if memory != expected_memory:
                raise NativePlanError(f"generated {language} unit requires {expected_memory} memory-management")
            units.append(NativeGeneratedUnit(name, language, standard, memory, source))
            names.append(name)
        if not names or names != sorted(set(names)):
            raise NativePlanError("generated units must be nonempty, sorted and uniquely named")
        return tuple(units)

    def _packages(self, value: object) -> tuple[dict[str, Path], set[tuple[str, str]]]:
        packages = PlanJson.array(value, "native link plan packages")
        roots: dict[str, Path] = {}
        names: list[str] = []
        dependencies: list[tuple[str, Mapping[str, object]]] = []
        for index, raw in enumerate(packages):
            package = PlanJson.exact_mapping(
                raw,
                frozenset({"dependencies", "name", "root"}),
                f"native link plan packages[{index}]",
            )
            name = PlanJson.text(package["name"], f"native link plan packages[{index}].name")
            if not DEFINE_NAME.fullmatch(name) or name in roots:
                raise NativePlanError(f"native link plan has invalid or duplicate package {name!r}")
            root = PlanPaths.real_directory(
                PlanJson.text(package["root"], f"package {name} root"), f"package {name} root"
            )
            raw_dependencies = package["dependencies"]
            if not isinstance(raw_dependencies, dict):
                raise NativePlanError(f"package {name} dependencies must be an object")
            roots[name] = root
            names.append(name)
            dependencies.append((name, raw_dependencies))
        if names != sorted(names):
            raise NativePlanError("native link plan packages must be sorted by name")
        edges: set[tuple[str, str]] = set()
        for name, aliases in dependencies:
            for alias, target in aliases.items():
                if not DEFINE_NAME.fullmatch(alias) or not isinstance(target, str) or target not in roots:
                    raise NativePlanError(f"package {name} has invalid dependency edge {alias!r}")
                edges.add((name, target))
        return roots, edges

    def _path_records(
        self,
        value: object,
        field: str,
        roots: Mapping[str, Path],
        *,
        directory: bool,
        scoped: bool = False,
    ) -> tuple[tuple[str, Path, str], ...]:
        result: list[tuple[str, Path, str]] = []
        for index, raw in enumerate(PlanJson.array(value, f"native link plan {field}")):
            context = f"native link plan {field}[{index}]"
            fields = frozenset({"package", "path"})
            consumer = ""
            if scoped and isinstance(raw, dict) and "consumer" in raw:
                fields = fields.union({"consumer"})
                consumer = PlanJson.text(raw["consumer"], f"{context}.consumer")
            record = PlanJson.exact_mapping(raw, fields, context)
            package = PlanJson.text(record["package"], f"native link plan {field}[{index}].package")
            if package not in roots:
                raise NativePlanError(f"native link plan {field}[{index}] names unknown package {package!r}")
            path_text = PlanJson.text(record["path"], f"native link plan {field}[{index}].path")
            path = (
                PlanPaths.real_directory(path_text, f"native link plan {field}[{index}].path")
                if directory
                else PlanPaths.regular_file(path_text, f"native link plan {field}[{index}].path")
            )
            PlanPaths.inside(path, roots[package], f"native link plan {field}[{index}].path")
            if consumer and (str(path) != path_text or ".." in path.parts):
                raise NativePlanError(f"{context} requires a canonical provider header path")
            result.append((package, path, consumer))
        if result != sorted(result, key=lambda item: (item[0], str(item[1]), item[2])):
            raise NativePlanError(f"native link plan {field} must be sorted")
        if len(result) != len(set(result)):
            raise NativePlanError(f"native link plan {field} contains duplicates")
        return tuple(result)

    @staticmethod
    def _provider_headers(
        headers: Sequence[tuple[str, Path, str]],
        roots: Mapping[str, Path],
        edges: set[tuple[str, str]],
        units: Sequence[NativeUnit],
        includes: Sequence[Path],
        operating_system: str,
    ) -> tuple[tuple[str, Path], ...]:
        """A directory search must expose exactly the files this provider requested."""
        if not any(consumer for _, _, consumer in headers):
            return ()
        consumers = {unit.package for unit in units if unit.language != "rc"}
        implementations = {unit.package for unit in units} | {source for source, _ in edges}
        global_paths = {path.resolve() for path in includes}
        ordinary_headers = {path.resolve() for _, path, consumer in headers if not consumer}
        names: set[tuple[str, str]] = set()
        owners: dict[Path, str] = {}
        selected: dict[tuple[str, Path], set[str]] = {}
        for owner, path, consumer in headers:
            if not consumer:
                continue
            if consumer == owner or (consumer, owner) not in edges:
                raise NativePlanError(f"provider header requires a direct dependency from {consumer} to {owner}")
            if consumer not in consumers or owner in implementations:
                raise NativePlanError("provider headers require a native consumer and a header-only dependency")
            root = roots[owner]
            if not path.is_relative_to(root) or path.resolve() != root.resolve() / path.relative_to(root):
                raise NativePlanError(f"provider header path aliases another location: {path}")
            directory = path.parent
            for parent in path.parents:
                if parent == root:
                    break
                if (parent / "btrc.toml").exists():
                    raise NativePlanError(f"provider header belongs to a nested package: {path}")
            resolved = directory.resolve()
            if (
                resolved in global_paths
                or path.resolve() in ordinary_headers
                or owners.setdefault(resolved, owner) != owner
            ):
                raise NativePlanError(f"provider header directory must be private to one package: {directory}")
            if not path.name.lower().endswith((".h", ".hh", ".hpp", ".hxx", ".inc")):
                raise NativePlanError(f"invalid provider header suffix: {path}")
            name = path.name.lower() if operating_system in {"macos", "ios", "windows"} else path.name
            if (consumer, name) in names:
                raise NativePlanError(f"ambiguous provider header {path.name} for {consumer}")
            names.add((consumer, name))
            selected.setdefault((consumer, directory), set()).add(path.name)
        for (consumer, directory), requested in selected.items():
            try:
                contents = set(os.listdir(directory))
            except OSError as error:
                raise NativePlanError(f"cannot read provider header directory {directory}: {error}") from error
            if contents != requested:
                raise NativePlanError(f"provider header directory contains unrequested entries for {consumer}: {directory}")
        return tuple((consumer, path) for _, path, consumer in headers if consumer)

    def _defines(self, value: object, roots: Mapping[str, Path]) -> tuple[tuple[str, str, str], ...]:
        result: list[tuple[str, str, str]] = []
        for index, raw in enumerate(PlanJson.array(value, "native link plan defines")):
            record = PlanJson.exact_mapping(
                raw,
                frozenset({"name", "package", "value"}),
                f"native link plan defines[{index}]",
            )
            package = PlanJson.text(record["package"], f"native link plan defines[{index}].package")
            name = PlanJson.text(record["name"], f"native link plan defines[{index}].name")
            detail = PlanJson.text(record["value"], f"native link plan defines[{index}].value", allow_empty=True)
            if package not in roots or not DEFINE_NAME.fullmatch(name):
                raise NativePlanError(f"native link plan defines[{index}] is invalid")
            result.append((package, name, detail))
        if result != sorted(result):
            raise NativePlanError("native link plan defines must be sorted")
        if len(result) != len(set(result)):
            raise NativePlanError("native link plan defines contains duplicates")
        return tuple(result)

    def _name_records(
        self,
        value: object,
        field: str,
        roots: Mapping[str, Path],
    ) -> tuple[str, ...]:
        result: list[tuple[str, str]] = []
        for index, raw in enumerate(PlanJson.array(value, f"native link plan {field}")):
            record = PlanJson.exact_mapping(
                raw,
                frozenset({"name", "package"}),
                f"native link plan {field}[{index}]",
            )
            package = PlanJson.text(record["package"], f"native link plan {field}[{index}].package")
            name = PlanJson.text(record["name"], f"native link plan {field}[{index}].name")
            if package not in roots or not NATIVE_NAME.fullmatch(name):
                raise NativePlanError(f"native link plan {field}[{index}] is invalid")
            result.append((package, name))
        if result != sorted(result) or len(result) != len(set(result)):
            raise NativePlanError(f"native link plan {field} must be sorted and unique")
        return tuple(name for _, name in result)

    def _units(self, value: object, roots: Mapping[str, Path]) -> tuple[NativeUnit, ...]:
        result: list[NativeUnit] = []
        keys: list[tuple[str, str, str]] = []
        for index, raw in enumerate(PlanJson.array(value, "native link plan units")):
            record = PlanJson.exact_mapping(
                raw,
                frozenset({"language", "package", "path", "standard"}),
                f"native link plan units[{index}]",
            )
            package = PlanJson.text(record["package"], f"native link plan units[{index}].package")
            language = PlanJson.text(record["language"], f"native link plan units[{index}].language")
            standard = PlanJson.text(record["standard"], f"native link plan units[{index}].standard")
            if package not in roots or language not in UNIT_STANDARDS or standard not in UNIT_STANDARDS[language]:
                raise NativePlanError(f"native link plan units[{index}] has unsupported language or standard")
            path = PlanPaths.regular_file(
                PlanJson.text(record["path"], f"native link plan units[{index}].path"),
                f"native link plan units[{index}].path",
            )
            PlanPaths.inside(path, roots[package], f"native link plan units[{index}].path")
            result.append(NativeUnit(language, package, path, standard))
            keys.append((package, str(path), language))
        if keys != sorted(keys) or len(keys) != len(set(keys)):
            raise NativePlanError("native link plan units must be sorted and unique")
        return tuple(result)


@dataclass
class NativeCompileResult:
    source: str
    command: list[str]
    object_path: str | None = None
    cache_status: str = "disabled"
    cache_key: str | None = None
    dependency_scan_s: float = 0.0
    cache_validation_s: float = 0.0
    compile_s: float = 0.0
    publication_s: float = 0.0
    publication_status: str = "not-requested"
    preprocessing_status: str = "not-requested"
    precompiled_prelude: bool = False
    # The parent needs the verified bytes' identity even for a spawned worker.
    object_digest: str | None = None


@dataclass
class NativeBuildReport:
    """Successful build evidence; per-unit durations may overlap across workers."""

    target: str
    optimization: int
    debug_info: bool
    jobs: int
    emitted_units: int
    native_units: int
    adapter_units: int
    units: list[NativeCompileResult] = field(default_factory=list)
    link_command: list[str] = field(default_factory=list)
    link_s: float = 0.0
    links: int = 0
    link_cache_status: str = "disabled"
    link_validation_s: float = 0.0
    wall_s: float = 0.0
    executable_bytes: int = 0
    preprocessing_s: float = 0.0
    preprocessing_units: int = 0
    preprocessing_hits: int = 0
    preprocessing_provider: str = "none"
    # Units whose object a direct record named without preprocessing, and
    # records written for units this build preprocessed.
    direct_hits: int = 0
    direct_records: int = 0
    direct_s: float = 0.0
    prelude_status: str = "none"
    prelude_s: float = 0.0
    adapter_source_status: str = "none"
    debug_object_status: str = "none"
    # The minimum OS version the objects are built for: the row's triple
    # pins it off the host; on the host it is the toolchain's own setting.
    deployment_target: str = ""
    warnings: list[str] = field(default_factory=list)
    auxiliary: dict[str, object] | None = None
    # The toolkit modules built beside the executable, by file name.
    toolkits: list[str] = field(default_factory=list)
    # Their compiles, each a hit when the object cache already held it.
    toolkit_units: list[NativeCompileResult] = field(default_factory=list)
    # The level hot units compiled at, when the build chose levels per unit,
    # and how many units it compiled there.
    hot_optimization: int | None = None
    hot_units: int = 0

    def as_dict(self) -> dict[str, object]:
        result = asdict(self)
        misses: dict[str, int] = {}
        for unit in self.units:
            if unit.cache_status not in {"hit", "disabled"}:
                misses[unit.cache_status] = misses.get(unit.cache_status, 0) + 1
        result.update(
            schema=1,
            compiled_units=sum(unit.cache_status != "hit" for unit in self.units),
            reused_units=sum(unit.cache_status == "hit" for unit in self.units),
            cache_misses=misses,
            summed_dependency_scan_s=sum(unit.dependency_scan_s for unit in self.units),
            summed_cache_validation_s=sum(unit.cache_validation_s for unit in self.units),
            summed_compile_s=sum(unit.compile_s for unit in self.units),
            prelude_units=sum(unit.precompiled_prelude for unit in self.units),
        )
        return result

    def write(self, path: Path) -> None:
        temporary: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=path.parent, prefix=".report-", delete=False
            ) as stream:
                temporary = Path(stream.name)
                stream.write(json.dumps(self.as_dict(), indent=2) + "\n")
            os.replace(temporary, path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)


@dataclass(frozen=True, slots=True)
class RuntimeObject:
    """One `[[external_objects]]` row: the C source, the helper sections of
    its declarations asset, and the system libraries each OS links it with."""

    source: str
    helpers: tuple[str, ...]
    libraries: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...]
    dependencies: tuple[str, ...] = ()

    def libraries_for(self, operating_system: str) -> tuple[str, ...]:
        return tuple(name for systems, names in self.libraries if operating_system in systems for name in names)


class RuntimeObjects:
    """The runtime's separately compiled objects that emitted C retains.

    The runtime manifest's ``[[external_objects]]`` rows each name a C source
    beside it and the declaration asset whose sections an emitted unit pastes
    (docs/design/windows-os-services.md, "Selection unit"). A unit that names
    any of those sections' helpers selects the whole object, which every
    builder compiles as its own translation unit, without the Windows overlay
    a generated unit gets, and links with the row's system libraries. Nothing
    relies on the linker to drop part of an object. The compilers never read
    these rows; build drivers do, as they recognize the compute runtime by its
    header.
    """

    DIRECTORY = Path(__file__).resolve().parents[1] / "core"
    WIN32_DIRECTORY = Path(__file__).resolve().parents[1] / "windows-win32"
    # Where the GPU driver ABI lives. A unit that declares a `@gpu` entry point
    # or makes a typed GPU call includes it by this bare name for its
    # descriptor and argument records (docs/design/gpu-native.md, section 4.3).
    GPU_DIRECTORY = Path(__file__).resolve().parents[1] / "gpu"
    GPU_HEADER = "btrc_gpu_driver.h"

    @classmethod
    def gpu_include_directories(cls, texts: Sequence[str]) -> tuple[Path, ...]:
        """The include directory emitted units need to find the GPU driver
        header: the runtime's ``gpu`` directory when a unit names the header,
        nothing otherwise, so a program without GPU code builds with the
        commands it always had."""
        if cls.GPU_DIRECTORY.is_dir() and any(f'"{cls.GPU_HEADER}"' in text for text in texts):
            return (cls.GPU_DIRECTORY,)
        return ()

    @classmethod
    def source_path(cls, source: str) -> Path:
        candidate = cls.DIRECTORY / source
        return candidate if candidate.is_file() else cls.WIN32_DIRECTORY / source

    _ROWS: ClassVar[tuple | None] = None
    # Comments and string or character literals: a compiler's own C names
    # these helpers in its catalog strings without retaining them.
    _NON_CODE = re.compile(r"/\*.*?\*/|//[^\n]*|\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'", re.DOTALL)
    _IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

    @classmethod
    def rows(cls) -> tuple[RuntimeObject, ...]:
        """The manifest's object rows. The code generator validates the
        manifest (generated-check, `RuntimeManifest`); this reads the rows it
        accepted, so the packaged adapter ships without the generator."""
        if cls._ROWS is None:
            document = tomllib.loads((cls.DIRECTORY / "manifest.toml").read_text(encoding="utf-8"))
            helpers = document.get("helpers", [])
            cls._ROWS = tuple(
                RuntimeObject(
                    source=row["source"],
                    helpers=tuple(helper["name"] for helper in helpers if helper.get("asset") == row["declarations"]),
                    libraries=tuple((tuple(entry["os"]), tuple(entry["names"])) for entry in row["libraries"]),
                    dependencies=tuple(row.get("dependencies", ())),
                )
                for row in document.get("external_objects", [])
            )
        return cls._ROWS

    @classmethod
    def helper_prefix_bytes(cls) -> tuple[bytes, ...]:
        rows = cls.rows()
        wanted = [name for row in rows for name in row.helpers]
        if not wanted:
            return ()
        common = os.path.commonprefix(wanted)
        if len(common) >= 6:
            return (common.encode("ascii"),)
        prefix_len = min(10, min(len(name) for name in wanted))
        return tuple({name[:prefix_len].encode("ascii") for name in wanted}) if prefix_len >= 4 else ()

    @classmethod
    def selected(cls, texts: Sequence[str]) -> tuple:
        """The object rows any of these emitted units retains, in manifest order:
        a row is retained when a unit's code (not a comment or literal) names
        one of its sections' helpers. Its object dependencies are retained even
        when their helpers never appear in the emitted unit. Cycles are valid:
        these are whole object files, not order-sensitive static archives."""
        rows = cls.rows()
        wanted = {name for row in rows for name in row.helpers}
        if not wanted:
            return ()
        # Fast coarse pre-filter: avoid scanning every unit against every
        # helper name when a short shared prefix (e.g. "__btrc_windows_") is
        # absent from the unit altogether.
        prefix_len = min(15, min(len(name) for name in wanted))
        prefixes = tuple({name[:prefix_len] for name in wanted}) if prefix_len >= 4 else ()
        present: set[str] = set()
        for text in texts:
            if prefixes and not any(prefix in text for prefix in prefixes):
                continue
            if any(name in text for name in wanted):
                present.update(wanted.intersection(cls._IDENTIFIER.findall(cls._NON_CODE.sub(" ", text))))
        by_source = {row.source: row for row in rows}
        pending = [row.source for row in rows if present.intersection(row.helpers)]
        selected: set[str] = set()
        while pending:
            source = pending.pop()
            if source in selected:
                continue
            selected.add(source)
            pending.extend(by_source[source].dependencies)
        return tuple(row for row in rows if row.source in selected)

    @classmethod
    def sources(cls, rows: Sequence) -> list[Path]:
        return [cls.source_path(row.source) for row in rows]

    @staticmethod
    def library_flags(rows: Sequence, operating_system: str) -> list[str]:
        names = (name for row in rows for name in row.libraries_for(operating_system))
        return [f"-l{name}" for name in dict.fromkeys(names)]


class TargetToolchain:
    """The compiler drivers, arguments and sysroot that build one target row.

    The compilers never discover a toolchain (platform-target-contract.md
    Principles); this owner and the test harness do. The host row keeps the
    caller's `cc` and `c++` with no target arguments, so a host build runs
    exactly today's commands. Every other row takes its driver from the row --
    zig for its `zig_target`, Xcode's clang for an xcrun SDK, the NDK's clang,
    or clang in a Windows SDK environment -- and is refused when that driver
    is missing: a cross build never falls back to the host compiler.
    """

    # The NDK the Stage 22 toolchain matrix pins under $ANDROID_HOME/ndk.
    NDK_VERSION = "29.0.14206865"
    # The NDK's prebuilt toolchain directory for each build host.
    NDK_HOSTS: ClassVar[Mapping[str, str]] = MappingProxyType(
        {"darwin": "darwin-x86_64", "linux": "linux-x86_64", "win32": "windows-x86_64"}
    )
    # The checkout's Windows compatibility overlay, which the Makefile's
    # WIN_COMPAT force-includes into every btrc-generated MinGW unit.
    WINDOWS_OVERLAY = Path(__file__).resolve().parents[1] / "windows-posix"
    # Xcode's own xcrun, which knows every installed platform SDK. A Nix
    # shell's xcrun, developer directory and SDKROOT name only its macOS SDK.
    SYSTEM_XCRUN = Path("/usr/bin/xcrun")
    _APPLE_SHELL_VARIABLES = ("DEVELOPER_DIR", "SDKROOT")
    # Variables Nix's Darwin shell sets that redirect Apple Clang ASan links
    # toward Nix's compiler-rt-libc (which deadlocks before main() on macOS 27).
    _DARWIN_ASAN_STRIP_VARIABLES = frozenset({"DEVELOPER_DIR", "SDKROOT", "NIX_LDFLAGS", "LIBRARY_PATH"})
    # Nixpkgs cc-wrapper hardening modes that append `-D_FORTIFY_SOURCE=2|3`
    # AFTER user arguments, causing glibc <features.h> to emit a `#warning`
    # under `-O0` that fails strict `-Werror` compiles.
    _NIX_FORTIFY_HARDENING_FLAGS = frozenset({"fortify", "fortify3"})
    _UNRESOLVED: ClassVar[object] = object()

    @staticmethod
    def optimization_flags(level: int) -> tuple[str, ...]:
        """Compiler flags for an optimization level.

        Passing ``-U_FORTIFY_SOURCE`` at ``-O0`` neutralizes distro toolchains
        or compiler wrappers that predefine ``_FORTIFY_SOURCE`` before user
        arguments, preventing glibc's ``<features.h>`` warning under ``-Werror``.
        """
        return ("-O0", "-U_FORTIFY_SOURCE") if level == 0 else (f"-O{level}",)

    @classmethod
    def _uses_unoptimized_compile(cls, command: Sequence[str]) -> bool:
        unoptimized = False
        for argument in command[1:]:
            if argument == "-O0":
                unoptimized = True
            elif argument.startswith("-O"):
                unoptimized = False
        return unoptimized

    @classmethod
    def _is_apple_clang_driver(cls, driver: str) -> bool:
        path = Path(driver)
        text = str(path)
        if text in {"/usr/bin/clang", "/usr/bin/clang++", "/usr/bin/cc", "/usr/bin/c++"}:
            return True
        return path.name in {"clang", "clang++"} and (
            ".app/Contents/Developer/" in text or text.startswith("/Library/Developer/")
        )

    @classmethod
    def _uses_address_sanitizer(cls, command: Sequence[str]) -> bool:
        for argument in command[1:]:
            if argument.startswith("-fsanitize=") and "address" in argument.split("=", 1)[1].split(","):
                return True
        return False

    @classmethod
    def darwin_asan_environment(
        cls,
        command: Sequence[str],
        environment: Mapping[str, str] | None = None,
        *,
        platform: str | None = None,
    ) -> dict[str, str] | None:
        """Sanitized subprocess environment for Apple Clang with ASan on Darwin, or None when unchanged."""
        if (sys.platform if platform is None else platform) != "darwin" or not command:
            return None
        if not cls._is_apple_clang_driver(command[0]) or not cls._uses_address_sanitizer(command):
            return None
        source = os.environ if environment is None else environment
        return {key: value for key, value in source.items() if key not in cls._DARWIN_ASAN_STRIP_VARIABLES}

    @classmethod
    def darwin_sqlite_flags(
        cls,
        operating_system: str,
        libraries: Sequence[str],
        driver: str,
        environment: Mapping[str, str] | None = None,
    ) -> tuple[list[str], list[str]]:
        """Compile and link flags for Nixpkgs sqlite on Darwin when apple-sdk omits sqlite3.

        Nixpkgs strips ``usr/include/sqlite3.h`` and ``usr/lib/libsqlite3.tbd`` from its
        Darwin ``apple-sdk``. When building macOS targets with a Nix compiler driver or an
        ``SDKROOT`` lacking ``usr/include/sqlite3.h``, ``btrc-native-plan`` supplies the
        Nix ``sqlite`` include and library directories from ``BTRC_DARWIN_SQLITE_INCLUDE``
        and ``BTRC_DARWIN_SQLITE_LIB`` while leaving Xcode/system SDK builds untouched.
        """
        if operating_system != "macos" or "sqlite3" not in libraries:
            return [], []
        source = os.environ if environment is None else environment
        sdkroot = source.get("SDKROOT", "").strip()
        sdk_missing_sqlite = bool(sdkroot) and not (Path(sdkroot) / "usr" / "include" / "sqlite3.h").is_file()
        nix_driver = bool(driver) and driver.startswith("/nix/store/")
        if not nix_driver and not sdk_missing_sqlite:
            return [], []
        include_dir = source.get("BTRC_DARWIN_SQLITE_INCLUDE", "").strip()
        lib_dir = source.get("BTRC_DARWIN_SQLITE_LIB", "").strip()
        compile_extra = ["-isystem", include_dir] if include_dir and (Path(include_dir) / "sqlite3.h").is_file() else []
        link_extra = ["-L", lib_dir] if lib_dir and Path(lib_dir).is_dir() else []
        return compile_extra, link_extra

    @classmethod
    def compile_environment(
        cls,
        command: Sequence[str],
        environment: Mapping[str, str] | None = None,
        *,
        platform: str | None = None,
    ) -> dict[str, str] | None:
        """Sanitized subprocess environment for a native compile command, or None when unchanged.

        Combines Darwin Apple Clang ASan cleanup with stripping Nixpkgs'
        ``fortify`` / ``fortify3`` hardening flags on ``-O0`` compiles so
        ``cc-wrapper`` does not append ``-D_FORTIFY_SOURCE=2|3`` after user
        arguments and trip glibc's ``<features.h>`` ``#warning`` under ``-Werror``.
        """
        result = cls.darwin_asan_environment(command, environment, platform=platform)
        if not command or not cls._uses_unoptimized_compile(command):
            return result
        source: Mapping[str, str] = os.environ if environment is None else environment
        base = source if result is None else result
        updates: dict[str, str] = {}
        for key, value in base.items():
            if key.startswith("NIX_HARDENING_ENABLE"):
                tokens = value.split()
                filtered = [token for token in tokens if token not in cls._NIX_FORTIFY_HARDENING_FLAGS]
                if len(filtered) != len(tokens):
                    updates[key] = " ".join(filtered)
            elif key.startswith("NIX_CFLAGS_COMPILE"):
                tokens = value.split()
                filtered = [
                    token for token in tokens if not token.startswith(("-D_FORTIFY_SOURCE", "-Wp,-D_FORTIFY_SOURCE"))
                ]
                if len(filtered) != len(tokens):
                    updates[key] = " ".join(filtered)
        if not updates:
            return result
        sanitized = dict(base)
        sanitized.update(updates)
        return sanitized

    def __init__(
        self,
        row: GeneratedTargetRow,
        *,
        cc: str | Sequence[str] | None = None,
        cxx: str | Sequence[str] | None = None,
        runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
        environment: Mapping[str, str] | None = None,
    ) -> None:
        self.row = row
        self.host = row == TargetRepository.host()
        self._runner = runner
        self._environment = dict(os.environ if environment is None else environment)
        self._sysroot: object = self._UNRESOLVED
        self._gnu_gcc_cache: dict[str, bool] = {}
        # Arguments after each unit's language and standard, also used to link.
        self.arguments: list[str] = []
        # Arguments only btrc-generated C units receive.
        self.generated_arguments: list[str] = []
        if self.host:
            resolved_cc = self.default_host_driver("cc", self._environment) if cc is None else cc
            resolved_cxx = self.default_host_driver("cxx", self._environment) if cxx is None else cxx
            self.drivers = {
                "cc": self._driver(resolved_cc, "C compiler"),
                "cxx": self._driver(resolved_cxx, "C++ compiler"),
            }
        elif row.sysroot_kind == "windows-sdk":
            self.drivers = self._windows_sdk_drivers()
            self.arguments = list(row.target_arguments)
        elif row.zig_target:
            zig = shutil.which("zig", path=self._environment.get("PATH"))
            if zig is None:
                raise self._missing("zig is not on PATH")
            self.drivers = {"cc": [zig, "cc"], "cxx": [zig, "c++"]}
            # zig takes its own target spelling and never the clang arguments.
            self.arguments = ["-target", row.zig_target]
            if row.operating_system == "windows":
                header = self.WINDOWS_OVERLAY / "btrc_win_compat.h"
                if not header.is_file():
                    raise self._missing(f"the Windows compatibility overlay {header} is missing")
                self.generated_arguments = ["-I", str(self.WINDOWS_OVERLAY), "-include", str(header)]
        elif row.sysroot_kind == "xcrun":
            compilers = [self._xcrun("--find", tool) for tool in ("clang", "clang++")]
            if None in compilers:
                raise self._missing(f"xcrun finds no clang for the {row.sysroot_name} SDK")
            self.drivers = {"cc": [compilers[0]], "cxx": [compilers[1]]}
            self.arguments = [*row.target_arguments, "-isysroot", str(self.sysroot())]
        elif row.sysroot_kind == "ndk":
            prebuilt = self._ndk_prebuilt()
            self.drivers = {"cc": [str(prebuilt / "bin" / "clang")], "cxx": [str(prebuilt / "bin" / "clang++")]}
            self.arguments = [*row.target_arguments, f"--sysroot={self.sysroot()}"]
        elif row.sysroot_kind == "emscripten":
            self.drivers = self._emscripten_drivers()
            self.arguments = []
        else:
            raise self._missing("its row names no cross-compiler driver")

    def _missing(self, reason: str) -> NativePlanError:
        return NativePlanError(f"no toolchain for {self.row.label}: {reason}")

    def _executable(self, value: str, context: str) -> str:
        PlanJson.text(value, context)
        resolved = shutil.which(value)
        if resolved is None:
            raise NativePlanError(f"{context} is unavailable: {value!r}")
        return resolved

    def _driver(self, value: str | Sequence[str], context: str) -> list[str]:
        arguments = [value] if isinstance(value, str) else list(value)
        if not arguments:
            raise NativePlanError(f"{context} command must not be empty")
        for argument in arguments:
            PlanJson.text(argument, context)
        return [self._executable(arguments[0], context), *arguments[1:]]

    @classmethod
    def default_host_driver(cls, kind: str, environment: Mapping[str, str] | None = None) -> str | list[str]:
        """Default host C or C++ driver when the caller omits cc/cxx.

        Honors CC/CXX from the environment when set; otherwise prefers
        clang/clang++ on Darwin (matching Apple SDK, Objective-C and native
        TLS requirements) before falling back to cc/c++.
        """
        env = os.environ if environment is None else environment
        configured = env.get("CC" if kind == "cc" else "CXX", "").strip()
        if configured:
            parts = shlex.split(configured)
            if parts:
                return parts
        if sys.platform == "darwin":
            preferred = "clang" if kind == "cc" else "clang++"
            if shutil.which(preferred):
                return preferred
        return "cc" if kind == "cc" else "c++"

    def _is_gnu_gcc(self, executable: str) -> bool:
        cached = self._gnu_gcc_cache.get(executable)
        if cached is not None:
            return cached
        is_gcc = False
        try:
            with tempfile.TemporaryDirectory(prefix="btrc-version-probe-") as probe_dir:
                completed = self._runner(
                    [executable, "--version"],
                    capture_output=True,
                    text=True,
                    check=False,
                    shell=False,
                    cwd=probe_dir,
                    env=self._environment,
                    timeout=30,
                )
            if completed.returncode == 0:
                banner = f"{completed.stdout}\n{completed.stderr}".lower()
                is_gcc = "clang" not in banner and ("gcc" in banner or "free software foundation" in banner)
        except OSError, subprocess.TimeoutExpired:
            is_gcc = False
        self._gnu_gcc_cache[executable] = is_gcc
        return is_gcc

    def _objc_clang_driver(self, language: str) -> list[str]:
        is_cxx = language in {"c++", "objective-c++"}
        name = "clang++" if is_cxx else "clang"
        env_key = "CXX" if is_cxx else "CC"
        configured = self._environment.get(env_key, "").strip()
        if configured:
            parts = shlex.split(configured)
            if parts:
                resolved = shutil.which(parts[0])
                if resolved is not None and not self._is_gnu_gcc(resolved):
                    return [resolved, *parts[1:]]
        for candidate in (name, f"/usr/bin/{name}"):
            resolved = shutil.which(candidate)
            if resolved is not None and not self._is_gnu_gcc(resolved):
                return [resolved]
        raise NativePlanError(f"{language} compiler requires clang on macOS, but {name} is unavailable")

    def driver_for(self, language: str, *, frameworks: bool = False) -> list[str]:
        """The compiler driver for one source language.

        C and C++ keep the row's configured drivers unless the macOS build
        links Apple frameworks. On a macOS host, Objective-C, Objective-C++,
        and Apple SDK framework headers/linking require Clang (they fail under
        GNU GCC), so a GNU GCC host driver falls back to Clang.
        """
        driver = self.drivers[SOURCE_DRIVERS[language]]
        if (
            self.host
            and self.row.operating_system == "macos"
            and (frameworks or language in {"objective-c", "objective-c++"})
            and self._is_gnu_gcc(driver[0])
        ):
            return self._objc_clang_driver(language)
        return driver

    def runtime_libraries(self) -> list[str]:
        """The libraries every btrc program links: libm, and threads off Windows and Web."""
        if self.row.sysroot_kind == "windows-sdk":
            return []
        if self.row.sysroot_kind == "emscripten":
            return ["-lm"]
        return ["-lm"] if self.row.operating_system == "windows" else ["-lm", "-pthread"]

    @staticmethod
    def waits_on_browser(path: Path) -> bool:
        """Whether a C unit defines a function that waits on a browser promise (EM_ASYNC_JS).

        Emscripten builds such a function only with Asyncify.
        """
        if path.suffix not in {".c", ".m", ".cc", ".cpp"}:
            return False
        try:
            return b"EM_ASYNC_JS(" in path.read_bytes()
        except OSError:
            return False

    def link_arguments(self, *, gpu_linked: bool = False, asyncify: bool = False) -> list[str]:
        """Target-specific link flags that belong to the link step only."""
        if self.row.sysroot_kind == "emscripten":
            # Library.GPU binds navigator.gpu itself with EM_JS, so a GPU program
            # needs no WebGPU port (Emscripten 5 dropped -sUSE_WEBGPU). It needs
            # Asyncify: fence waits, device open and pipeline builds block on the
            # browser's promises, as the DOM event loop of Library.UI.Native does.
            flags = ["-sWASM=1", "-sALLOW_MEMORY_GROWTH=1"]
            if asyncify or gpu_linked:
                flags.extend(["-sASYNCIFY", f"-sASYNCIFY_STACK_SIZE={WEB_ASYNCIFY_STACK_BYTES}"])
            return flags
        return []

    def compile_command(
        self,
        source: Path,
        output: Path,
        *,
        language: str = "c",
        standard: str = "c11",
        generated: bool = True,
        flags: Sequence[str] = (),
    ) -> list[str]:
        """One compile-only command for this row, as the builder spells it."""
        return [
            *self.driver_for(language),
            *SOURCE_LANGUAGE_ARGUMENTS[language],
            f"-std={standard}",
            *self.arguments,
            *(self.generated_arguments if generated else ()),
            *flags,
            "-c",
            str(source),
            "-o",
            str(output),
        ]

    def deployment_target(self) -> str:
        """The minimum OS version objects are built for, or "" for the toolchain's default."""
        if self.host and self.row.operating_system == "macos":
            return self._environment.get("MACOSX_DEPLOYMENT_TARGET", "")
        return self.row.minimum_version

    def deployment_warning(self) -> str | None:
        """A host build whose deployment target differs from the row's minimum (Q1)."""

        def components(version: str) -> tuple[int, ...]:
            parts = [int(part) if part.isdigit() else -1 for part in version.split(".")] if version else []
            while parts and parts[-1] == 0:
                parts.pop()
            return tuple(parts)

        effective = self.deployment_target()
        if not self.row.minimum_version or components(effective) == components(self.row.minimum_version):
            return None
        return (
            f"{self.row.label} objects target {effective or 'the toolchain default'}, "
            f"not the row minimum {self.row.minimum_version}"
        )

    def sysroot(self) -> Path:
        """The row's sysroot on this host: the BTRC_NATIVE_SYSROOT a build gave
        the compiler for this row's triple, else the toolchain's own."""
        if self._sysroot is self._UNRESOLVED:
            self._sysroot = self._discover_sysroot()
        if self._sysroot is None:
            raise self._missing(f"cannot locate its {self.row.sysroot_kind} sysroot")
        return self._sysroot

    def _discover_sysroot(self) -> Path | None:
        row = self.row
        given = self._environment.get("BTRC_NATIVE_SYSROOT", "")
        if given and self._environment.get("BTRC_NATIVE_TARGET", "") in (row.triple, *row.triple_aliases):
            return Path(given)
        if row.sysroot_kind == "xcrun":
            path = self._xcrun("--show-sdk-path")
        elif row.sysroot_kind == "ndk":
            path = str(self._ndk_prebuilt() / "sysroot")
        elif row.sysroot_kind == "zig-mingw":
            path = self._zig_libc()
        elif row.sysroot_kind == "emscripten":
            path = self._emscripten_sysroot()
        else:
            path = None
        return Path(path) if path and Path(path).is_dir() else None

    def _xcrun(self, *arguments: str) -> str | None:
        """Ask xcrun about the row's SDK. The host row asks in the build's own
        environment, where its compiler runs; another Apple row asks Xcode."""
        environment = self._environment
        if self.host:
            xcrun = shutil.which("xcrun", path=environment.get("PATH"))
        else:
            xcrun = str(self.SYSTEM_XCRUN) if self.SYSTEM_XCRUN.is_file() else None
            environment = {
                name: value
                for name, value in environment.items()
                if not (name in self._APPLE_SHELL_VARIABLES and value.startswith("/nix/store/"))
            }
        if xcrun is None:
            return None
        try:
            completed = self._runner(
                [xcrun, "--sdk", self.row.sysroot_name, *arguments],
                capture_output=True,
                text=True,
                check=False,
                shell=False,
                env=environment,
                timeout=120,
            )
        except OSError, subprocess.TimeoutExpired:
            return None
        answer = completed.stdout.strip()
        return answer if completed.returncode == 0 and answer and os.path.exists(answer) else None

    def _ndk_prebuilt(self) -> Path:
        """$ANDROID_NDK_HOME, else the pinned NDK under $ANDROID_HOME."""
        ndk = self._environment.get("ANDROID_NDK_HOME") or (
            str(Path(self._environment["ANDROID_HOME"]) / "ndk" / self.NDK_VERSION)
            if self._environment.get("ANDROID_HOME")
            else ""
        )
        if not ndk:
            raise self._missing(f"neither ANDROID_NDK_HOME nor ANDROID_HOME/ndk/{self.NDK_VERSION} names an NDK")
        host = self.NDK_HOSTS.get(sys.platform)
        prebuilt = Path(ndk) / "toolchains" / "llvm" / "prebuilt" / (host or sys.platform)
        if host is None or not (prebuilt / "bin" / "clang").is_file():
            raise self._missing(f"the NDK at {ndk} has no clang for this build host")
        return prebuilt

    def zig_libc(self) -> Path | None:
        """zig's bundled libc tree (`<lib_dir>/libc`), or None when zig is unavailable."""
        path = self._zig_libc()
        return Path(path) if path and Path(path).is_dir() else None

    def _zig_libc(self) -> str | None:
        """zig's MinGW sysroot: the `.lib_dir` of `zig env` (ZON in 0.16) joined with libc."""
        zig = shutil.which("zig", path=self._environment.get("PATH"))
        if zig is None:
            return None
        try:
            listed = self._runner(
                [zig, "env"],
                capture_output=True,
                text=True,
                check=False,
                shell=False,
                env=self._environment,
                timeout=120,
            )
        except OSError, subprocess.TimeoutExpired:
            return None
        match = re.search(r'\.lib_dir = "([^"]+)"', listed.stdout) or re.search(
            r'"lib_dir"\s*:\s*"([^"]+)"', listed.stdout
        )
        return str(Path(match.group(1)) / "libc") if listed.returncode == 0 and match else None

    def _windows_sdk_drivers(self) -> dict[str, list[str]]:
        """clang in a Windows SDK environment, as vcvarsall leaves it (runner-bound)."""
        clang = shutil.which("clang", path=self._environment.get("PATH"))
        clangxx = shutil.which("clang++", path=self._environment.get("PATH"))
        if not (self._environment.get("WindowsSdkDir") and self._environment.get("VCToolsInstallDir")):
            raise self._missing("no Windows SDK environment (WindowsSdkDir and VCToolsInstallDir); it is runner-bound")
        if clang is None or clangxx is None:
            raise self._missing("clang is not on PATH")
        return {"cc": [clang], "cxx": [clangxx]}

    def _emscripten_tool(self, name: str) -> str | None:
        resolved = shutil.which(name, path=self._environment.get("PATH"))
        if resolved is not None:
            return resolved
        for variable, suffix in (("EMSCRIPTEN", ()), ("EMSDK", ("upstream", "emscripten"))):
            base = self._environment.get(variable, "").strip()
            if not base:
                continue
            candidate = Path(base).joinpath(*suffix, name)
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate)
        return None

    def _emscripten_drivers(self) -> dict[str, list[str]]:
        """Emscripten's emcc and em++ drivers for WebAssembly browser builds."""
        emcc = self._emscripten_tool("emcc")
        if emcc is None:
            raise self._missing("emcc is not on PATH (install Emscripten or set EMSDK/EMSCRIPTEN)")
        emxx = self._emscripten_tool("em++")
        if emxx is None:
            raise self._missing("em++ is not on PATH (install Emscripten or set EMSDK/EMSCRIPTEN)")
        return {"cc": [emcc], "cxx": [emxx]}

    def _emscripten_sysroot(self) -> str | None:
        emcc = self._emscripten_tool("emcc")
        if emcc is None:
            return None
        candidate = Path(emcc).resolve().parent / "cache" / "sysroot"
        return str(candidate) if candidate.is_dir() else None

    def verify_identity(self, identity: str) -> None:
        """Refuse a build whose sysroot is not the one the plan's headers were read through.

        Only a row the builder supplies the sysroot for is checked. The host
        row's compiler is the caller's, with today's flags: it finds its SDK
        through the caller's environment (SDKROOT, DEVELOPER_DIR, a runner's
        own environment), which the builder neither chooses nor observes.
        """
        if not identity or self.host:
            return
        from src.compiler.python.frontend.native_imports import NativeSysroot
        from src.compiler.python.frontend.packages import IncludeResolutionError

        sysroot = self.sysroot()
        try:
            current = NativeSysroot(self.row, str(sysroot)).validate()
        except IncludeResolutionError as error:
            raise NativePlanError(str(error)) from error
        if current != identity:
            raise NativePlanError(f"sysroot identity changed since the plan was emitted ({self.row.label}: {sysroot})")


_PreludeKey = tuple[str, tuple[str, ...]]


class _PreludeAccelerator:
    """Precompiled headers of the prologues many emitted units share.

    A module-unit program's units begin with feature macros and includes that
    are nearly all the same, and a cold build otherwise parses those headers
    once per unit. Each prologue enough compiles share is precompiled once,
    and a unit compiles with the longest one that is a prefix of its own
    leading lines; its own includes then meet the guards the header already
    defined, and its own feature macros the header's closing restatement of
    them. A C library may rewrite a feature macro it reads -- glibc's
    features.h makes `_DEFAULT_SOURCE` 1 -- and the unit's definition would
    otherwise be a redefinition. The translation is unchanged but for such a
    macro keeping the unit's spelling past the prologue, which only the
    library read, behind its own guard. It only accelerates: cache keys
    and dependency receipts come from the unaltered command, and a compile
    that fails with a header runs again without it.
    """

    # This threshold pays for creating a header. A validated existing
    # header can serve a single pending unit.
    MINIMUM_UNITS = 16
    _SYSTEM = re.compile(r"#define _[A-Z0-9_]+|#include <[^<>\n]+>")
    _GUARD = re.compile(r"#ifndef (BTRC_INCLUDE_[0-9A-F]{16})")
    _QUOTED = re.compile(r'#include "([^"\n]+)"')
    _MODULAR_PREFIXES = ("unit-", "pkg-", "inst-")
    # Only a unit's first lines are read for its prologue.
    _PROLOGUE_LINES = 512

    def __init__(
        self,
        runner: Callable[..., subprocess.CompletedProcess[str]],
        directory: Path,
        stdlib_store: _ObjectCache | None = None,
        local_store: _ObjectCache | None = None,
        seed_prelude: Callable[[_ObjectCache, list[str], Path, Path], None] | None = None,
    ) -> None:
        self._runner = runner
        self._directory = directory
        self._stdlib_store = stdlib_store
        self._local_store = local_store
        self._seed_prelude = seed_prelude
        self.prelude_sources: dict[Path, Path] = {}
        self.status = "none"
        self.seconds = 0.0

    @classmethod
    def _is_modular_header(cls, header: str) -> bool:
        """Whether `header` is a compiler-emitted modular or stdlib archive header."""
        return (
            "/" not in header
            and "\\" not in header
            and header.endswith(".h")
            and (header == "btrc_stdlib.h" or header.startswith(cls._MODULAR_PREFIXES))
        )

    @classmethod
    def _header_dir_for(cls, directory: Path, prologue: tuple[str, ...]) -> str:
        """A local quoted header must win over both the SDK and -I paths."""
        for line in prologue:
            quoted = cls._QUOTED.fullmatch(line)
            if quoted and cls._is_modular_header(quoted[1]):
                if quoted[1] != "btrc_stdlib.h" or (directory / quoted[1]).exists():
                    return str(directory)
        return ""

    @classmethod
    def _read_prologue(cls, stream: Iterable[bytes]) -> tuple[str, ...]:
        """Stop at the first ordinary declaration. Never take part of a guard."""
        prologue: list[str] = []
        lines = (line.rstrip(b"\r\n").decode("utf-8", errors="surrogateescape") for line in stream)
        for line in lines:
            if not prologue and (not line or line.startswith(("/*", "#pragma "))):
                continue
            if len(prologue) >= cls._PROLOGUE_LINES:
                break
            if cls._SYSTEM.fullmatch(line):
                prologue.append(line)
                continue
            guard = cls._GUARD.fullmatch(line)
            if not guard or len(prologue) + 4 > cls._PROLOGUE_LINES:
                break
            define, include, end = next(lines, ""), next(lines, ""), next(lines, "")
            quoted = cls._QUOTED.fullmatch(include)
            if (
                define != f"#define {guard[1]}"
                or not quoted
                or end != "#endif"
                or not (os.path.isabs(quoted[1]) or cls._is_modular_header(quoted[1]))
            ):
                break
            prologue.extend((line, define, include, end))
        return tuple(prologue)

    @classmethod
    def prologue(cls, source: Path) -> tuple[str, ...]:
        """Read the guarded native and modular includes of a generated unit."""
        try:
            with source.open("rb") as stream:
                return cls._read_prologue(stream)
        except OSError:
            return ()

    @classmethod
    def _shared_prefix(cls, prologue: tuple[str, ...], *, packages: bool) -> tuple[str, ...]:
        """Stop before any private unit header or application-specific include."""
        length = 0
        while length < len(prologue):
            if cls._SYSTEM.fullmatch(prologue[length]):
                length += 1
                continue
            block = prologue[length : length + 4]
            quoted = cls._QUOTED.fullmatch(block[2]) if len(block) == 4 else None
            if not quoted or not (
                quoted[1] in ("btrc_stdlib.h", "unit-runtime.h") or (packages and quoted[1].startswith("pkg-"))
            ):
                break
            length += 4
        return prologue[:length]

    @classmethod
    def _system_prefix(cls, prologue: tuple[str, ...]) -> tuple[str, ...]:
        return cls._shared_prefix(prologue, packages=False)

    @classmethod
    def _package_prefix(cls, prologue: tuple[str, ...]) -> tuple[str, ...]:
        return cls._shared_prefix(prologue, packages=True)

    def arguments(
        self,
        commands: Sequence[tuple[list[str], Path]],
        jobs: int,
        precomputed_prologues: Mapping[Path, tuple[str, ...]] | None = None,
    ) -> dict[Path, list[str]]:
        """Reuse a verified header even for one edit. Build a new header
        only when enough pending units will share its cost."""
        if not commands:
            self.status = "too-few-units"
            return {}
        started = time.perf_counter()
        command = commands[0][0]
        directory_for = memoize(Path.resolve)
        header_dir = memoize(self._header_dir_for)
        choices: dict[Path, tuple[_PreludeKey, ...]] = {}
        for _, source in commands:
            prologue = (precomputed_prologues or {}).get(source)
            if prologue is None:
                prologue = self.prologue(source)
            if prologue:
                prefixes = (prologue, self._package_prefix(prologue), self._system_prefix(prologue))
                directory = directory_for(source.parent)
                choices[source] = tuple((header_dir(directory, prefix), prefix) for prefix in prefixes if prefix)

        # Probe each distinct prefix once. An edit may have changed its own
        # declarations while retaining the package or runtime prefix.
        keys = sorted({key for prefixes in choices.values() for key in prefixes})
        indices = {key: index for index, key in enumerate(keys)}
        headers = self._restore(command, indices, jobs)
        chosen: dict[Path, _PreludeKey] = {}
        for source, prefixes in choices.items():
            for key in prefixes:
                if key in headers:
                    chosen[source] = key
                    break

        reused = len(set(chosen.values()))
        # Group the remaining units by their full, package, then runtime
        # prefixes. No pairwise comparisons of unrelated packages.
        to_build: list[tuple[int, str, tuple[str, ...]]] = []
        scheduled: set[_PreludeKey] = set()
        for depth in range(3):
            groups: dict[_PreludeKey, list[Path]] = {}
            for source, prefixes in choices.items():
                if source not in chosen and depth < len(prefixes):
                    groups.setdefault(prefixes[depth], []).append(source)
            for key, sources in groups.items():
                if key not in scheduled and len(sources) < self.MINIMUM_UNITS:
                    continue
                if key not in scheduled:
                    scheduled.add(key)
                    to_build.append((len(to_build), *key))
                for source in sources:
                    chosen[source] = key
        if to_build:
            driver_kind = self._driver_kind(command[0])
            if not driver_kind:
                self.status = "unsupported-driver"
                return {}
            from concurrent.futures import ThreadPoolExecutor

            with ThreadPoolExecutor(max_workers=max(1, min(jobs, len(to_build)))) as pool:
                built = pool.map(lambda item: self._build(command, *item, driver_kind), to_build)
                for (_, header_dir, prologue), entry in zip(to_build, built, strict=True):
                    if entry is not None:
                        headers[header_dir, prologue] = entry

        self.seconds = time.perf_counter() - started
        statuses = [f"reused-{reused}"] if reused else []
        if to_build:
            count = sum(key in headers for key in scheduled)
            statuses.append(f"built-{count}" if count == len(to_build) else f"built-{count}-of-{len(to_build)}")
        self.status = ",".join(statuses) or "too-few-units"
        return {
            source: [entry[0], str(entry[1])]
            for source, prelude in chosen.items()
            if (entry := headers.get(prelude)) is not None
        }

    def _restore(
        self, command: list[str], indices: dict[_PreludeKey, int], jobs: int
    ) -> dict[_PreludeKey, tuple[str, Path]]:
        headers = {}
        for store in (self._stdlib_store, self._local_store):
            if store is None or not (store.directory / "direct-v1").is_dir():
                continue
            candidates = {}
            for key, index in indices.items():
                header_dir, prologue = key
                if key in headers or (header_dir and store is self._stdlib_store):
                    continue
                text = self._prologue_text(prologue).encode()
                source = self._cached_source(store, text)
                try:
                    if source.read_bytes() != text:
                        continue
                except OSError:
                    continue
                if self._eligible(store, header_dir, prologue):
                    candidates[key] = self._cached_pch(source, command, header_dir, f"restored-{index}")
            hits = store.restore_prebuilt(list(candidates.values()), jobs)
            for key, hit in zip(candidates, hits, strict=True):
                if hit is not None:
                    _, source, header = candidates[key]
                    self.prelude_sources[header.absolute()] = source.absolute()
                    headers[key] = ("-include-pch", header)
        return headers

    def _prologue_text(self, prologue: tuple[str, ...]) -> str:
        restored = [
            text
            for line in prologue
            if line.startswith("#define _")
            for text in (line.replace("define", "undef", 1), line)
        ]
        return "\n".join((*prologue, *restored)) + "\n"

    def _eligible(self, store: _ObjectCache, header_dir: str, prologue: tuple[str, ...]) -> bool:
        # A quoted include searches the directory of the synthetic header
        # before -iquote. Never allow a file in the cache to shadow a unit.
        for line in prologue:
            quoted = self._QUOTED.fullmatch(line)
            if not quoted:
                continue
            if store is self._stdlib_store and (header_dir or quoted[1] != "btrc_stdlib.h"):
                return False
            if not os.path.isabs(quoted[1]) and os.path.lexists(store.directory / quoted[1]):
                return False
        return True

    @staticmethod
    def _pch_arguments(command: list[str], header_dir: str) -> list[str]:
        # Keep driver prefixes such as "zig cc" before the language option.
        arguments = command[:-4]
        language = arguments.index("-x") if "-x" in arguments else 1
        driver = arguments[:language]
        flags = arguments[language + 2 :] if "-x" in arguments else arguments[language:]
        quote = ["-iquote", header_dir] if header_dir else []
        return [*driver, "-x", "c-header", *quote, *flags]

    @staticmethod
    def _cached_source(store: _ObjectCache, text: bytes) -> Path:
        return store.directory / f"prelude-{hashlib.sha256(text).hexdigest()}.h"

    def _cached_pch(
        self, source: Path, command: list[str], header_dir: str, name: str
    ) -> tuple[list[str], Path, Path]:
        # The text is stable across builds. The command still depends on the
        # actual generated header directory and include search order.
        output = self._directory / f"{name}.pch"
        build = [*self._pch_arguments(command, header_dir), "-c", str(source), "-o", str(output)]
        return build, source, output

    def _driver_kind(self, driver: str) -> str:
        with tempfile.TemporaryDirectory(prefix="btrc-version-probe-") as probe_dir:
            version = self._runner(
                [driver, "--version"],
                capture_output=True,
                text=True,
                check=False,
                shell=False,
                cwd=probe_dir,
            )
        if version.returncode != 0:
            return ""
        lower = version.stdout.lower()
        if "clang" in lower:
            return "clang"
        if "gcc" in lower or "free software foundation" in lower:
            return "gcc"
        return ""

    def _clang(self, driver: str) -> bool:
        return self._driver_kind(driver) == "clang"

    def _build(
        self,
        command: list[str],
        index: int,
        header_dir: str,
        prologue: tuple[str, ...],
        driver_kind: str = "clang",
    ) -> tuple[str, Path] | None:
        pch_text = self._prologue_text(prologue)
        store = next(
            (
                cache
                for cache in (self._stdlib_store, self._local_store)
                if cache is not None and not cache.read_only and self._eligible(cache, header_dir, prologue)
            ),
            None,
        )
        if driver_kind == "clang" and store is not None and self._seed_prelude is not None:
            text = pch_text.encode()
            source = self._cached_source(store, text)
            build, _, header = self._cached_pch(source, command, header_dir, f"prelude-{index}")
            try:
                if not source.is_file() or source.read_bytes() != text:
                    with tempfile.TemporaryDirectory(dir=store.directory) as tmp:
                        staged = Path(tmp) / source.name
                        staged.write_bytes(text)
                        os.replace(staged, source)
                self._seed_prelude(store, build, source, header)
                self.prelude_sources[header.absolute()] = source.absolute()
                return ("-include-pch", header)
            except (OSError, NativePlanError):
                # A cache that cannot be written still permits a temporary header.
                header.unlink(missing_ok=True)
        arguments = self._pch_arguments(command, header_dir)
        source = self._directory / f"prelude-{index}.h"
        source.write_text(pch_text, encoding="utf-8")
        if driver_kind == "gcc":
            gch_out = self._directory / f"prelude-{index}.h.gch"
            pch_command = [*arguments, str(source), "-o", str(gch_out)]
            consume = ("-include", source)
        else:
            header = self._directory / f"prelude-{index}.pch"
            pch_command = [*arguments, str(source), "-o", str(header)]
            consume = ("-include-pch", header)
        run_kwargs = {"capture_output": True, "text": True, "check": False, "shell": False}
        env = TargetToolchain.compile_environment(pch_command)
        if env is not None:
            run_kwargs["env"] = env
        built = self._runner(pch_command, **run_kwargs)
        return consume if built.returncode == 0 else None


_FileIdentity = tuple[str, int, int, int, int, int]


def _file_identity(path: Path, status: os.stat_result) -> _FileIdentity:
    # An in-place write can restore size and mtime. Include ctime and the
    # physical file to detect that case and atomic replacements.
    return (str(path), status.st_dev, status.st_ino, status.st_size, status.st_mtime_ns, status.st_ctime_ns)


@dataclass
class _EmittedInputs:
    """Small facts from one pass over the generated C, in plan order."""

    prologues: dict[Path, tuple[str, ...]] = field(default_factory=dict)
    sources: dict[Path, frozenset[str]] = field(default_factory=dict)
    digests: dict[_FileIdentity, str] = field(default_factory=dict)
    runtime: tuple[RuntimeObject, ...] = ()
    gpu_includes: tuple[Path, ...] = ()

    @classmethod
    def read(cls, paths: Sequence[Path], jobs: int, *, hot: bool, cacheable: bool) -> _EmittedInputs:
        from concurrent.futures import ThreadPoolExecutor

        prefixes = RuntimeObjects.helper_prefix_bytes()
        gpu = f'"{RuntimeObjects.GPU_HEADER}"'.encode("ascii")

        def scan(path: Path):
            digest = None
            with path.open("rb") as stream:
                before = _file_identity(path, os.fstat(stream.fileno())) if cacheable else None
                raw = stream.read()
                if before is not None and before == _file_identity(path, os.fstat(stream.fileno())):
                    digest = (before, hashlib.sha256(raw).hexdigest())
            prologue = _PreludeAccelerator._read_prologue(BytesIO(raw))
            sources = HotUnits.line_sources(raw) if hot else frozenset()
            retained = ()
            if not prefixes or any(prefix in raw for prefix in prefixes):
                retained = RuntimeObjects.selected([raw.decode("utf-8", errors="replace")])
            return path, prologue, sources, digest, retained, gpu in raw

        result = cls()
        selected: set[str] = set()
        uses_gpu = False
        # A worker releases the C bytes before reading another unit. Keep
        # only the facts needed to assemble commands and validate objects.
        with contextlib.ExitStack() as stack:
            if jobs > 1 and len(paths) > 4:
                pool = stack.enter_context(ThreadPoolExecutor(max_workers=min(jobs, 8)))
                entries = pool.map(scan, paths)
            else:
                entries = map(scan, paths)
            for path, prologue, sources, digest, retained, has_gpu in entries:
                result.prologues[path] = prologue
                if hot:
                    result.sources[path] = sources
                if digest is not None:
                    result.digests[digest[0]] = digest[1]
                selected.update(row.source for row in retained)
                uses_gpu |= has_gpu
        result.runtime = tuple(row for row in RuntimeObjects.rows() if row.source in selected)
        if uses_gpu and RuntimeObjects.GPU_DIRECTORY.is_dir():
            result.gpu_includes = (RuntimeObjects.GPU_DIRECTORY,)
        return result


@dataclass(frozen=True)
class DarwinSigning:
    """Explicit signing policy; credentials and keychain unlocking belong to the caller."""

    identity: str
    keychain: Path | None = None
    identifier: str | None = None
    tool: str = "/usr/bin/codesign"


class _DarwinSigner:
    """Finalize a staged Mach-O before its exact-byte link receipt is published."""

    def __init__(self, configuration: DarwinSigning, runner: Callable[..., subprocess.CompletedProcess[str]]) -> None:
        self.configuration = configuration
        self.runner = runner
        PlanJson.text(configuration.identity, "codesign identity")
        if configuration.identifier is not None:
            PlanJson.text(configuration.identifier, "codesign identifier")
        PlanJson.text(configuration.tool, "codesign tool")
        self.tool = shutil.which(configuration.tool)
        if self.tool is None:
            raise NativePlanError(f"codesign tool is unavailable: {configuration.tool!r}")
        self.keychain = None
        if configuration.keychain is not None:
            self.keychain = str(configuration.keychain.resolve(strict=True))
            PlanPaths.regular_file(self.keychain, "codesign keychain")
        self.context = self._context()

    def _run(self, command: list[str]) -> subprocess.CompletedProcess[str]:
        try:
            result = self.runner(command, capture_output=True, text=True, check=False, shell=False, timeout=60)
        except subprocess.TimeoutExpired as error:
            raise NativePlanError("codesign operation timed out") from error
        if result.returncode:
            raise NativePlanError(f"codesign operation failed: {result.stderr.strip()}")
        return result

    def _context(self) -> dict[str, object]:
        requested = self.configuration.identity
        certificate = requested
        if requested != "-":
            # Resolve the caller's identity without imposing a new global-trust
            # policy: local signing certificates may be intentionally untrusted.
            command = ["/usr/bin/security", "find-identity", "-p", "codesigning"]
            if self.keychain is not None:
                command.append(self.keychain)
            listing = self._run(command)
            candidates = set()
            for line in listing.stdout.splitlines():
                match = re.fullmatch(r'\s*\d+\)\s+([0-9A-Fa-f]{40})\s+"(.*)"(?:\s+\([A-Z][A-Z0-9_]*\))?\s*', line)
                if match and (match[1].lower() == requested.lower() or match[2] == requested):
                    candidates.add(match[1].lower())
            if len(candidates) != 1:
                raise NativePlanError("codesign identity must resolve to exactly one certificate")
            certificate = candidates.pop()
        return {
            "identity": requested,
            "certificate": certificate,
            "keychain": self.keychain,
            "identifier": self.configuration.identifier,
            "tool": _DarwinLinkReceipt.file_identity(self.tool),
        }

    def validate_context(self) -> None:
        if self._context() != self.context:
            raise NativePlanError("codesign configuration changed during the build")

    def sign(self, staged: Path) -> None:
        self.validate_context()
        command = [self.tool, "--force", "--sign", str(self.context["certificate"])]
        if self.keychain is not None:
            command.extend(["--keychain", self.keychain])
        if self.configuration.identifier is not None:
            command.extend(["--identifier", self.configuration.identifier])
        self._run([*command, str(staged)])
        verification = [self.tool, "--verify", "--strict"]
        requirements = []
        if self.context["certificate"] != "-":
            requirements.append(f'certificate leaf = H"{self.context["certificate"]}"')
        if self.configuration.identifier is not None:
            requirements.append("identifier " + json.dumps(self.configuration.identifier, ensure_ascii=False))
        if requirements:
            verification.extend(["--test-requirement", "=" + " and ".join(requirements)])
        self._run([*verification, str(staged)])
        self.validate_context()


@dataclass(frozen=True)
class _SupervisorPublication(StagedPublicationPolicy):
    """Bind the staged pair to the exact bytes used by its metadata adapter."""

    builder: NativePlanBuilder
    auxiliary: NativeAuxiliaryExecutable
    digests: tuple[str, str]
    inputs: tuple[Path, ...]
    destinations: tuple[Path, Path]
    report: Path | None

    def validate(self, staged: tuple[Path, ...]) -> None:
        self.auxiliary.validate_source()
        for path, expected in zip(staged, self.digests, strict=True):
            with path.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                    raise NativePlanError("finalized companion pair changed before publication")
        companion, consumer = self.destinations
        self.builder._validate_destination(consumer, self.inputs, "native output")
        self.builder._validate_destination(companion, (*self.inputs, consumer), "companion output")
        if self.report is not None:
            self.builder._validate_destination(self.report, (*self.inputs, *self.destinations), "native report")


class NativePlanBuilder:
    """Compile and link exactly one validated plan without a command shell."""

    def __init__(
        self,
        *,
        runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
        reader: NativePlanReader | None = None,
        process_workers: bool = False,
        discovery: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    ) -> None:
        self._runner = runner
        # Toolchain discovery (xcrun, zig env) runs apart from the build's
        # compile and link commands, which `runner` executes.
        self._discovery = discovery
        self._reader = reader or NativePlanReader()
        # A guarded process entry point may opt in. Embedded callers and
        # custom capabilities retain their existing in-process execution.
        self._process_workers = process_workers and runner is subprocess.run and reader is None

    def build(
        self,
        *,
        plan_path: Path,
        generated_c: Path,
        output: Path,
        cc: str | Sequence[str] | None = None,
        cxx: str | Sequence[str] | None = None,
        pkg_config: str = "pkg-config",
        optimization: int = 2,
        jobs: int | None = None,
        debug_info: bool = False,
        object_cache: Path | None = None,
        report_path: Path | None = None,
        signing: DarwinSigning | None = None,
        compile_flags: Sequence[str] = (),
        link_flags: Sequence[str] = (),
        package_archives: Sequence[tuple[Path, Path]] = (),
        hot_units: HotUnits | None = None,
        frontend: Sequence[str] | None = None,
        finalize_image: Callable[[Path], None] | None = None,
    ) -> NativeBuildReport:
        """Use the consumer's frontend command for any declared companion.

        The command is supplied by the build driver, never by a package plan.
        A signing owner may finalize each staged image before publication.
        """
        options = dict(
            plan_path=plan_path,
            generated_c=generated_c,
            output=output,
            cc=cc,
            cxx=cxx,
            pkg_config=pkg_config,
            optimization=optimization,
            jobs=jobs,
            debug_info=debug_info,
            object_cache=object_cache,
            report_path=report_path,
            signing=signing,
            compile_flags=compile_flags,
            link_flags=link_flags,
            package_archives=package_archives,
            hot_units=hot_units,
        )
        if frontend is None:
            if finalize_image is not None:
                raise NativePlanError("image finalization requires the consumer frontend")
            return self._build_single(**options)
        if isinstance(frontend, str) or not frontend:
            raise NativePlanError("consumer frontend must be a nonempty argument sequence")
        for argument in frontend:
            PlanJson.text(argument, "consumer frontend argument")
        try:
            return self._build_pair(options, tuple(frontend), finalize_image)
        except ValueError as error:
            if isinstance(error, NativePlanError):
                raise
            raise NativePlanError(str(error)) from error

    def build_library(
        self,
        *,
        plan_path: Path,
        generated_c: Path,
        output: Path,
        shared: bool = False,
        install_name: str | None = None,
        ar: str = "ar",
        cc: str | Sequence[str] | None = None,
        cxx: str | Sequence[str] | None = None,
        pkg_config: str = "pkg-config",
        optimization: int = 2,
        jobs: int | None = None,
        debug_info: bool = False,
        object_cache: Path | None = None,
        report_path: Path | None = None,
        signing: DarwinSigning | None = None,
        compile_flags: Sequence[str] = (),
        link_flags: Sequence[str] = (),
        package_archives: Sequence[tuple[Path, Path]] = (),
        hot_units: HotUnits | None = None,
    ) -> NativeBuildReport:
        """Compile a package archive into a static (.a) or shared (.dylib/.so) library."""
        if not shared and signing is not None:
            raise NativePlanError("codesign applies to shared libraries or executables, not static archives")
        if install_name is not None:
            PlanJson.text(install_name, "shared library install name")
        PlanJson.text(ar, "archiver executable")
        return self._build_single(
            plan_path=plan_path,
            generated_c=generated_c,
            output=output,
            cc=cc,
            cxx=cxx,
            pkg_config=pkg_config,
            optimization=optimization,
            jobs=jobs,
            debug_info=debug_info,
            object_cache=object_cache,
            report_path=report_path,
            signing=signing,
            compile_flags=compile_flags,
            link_flags=link_flags,
            package_archives=package_archives,
            hot_units=hot_units,
            output_kind="shared" if shared else "static",
            install_name=install_name,
            ar=ar,
        )

    def _resolve_package_archives(
        self,
        package_archives: Sequence[tuple[Path, Path]],
        target_label: str,
    ) -> tuple[
        list[Path],
        list[Path],
        list[tuple[str, str]],
        list[tuple[str, str, str]],
        list[str],
        list[str],
        list[str],
        set[Path],
        set[str],
        set[str],
        list[RuntimeObject],
    ]:
        repository = PackageArtifactRepository()
        include_dirs: list[Path] = []
        libraries: list[Path] = []
        archive_defines: list[tuple[str, str]] = []
        archive_package_defines: list[tuple[str, str, str]] = []
        archive_pkg_config: list[str] = []
        archive_frameworks: list[str] = []
        archive_sys_libs: list[str] = []
        excluded_native_units: set[Path] = set()
        excluded_generated_units: set[str] = set()
        excluded_runtime_sources: set[str] = set()
        archive_runtime_objects: list[RuntimeObject] = []
        for archive_dir, library_binary in package_archives:
            resolved_dir = PlanPaths.real_directory(str(archive_dir.absolute()), "package archive directory")
            resolved_lib = PlanPaths.regular_file(str(library_binary.absolute()), "package archive library")
            try:
                manifest = repository.load(str(resolved_dir), target_label)
            except (PackageArchiveError, OSError, ValueError) as error:
                raise NativePlanError(str(error)) from error
            archive_plan = self._reader.read(resolved_dir / manifest["link_plan_name"])
            include_dirs.append(resolved_dir.resolve())
            for inc in archive_plan.include_directories:
                if inc not in include_dirs:
                    include_dirs.append(inc)
            for define in archive_plan.defines:
                if define not in archive_defines:
                    archive_defines.append(define)
            for pkg_define in archive_plan.package_defines:
                if pkg_define not in archive_package_defines:
                    archive_package_defines.append(pkg_define)
            for pkg in archive_plan.pkg_config:
                if pkg not in archive_pkg_config:
                    archive_pkg_config.append(pkg)
            if resolved_lib.suffix == ".a":
                for fw in archive_plan.frameworks:
                    if fw not in archive_frameworks:
                        archive_frameworks.append(fw)
                for lib_name in archive_plan.libraries:
                    if lib_name not in archive_sys_libs:
                        archive_sys_libs.append(lib_name)
            libraries.append(resolved_lib.resolve())
            excluded_native_units.update(Path(unit).resolve() for unit in manifest["native_units"])
            excluded_generated_units.update(manifest["generated_units"])
            impl_path = resolved_dir / manifest["impl_name"]
            selected = RuntimeObjects.selected([impl_path.read_text(encoding="utf-8", errors="replace")])
            for row in selected:
                excluded_runtime_sources.add(row.source)
                if row not in archive_runtime_objects:
                    archive_runtime_objects.append(row)
        return (
            include_dirs,
            libraries,
            archive_defines,
            archive_package_defines,
            archive_pkg_config,
            archive_frameworks,
            archive_sys_libs,
            excluded_native_units,
            excluded_generated_units,
            excluded_runtime_sources,
            archive_runtime_objects,
        )

    @contextlib.contextmanager
    def _auxiliary_workspace(self, parent: Path, output: Path, *, retain: bool, required: bool) -> Iterator[Path]:
        """Keep source paths stable for native cache validation and debug info.

        The owner lock precedes all compiler-generation leases and remains held
        through pair publication. It is not a directory publication lock.
        """
        identity = hashlib.sha256(os.fsencode(output.name)).hexdigest()[:24]
        with ArtifactPublisher().lock(parent, "native-auxiliary-" + identity):
            if retain:
                work = parent / (".btrc-supervisor-v1-" + identity)
                try:
                    work.mkdir(mode=0o700, exist_ok=True)
                    metadata = ArtifactStorage().require_real_directory(work, "supervisor build directory")
                    if os.name != "nt" and (metadata.st_uid != os.getuid() or stat.S_IMODE(metadata.st_mode) & 0o077):
                        raise NativePlanError("supervisor build directory must be private to the current user")
                except OSError:
                    if required:
                        raise
                    # An unavailable cache only forfeits source-path reuse.
                else:
                    yield work
                    return
            with tempfile.TemporaryDirectory(prefix=".btrc-supervisor-", dir=parent) as temporary:
                yield Path(temporary)

    def _build_pair(
        self,
        options: dict,
        frontend: tuple[str, ...],
        finalize_image: Callable[[Path], None] | None,
    ) -> NativeBuildReport:
        started = time.perf_counter()
        output = options["output"].absolute()
        parent = PlanPaths.real_directory(str(output.parent), "native output directory")
        companion = output.with_name(output.name + ".btrc-supervisor.exe")
        plan_path = options["plan_path"].absolute()
        generated = options["generated_c"].absolute()
        # Avoid allocating a companion workspace for ordinary native plans.
        if self._reader.read(plan_path).auxiliary is None:
            if finalize_image is not None:
                raise NativePlanError("image finalization requires a companion declaration")
            return self._build_single(**options)
        with self._auxiliary_workspace(
            parent,
            output,
            retain=options["object_cache"] is not None or options["debug_info"],
            required=options["debug_info"],
        ) as work:
            with self._reader.generation(plan_path, generated) as plan:
                auxiliary = plan.auxiliary
                if auxiliary is None:
                    if finalize_image is not None:
                        raise NativePlanError("image finalization requires a companion declaration")
                    return self._build_single(**options, _validated_plan=plan)
                if options["signing"] is not None:
                    raise NativePlanError("Darwin signing cannot sign a Windows companion")
                inputs = {
                    plan_path,
                    generated,
                    auxiliary.path,
                    *plan.emitted_paths,
                    *(path for _, path in plan.provider_headers),
                    *(unit.path for unit in plan.units),
                    *RuntimeObjects.sources(RuntimeObjects.rows()),
                }
                self._validate_destination(output, inputs, "native output")
                self._validate_destination(companion, (*inputs, output), "companion output")
                if options["report_path"] is not None:
                    self._validate_destination(
                        options["report_path"].absolute(), (*inputs, output, companion), "native report"
                    )
                leaf_directory = work / "leaf"
                consumer_directory = work / "consumer"
                for directory in (leaf_directory, consumer_directory):
                    directory.mkdir(mode=0o700, exist_ok=True)
                    ArtifactStorage().require_real_directory(directory, "supervisor build directory")
                leaf_c = leaf_directory / "supervisor.c"
                leaf_plan_path = leaf_directory / "supervisor.json"
                command = [
                    *frontend,
                    str(auxiliary.path),
                    "--strict-imports",
                    "--target",
                    plan.label,
                    "-o",
                    str(leaf_c),
                    "--emit-link-plan",
                    str(leaf_plan_path),
                ]
                completed = self._runner(command, capture_output=True, text=True, check=False, shell=False, timeout=900)
                if completed.returncode:
                    raise NativePlanError(f"supervisor frontend failed: {completed.stderr.strip()}")
                auxiliary.validate_source()
                leaf_output = leaf_directory / companion.name
                leaf_options = {
                    **options,
                    "plan_path": leaf_plan_path,
                    "generated_c": leaf_c,
                    "output": leaf_output,
                    "report_path": None,
                    "signing": None,
                }
                with self._reader.generation(leaf_plan_path, leaf_c) as leaf_plan:
                    # Header-free programs have no observed sysroot identity.
                    # Compare observations only when both frontends made one;
                    # each build still verifies its recorded identity against
                    # the selected toolchain before compiling any unit.
                    different_sysroots = (
                        leaf_plan.sysroot_identity
                        and plan.sysroot_identity
                        and leaf_plan.sysroot_identity != plan.sysroot_identity
                    )
                    if leaf_plan.row != plan.row or different_sysroots:
                        raise NativePlanError("supervisor frontend changed the consumer ABI or sysroot")
                    if leaf_plan.auxiliary is not None:
                        raise NativePlanError("recursive auxiliary executable declaration")
                    retained = RuntimeObjects.selected(
                        [path.read_text(encoding="utf-8") for path in (leaf_c, *leaf_plan.emitted_paths)]
                    )
                    if any(row.source == "windows_daemon_image.c" for row in retained):
                        raise NativePlanError("supervisor leaf must not retain the consumer image runtime")
                    if plan.row.environment == "gnu":
                        unit = NativeGeneratedUnit(
                            "BtrcSupervisorLoadConfig", "c", "c11", "manual", SupervisorImage.load_configuration()
                        )
                        if any(existing.name == unit.name for existing in leaf_plan.generated_units):
                            raise NativePlanError("supervisor load-configuration unit name is reserved")
                        leaf_plan = replace(leaf_plan, generated_units=(*leaf_plan.generated_units, unit))
                        leaf_options["link_flags"] = (*options["link_flags"], "-static")
                    else:
                        leaf_options["compile_flags"] = (*options["compile_flags"], "-fms-runtime-lib=static")
                        leaf_options["link_flags"] = (
                            *options["link_flags"],
                            "-fms-runtime-lib=static",
                            "-Wl,/dependentloadflag:0x800",
                        )
                    leaf_report = self._build_single(**leaf_options, _validated_plan=leaf_plan)
                if finalize_image is not None:
                    finalize_image(leaf_output)
                image = SupervisorImage(leaf_output, plan.architecture)
                image_evidence = image.qualify()
                unit = NativeGeneratedUnit(
                    "BtrcWindowsDaemonMetadata",
                    "c",
                    "c11",
                    "manual",
                    image.metadata(plan.label, companion.name, auxiliary.protocol),
                )
                if any(existing.name == unit.name for existing in plan.generated_units):
                    raise NativePlanError("consumer metadata unit name is reserved")
                consumer_plan = replace(
                    plan,
                    auxiliary=None,
                    generated_units=(*plan.generated_units, unit),
                    include_directories=(
                        *plan.include_directories,
                        RuntimeObjects.DIRECTORY,
                        RuntimeObjects.WIN32_DIRECTORY,
                    ),
                )
                staged_consumer = consumer_directory / output.name
                report = self._build_single(
                    **{**options, "output": staged_consumer, "report_path": None}, _validated_plan=consumer_plan
                )
                if finalize_image is not None:
                    finalize_image(staged_consumer)
                consumer_image = SupervisorImage(staged_consumer, plan.architecture)
                consumer_digest = hashlib.sha256(consumer_image.data).hexdigest()
                auxiliary.validate_source()
            # Compiler-generation leases are released before the publisher
            # takes directory locks; inputs and outputs often share a parent.
            self._validate_destination(output, inputs, "native output")
            self._validate_destination(companion, (*inputs, output), "companion output")
            name = "native-pair-" + hashlib.sha256(os.fsencode(output.name)).hexdigest()[:24]
            ArtifactPublisher().publish(
                name,
                (PublishedArtifact(leaf_output, companion), PublishedArtifact(staged_consumer, output)),
                policy=_SupervisorPublication(
                    self,
                    auxiliary,
                    (image_evidence["sha256"], consumer_digest),
                    tuple(inputs),
                    (companion, output),
                    options["report_path"].absolute() if options["report_path"] is not None else None,
                ),
            )
            report.auxiliary = {
                **image_evidence,
                "path": str(companion),
                "abi": plan.label,
                "protocol": auxiliary.protocol,
                "frontend": list(frontend),
                "build": leaf_report.as_dict(),
            }
            report.wall_s = time.perf_counter() - started
            report.executable_bytes = output.stat().st_size
            if options["report_path"] is not None:
                report.write(options["report_path"])
            return report

    def _build_single(
        self,
        *,
        plan_path: Path,
        generated_c: Path,
        output: Path,
        cc: str | Sequence[str] | None = None,
        cxx: str | Sequence[str] | None = None,
        pkg_config: str = "pkg-config",
        optimization: int = 2,
        jobs: int | None = None,
        debug_info: bool = False,
        object_cache: Path | None = None,
        report_path: Path | None = None,
        signing: DarwinSigning | None = None,
        compile_flags: Sequence[str] = (),
        link_flags: Sequence[str] = (),
        package_archives: Sequence[tuple[Path, Path]] = (),
        hot_units: HotUnits | None = None,
        output_kind: str = "executable",
        install_name: str | None = None,
        ar: str = "ar",
        _validated_plan: NativeBuildPlan | None = None,
    ) -> NativeBuildReport:
        # Caller flags retain corpus sanitizer and optimization settings. They
        # are part of the actual commands and therefore their cache receipts.
        if isinstance(compile_flags, str) or isinstance(link_flags, str):
            raise NativePlanError("native build flags must be argument sequences")
        compile_flags, link_flags = tuple(compile_flags), tuple(link_flags)
        for flag in (*compile_flags, *link_flags):
            PlanJson.text(flag, "native build flag")
        native_compile_flags = tuple(flag for flag in compile_flags if not flag.startswith("-std="))
        started = time.perf_counter()
        if type(optimization) is not int or optimization not in range(4):
            raise NativePlanError("optimization must be an integer from 0 through 3")
        if jobs is None:
            jobs = os.cpu_count() or 1
        if type(jobs) is not int or jobs < 1:
            raise NativePlanError("jobs must be a positive integer")
        plan_path = plan_path.parent.resolve(strict=True) / plan_path.name
        generated_c = generated_c.parent.resolve(strict=True) / generated_c.name
        lease = (
            self._reader.generation(plan_path, generated_c)
            if _validated_plan is None
            else contextlib.nullcontext(_validated_plan)
        )
        with lease as plan:
            if plan.auxiliary is not None:
                raise NativePlanError("auxiliary executable build requires the consumer frontend command")
            if signing is not None and (sys.platform != "darwin" or plan.operating_system != "macos"):
                raise NativePlanError("codesign requires a Darwin host and macOS target")
            signer = _DarwinSigner(signing, self._runner) if signing is not None else None
            (
                archive_include_dirs,
                archive_libraries,
                archive_defines,
                archive_package_defines,
                archive_pkg_config,
                archive_frameworks,
                archive_sys_libs,
                excluded_native_units,
                excluded_generated_units,
                excluded_runtime_sources,
                archive_runtime_objects,
            ) = self._resolve_package_archives(package_archives, plan.label)
            # Resource scripts become one object the builder writes itself. A
            # package archive's copy is never linked, since no symbol pulls it
            # from the archive, so the program always compiles its own.
            resource_scripts = [unit.path for unit in plan.units if unit.language == "rc"]
            active_native_units = tuple(
                unit
                for unit in plan.units
                if unit.language != "rc" and unit.path.resolve() not in excluded_native_units
            )
            active_generated_units = tuple(
                unit for unit in plan.generated_units if unit.name not in excluded_generated_units
            )
            report = NativeBuildReport(
                plan.label,
                optimization,
                debug_info,
                jobs,
                1 + plan.emitted_units,
                len(active_native_units),
                len(active_generated_units),
            )
            if hot_units is not None:
                report.hot_optimization = hot_units.level
            generated = self._reader.generated_input(str(generated_c.absolute()), "generated C input")
            emitted = self._reader.emitted_sources(plan)
            if emitted:

                def _file_id(path: Path) -> tuple[int, int]:
                    st = path.stat()
                    return (st.st_dev, st.st_ino)

                protected_ids = {_file_id(generated), *(_file_id(native.path) for native in plan.units)}
                protected_ids.update(_file_id(path) for _, path in plan.provider_headers)
                for unit in emitted:
                    if _file_id(unit) in protected_ids:
                        raise NativePlanError(
                            "emitted translation units must differ from primary and native source inputs"
                        )
            if not output.is_absolute():
                output = output.absolute()
            parent = PlanPaths.real_directory(str(output.parent), "native output directory")
            units = _EmittedInputs.read(
                (generated, *emitted),
                jobs,
                hot=hot_units is not None,
                cacheable=os.name == "posix" and (object_cache is not None or plan.stdlib_archive is not None),
            )
            runtime_objects = units.runtime
            gpu_include_dirs = units.gpu_includes
            compile_runtime_objects = tuple(
                row for row in runtime_objects if row.source not in excluded_runtime_sources
            )
            runtime_sources = RuntimeObjects.sources(compile_runtime_objects)
            all_runtime_objects = tuple(dict.fromkeys((*runtime_objects, *archive_runtime_objects)))
            inputs = {
                plan_path.absolute(),
                generated,
                *emitted,
                *(path for _, path in plan.provider_headers),
                *(unit.path for unit in plan.units),
                *runtime_sources,
                *archive_libraries,
            }
            self._validate_destination(output, inputs, "native output")
            if report_path is not None:
                report_path = report_path.absolute()
                PlanPaths.real_directory(str(report_path.parent), "native report directory")
                self._validate_destination(report_path, (*inputs, output), "native report")
            # The host row keeps cc/c++ and today's flags; any other row takes
            # its driver from the row, or the build is refused.
            toolchain = TargetToolchain(plan.row, cc=cc, cxx=cxx, runner=self._discovery)
            toolchain.verify_identity(plan.sysroot_identity)
            report.deployment_target = toolchain.deployment_target()
            warning = toolchain.deployment_warning()
            if warning is not None:
                report.warnings.append(warning)
            tools = toolchain.drivers
            has_objc = any(
                unit.language in {"objective-c", "objective-c++"}
                for unit in (*active_native_units, *active_generated_units)
            )
            has_frameworks = bool(plan.frameworks or archive_frameworks)
            generated_cc = toolchain.driver_for("c", frameworks=has_frameworks)
            link_driver = (
                toolchain.driver_for("objective-c++" if plan.linker_language == "c++" else "objective-c")
                if (has_objc or has_frameworks)
                else tools["cxx" if plan.linker_language == "c++" else "cc"]
            )
            apple = plan.operating_system in APPLE_OPERATING_SYSTEMS
            sections = ModularSections.for_output(plan, output_kind)
            pic_flags = (
                ("-fPIC",) if output_kind == "shared" and plan.operating_system not in {"windows", "web"} else ()
            )
            # The link receipt's toolchain queries do not depend on the objects:
            # answer them beside preprocessing. Injected runners keep their
            # exact call sequences. The thread stays off the builder, which
            # compile workers receive by pickling.
            prefetch = None
            if (
                output_kind != "static"
                and object_cache is not None
                and sys.platform == "darwin"
                and apple
                and self._runner is subprocess.run
            ):
                driver = link_driver[0]
                prefetch = threading.Thread(
                    target=_DarwinLinkReceipt.prefetch, args=(self._runner, driver), daemon=True
                )
                prefetch.start()
            package_compile, package_link = self._pkg_config(plan, pkg_config)
            extra_pkg_names = tuple(name for name in archive_pkg_config if name not in plan.pkg_config)
            if extra_pkg_names:
                extra_compile, extra_link = self._pkg_config(replace(plan, pkg_config=extra_pkg_names), pkg_config)
                package_compile = [*package_compile, *extra_compile]
                if any(lib.suffix == ".a" for lib in archive_libraries):
                    package_link = [*package_link, *extra_link]
            extra_includes = list(archive_include_dirs)
            stdlib_c_source: Path | None = None
            sdk_root: Path | None = None
            if plan.stdlib_archive is not None:
                if plan.stdlib_archive not in extra_includes:
                    extra_includes.insert(0, plan.stdlib_archive)
                stdlib_static_lib = plan.stdlib_archive / "btrc_stdlib.a"
                if stdlib_static_lib.is_file():
                    archive_libraries = [*archive_libraries, stdlib_static_lib]
                elif (plan.stdlib_archive / "btrc_stdlib.c").is_file():
                    stdlib_c_source = plan.stdlib_archive / "btrc_stdlib.c"
                stdlib_objects_dir = plan.stdlib_archive / "objects"
                if stdlib_objects_dir.is_dir():
                    sdk_root = stdlib_objects_dir / "native-v2"
            if output_kind in {"static", "shared"}:
                generated_dir = generated.parent.resolve()
                if generated_dir not in extra_includes:
                    extra_includes.insert(0, generated_dir)
            all_includes = list(dict.fromkeys((*extra_includes, *plan.include_directories, *gpu_include_dirs)))
            includes = [f"-I{path}" for path in all_includes]

            def _format_defines(pairs: Sequence[tuple[str, str]]) -> list[str]:
                return [f"-D{name}={value}" if value else f"-D{name}" for name, value in dict.fromkeys(pairs)]

            all_defines = list(dict.fromkeys((*plan.defines, *archive_defines)))
            defines = _format_defines(all_defines)
            all_package_defines = list(dict.fromkeys((*plan.package_defines, *archive_package_defines)))

            def _defines_for_package(package: str) -> list[str]:
                # Scope each package's [[native.defines]] to its own native C/C++/ObjC
                # units so consumer feature-test macros (e.g. _POSIX_C_SOURCE) never leak
                # onto stdlib or dependency C sources (btr-apps/btrc#296).
                if not all_package_defines:
                    return defines
                return _format_defines(
                    [(name, value) for owner, name, value in all_package_defines if owner == package]
                )

            def _stdlib_defines() -> list[str]:
                if not all_package_defines:
                    return defines
                return _format_defines(
                    [(name, value) for owner, name, value in all_package_defines if owner.startswith("btrc_stdlib")]
                )

            strict = ["-pedantic-errors", "-Wall", "-Wextra", "-Werror"]
            if plan.operating_system == "web":
                # Emscripten's EM_JS expands to whole declarations and its documented
                # form ends with a semicolon, which is then an empty declaration.
                strict.append("-Wno-extra-semi")
                # An EM_JS body is one string literal, and Web/WebDomViews.c has
                # bodies longer than the 4095 characters C99 promises.
                strict.append("-Wno-overlength-strings")
            if debug_info:
                strict.append("-g")
            # Objects are keyed by the row's label and, when the plan read
            # native headers, the sysroot identity they were read through.
            cache_target = f"{plan.label}+{plan.sysroot_identity}" if plan.sysroot_identity else plan.label
            cache_drivers = tuple(
                dict.fromkeys(
                    (
                        *(tuple(driver) for driver in tools.values()),
                        tuple(generated_cc),
                        *(
                            tuple(toolchain.driver_for(unit.language, frameworks=has_frameworks))
                            for unit in (*active_native_units, *active_generated_units)
                        ),
                        tuple(link_driver),
                        *(tuple(toolchain.driver_for(module.language)) for module in plan.toolkits),
                    )
                )
            )
            # A seed build uses the same observed inputs, dependency records
            # and object manifests as a normal build. Keep these separate from
            # older archives whose keys omitted relative and transitive headers.
            sdk = None
            populate = os.environ.get("BTRC_POPULATE_STDLIB_OBJECTS") == "1"
            if sdk_root is not None and (populate or (sdk_root / "direct-v1").is_dir()):
                sdk = _ObjectCache(
                    sdk_root,
                    self._runner,
                    target=cache_target,
                    drivers=cache_drivers,
                    read_only=not populate,
                    inputs=units.digests,
                )
            cache = sdk if populate else None
            if cache is None and object_cache is not None:
                cache = _ObjectCache(
                    object_cache, self._runner, target=cache_target, drivers=cache_drivers, inputs=units.digests
                )
            with tempfile.TemporaryDirectory(prefix=".btrc-native-", dir=parent) as temporary_text:
                temporary = Path(temporary_text)
                retain_adapters = False
                with contextlib.suppress(OSError):
                    retain_adapters = cache is not None and cache.directory.is_dir()
                generations = RetainedGenerations(parent, output)
                active_plan = (
                    replace(plan, generated_units=active_generated_units)
                    if len(active_generated_units) != len(plan.generated_units)
                    else plan
                )
                # A generated adapter's path is part of the compiler invocation.
                # Give a relocatable adapter one real, stable path across apps.
                # Debug builds retain their sources alongside the final image.
                shared_sources = None
                if retain_adapters and not debug_info and cache is not sdk:
                    shared_sources = self._shared_adapter_sources(active_plan, (*package_compile, *native_compile_flags))
                if shared_sources and len(shared_sources) == len(active_generated_units) + len(plan.generated_headers):
                    adapter_sources, report.adapter_source_status = shared_sources, "shared"
                else:
                    adapter_sources, report.adapter_source_status = self._generated_sources(
                        active_plan,
                        temporary,
                        parent,
                        retain=retain_adapters or debug_info,
                        required=debug_info,
                        generations=generations,
                    )
                    if shared_sources:
                        # Keep the complete local tree for relative consumers.
                        adapter_sources.update(shared_sources)
                if plan.generated_headers:
                    scoped = tuple((h.package, adapter_sources[h.filename]) for h in plan.generated_headers)
                    plan = replace(plan, provider_headers=(*plan.provider_headers, *scoped))
                if report_path is not None and any(
                    report_path.resolve().is_relative_to(path.parent.resolve()) for path in adapter_sources.values()
                ):
                    raise NativePlanError("native report must be outside generated adapter directories")
                objects: list[Path] = []
                commands: list[tuple[list[str], Path, Path]] = []

                def _level(hot: bool) -> int:
                    """A unit's optimization level: the hot level for a hot unit."""
                    if hot and hot_units is not None:
                        report.hot_units += 1
                        return hot_units.level
                    return optimization

                for index, source in enumerate((generated, *emitted)):
                    generated_object = temporary / ("generated.o" if index == 0 else f"generated-{index}.o")
                    generated_level = _level(
                        hot_units is not None and hot_units.unit_is_hot(units.sources[source])
                    )
                    commands.append(
                        (
                            [
                                *generated_cc,
                                "-x",
                                "c",
                                "-std=c11",
                                *toolchain.arguments,
                                *toolchain.generated_arguments,
                                *pic_flags,
                                *strict,
                                *includes,
                                *defines,
                                *package_compile,
                                *sections.compile_flags,
                                *TargetToolchain.optimization_flags(generated_level),
                                *compile_flags,
                                "-c",
                                str(source),
                                "-o",
                                str(generated_object),
                            ],
                            Path(source),
                            generated_object,
                        )
                    )
                    objects.append(generated_object)
                # Runtime objects the emitted units retain compile as their
                # own units, without the generated-unit overlay.
                for index, source in enumerate(runtime_sources):
                    runtime_object = temporary / f"runtime-{index}.o"
                    runtime_level = _level(hot_units is not None and hot_units.library_is_hot)
                    commands.append(
                        (
                            [
                                *tools["cc"],
                                "-x",
                                "c",
                                "-std=c11",
                                *toolchain.arguments,
                                *pic_flags,
                                *strict,
                                *TargetToolchain.optimization_flags(runtime_level),
                                *compile_flags,
                                "-c",
                                str(source),
                                "-o",
                                str(runtime_object),
                            ],
                            source,
                            runtime_object,
                        )
                    )
                    objects.append(runtime_object)
                sqlite_compile_flags, sqlite_link_flags = TargetToolchain.darwin_sqlite_flags(
                    plan.operating_system,
                    tuple(dict.fromkeys((*plan.libraries, *archive_sys_libs))),
                    toolchain.driver_for("c")[0],
                )
                for index, unit in enumerate((*active_native_units, *active_generated_units)):
                    object_path = temporary / f"native-{index}.o"
                    policy = []
                    if isinstance(unit, NativeGeneratedUnit):
                        source_path = adapter_sources[unit.name]
                        unit_defines = defines
                        if unit.memory_management == "arc":
                            policy = [
                                "-fobjc-arc",
                                "-fobjc-exceptions",
                                "-fobjc-arc-exceptions",
                                "-Werror=overriding-method-mismatch",
                            ]
                        elif unit.memory_management == "raii":
                            policy = ["-fexceptions"]
                    else:
                        source_path = unit.path
                        policy = plan.provider_includes(unit.package)
                        unit_defines = _defines_for_package(unit.package)
                    native_level = _level(
                        hot_units is not None
                        and not isinstance(unit, NativeGeneratedUnit)
                        and hot_units.native_is_hot(unit.path)
                    )
                    unit_extra_compile = (
                        sqlite_compile_flags
                        if not isinstance(unit, NativeGeneratedUnit) and unit.package == "btrc_stdlib_data_sqlite"
                        else []
                    )
                    commands.append(
                        (
                            [
                                *toolchain.driver_for(unit.language, frameworks=has_frameworks),
                                *SOURCE_LANGUAGE_ARGUMENTS[unit.language],
                                f"-std={unit.standard}",
                                *toolchain.arguments,
                                *pic_flags,
                                *strict,
                                *policy,
                                *includes,
                                *unit_defines,
                                *package_compile,
                                *unit_extra_compile,
                                *TargetToolchain.optimization_flags(native_level),
                                *native_compile_flags,
                                "-c",
                                str(source_path),
                                "-o",
                                str(object_path),
                            ],
                            Path(source_path),
                            object_path,
                        )
                    )
                    objects.append(object_path)
                if resource_scripts and output_kind != "static":
                    resource_object = temporary / "resources.o"
                    try:
                        WindowsResources.compile(resource_scripts, plan.row.architecture, resource_object)
                    except ResourceScriptError as error:
                        raise NativePlanError(str(error)) from error
                    objects.append(resource_object)
                if stdlib_c_source is not None:
                    stdlib_object = temporary / "btrc_stdlib.o"
                    stdlib_level = _level(hot_units is not None and hot_units.library_is_hot)
                    commands.append(
                        (
                            [
                                *generated_cc,
                                "-x",
                                "c",
                                "-std=c11",
                                *toolchain.arguments,
                                *toolchain.generated_arguments,
                                *pic_flags,
                                *strict,
                                *includes,
                                *_stdlib_defines(),
                                *package_compile,
                                *sections.compile_flags,
                                *TargetToolchain.optimization_flags(stdlib_level),
                                *compile_flags,
                                "-c",
                                str(stdlib_c_source),
                                "-o",
                                str(stdlib_object),
                            ],
                            stdlib_c_source,
                            stdlib_object,
                        )
                    )
                    objects.append(stdlib_object)
                # Installed seeds get first refusal. A package provider can
                # serve multiple workspaces from its unchanged absolute path.
                # Workspace-generated C and private adapters keep local keys.
                if cache is not None and cache is not sdk:
                    sdk_sources = {*runtime_sources, *(unit.path for unit in active_native_units)}
                    if stdlib_c_source is not None:
                        sdk_sources.add(stdlib_c_source)
                    if shared_sources:
                        sdk_sources.update(shared_sources.values())
                    shared_abi = {
                        shared_sources[h.filename].parent
                        for h in plan.generated_headers
                        if shared_sources and h.filename in shared_sources
                    }
                    cache.share_sdk(commands, sdk_sources, shared_abi)
                unit_results: list[NativeCompileResult | None] = [None] * len(commands)
                if sdk is not None and sdk is not cache:
                    unit_results = sdk.restore_prebuilt(commands, jobs)
                active_indices = [i for i, unit in enumerate(unit_results) if unit is None]
                active_commands = [commands[idx] for idx in active_indices]
                # Shared receipt validation precedes the bounded compile pool.
                # Only each job's own manifest crosses a process boundary.
                prepared = [None] * len(active_commands)
                if cache is not None and active_commands:
                    preparation = time.perf_counter()
                    # Missing receipts are captured here too, in the same chunked
                    # sessions: a cold build otherwise started one driver
                    # expansion and one reader session per unit, twice.
                    prepared = cache.prepare(
                        [(command, source) for command, source, _ in active_commands], jobs, capture=True, direct=True
                    )
                    report.preprocessing_s = time.perf_counter() - preparation
                    report.preprocessing_provider = cache.preprocessing_provider
                # Put actual compiles ahead of restores. A direct probe has
                # checked object presence already. Only other keys need a stat.
                order, compiling = self._compile_order(active_commands, prepared, cache)
                pending = [
                    (active_commands[pos][0], active_commands[pos][1])
                    for pos in sorted(order[:compiling])
                    if active_indices[pos] < report.emitted_units
                ]
                # A precompiled header serves only units compiled at its own
                # level, so units compiled at different levels share none.
                by_level: dict[str, list[tuple[list[str], Path]]] = {}
                for command, source in pending:
                    levels = [argument for argument in command if re.fullmatch(r"-O[0-9gsz]?", argument)]
                    level = levels[-1] if levels else ""
                    by_level.setdefault(level, []).append((command, source))
                preludes: dict[Path, list[str]] = {}
                statuses: list[str] = []
                for level, level_pending in sorted(by_level.items()):
                    directory = temporary
                    if len(by_level) > 1:
                        directory = temporary / f"prelude{level}"
                        directory.mkdir()
                    accelerator = _PreludeAccelerator(
                        self._runner,
                        directory,
                        stdlib_store=sdk,
                        local_store=cache if cache is not sdk else None,
                        seed_prelude=self._seed_prelude,
                    )
                    preludes.update(accelerator.arguments(level_pending, jobs, precomputed_prologues=units.prologues))
                    if cache is not None:
                        cache.prelude_sources.update(accelerator.prelude_sources)
                    statuses.append(accelerator.status if len(by_level) == 1 else f"{level}:{accelerator.status}")
                    report.prelude_s += accelerator.seconds
                if statuses:
                    report.prelude_status = ",".join(statuses)
                compiled = self._compile_units(active_commands, prepared, preludes, cache, order, jobs)
                for index, result in zip(active_indices, compiled, strict=True):
                    unit_results[index] = result
                report.units.extend(res for res in unit_results if res is not None)
                # A corrupt object can fail restoration after a valid probe.
                report.direct_hits = sum(unit.preprocessing_status == "direct-hit" for unit in report.units)
                from concurrent.futures import ThreadPoolExecutor

                retain_debug = debug_info and apple and output_kind != "static"
                # Snapshot worker digests before deferred publishers can update them.
                known = {}
                if retain_debug:
                    known = {u.object_path: u.object_digest for u in report.units if u.object_digest and u.object_path}
                # The deferred units' second validation is a reader session of
                # its own and the debug inventory only reads finished objects:
                # neither waits for the other.
                with ThreadPoolExecutor(max_workers=2) as deferral:
                    deferred = (
                        deferral.submit(
                            self._publish_deferred,
                            cache,
                            commands,
                            report,
                            jobs,
                        )
                        if cache is not None and active_commands
                        else None
                    )
                    if retain_debug:
                        objects, report.debug_object_status = generations.debug_objects(
                            objects, temporary, known, jobs, _DarwinLinkReceipt.file_identity
                        )
                    staged = temporary / output.name
                    if output_kind == "static":
                        report.link_command = [ar, "rcs", str(staged), *(str(path) for path in objects)]
                    else:
                        runtime_libraries = toolchain.runtime_libraries()
                        # Group packages may each declare the same framework; link it once.
                        framework_flags = [
                            part
                            for name in dict.fromkeys((*plan.frameworks, *archive_frameworks))
                            for part in ("-framework", name)
                        ]
                        # So may system libraries (ole32 for Library.COM): each links once, after the objects.
                        library_flags = [f"-l{name}" for name in dict.fromkeys((*plan.libraries, *archive_sys_libs))]
                        library_flags += [
                            flag
                            for flag in RuntimeObjects.library_flags(all_runtime_objects, plan.operating_system)
                            if flag not in library_flags
                        ]
                        gpu_linked = bool(gpu_include_dirs) or any(
                            unit.package == "btrc_stdlib_gpu" for unit in plan.units
                        )
                        # A unit that waits on the browser (EM_ASYNC_JS) needs
                        # Asyncify, whichever package it belongs to.
                        asyncify_linked = (
                            plan.operating_system == "web"
                            and output_kind != "shared"
                            and any(
                                unit.path.name == "WebDom.c"
                                or unit.package == "btrc_stdlib_ui_native"
                                or TargetToolchain.waits_on_browser(unit.path)
                                for unit in plan.units
                            )
                        )
                        # A side module is instrumented by the main module's link, not its own.
                        target_link_flags = toolchain.link_arguments(
                            gpu_linked=gpu_linked and output_kind != "shared", asyncify=asyncify_linked
                        )
                        shared_flags: list[str] = []
                        if output_kind == "shared":
                            if apple:
                                shared_flags = ["-dynamiclib", "-install_name", install_name or f"@rpath/{output.name}"]
                            elif plan.operating_system == "windows":
                                shared_flags = ["-shared"]
                            elif plan.operating_system == "web":
                                shared_flags = ["-sSIDE_MODULE=1"]
                            else:
                                shared_flags = ["-shared", f"-Wl,-soname,{install_name or output.name}"]
                            shared_flags += SharedExports.link_flags(plan, apple, temporary)
                        report.link_command = [
                            *link_driver,
                            *toolchain.arguments,
                            *target_link_flags,
                            *shared_flags,
                            *sections.link_flags,
                            *(str(path) for path in objects),
                            *(str(lib) for lib in archive_libraries),
                            *package_link,
                            *framework_flags,
                            *sqlite_link_flags,
                            *library_flags,
                            *runtime_libraries,
                            *link_flags,
                            "-o",
                            str(staged),
                        ]
                    # The link receipt's driver expansion of this exact command
                    # also runs while the deferred units are validated.
                    if prefetch is not None:
                        deferral.submit(_DarwinLinkReceipt.expand, self._runner, report.link_command.copy())
                    if deferred is not None:
                        deferred.result()
                if cache is not None and active_commands:
                    # Units this build preprocessed get direct records, so the
                    # next build can name their objects without preprocessing.
                    remembering = time.perf_counter()
                    report.direct_records = cache.remember(report.units, jobs)
                    report.direct_s = time.perf_counter() - remembering
                report.preprocessing_units = sum(
                    unit.preprocessing_status.startswith("receipt-") for unit in report.units
                )
                report.preprocessing_hits = sum(unit.preprocessing_status == "receipt-hit" for unit in report.units)
                if output_kind == "static":
                    self._archive_static(report, staged, output)
                else:
                    self._link(report, objects, staged, output, cache, prefetch, signer, apple, plan.sysroot_identity)
                if output_kind == "executable":
                    self._build_toolkits(
                        plan,
                        report,
                        temporary,
                        output.parent,
                        toolchain,
                        [
                            *strict,
                            *includes,
                            *TargetToolchain.optimization_flags(optimization),
                            *native_compile_flags,
                        ],
                        link_flags,
                        pkg_config,
                        cache,
                        jobs,
                        defines_for_package=_defines_for_package,
                    )
            if cache is not None and cache is not sdk:
                cache.prune()
            report.wall_s = time.perf_counter() - started
            report.executable_bytes = output.stat().st_size
            if report_path is not None:
                report.write(report_path)
            return report

    def _build_toolkits(
        self,
        plan: NativeBuildPlan,
        report: NativeBuildReport,
        temporary: Path,
        directory: Path,
        toolchain: TargetToolchain,
        compile_flags: Sequence[str],
        link_flags: Sequence[str],
        pkg_config: str,
        cache: _ObjectCache | None = None,
        jobs: int = 1,
        defines_for_package: Callable[[str], list[str]] | None = None,
    ) -> None:
        """Builds each toolkit module the plan names beside the executable, where
        the shim's dispatcher looks first after BTRC_UI_TOOLKIT_PATH. A module
        whose pkg-config packages this host lacks is not built, and the report
        says so: the program then runs on the toolkits it has. Every module's
        sources compile together, `jobs` at a time, through the program's
        object cache: keyed like the program's own units on the preprocessed
        source, the command and the compiler, so only the modules' links run
        again when nothing they read has changed."""
        tool = shutil.which(pkg_config) if any(module.pkg_config for module in plan.toolkits) else None
        pic = ["-fPIC"] if plan.operating_system != "windows" else []
        modules: list[tuple[NativeToolkitModule, list[str], list[str]]] = []
        work: list[tuple[list[str], Path, Path]] = []
        for module in plan.toolkits:
            libs: list[str] = []
            cflags: list[str] = []
            if module.pkg_config:
                found = tool is not None and (
                    self._runner(
                        [tool, "--exists", *module.pkg_config], capture_output=True, text=True, check=False, shell=False
                    ).returncode
                    == 0
                )
                if not found:
                    report.warnings.append(
                        f"toolkit {module.name} not built: pkg-config cannot find {', '.join(module.pkg_config)}"
                    )
                    continue
                assert tool is not None
                cflags = self._pkg_config_arguments(tool, "--cflags", module.pkg_config)
                libs = self._pkg_config_arguments(tool, "--libs", module.pkg_config)
            driver = toolchain.driver_for(module.language)
            module_defines = defines_for_package(module.package) if defines_for_package is not None else []
            objects = []
            for index, source in enumerate(module.sources):
                object_path = temporary / f"toolkit-{module.name}-{index}.o"
                command = [
                    *driver,
                    *SOURCE_LANGUAGE_ARGUMENTS[module.language],
                    f"-std={module.standard}",
                    *toolchain.arguments,
                    *pic,
                    *plan.provider_includes(module.package),
                    *compile_flags,
                    *module_defines,
                    *cflags,
                    "-c",
                    str(source),
                    "-o",
                    str(object_path),
                ]
                work.append((command, source, object_path))
                objects.append(str(object_path))
            modules.append((module, objects, libs))

        def compile_one(job: tuple[list[str], Path, Path]) -> NativeCompileResult | None:
            command, source, object_path = job
            if cache is None:
                self._run(command)
                return None
            return self._compile(cache, command, source, object_path)

        if jobs > 1 and len(work) > 1:
            from concurrent.futures import ThreadPoolExecutor

            with ThreadPoolExecutor(max_workers=min(jobs, len(work))) as pool:
                results = list(pool.map(compile_one, work))
        else:
            results = [compile_one(job) for job in work]
        report.toolkit_units.extend(result for result in results if result is not None)
        for module, objects, libs in modules:
            filename = module.filename(plan.operating_system)
            staged = temporary / filename
            self._run(
                [
                    *toolchain.driver_for(module.language),
                    *toolchain.arguments,
                    "-shared",
                    *objects,
                    *libs,
                    *(f"-l{name}" for name in module.libraries),
                    *link_flags,
                    "-o",
                    str(staged),
                ]
            )
            publication = ArtifactPublisher()
            with publication.lock(directory, "native-toolkit-" + module.name):
                os.replace(staged, directory / filename)
            report.toolkits.append(filename)

    def _archive_static(self, report: NativeBuildReport, staged: Path, output: Path) -> None:
        publication = ArtifactPublisher()
        with publication.lock(output.parent, "native-link"):
            staged.unlink(missing_ok=True)
            started = time.perf_counter()
            self._run(report.link_command)
            report.links += 1
            report.link_s += time.perf_counter() - started
            os.replace(staged, output)

    def _link(
        self,
        report: NativeBuildReport,
        objects: list[Path],
        staged: Path,
        output: Path,
        cache: _ObjectCache | None,
        prefetch: threading.Thread | None = None,
        signer: _DarwinSigner | None = None,
        apple: bool = False,
        sysroot_identity: str = "",
    ) -> None:
        publication = ArtifactPublisher()
        # A parent lock also serializes differently spelled aliases of the
        # same destination on case-insensitive filesystems.
        with publication.lock(output.parent, "native-link"):
            started = time.perf_counter()
            receipt = None
            context = None
            if prefetch is not None:
                prefetch.join()
            if cache is not None and not (sys.platform == "darwin" and apple):
                # Only ld64's -dependency_info proves a retained executable, for
                # a macos or ios row; every other host and row relinks.
                report.link_cache_status = "host-unsupported"
            elif cache is not None:
                receipt = _DarwinLinkReceipt(
                    cache.directory,
                    self._runner,
                    report.link_command.copy(),
                    objects,
                    output,
                    {
                        "target": report.target,
                        **({"sysroot": sysroot_identity} if sysroot_identity else {}),
                        "optimization": report.optimization,
                        "debug": report.debug_info,
                        "unit_keys": [
                            unit.cache_key
                            if unit.cache_status == "hit" or unit.publication_status == "stored"
                            else None
                            for unit in report.units
                        ],
                        "sources": [unit.source for unit in report.units],
                        **({"signing": signer.context} if signer is not None else {}),
                    },
                )
                context = receipt.context()
                report.link_cache_status = "unsupported-input" if context is None else "miss"
                if context is not None and receipt.retained(context):
                    if signer is not None:
                        signer.validate_context()
                    report.link_cache_status = "hit"
                    report.link_validation_s = time.perf_counter() - started
                    return
            dependencies_path = staged.parent / "link.dependencies"
            # The previous receipt's inputs, snapshotted before this link: when
            # the link reports exactly those inputs and they are unchanged after
            # it, this one link was bracketed like a qualifying link.
            prior = None
            if context is not None:
                report.link_command.extend(["-Xlinker", "-dependency_info", "-Xlinker", str(dependencies_path)])
                with contextlib.suppress(OSError, ValueError, TypeError, KeyError, RecursionError):
                    previous = receipt.previous_dependencies()
                    if previous is not None:
                        prior = (previous, receipt.snapshot(previous))
            report.link_validation_s = time.perf_counter() - started
            link_started = time.perf_counter()
            self._run(report.link_command)
            report.links += 1
            report.link_s += time.perf_counter() - link_started
            qualified = False
            if context is not None:
                started = time.perf_counter()
                try:
                    dependencies = receipt.dependencies(dependencies_path)
                    before = receipt.snapshot(dependencies)
                    ready = receipt.context() == context
                except OSError, ValueError, TypeError, KeyError:
                    ready = False
                report.link_validation_s += time.perf_counter() - started
                if ready and prior is not None and prior[0] == dependencies and prior[1] == before:
                    qualified = True
                elif ready:
                    link_started = time.perf_counter()
                    self._run(report.link_command)
                    report.links += 1
                    report.link_s += time.perf_counter() - link_started
                    started = time.perf_counter()
                    with contextlib.suppress(OSError, ValueError, TypeError, KeyError):
                        qualified = (
                            receipt.dependencies(dependencies_path) == dependencies
                            and receipt.snapshot(dependencies) == before
                            and receipt.context() == context
                        )
                    report.link_validation_s += time.perf_counter() - started
            if signer is not None:
                signer.sign(staged)
            os.replace(staged, output)
            for sidecar_suffix in (".wasm", ".js"):
                if output.suffix != sidecar_suffix:
                    sidecar = staged.with_suffix(sidecar_suffix)
                    if sidecar.is_file():
                        os.replace(sidecar, output.with_suffix(sidecar_suffix))
            if qualified:
                report.link_cache_status = (
                    "stored" if receipt.store(context, dependencies, before) else "publication-failed"
                )
            elif context is not None:
                report.link_cache_status = "unverified-inputs"

    def _validate_destination(self, path: Path, inputs: Sequence[Path] | set[Path], subject: str) -> None:
        for candidate in (path, path.resolve()):
            if any(part.startswith(".btrc-debug-") for part in candidate.parts):
                raise NativePlanError(f"{subject} must be outside retained debug object directories: {path}")
            if (
                candidate.name == ".btrc-publications.lock"
                or candidate.name.startswith(RetainedGenerations.RECORD_PREFIX)
                or (candidate.name.startswith(".") and ".publish." in candidate.name)
            ):
                raise NativePlanError(f"{subject} must not replace publication control files: {path}")
        for existing in inputs:
            if path.resolve() == existing.resolve() or (
                path.exists() and existing.exists() and path.samefile(existing)
            ):
                raise NativePlanError(f"{subject} must differ from its output, plan and source inputs")

    @staticmethod
    def _portable_adapter(source: bytes) -> bool:
        """Reject uncertain searches and spellings that can observe the adapter directory."""
        if any(word in source for word in (b"\\\n", b"\\\r", b"??")):
            return False
        sensitive = (b"__FILE", b"__BASE_FILE", b"__builtin_FILE", b"source_location", b"##", b"%:%:")
        if any(word in source for word in sensitive):
            return False
        names = HeaderNames.read(source)
        if names is None:
            return False
        literals, computed = names
        return not computed and all(kind == "angle" or os.path.isabs(path) for kind, path in literals)

    def _shared_adapter_sources(
        self, plan: NativeBuildPlan, flags: Sequence[str]
    ) -> dict[str, Path] | None:
        """Publish adapters individually and ABI headers per consumer package.

        The source path must reflect every sibling visible through a package's
        -I directory, including new shadowing headers. An unrelated adapter or
        a different package must not change that path.
        """
        if not (plan.generated_units or plan.generated_headers) or not _ObjectCache._sdk_flags(flags):
            return None
        try:
            root = _ObjectCache.shared_directory("native-sources-v1")
            if root is None:
                return None
            root = root.resolve(strict=True)
            groups: dict[str, dict[str, bytes]] = {}
            filenames = {}
            for unit in plan.generated_units:
                filename = f"adapter-{unit.name}.source"
                filenames[unit.name] = filename
                groups[filename] = {filename: unit.source.encode("utf-8")}
            for header in plan.generated_headers:
                filenames[header.filename] = header.filename
                groups.setdefault(header.package, {})[header.filename] = header.source.encode("utf-8")
            paths = {}
            for contents in groups.values():
                if not all(self._portable_adapter(data) for data in contents.values()):
                    continue
                identity = {name: hashlib.sha256(data).hexdigest() for name, data in contents.items()}
                directory = root / hashlib.sha256(PlanJson.encoded(identity)).hexdigest()
                if not self._install_sources(directory, contents, root):
                    continue
                paths.update({name: directory / name for name in contents})
            return {key: paths[name] for key, name in filenames.items() if name in paths}
        except OSError, ValueError, RuntimeError:
            return None

    def _generated_sources(
        self,
        plan: NativeBuildPlan,
        temporary: Path,
        parent: Path,
        *,
        retain: bool,
        required: bool = False,
        generations: RetainedGenerations | None = None,
    ) -> tuple[dict[str, Path], str]:
        """Materialize one immutable adapter generation without rewriting paths.

        Both temporary and retained sources sit one directory below the native
        output parent, preserving relative quoted-include lookup. Stable real
        paths are still part of ordinary dependency validation and debug data.
        A generation is chosen and claimed for the output under the retention
        lock before anything compiles from it, so no build removes files
        another compiler may still be reading (RetainedGenerations).
        """
        if not plan.generated_units and not plan.generated_headers:
            return {}, "none"
        filenames = {
            unit.name: f"adapter-{len(plan.units) + index}.source" for index, unit in enumerate(plan.generated_units)
        }
        contents = {filenames[unit.name]: unit.source.encode("utf-8") for unit in plan.generated_units}
        for header in plan.generated_headers:
            filenames[header.filename] = header.filename
            contents[header.filename] = header.source.encode("utf-8")
        if retain:
            manifest = {
                "schema": 1,
                "units": [
                    {
                        "name": unit.name,
                        "file": filenames[unit.name],
                        "language": unit.language,
                        "standard": unit.standard,
                        "memory-management": unit.memory_management,
                        "sha256": hashlib.sha256(contents[filenames[unit.name]]).hexdigest(),
                    }
                    for unit in plan.generated_units
                ],
            }
            if plan.generated_headers:
                manifest["headers"] = [
                    {"file": h.filename, "sha256": hashlib.sha256(contents[h.filename]).hexdigest()}
                    for h in plan.generated_headers
                ]
            encoded = (json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
            destination = parent / f".btrc-adapters-v1-{hashlib.sha256(encoded).hexdigest()}"
            expected = {**contents, "manifest.json": encoded}
            with generations.lock() if generations is not None else contextlib.nullcontext():
                if self._install_sources(destination, expected, temporary):
                    if generations is not None:
                        generations.claim("adapters", destination)
                    return {name: destination / filename for name, filename in filenames.items()}, "retained"
                if required:
                    # Debug source is an output dependency even without an
                    # object cache. Never silently delete it on the fallback path.
                    staged = temporary / "private-sources"
                    staged.mkdir()
                    self._write_generated_sources(staged, expected)
                    destination = parent / f".btrc-adapters-private-{temporary.name}"
                    staged.rename(destination)
                    if generations is not None:
                        generations.claim("adapters", destination)
                    return {name: destination / filename for name, filename in filenames.items()}, "retained-private"
        # Never repair/remove a shared generation in place: another build may
        # have it open. A partial/corrupt/unwritable cache only forfeits reuse.
        self._write_generated_sources(temporary, contents)
        return {
            name: temporary / filename for name, filename in filenames.items()
        }, "fallback" if retain else "temporary"

    def _install_sources(self, destination: Path, contents: dict[str, bytes], staging: Path) -> bool:
        """Publish a complete directory or verify the concurrent winner. Never repair a live generation."""
        try:
            if not destination.exists():
                with tempfile.TemporaryDirectory(prefix=".publish-", dir=staging) as scratch:
                    staged = Path(scratch) / "sources"
                    staged.mkdir()
                    self._write_generated_sources(staged, contents)
                    staged.rename(destination)
        except OSError:
            pass
        return self._generated_sources_match(destination, contents)

    @staticmethod
    def _write_generated_sources(directory: Path, contents: dict[str, bytes]) -> None:
        for name, content in contents.items():
            path = directory / name
            if path.parent != directory:
                path.parent.mkdir(exist_ok=True)
            path.write_bytes(content)

    def _generated_sources_match(self, directory: Path, expected: dict[str, bytes]) -> bool:
        try:
            children: dict[Path, set[str]] = {directory: set()}
            for name in expected:
                path = directory / name
                children[directory].add(name.split("/", 1)[0])
                if path.parent != directory:
                    children.setdefault(path.parent, set()).add(path.name)
            for folder, names in children.items():
                PlanPaths.real_directory(str(folder), "generated adapter directory")
                with os.scandir(folder) as entries:
                    if {entry.name for entry in entries} != names:
                        return False
            for name, content in expected.items():
                path = PlanPaths.regular_file(str(directory / name), "generated adapter artifact")
                if PlanJson.read_regular(path) != content:
                    return False
        except OSError, NativePlanError:
            return False
        return True

    @staticmethod
    def _compile_order(
        commands: list[tuple[list[str], Path, Path]], probes: list[CacheProbe | None], cache: _ObjectCache | None
    ) -> tuple[list[int], int]:
        """Start the largest misses first. Preserve plan order among ties and restores."""
        misses = []
        restores = []
        for pos, ((command, source, _), probe) in enumerate(zip(commands, probes, strict=True)):
            if probe is not None and (
                probe.object_digest is not None or (cache is not None and cache.for_command(command).holds(probe.key))
            ):
                restores.append(pos)
                continue
            try:
                size = source.stat().st_size
            except OSError:
                size = 0
            misses.append((-size, pos))
        return [pos for _, pos in sorted(misses)] + restores, len(misses)

    def _compile_units(
        self,
        commands: Sequence[tuple[list[str], Path, Path]],
        prepared: Sequence[CacheProbe | None],
        preludes: Mapping[Path, list[str]],
        cache: _ObjectCache | None,
        order: Sequence[int],
        jobs: int,
    ) -> list[NativeCompileResult]:
        """Prioritize costly jobs, but select diagnostics and link inputs in plan order."""
        from concurrent.futures import BrokenExecutor, ThreadPoolExecutor

        def arguments(index: int):
            command, source, output = commands[index]
            return command, source, output, prepared[index], preludes.get(source, ())

        if jobs <= 1 or len(commands) <= 1:
            return [self._compile(cache, *arguments(index)) for index in range(len(commands))]

        # Spawn interpreters only if unresolved dependency checks can amortize
        # their startup. Do not copy parent locks or file caches per task.
        processes = (
            self._process_workers
            and cache is not None
            and sum(probe is None or probe.key is None for probe in prepared) > jobs
        )
        if processes:
            from concurrent.futures import ProcessPoolExecutor
            from multiprocessing import get_context

            pool = ProcessPoolExecutor(
                max_workers=jobs,
                mp_context=get_context("spawn"),
                initializer=_CompileWorker.start,
                initargs=(self, cache),
            )
        else:
            pool = ThreadPoolExecutor(max_workers=min(jobs, len(commands)))
        try:
            futures = {}
            for index in order:
                job = arguments(index)
                futures[index] = (
                    pool.submit(_CompileWorker.compile, job) if processes else pool.submit(self._compile, cache, *job)
                )
            return [futures[index].result() for index in range(len(commands))]
        except BrokenExecutor as error:
            raise NativePlanError("native compile worker exited unexpectedly") from error
        finally:
            pool.shutdown(wait=True, cancel_futures=True)

    def _compile(
        self,
        cache: _ObjectCache | None,
        command: list[str],
        source: Path,
        object_path: Path,
        prepared: CacheProbe | None = None,
        prelude: Sequence[str] = (),
    ) -> NativeCompileResult:
        """Run one compile, or copy the object the cache holds for the same source and command.

        `prelude` names a precompiled header of the unit's own prologue; it
        joins the compile only, never the cache key."""
        if cache is not None:
            cache = cache.for_command(command)
        if cache is not None and prepared is not None and prepared.reason == "unrecorded":
            observed = self._compile_observed(cache, command, source, object_path, prelude)
            if observed is not None:
                return observed
            prepared = None
        result = NativeCompileResult(str(source), command, str(object_path))
        batched = prepared is not None and prepared.key is not None
        if cache is not None:
            started = time.perf_counter()
            probe = prepared if batched else cache.probe(command, source)
            if probe.object_digest is not None:
                result.preprocessing_status = "direct-hit"
            elif probe.key is not None and probe.manifest is not None:
                cache._manifests[probe.key] = probe.manifest
                result.preprocessing_status = "receipt-hit" if probe.receipt_hit else "receipt-captured"
            else:
                result.preprocessing_status = "ordinary"
            result.cache_key = probe.key
            result.dependency_scan_s = probe.scan_s
            result.cache_status = cache.restore_probe(probe, object_path, result)
            if result.cache_status != "hit" and probe.object_digest is not None:
                # A direct record named an object the cache no longer holds
                # intact: preprocess as if there had been no record.
                probe = cache.probe(command, source)
                if probe.key is not None and probe.manifest is not None:
                    cache._manifests[probe.key] = probe.manifest
                    result.preprocessing_status = "receipt-hit" if probe.receipt_hit else "receipt-captured"
                else:
                    result.preprocessing_status = "ordinary"
                result.cache_key = probe.key
                result.dependency_scan_s = probe.scan_s
                result.cache_status = cache.restore_probe(probe, object_path, result)
            result.cache_validation_s = time.perf_counter() - started - probe.scan_s
            if result.cache_status == "hit":
                return result
        started = time.perf_counter()
        result.precompiled_prelude = self._run_with_prelude(command, prelude, cache.cwd if cache else None)
        result.compile_s = time.perf_counter() - started
        # A source/header changed while the compiler ran must not publish an
        # object under the earlier inputs. A failed validation leaves the build
        # usable but uncached; normal compiler diagnostics remain authoritative.
        # Batch-prepared units are validated together once every compile has
        # finished (_publish_deferred).
        if result.cache_key is not None and batched:
            result.publication_status = "deferred"
        elif result.cache_key is not None:
            started = time.perf_counter()
            after = cache.probe(command, source)
            result.dependency_scan_s += after.scan_s
            result.cache_validation_s += time.perf_counter() - started - after.scan_s
            result.publication_status = "inputs-changed"
            if after.key == result.cache_key:
                cache.publish_unit(result, object_path)
        return result

    def _seed_prelude(self, cache: _ObjectCache, command: list[str], source: Path, output: Path) -> None:
        """Validate the complete dependency graph before recording a precompiled header."""
        lookup = cache._direct_lookup(command)
        result = self._compile(cache, command, source, output)
        published = result.publication_status == "stored" or result.cache_status == "hit"
        if lookup is not None and result.cache_key is not None and published:
            cache._record(lookup, result)

    def _compile_observed(
        self,
        cache: _ObjectCache,
        command: list[str],
        source: Path,
        object_path: Path,
        prelude: Sequence[str],
    ) -> NativeCompileResult | None:
        """Compile a unit no direct record names, and store its object under
        the files the compile itself reports reading (`observed_key`).

        Without a record the cache cannot hold this unit's object under any
        name a later build would find without preprocessing, and naming it by
        preprocessing costs a dependency scan before the compile and another
        after it. The compile's own dependency report lists the same files.

        None sends the unit down the preprocessing path: when the command
        cannot report its files (nothing has run then), and when a file it
        read changed too recently to tell whether it changed during the
        compile, so that the object is still stored under the key a scan names.
        """
        if not cache.observable(command):
            return None
        result = NativeCompileResult(str(source), command, str(object_path))
        result.preprocessing_status = "observed"
        result.cache_status = "unrecorded"
        started = time.perf_counter()
        try:
            before = cache._cached_file_digest(source)
            observation = tempfile.TemporaryDirectory(prefix=".observe-", dir=cache.directory)
        except OSError:
            return None
        with observation as temporary:
            reported = (Path(temporary) / "source.d", Path(temporary) / "headers.txt")
            flags = [flag.format(depfile=reported[0], headers=reported[1]) for flag in _ObjectCache.OBSERVED_FLAGS]
            # Every compile command ends with `-c <source> -o <object>`.
            observing = [*command[:-4], *flags, *command[-4:]]
            result.cache_validation_s = time.perf_counter() - started
            started_ns = time.time_ns()
            started = time.perf_counter()
            try:
                result.precompiled_prelude = self._run_with_prelude(observing, prelude, cache.cwd)
            except NativePlanError:
                # A failure is reported from the unit's own command.
                self._run_with_prelude(command, (), cache.cwd)
                result.compile_s = time.perf_counter() - started
                result.publication_status = "unobserved"
                return result
            result.compile_s = time.perf_counter() - started
            started = time.perf_counter()
            result.cache_key, reason = cache.observed_key(
                command, source, before, started_ns, reported, prelude if result.precompiled_prelude else ()
            )
            result.cache_validation_s += time.perf_counter() - started
        if reason == "inputs-changed":
            return None
        result.publication_status = reason
        if result.cache_key is not None:
            cache.publish_unit(result, object_path)
        return result

    def _publish_deferred(
        self,
        cache: _ObjectCache,
        commands: list[tuple[list[str], Path, Path]],
        report: NativeBuildReport,
        jobs: int,
    ) -> None:
        """Validate every deferred unit's inputs again, after all compiles, in one
        batch; an object is published only when its inputs still have the key
        it was compiled under."""
        deferred = [
            (unit, command, source, object_path)
            for unit, (command, source, object_path) in zip(report.units, commands, strict=True)
            if unit.publication_status == "deferred"
        ]
        if not deferred:
            return
        started = time.perf_counter()
        after = cache.prepare([(command, source) for _, command, source, _ in deferred], jobs, capture=True)
        share = (time.perf_counter() - started) / len(deferred)

        def publish(item: tuple[tuple[NativeCompileResult, list[str], Path, Path], CacheProbe | None]) -> None:
            (unit, command, source, object_path), probe = item
            owner = cache.for_command(command)
            unit.cache_validation_s += share
            unit.publication_status = "inputs-changed"
            if probe is None or probe.key is None:
                # This unit's batch record is unavailable: validate it alone.
                started = time.perf_counter()
                probe = owner.probe(command, source)
                unit.dependency_scan_s += probe.scan_s
                unit.cache_validation_s += time.perf_counter() - started - probe.scan_s
            if probe.key != unit.cache_key:
                return
            # An ordinary probe keeps its own manifest; a receipt's travels
            # with the probe.
            if probe.manifest is not None:
                owner._manifests[probe.key] = probe.manifest
            owner.publish_unit(unit, object_path)

        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=max(1, min(jobs, len(deferred)))) as pool:
            list(pool.map(publish, zip(deferred, after, strict=True)))

    def _pkg_config(self, plan: NativeBuildPlan, executable: str) -> tuple[list[str], list[str]]:
        if not plan.pkg_config:
            return [], []
        PlanJson.text(executable, "pkg-config tool")
        tool = shutil.which(executable)
        if tool is None:
            raise NativePlanError(f"pkg-config tool is unavailable: {executable!r}")
        return (
            self._pkg_config_arguments(tool, "--cflags", plan.pkg_config),
            self._pkg_config_arguments(tool, "--libs", plan.pkg_config),
        )

    def _pkg_config_arguments(self, tool: str, mode: str, packages: Sequence[str]) -> list[str]:
        completed = self._runner(
            [tool, mode, *packages],
            capture_output=True,
            text=True,
            check=False,
            shell=False,
        )
        if completed.returncode != 0:
            detail = completed.stderr.strip()
            raise NativePlanError(f"pkg-config {mode} failed for {', '.join(packages)}: {detail}")
        try:
            arguments = shlex.split(completed.stdout, posix=os.name != "nt")
        except ValueError as error:
            raise NativePlanError(f"pkg-config {mode} returned malformed arguments: {error}") from error
        if any("\0" in argument for argument in arguments):
            raise NativePlanError(f"pkg-config {mode} returned an argument containing NUL")
        return arguments

    def _run_with_prelude(self, command: list[str], prelude: Sequence[str], cwd: Path | None = None) -> bool:
        """Compile with the precompiled prelude when there is one; a compile
        that fails with it runs again without, whose diagnostics are the
        ones reported. Whether the prelude served the compile."""
        if prelude:
            # Every compile command ends with `-c <source> -o <object>`.
            accelerated = [*command[:-4], *prelude, *command[-4:]]
            run_kwargs: dict[str, object] = {"capture_output": True, "text": True, "check": False, "shell": False}
            if cwd is not None:
                run_kwargs["cwd"] = cwd
            env = TargetToolchain.compile_environment(accelerated)
            if env is not None:
                run_kwargs["env"] = env
            completed = self._runner(accelerated, **run_kwargs)
            if completed.returncode == 0:
                return True
        if cwd is None:
            self._run(command)
        else:
            self._execute(command, cwd)
        return False

    def _run(self, command: list[str]) -> None:
        self._execute(command, None)

    def _execute(self, command: list[str], cwd: Path | None) -> None:
        run_kwargs: dict[str, object] = {"capture_output": True, "text": True, "check": False, "shell": False}
        if cwd is not None:
            run_kwargs["cwd"] = cwd
        env = TargetToolchain.compile_environment(command)
        if env is not None:
            run_kwargs["env"] = env
        completed = self._runner(command, **run_kwargs)
        if completed.returncode != 0:
            rendered = " ".join(shlex.quote(part) for part in command)
            detail = completed.stderr.strip()
            raise NativePlanError(f"native build command failed ({rendered}): {detail}")


class _CompileWorker:
    """One builder and cache per spawned process, one probe per unit.

    Sending the whole cache with each job copies every input digest and
    command lookup once per translation unit. Only the parent writes the
    direct records and checks deferred publications.
    """

    _builder: ClassVar[NativePlanBuilder]
    _cache: ClassVar[_ObjectCache]

    @classmethod
    def start(cls, builder: NativePlanBuilder, cache: _ObjectCache) -> None:
        from multiprocessing import parent_process
        from multiprocessing.connection import wait
        from threading import Thread

        parent = parent_process()
        if parent is None:
            raise NativePlanError("native compile worker has no owning process")
        cls._builder = builder
        cls._cache = cache

        def watch_owner() -> None:
            wait([parent.sentinel])
            # Queue endpoints can keep an orphaned ProcessPoolExecutor worker
            # alive indefinitely. The inherited parent sentinel is an ownership
            # handle, unaffected by PID reuse or whether a job is still active.
            os._exit(1)

        Thread(target=watch_owner, name="native-compile-owner", daemon=True).start()

    @classmethod
    def compile(cls, job: tuple[list[str], Path, Path, CacheProbe | None, list[str]]) -> NativeCompileResult:
        try:
            return cls._builder._compile(cls._cache, *job)
        finally:
            cls._cache.clear_unit()


class _DarwinLinkReceipt:
    """Prove a retained executable against Darwin's real link dependencies.

    A discovery link establishes the input set. A second link bracketed by
    content/negative-lookup snapshots qualifies the receipt. Later invocations
    validate those inputs and the executable before skipping the linker.
    """

    def __init__(
        self,
        directory: Path,
        runner: Callable[..., subprocess.CompletedProcess[str]],
        command: list[str],
        objects: list[Path],
        output: Path,
        configuration: dict[str, object],
    ) -> None:
        self.directory = directory / "links"
        self.runner = runner
        self.command = command
        self.objects = objects
        self.output = output
        self.configuration = configuration
        self.path = self.directory / ("link-v1-" + hashlib.sha256(str(output).encode()).hexdigest() + ".json")
        # One link computes its context and dependency snapshot more than once
        # (before, between and after the qualifying links). A file is re-read
        # only when its identity changed (a write always changes ctime), and a
        # toolchain query only when the files it depends on did. Both caches
        # are the process's, so prefetch() can fill them while receipts run
        # and debug-object retention records the objects it verified.
        self._queries = _DarwinLinkReceipt._shared_queries

    _shared_identities: ClassVar[dict[tuple[object, ...], dict[str, object]]] = {}
    _shared_queries: ClassVar[dict[tuple[object, ...], subprocess.CompletedProcess[str]]] = {}

    @staticmethod
    def prefetch(runner: Callable[..., subprocess.CompletedProcess[str]], driver: str) -> None:
        """Query and identify `driver`'s linker and compiler ahead of the link.

        The queries a context makes of the toolchain do not depend on the
        objects, so they can run beside preprocessing; context() still runs
        every query it needs, answered from the shared caches when this got
        there first. Any failure here only leaves them for context()."""
        with contextlib.suppress(Exception):
            probe = _DarwinLinkReceipt(Path("."), runner, [driver], [], Path("a.out"), {})
            traced = probe._run([driver, "-###", "/dev/null", "-o", "btrc-link-probe"])
            lines = [line.strip() for line in traced.stderr.splitlines() if line.lstrip().startswith('"')]
            installed = [
                line.removeprefix("InstalledDir: ")
                for line in traced.stderr.splitlines()
                if line.startswith("InstalledDir: ")
            ]
            if traced.returncode or len(lines) != 1 or len(installed) != 1:
                return
            version = probe._traced([shlex.split(lines[0])[0], "-v"])
            compiler_version = probe._traced([str(Path(installed[0]) / "clang"), "--version"])
            probe._images(version, compiler_version)

    @staticmethod
    def expand(runner: Callable[..., subprocess.CompletedProcess[str]], command: list[str]) -> None:
        """Answer context()'s driver expansion of `command` ahead of the link."""
        with contextlib.suppress(Exception):
            _DarwinLinkReceipt(Path("."), runner, command, [], Path("a.out"), {})._run([*command, "-###"])

    def _run(self, command: list[str]) -> subprocess.CompletedProcess[str]:
        env = TargetToolchain.darwin_asan_environment(command)
        key = ("run", *command) if env is None else ("run-sanitized", *command)
        if key not in self._queries:
            run_kwargs: dict[str, object] = {"capture_output": True, "text": True, "check": False, "shell": False}
            if env is not None:
                run_kwargs["env"] = env
            self._queries[key] = self.runner(command, **run_kwargs)
        return self._queries[key]

    def _file(self, path: str | Path) -> dict[str, object]:
        return _DarwinLinkReceipt.file_identity(path)

    @staticmethod
    def file_identity(path: str | Path) -> dict[str, object]:
        """A file's content identity, read again only when its metadata changed."""
        path = Path(path)
        resolved = path.resolve(strict=True)
        current = resolved.stat()
        key = (
            str(path),
            str(resolved),
            current.st_dev,
            current.st_ino,
            current.st_size,
            current.st_mtime_ns,
            current.st_ctime_ns,
            current.st_mode,
        )
        known = _DarwinLinkReceipt._shared_identities.get(key)
        if known is not None:
            return dict(known)
        identity = _DarwinLinkReceipt._read_identity(path, resolved)
        _DarwinLinkReceipt._shared_identities[key] = identity
        return dict(identity)

    @staticmethod
    def _read_identity(path: Path, resolved: Path) -> dict[str, object]:
        with resolved.open("rb") as stream:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode):
                raise ValueError("link dependency is not a regular file")
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
            after = os.fstat(stream.fileno())
        if (
            (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns, before.st_mode)
            != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns, after.st_mode)
            or path.resolve(strict=True) != resolved
            or resolved.stat() != after
        ):
            raise ValueError("link dependency changed while reading")
        return {"path": str(path), "resolved": str(resolved), "sha256": digest, "mode": stat.S_IMODE(after.st_mode)}

    def _tool(self, path: str | Path) -> dict[str, object]:
        path = Path(path)
        identity = self._file(path)
        with path.open("rb") as stream:
            script = stream.read(2) == b"#!"
        if script:
            # Standard Nix wrappers close over immutable store inputs. Retain
            # their support inventory as well as the selected wrapper bytes.
            root = path.resolve().parent.parent
            if root.parent != Path("/nix/store") or not re.fullmatch(r"[0-9a-df-np-sv-z]{32}-.+", root.name):
                raise ValueError("unqualified compiler/linker wrapper")
            support = root / "nix-support"
            if not support.is_dir():
                raise ValueError("missing Nix wrapper support")
            identity["support"] = [self._file(p) for p in sorted(support.iterdir())]
        return identity

    def _traced(self, command: list[str]) -> subprocess.CompletedProcess[str]:
        # The traced tool's own files are re-identified on every context, so a
        # replaced tool still changes the context even when this trace is reused.
        key = ("traced", *command)
        if key not in self._queries:
            self._queries[key] = self.runner(
                command,
                capture_output=True,
                text=True,
                check=False,
                shell=False,
                env={**os.environ, "DYLD_PRINT_LIBRARIES": "1"},
            )
        return self._queries[key]

    def _images(self, *traces: subprocess.CompletedProcess[str]) -> list[dict[str, object]]:
        images = set()
        for trace in traces:
            for line in trace.stderr.splitlines():
                match = re.fullmatch(r"dyld\[\d+\]: <([0-9A-Fa-f-]{36})> (/.+)", line)
                if match:
                    images.add((match[2], match[1]))
        if not images:
            raise ValueError("toolchain loader identity unavailable")
        identities = []
        for name, uuid in sorted(images):
            path = Path(name)
            if path.exists():
                identities.append({"uuid": uuid, "file": self._file(path)})
            elif name.startswith(("/usr/lib/", "/System/Library/")):
                # These images live in the sealed OS shared cache, not separate
                # files. The loader's actual image UUID identifies that content.
                identities.append({"uuid": uuid, "shared_cache_path": name})
            else:
                raise ValueError("unreadable toolchain image")
        return identities

    def context(self) -> dict[str, object] | None:
        # The same environment policy as the header reader's receipts.
        from src.compiler.python.frontend.native.environment import NativeToolEnvironment

        try:
            if os.environ.get("DYLD_DIAGNOSTICS_FILE"):
                return None
            if any(unit is None for unit in self.configuration["unit_keys"]):
                return None
            traced = self._run([*self.command, "-###"])
            if traced.returncode or "clang version" not in traced.stderr:
                return None
            lines = [line.strip() for line in traced.stderr.splitlines() if line.lstrip().startswith('"')]
            if len(lines) != 1:
                return None
            expanded = shlex.split(lines[0])
            linker = self._tool(expanded[0])
            version = self._traced([expanded[0], "-v"])
            if "PROGRAM:ld PROJECT:ld" not in version.stdout + version.stderr:
                return None
            roots = [
                Path("/usr/lib"),
                Path("/usr/local/lib"),
                Path("/Library/Frameworks"),
                Path("/System/Library/Frameworks"),
            ]
            roots.extend(
                Path(line.strip()) for line in (version.stdout + version.stderr).splitlines() if line.startswith("\t/")
            )
            side_inputs = []
            # Both command forms identify repeated paths by the first
            # object slot, while the identity list keeps every occurrence.
            object_indices: dict[str, int] = {}
            for slot, path in enumerate(self.objects):
                object_indices.setdefault(str(path), slot)
            index = 1
            no_value = {
                "-demangle",
                "-dynamic",
                "-pie",
                "-no_deduplicate",
                "-search_paths_first",
                "-headerpad_max_install_names",
                "-no_warn_duplicate_libraries",
                "-dead_strip",
                "-ObjC",
            }
            scalar = {"-arch", "-o", "-framework", "-rpath"}
            while index < len(expanded):
                arg = expanded[index]
                if (
                    arg in object_indices
                    or arg in no_value
                    or (
                        arg.startswith("-l")
                        and len(arg) > 2
                        and not arg.startswith(("-lto", "-lazy", "-load", "-link"))
                    )
                ):
                    index += 1
                elif arg in scalar or (arg == "-u" and C_IDENTIFIER.fullmatch(expanded[index + 1])):
                    index += 2
                elif arg == "-platform_version":
                    index += 4
                elif arg == "-mllvm" and expanded[index + 1] == "-enable-linkonceodr-outlining":
                    index += 2
                elif arg in {"-L", "-F", "-syslibroot"}:
                    roots.append(Path(expanded[index + 1]).absolute())
                    index += 2
                elif arg.startswith(("-L", "-F")):
                    roots.append(Path(arg[2:]).absolute())
                    index += 1
                elif arg == "-lto_library":
                    side_inputs.append(self._file(expanded[index + 1]))
                    index += 2
                elif not arg.startswith("-") and Path(arg).suffix in {".a", ".dylib", ".tbd"}:
                    side_inputs.append(self._file(arg))
                    index += 1
                else:
                    return None
            installed = [
                line.removeprefix("InstalledDir: ")
                for line in traced.stderr.splitlines()
                if line.startswith("InstalledDir: ")
            ]
            if len(installed) != 1:
                return None
            compiler = Path(installed[0]) / "clang"
            compiler_version = self._traced([str(compiler), "--version"])
            images = self._images(version, compiler_version)
            object_identities = []
            for path in self.objects:
                identity = self._file(path)
                if self.configuration["debug"]:
                    identity["mtime_ns"] = path.stat().st_mtime_ns
                else:
                    identity.pop("path")
                    identity.pop("resolved")
                object_identities.append(identity)

            def normalized(arguments: Sequence[str]) -> list[object]:
                result = []
                for value in arguments:
                    if (slot := object_indices.get(value)) is not None:
                        result.append({"object": slot})
                    elif value == self.command[-1]:
                        result.append({"output": str(self.output)})
                    else:
                        result.append(value)
                return result

            return {
                "schema": 1,
                "configuration": self.configuration,
                "command": normalized(self.command),
                "expanded": normalized(expanded),
                "driver": self._tool(self.command[0]),
                "compiler": self._tool(compiler),
                "linker": linker,
                "linker_version": version.stdout
                + "\n".join(line for line in version.stderr.splitlines() if not line.startswith("dyld[")),
                "toolchain_images": images,
                "side_inputs": side_inputs,
                "objects": object_identities,
                "search_roots": [
                    {"path": str(p), "resolved": str(p.resolve()), "directory": p.is_dir()} for p in roots
                ],
                "cwd": str(Path.cwd()),
                "host": list(os.uname()),
                "environment": hashlib.sha256(
                    PlanJson.encoded(
                        NativeToolEnvironment.view(TargetToolchain.darwin_asan_environment(self.command) or os.environ)
                    )
                ).hexdigest(),
            }
        except OSError, ValueError, IndexError:
            return None

    def dependencies(self, path: Path) -> dict[str, list[str]]:
        data = PlanJson.read_regular(path)
        records = []
        position = 0
        while position < len(data):
            opcode = data[position]
            end = data.index(0, position + 1)
            value = os.fsdecode(data[position + 1 : end])
            if opcode not in {0, 0x10, 0x11, 0x40} or not value:
                raise ValueError("invalid linker dependency record")
            records.append((opcode, value))
            position = end + 1
        if not records or records[0][0] != 0 or sum(opcode == 0 for opcode, _ in records) != 1:
            raise ValueError("missing linker dependency version")
        outputs = [Path(value).resolve() for opcode, value in records if opcode == 0x40]
        if outputs != [Path(self.command[-1]).resolve()]:
            raise ValueError("linker dependency output mismatch")
        objects = {p.resolve() for p in self.objects}
        found = {Path(value).absolute() for opcode, value in records if opcode == 0x10}
        if not objects <= {p.resolve() for p in found}:
            raise ValueError("linker omitted object dependencies")
        return {
            "inputs": sorted(str(p) for p in found if p.resolve() not in objects),
            "missing": sorted({str(Path(value).absolute()) for opcode, value in records if opcode == 0x11}),
        }

    def snapshot(self, dependencies: dict[str, list[str]]) -> dict[str, object]:
        if set(dependencies) != {"inputs", "missing"} or not dependencies["inputs"]:
            raise ValueError("invalid link dependency inventory")
        if any(os.path.lexists(p) for p in dependencies["missing"]):
            raise ValueError("a previously missing link candidate now exists")
        return {"inputs": [self._file(p) for p in dependencies["inputs"]], "missing": dependencies["missing"]}

    def previous_dependencies(self) -> dict[str, list[str]] | None:
        """The input inventory of this output's last stored receipt, if any."""
        if not self.path.exists():
            return None
        record = json.loads(PlanJson.read_regular(self.path))
        dependencies = record.get("dependencies") if isinstance(record, dict) else None
        if not isinstance(dependencies, dict) or set(dependencies) != {"inputs", "missing"}:
            return None
        return dependencies

    def retained(self, context: dict[str, object]) -> bool:
        try:
            record = json.loads(PlanJson.read_regular(self.path))
            if set(record) != {"context", "dependencies", "snapshot", "output"} or record["context"] != context:
                return False
            PlanPaths.regular_file(str(self.output), "retained executable")
            return (
                self.snapshot(record["dependencies"]) == record["snapshot"]
                and self._file(self.output) == record["output"]
            )
        except OSError, ValueError, TypeError, KeyError, RecursionError:
            return False

    def store(
        self, context: dict[str, object], dependencies: dict[str, list[str]], snapshot: dict[str, object]
    ) -> bool:
        try:
            self.directory.mkdir(exist_ok=True)
            record = {
                "context": context,
                "dependencies": dependencies,
                "snapshot": snapshot,
                "output": self._file(self.output),
            }
            with tempfile.NamedTemporaryFile(dir=self.directory, prefix=".link-", delete=False) as stream:
                candidate = Path(stream.name)
                stream.write(PlanJson.encoded(record))
            try:
                os.replace(candidate, self.path)
            finally:
                candidate.unlink(missing_ok=True)
        except OSError:
            return False
        return True


class _PreprocessingReceipts:
    """Fresh driver expansion and one bound reader session for native inputs.

    Only Darwin has a receipt provider: the reader binds its preprocessing
    session to Apple's loaded-image identities (NativeHeaderReader.cpp's
    __APPLE__ provider), and elsewhere it answers unsupported-compiler-provider.
    Other hosts keep the object cache on its ordinary dependency scan, and
    `provider` names which path a build took and why.
    """

    def __init__(self, directory: Path, drivers: tuple[str, ...], runner: Callable) -> None:
        self.directory = directory
        self.drivers = drivers
        self.reader = None
        self.provider = self.unavailable(drivers, runner)
        if self.provider is None:
            candidate = os.environ.get("BTRC_NATIVE_HEADER_READER") or shutil.which("btrc-native-header")
            if candidate and candidate.startswith("/nix/store/"):
                self.reader = candidate
                self.provider = "reader-receipts"
            else:
                self.provider = "dependency-scan: no store reader"

    @staticmethod
    def unavailable(drivers: tuple[str, ...], runner: Callable, system: str = sys.platform) -> str | None:
        """Why this build cannot use preprocessing receipts, or None when it can."""
        if system != "darwin":
            return "dependency-scan: host has no receipt provider"
        if runner is not subprocess.run:
            return "dependency-scan: injected runner"
        if not drivers or not all(driver.startswith("/nix/store/") for driver in drivers):
            return "dependency-scan: drivers outside the store"
        if os.environ.get("BTRC_NATIVE_PREPROCESS_RECEIPTS", "1") == "0":
            return "dependency-scan: BTRC_NATIVE_PREPROCESS_RECEIPTS=0"
        return None

    def _expand(self, command: list[str], directory: Path) -> list[str] | None:
        try:
            arguments = compile_inputs(command)
            if any(arg.startswith(("@", "-fmodule", "-include-pch", "-include-pth")) for arg in arguments):
                return None
            result = subprocess.run(
                [
                    command[0],
                    *arguments,
                    "-E",
                    "-MD",
                    "-MF",
                    str(directory / "source.d"),
                    "-MT",
                    "btrc-object",
                    "-Xclang",
                    "-header-include-file",
                    "-Xclang",
                    str(directory / "headers.txt"),
                    "-Xclang",
                    "-fshow-skipped-includes",
                    "-o",
                    str(directory / "source.i"),
                    "-###",
                ],
                capture_output=True,
                text=True,
                shell=False,
                timeout=30,
            )
            if result.returncode or len(result.stderr.encode()) > MAX_PLAN_BYTES:
                return None
            jobs = [shlex.split(line.strip()) for line in result.stderr.splitlines() if line.lstrip().startswith('"')]
            if len(jobs) != 1 or len(jobs[0]) < 3 or jobs[0][1] != "-cc1":
                return None
            return jobs[0]
        except OSError, ValueError, subprocess.TimeoutExpired:
            return None

    def _expand_all(self, commands: list[tuple[list[str], Path]], directory: Path, jobs: int) -> list[list[str] | None]:
        """Each command's -cc1 job, expanding one driver run per command shape.

        Units compiled with the same flags differ only in their source file.
        Two of them are expanded; when the second equals the first with its
        own source spellings substituted, the rest are derived the same way
        instead of each starting a driver process. Any mismatch expands every
        command separately.
        """
        from concurrent.futures import ThreadPoolExecutor

        def shape(index: int, command: list[str], source: Path) -> tuple[str, ...]:
            # The object path is not part of the expanded preprocessing job.
            try:
                arguments = compile_inputs(command)
            except ValueError:
                return ("\0unique", str(index))
            return (command[0], *("\0source" if argument == str(source) else argument for argument in arguments))

        def spellings(source: Path) -> dict[str, str]:
            return {str(source): "\0source", source.name: "\0name"}

        def substitute(template: list[str], source: Path) -> list[str]:
            values = {marker: value for value, marker in spellings(source).items()}
            return [values.get(argument, argument) for argument in template]

        groups: dict[tuple[str, ...], list[int]] = {}
        for index, (command, source) in enumerate(commands):
            groups.setdefault(shape(index, command, source), []).append(index)
        expanded: list[list[str] | None] = [None] * len(commands)
        pending: list[int] = []
        with ThreadPoolExecutor(max_workers=max(1, min(jobs, len(commands)))) as pool:
            for members in groups.values():
                first, second = (members + [None, None])[:2]
                sources = [commands[index][1] for index in members]
                if second is None or len({str(source) for source in sources}) != len(sources):
                    pending.extend(members)
                    continue
                expanded_first, expanded_second = pool.map(
                    lambda index: self._expand(commands[index][0], directory), (first, second)
                )
                if expanded_first is None or expanded_second is None:
                    pending.extend(members)
                    continue
                source = commands[first][1]
                markers = spellings(source)
                template = [markers.get(argument, argument) for argument in expanded_first]
                if substitute(template, commands[second][1]) != expanded_second:
                    pending.extend(members)
                    continue
                expanded[first], expanded[second] = expanded_first, expanded_second
                for index in members[2:]:
                    expanded[index] = substitute(template, commands[index][1])
            for index, result in zip(
                pending, pool.map(lambda index: self._expand(commands[index][0], directory), pending), strict=True
            ):
                expanded[index] = result
        return expanded

    @staticmethod
    def _chunks(requested: list[tuple[int, list[str]]], *, pieces: int = 1) -> Iterator[list[tuple[int, list[str]]]]:
        """Consecutive units whose request stays within half the protocol bound,
        split into at least `pieces` chunks so their sessions can run together."""
        chunk: list[tuple[int, list[str]]] = []
        size = 0
        per_chunk = max(1, -(-len(requested) // max(1, pieces)))
        for index, arguments in requested:
            unit = len(json.dumps({"id": str(index), "cc1": arguments}).encode())
            if chunk and (size + unit > MAX_PLAN_BYTES // 2 or len(chunk) >= per_chunk):
                yield chunk
                chunk, size = [], 0
            chunk.append((index, arguments))
            size += unit
        if chunk:
            yield chunk

    def _read_chunk(
        self, chunk: list[tuple[int, list[str]]], commands: list[tuple[list[str], Path]], directory: str, capture: bool
    ) -> dict[int, dict] | None:
        """One reader session for a chunk; None rejects the whole batch."""
        # These existing reader owners supply process-group deadlines, bounded
        # captures and no-follow, checksummed private blob reads for both APIs.
        from src.compiler.python.frontend.native_imports import NativeHeaderRead, NativeHeaderSession

        records: dict[int, dict] = {}
        payload = json.dumps(
            {
                "schema": "btrc.native-preprocess.v1",
                "capture": capture,
                "cache_directory": directory,
                "drivers": list(self.drivers),
                "units": [{"id": str(index), "cc1": arguments} for index, arguments in chunk],
            }
        )
        if len(payload.encode()) > MAX_PLAN_BYTES:
            return None
        encoded = NativeHeaderRead((self.reader, "--native-preprocess=-"), (0,), payload).read(_stable_environment())
        response = json.loads(
            encoded, object_pairs_hook=PlanJson.unique_object, parse_constant=PlanJson.reject_constant
        )
        if (
            not isinstance(response, dict)
            or response.get("schema") != "btrc.native-preprocess.v1"
            or response.get("launcher") != self.reader
            or response.get("eligible_launcher") is not True
        ):
            return None
        contexts, units = response.get("contexts"), response.get("units")
        if not isinstance(contexts, list) or not isinstance(units, list) or len(units) != len(chunk):
            return None
        bound = set()
        for context in contexts:
            if not isinstance(context, dict):
                return None
            if context.get("eligible") is True:
                compiler = context.get("compiler")
                if not isinstance(compiler, str) or context.get("drivers") != list(self.drivers):
                    return None
                bound.add(compiler)
        for (index, arguments), unit in zip(chunk, units, strict=True):
            if not isinstance(unit, dict) or unit.get("id") != str(index):
                return None
            if unit.get("eligible") is not True:
                continue
            identity, streams = unit.get("identity_sha256"), unit.get("response")
            if (
                str(Path(arguments[0]).resolve(strict=True)) not in bound
                or not isinstance(identity, str)
                or not re.fullmatch("[0-9a-f]{64}", identity)
                or type(unit.get("cache_hit")) is not bool
            ):
                return None
            if not capture and not unit["cache_hit"] and unit.get("reason") == "receipt-miss" and streams is None:
                records[index] = {"identity": identity, "content": None, "cache_hit": False}
                continue
            if not isinstance(streams, dict):
                return None
            text = NativeHeaderSession._stream(directory, streams.get("stdout"), MAX_PLAN_BYTES)
            errors = NativeHeaderSession._stream(directory, streams.get("stderr"), MAX_PLAN_BYTES)
            if text is None or errors is None:
                return None
            content = json.loads(
                text, object_pairs_hook=PlanJson.unique_object, parse_constant=PlanJson.reject_constant
            )
            PlanJson.exact_mapping(
                content,
                frozenset({"schema", "preprocessed", "dependencies", "headers", "buffers"}),
                "preprocessed inputs",
            )
            if content["schema"] != "btrc.native-preprocessed.v1":
                return None
            for name in ["preprocessed", "dependencies", "headers"]:
                if not isinstance(content[name], str) or not re.fullmatch("[0-9a-f]{64}", content[name]):
                    return None
            buffers = content["buffers"]
            if not isinstance(buffers, list) or not buffers:
                return None
            paths = set()
            for buffer in buffers:
                if (
                    not isinstance(buffer, list)
                    or len(buffer) != 2
                    or not isinstance(buffer[0], str)
                    or not buffer[0]
                    or "\0" in buffer[0]
                    or not isinstance(buffer[1], str)
                    or not re.fullmatch("[0-9a-f]{64}", buffer[1])
                ):
                    return None
                paths.add(os.path.abspath(buffer[0]))
            if os.path.abspath(commands[index][1]) not in paths:
                return None
            records[index] = {"identity": identity, "content": content, "cache_hit": unit["cache_hit"]}
        return records

    def read(self, commands: list[tuple[list[str], Path]], jobs: int, *, capture: bool) -> list[dict | None]:
        empty = [None] * len(commands)
        if not self.reader or not commands:
            return empty
        try:
            directory = str(self.directory.resolve(strict=True) / "preprocessing-v1")
            with tempfile.TemporaryDirectory(prefix=".expand-", dir=self.directory) as temporary:
                expanded = self._expand_all(commands, Path(temporary), jobs)
            requested = [(index, arguments) for index, arguments in enumerate(expanded) if arguments is not None]
            if not requested:
                return empty
            # One request per chunk that fits the protocol bound: every unit's
            # full -cc1 command (tens of KB with SDK and package paths) made a
            # few hundred units exceed it, and the whole batch fell back to one
            # reader session per unit. Any invalid chunk still rejects all.
            # Chunks are independent helper sessions: validate them together.
            from concurrent.futures import ThreadPoolExecutor

            chunks = list(self._chunks(requested, pieces=jobs))
            with ThreadPoolExecutor(max_workers=min(jobs, len(chunks))) as pool:
                answered = list(pool.map(lambda chunk: self._read_chunk(chunk, commands, directory, capture), chunks))
            if any(records is None for records in answered):
                return empty
            results = empty.copy()
            for records in answered:
                for index, record in records.items():
                    results[index] = record
            return results
        except OSError, ValueError, UnicodeError, RecursionError, subprocess.TimeoutExpired:
            return empty


class _ObjectCache:
    """Validate current preprocessing before reusing a native object.

    Scanning again is intentional: yesterday's dependency list cannot detect
    a newly created header earlier on the include path. Include system headers,
    observable source paths and compiler bytes, not only source mtimes/version.
    Cache failure is always a miss; the normal compile supplies diagnostics.
    """

    SCHEMA = 3
    KEEP_SECONDS = 14 * 24 * 3600
    _MAKE_WORDS = re.compile(r"(?:\\[ \t#\\]|[^\s])+")
    _MAKE_ESCAPES = re.compile(r"\\([ \t#\\])")

    def __init__(
        self,
        directory: Path,
        runner: Callable[..., subprocess.CompletedProcess[str]],
        *,
        target: str,
        drivers: tuple[tuple[str, ...], ...] = (),
        read_only: bool = False,
        inputs: Mapping[_FileIdentity, str] | None = None,
        cwd: Path | None = None,
    ) -> None:
        self.read_only = read_only
        self.directory = directory
        self.cwd = cwd
        self._shared: _ObjectCache | None = None
        self._shared_commands: frozenset[tuple[str, ...]] = frozenset()
        self._abi_directories: dict[str, Path] = {}
        # An SDK scan and the corresponding compile must see the exact
        # same directory, including in spawned workers. Reader sessions
        # require the caller's cwd, so use dependency scans for these jobs.
        self._runner = partial(runner, cwd=cwd) if cwd is not None else runner
        self._target = target
        self._drivers = tuple(sorted(drivers, key=len, reverse=True))
        self._receipts = _PreprocessingReceipts(
            directory, tuple(dict.fromkeys(driver[0] for driver in drivers)), self._runner
        )
        self._manifests: dict[str, dict[str, object]] = {}
        self._probe_lock = threading.Lock()
        # BTRC_NATIVE_DIRECT_RECORDS=0 preprocesses every unit again, as
        # before direct records: for diagnosis, and for proofs of the paths
        # beneath them.
        self._direct: DirectRecords | None = (
            None
            if os.environ.get("BTRC_NATIVE_DIRECT_RECORDS", "1") == "0"
            else DirectRecords(
                directory / "direct-v1",
                target,
                self._cached_file_digest,
                environment=TargetToolchain.compile_environment,
                cwd=cwd,
            )
        )
        # Each command's direct lookup, computed before it was first preprocessed.
        self._lookups: dict[tuple[str, ...], str] = {}
        # A host without a receipt provider would preprocess a unit twice to
        # store its first object: once to name it and once more after the
        # compile. A unit no direct record names is instead compiled observed
        # (observed_key). BTRC_NATIVE_OBSERVED_COMPILES=0 preprocesses it as
        # before, for diagnosis and for proofs of the preprocessing paths.
        self._observes = (
            self._direct is not None
            and self._receipts.reader is None
            and os.name != "nt"
            and os.environ.get("BTRC_NATIVE_OBSERVED_COMPILES", "1") != "0"
        )
        self._versions = SharedQueries[tuple[int, str]]()
        self._digest_cache = dict(inputs or {})
        # Emitted C keeps its path through edits. Its digest is already known
        # from the prologue scan. Use it to find a revision, never as proof
        # that this revision or any of its headers is still current.
        self._emitted_digests = {identity[0]: digest for identity, digest in self._digest_cache.items()}
        # A cached PCH has a build-local path but a persistent header path.
        # Neither is a dependency of the ordinary translation unit.
        self.prelude_sources: dict[Path, Path] = {}
        self._gch_cache: dict[str, bool] = {}
        self._default_env_digest: str | None = None
        # An optional cache must not make an otherwise valid build fail.
        if not read_only:
            with contextlib.suppress(OSError):
                directory.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _sdk_flags(flags: Sequence[str]) -> bool:
        """Accept only settings whose meaning survives a change of working directory."""
        args = iter(flags)
        for flag in args:
            if flag in {"-I", "-F", "-isystem", "-iquote", "-isysroot", "--sysroot", "-iframework", "-idirafter"}:
                if not os.path.isabs(next(args, "")):
                    return False
            elif flag in {"-target", "--target", "-arch", "-x"}:
                if not re.fullmatch(r"[A-Za-z0-9_+.-]+", next(args, "")):
                    return False
            elif not (
                flag.startswith(("-I/", "-F/", "-isystem/", "-iframework/", "--sysroot=/", "-D", "-U"))
                or flag in {
                    "-pedantic-errors", "-pthread", "-g", "-fPIC", "-fpic", "-fPIE", "-fpie",
                    "-ffunction-sections", "-fdata-sections", "-fobjc-arc", "-fobjc-exceptions",
                    "-fobjc-arc-exceptions", "-fexceptions", "-fno-omit-frame-pointer",
                }
                or re.fullmatch(r"-(?:O[0-3sgz]|W[A-Za-z0-9_+=.-]+|std=[A-Za-z0-9+]+)", flag)
                or re.fullmatch(r"(?:--target=|-m[a-z-]+-version-min=|-march=|-mcpu=)[A-Za-z0-9_+.-]+", flag)
            ):
                return False
        return True

    @classmethod
    def _sdk_environment(cls) -> bool:
        # Empty search components mean the caller's current directory.
        for name, value in os.environ.items():
            if name.endswith("_INCLUDE_PATH") or name in {
                "CPATH", "PATH", "COMPILER_PATH", "LIBRARY_PATH", "GCC_EXEC_PREFIX", "SDKROOT", "DEVELOPER_DIR"
            }:
                if any(not os.path.isabs(part) for part in value.split(os.pathsep)):
                    return False
            if name.startswith("NIX_CFLAGS_COMPILE") and not cls._sdk_flags(shlex.split(value)):
                return False
        return True

    @classmethod
    def shared_directory(cls, name: str) -> Path | None:
        """Only use private, real directories under the configured module store."""
        root = os.environ.get("BTRC_MODULE_CACHE_DIR")
        if not root or os.name != "posix" or not cls._sdk_environment():
            return None
        directory = Path(root).absolute() / name
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        mode = directory.lstat()
        if not stat.S_ISDIR(mode.st_mode) or mode.st_uid != os.getuid() or mode.st_mode & 0o077:
            return None
        return directory

    def share_sdk(
        self, commands: Sequence[tuple[list[str], Path, Path]], sources: set[Path], abi: Iterable[Path] = ()
    ) -> None:
        """Route eligible package jobs to the module cache within the existing worker budget."""
        if not sources or self.read_only:
            return
        try:
            selected = frozenset(
                tuple(command)
                for command, source, output in commands
                if source in sources and ".." not in source.parts and source.is_absolute() and output.is_absolute()
                and command[-4:] == ["-c", str(source), "-o", str(output)]
                and os.path.isabs(command[0]) and self._sdk_flags(command[1:-4])
            )
            if not selected:
                return
            directory = self.shared_directory("native-objects-v1")
            if directory is None:
                return
            # The SDK root is stable across workspaces. This is the driver's
            # real working directory, including for -g, never just a key alias.
            self._shared = _ObjectCache(
                directory,
                self._runner,
                target=self._target,
                drivers=self._drivers,
                cwd=Path(__file__).resolve().parents[2],
            )
            self._shared._abi_directories = {f"-I{path}": path for path in abi}
            self._shared_commands = selected
        except OSError, ValueError, RuntimeError:
            return

    def for_command(self, command: list[str]) -> _ObjectCache:
        if self._shared is not None and tuple(command) in self._shared_commands:
            return self._shared
        return self

    def __getstate__(self) -> dict[str, object]:
        state = self.__dict__.copy()
        state.pop("_probe_lock", None)
        # A process worker needs file identities and driver observations.
        # Prepared probes carry their own manifests in the individual job.
        state["_direct"] = None
        for name in ("_lookups", "_manifests", "_gch_cache", "_emitted_digests"):
            state[name] = {}
        return state

    def clear_unit(self) -> None:
        """Release job-specific data between tasks in one process worker."""
        self._manifests.clear()
        self._gch_cache.clear()
        if self._shared is not None:
            self._shared.clear_unit()

    def __setstate__(self, state: dict[str, object]) -> None:
        self.__dict__.update(state)
        self._probe_lock = threading.Lock()

    @staticmethod
    def _file_digest(path: Path) -> str:
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()

    def _cached_file_digest(self, path: Path) -> str:
        key = _file_identity(path, path.stat())
        with self._probe_lock:
            digest = self._digest_cache.get(key)
        if digest is not None:
            return digest
        digest = self._file_digest(path)
        with self._probe_lock:
            self._digest_cache[key] = digest
        return digest

    def _has_gch(self, path: Path) -> bool:
        key = str(path)
        with self._probe_lock:
            cached = self._gch_cache.get(key)
        if cached is not None:
            return cached
        exists = Path(f"{key}.gch").exists()
        with self._probe_lock:
            self._gch_cache[key] = exists
        return exists

    def _driver_version(self, driver: tuple[str, ...]) -> tuple[int, str]:
        def probe() -> tuple[int, str]:
            with tempfile.TemporaryDirectory(prefix="btrc-version-probe-") as probe_dir:
                version = self._runner(
                    [*driver, "--version"],
                    capture_output=True,
                    text=True,
                    check=False,
                    shell=False,
                    cwd=probe_dir,
                )
            return version.returncode, version.stdout

        return self._versions.resolve(driver, probe)

    @classmethod
    def _dependency_words(cls, text: str) -> list[str]:
        """Read the single -MT rule, including Make escaping (not shell quoting)."""
        target, separator, body = text.replace("\\\r\n", "").replace("\\\n", "").partition(":")
        if not separator or target != "btrc-object":
            raise ValueError("unexpected dependency rule")
        words = [
            (cls._MAKE_ESCAPES.sub(r"\1", word) if "\\" in word else word).replace("$$", "$")
            for word in cls._MAKE_WORDS.findall(body)
        ]
        if not words:
            raise ValueError("empty dependency rule")
        return words

    @classmethod
    def _dependencies(cls, text: str, cwd: Path | None = None) -> list[Path]:
        base = cwd or Path.cwd()
        return [base / word for word in dict.fromkeys(cls._dependency_words(text))]

    @classmethod
    def _clang_dependencies(cls, text: str, headers: str, source: Path, cwd: Path | None = None) -> list[Path]:
        """Recover physical include names without dropping other dependencies.

        Clang's Make writer converts backslashes to separators on POSIX and
        leaves tabs unquoted. Its header report retains both, but omits inputs
        such as __has_include probes. Reconcile reported names against their
        Make spelling, then retain the remaining dependency words as well.
        Multiplicity matters: two distinct files can have one Make spelling.
        """
        names = [str(source)]
        for line in headers.split("\n"):
            if not line:
                continue
            # Lexer::Stringify quotes backslashes and double quotes, but folds
            # CR, LF and CRLF into the same escape. That spelling is ambiguous;
            # decline reuse instead of guessing which physical file was read.
            if "\\" in line:
                if not re.fullmatch(r'(?:[^\\]|\\[\\"])*', line):
                    raise ValueError("ambiguous Clang header report")
                line = re.sub(r'\\([\\"])', r"\1", line)
            names.append(line)
        names = list(dict.fromkeys(names))
        remaining = Counter(cls._dependency_words(text))
        for name in names:
            while name.startswith("./"):
                name = name[2:]
            # After Make decoding, Clang's quoted spaces, dollars and hashes
            # retain their spelling. Other whitespace remains a word boundary.
            words = [word for word in re.split(r"[^\S ]+", name.replace("\\", "/")) if word]
            if not words:
                raise ValueError("empty Clang dependency spelling")
            for word in words:
                if not remaining[word]:
                    raise ValueError("header report disagrees with dependency rule")
                remaining[word] -= 1
        base = cwd or Path.cwd()
        return list(dict.fromkeys(base / name for name in [*names, *remaining.elements()]))

    @property
    def preprocessing_provider(self) -> str:
        return self._receipts.provider

    def _environment_digest(self, command: list[str]) -> str:
        return self._effective_environment_digest(TargetToolchain.compile_environment(command))

    def _effective_environment_digest(self, scan_env: Mapping[str, str] | None) -> str:
        from src.compiler.python.frontend.native.environment import NativeToolEnvironment

        if scan_env is not None:
            return hashlib.sha256(PlanJson.encoded(NativeToolEnvironment.view(scan_env))).hexdigest()
        with self._probe_lock:
            env_digest = self._default_env_digest
        if env_digest is None:
            env_digest = hashlib.sha256(PlanJson.encoded(NativeToolEnvironment.view(os.environ))).hexdigest()
            with self._probe_lock:
                self._default_env_digest = env_digest
        return env_digest

    def _direct_lookup(self, command: list[str]) -> str | None:
        """The direct record name for `command`: everything its key depends on
        besides the files it reads and the lookups it makes."""
        if self._direct is None:
            return None
        try:
            arguments = compile_inputs(command)
            if not self._direct.supports(arguments):
                return None
            tool = Path(command[0])
            resolved = tool.resolve(strict=True)
            if self._direct.immutable(str(tool)) and self._direct.immutable(str(resolved)):
                compiler: dict[str, object] = {"path": str(resolved)}
            else:
                driver = next(
                    (prefix for prefix in self._drivers if tuple(command[: len(prefix)]) == prefix),
                    (str(tool),),
                )
                version_rc, version_stdout = self._driver_version(driver)
                if version_rc:
                    return None
                compiler = {
                    "path": str(resolved),
                    "sha256": self._cached_file_digest(tool),
                    "version": version_stdout,
                }
            return self._direct.lookup(
                {
                    # A dependency scan identifies the same inputs regardless
                    # of why receipts are unavailable. Keep that explanation
                    # in the build report, outside the cache key.
                    "provider": "reader-receipts" if self._receipts.reader is not None else "dependency-scan",
                    "driver": command[0],
                    "compiler": compiler,
                    "arguments": arguments,
                    "cwd": str(self.cwd or Path.cwd()),
                    "environment": self._environment_digest(command),
                    "host": list(os.uname()),
                }
            )
        except OSError, ValueError, RuntimeError:
            return None

    def _abi_hint(self, command: list[str], digest: str | None) -> tuple[str, int, Path] | None:
        """A hint names a prior generation, never an object or a cache hit."""
        if not self._abi_directories or not digest or self._direct is None:
            return None
        slots = [i for i, arg in enumerate(command) if arg in self._abi_directories]
        if len(slots) != 1:
            return None
        slot = slots[0]
        directory = self._abi_directories[command[slot]]
        shape = compile_inputs(command)
        shape[shape.index(command[slot])] = f"-I{directory.parent.parent}/<generation>/{directory.name}"
        key = self._direct.lookup({"abi-shape": shape, "source": digest})
        return f"abi-{key}.json", slot, directory

    @staticmethod
    def _abi_names(directory: Path) -> set[str]:
        with os.scandir(directory) as listing:
            names = set()
            for entry in listing:
                if not entry.is_file(follow_symlinks=False):
                    return set()
                names.add(entry.name)
            return names

    def _prior_abi_candidate(self, command: list[str], digest: str | None) -> DirectCandidate | None:
        """Only an unchanged include namespace and identical observed headers can cross generations.

        Reconstruct the previous command and let normal direct validation
        recheck its full include search, inputs and object. A miss always
        compiles the current command with the complete current directory.
        """
        try:
            hint = self._abi_hint(command, digest)
            if hint is None or self._direct is None:
                return None
            name, slot, current = hint
            revision = json.loads(PlanJson.read_regular(self._direct.directory / name))["revision"]
            if not SHA256_DIGEST.fullmatch(revision) or revision == current.parent.name:
                return None
            old = current.parent.parent / revision / current.name
            # Aliases, deleted generations and unverified directory members
            # cannot establish which generated files the old command read.
            if old.resolve(strict=True) != old or current.resolve(strict=True) != current:
                return None
            if self._direct.immutable(str(old)):
                return None
            # Every file and absence has the same search precedence. This
            # includes __has_include and a new sibling shadowing an SDK header.
            entries = self._abi_names(current)
            if not entries or entries != self._abi_names(old):
                return None
            previous = command.copy()
            previous[slot] = f"-I{old}"
            identity = self._direct_lookup(previous)
            if identity is None:
                return None
            found = self._direct.candidate(self._direct.lookup({"command": identity, "source": digest}))
            if found is None:
                return None
            # The checksummed compiler manifest supplies the complete read
            # set. Require the corresponding mutable direct records too.
            _, files = self._object_inputs(found.key, found.object_digest)
            recorded = dict(found.inputs.files)
            for filename, expected in files:
                path = Path(filename)
                if ".." in path.parts and old.parent in path.parents:
                    return None
                if path.parent != old:
                    continue
                if path.name not in entries or recorded.get(filename) != expected:
                    return None
                if self._cached_file_digest(current / path.name) != expected:
                    return None
            return found
        except OSError, ValueError, TypeError, KeyError, IndexError, RecursionError, RuntimeError:
            return None

    def _direct_find(
        self, commands: list[tuple[list[str], Path]], jobs: int, *, restore_only: bool = False
    ) -> list[CacheProbe | None]:
        """Probes for the commands whose direct records still hold, and an
        `unrecorded` probe for each command observed compiles may serve."""
        from concurrent.futures import ThreadPoolExecutor

        def find(entry: tuple[list[str], Path]) -> DirectCandidate | CacheProbe | None:
            command, source = entry
            command_key = self._direct_lookup(command)
            if command_key is None:
                return None
            # An observed compile has no preprocessing key to fall back on.
            # Keep each emitted revision addressable after an edit and revert.
            digest = self._emitted_digests.get(str(source))
            if self.cwd is not None and digest is None:
                # SDK sources keep their path through changes and reverts.
                # Address each revision independently, just like emitted C.
                try:
                    digest = self._cached_file_digest(source)
                except OSError:
                    return None
                with self._probe_lock:
                    self._emitted_digests[str(source)] = digest
            lookup = self._direct.lookup({"command": command_key, "source": digest}) if digest else command_key
            if not restore_only:
                with self._probe_lock:
                    self._lookups[tuple(command)] = lookup
            found = self._direct.candidate(lookup)
            if found is None and digest:
                # Older SDKs and workspaces publish by command alone. The
                # common batch validation still checks every recorded input.
                found = self._direct.candidate(command_key)
            if found is None and self._abi_directories:
                found = self._prior_abi_candidate(command, digest)
            if found is None or not self.holds(found.key):
                if not restore_only and self._observes and not self._direct.recorded(lookup):
                    # Only a direct record can find an observed object. If the
                    # SDK search cannot be recorded, preprocess from build one.
                    if self._direct.recordable_search(self._runner, command, source) is None:
                        return None
                    return CacheProbe(reason="unrecorded")
                return None
            return found

        self._direct.begin(restore_only=restore_only)
        with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
            candidates = list(pool.map(find, commands))
            return self._direct.validate(candidates, pool, max(1, jobs), touch=not self.read_only)

    def prepare(
        self,
        commands: list[tuple[list[str], Path]],
        jobs: int,
        *,
        capture: bool = False,
        direct: bool = False,
    ) -> list[CacheProbe | None]:
        """Probe each command; with `direct`, a command whose direct record
        holds is answered without preprocessing (a build's first probe only,
        never the validation that follows a compile)."""
        if self._shared is not None:
            shared = [i for i, (command, _) in enumerate(commands) if self.for_command(command) is self._shared]
            if shared:
                selected = set(shared)
                own = [i for i in range(len(commands)) if i not in selected]
                results: list[CacheProbe | None] = [None] * len(commands)
                for owner, indices in ((self, own), (self._shared, shared)):
                    if indices:
                        probes = owner.prepare([commands[i] for i in indices], jobs, capture=capture, direct=direct)
                        for i, probe in zip(indices, probes, strict=True):
                            results[i] = probe
                return results
        if direct and self._direct is not None and commands:
            found = self._direct_find(commands, jobs)
            # An unrecorded command is compiled observed, without preprocessing.
            missing = [index for index, probe in enumerate(found) if probe is None]
            if missing:
                rest = self.prepare([commands[index] for index in missing], jobs, capture=capture)
                for index, probe in zip(missing, rest, strict=True):
                    found[index] = probe
            return found
        records = self._receipts.read(commands, jobs, capture=capture)
        probes = []
        for (command, _), record in zip(commands, records, strict=True):
            if record is None:
                probes.append(None)
                continue
            if record["content"] is None:
                probes.append(CacheProbe(reason="receipt-miss"))
                continue
            manifest = {
                "schema": self.SCHEMA,
                "target": self._target,
                "driver": command[0],
                "arguments": compile_inputs(command),
                "cwd": str(self.cwd or Path.cwd()),
                "preprocessing_receipt": record["identity"],
                "observed_inputs": record["content"],
            }
            key = hashlib.sha256(PlanJson.encoded(manifest)).hexdigest()
            probes.append(CacheProbe(key=key, reason="validated", manifest=manifest, receipt_hit=record["cache_hit"]))
        return probes

    def probe(self, command: list[str], source: Path) -> CacheProbe:
        started = time.perf_counter()
        prepared = self.prepare([(command, source)], 1, capture=True)[0]
        if prepared is not None:
            prepared.scan_s = time.perf_counter() - started
            self._manifests[prepared.key] = prepared.manifest
            return prepared
        return self._ordinary_probe(command, source)

    def _ordinary_probe(self, command: list[str], source: Path) -> CacheProbe:
        result = CacheProbe()
        try:
            arguments = compile_inputs(command)
            # Module/PCH side inputs need their own compiler-specific validation.
            # Do not silently apply the textual dependency contract to them.
            if any(arg.startswith(("@", "-fmodule", "-include-pch", "-include-pth")) for arg in arguments):
                result.reason = "unsupported-input"
                return result
            tool = Path(command[0])
            driver = next((prefix for prefix in self._drivers if tuple(command[: len(prefix)]) == prefix), (str(tool),))
            version_rc, version_stdout = self._driver_version(driver)
            if version_rc:
                result.reason = "compiler-identity-unavailable"
                return result
            with tempfile.TemporaryDirectory(prefix=".scan-", dir=self.directory) as temporary:
                preprocessed = Path(temporary) / "source.i"
                depfile = Path(temporary) / "source.d"
                headers = Path(temporary) / "headers.txt"
                # This spelling contract is for the POSIX Clang driver. Other
                # providers retain their own Make dependency path.
                clang_headers = os.name != "nt" and "clang" in version_stdout.lower()
                header_arguments = (
                    ["-Xclang", "-header-include-file", "-Xclang", str(headers), "-Xclang", "-fshow-skipped-includes"]
                    if clang_headers
                    else []
                )
                started = time.perf_counter()
                scan_command = [
                    str(tool),
                    *arguments,
                    "-E",
                    "-MD",
                    "-MF",
                    str(depfile),
                    "-MT",
                    "btrc-object",
                    *header_arguments,
                    "-o",
                    str(preprocessed),
                ]
                scan_env = TargetToolchain.compile_environment(scan_command)
                scan_kwargs: dict[str, object] = {"capture_output": True, "text": True, "check": False, "shell": False}
                if scan_env is not None:
                    scan_kwargs["env"] = scan_env
                scanned = self._runner(scan_command, **scan_kwargs)
                result.scan_s = time.perf_counter() - started
                if scanned.returncode:
                    result.reason = "dependency-scan-failed"
                    return result
                dependency_text = depfile.read_text(encoding="utf-8", errors="surrogateescape")
                dependencies = (
                    self._clang_dependencies(
                        dependency_text, headers.read_text(encoding="utf-8", errors="surrogateescape"), source, self.cwd
                    )
                    if clang_headers
                    else self._dependencies(dependency_text, self.cwd)
                )
                if source.absolute() not in dependencies:
                    result.reason = "invalid-dependencies"
                    return result
                if any(self._has_gch(path) for path in dependencies):
                    result.reason = "unsupported-input"
                    return result
                manifest = {
                    "schema": self.SCHEMA,
                    "target": self._target,
                    "driver": str(tool),
                    "compiler": {
                        "path": str(tool.resolve()),
                        "sha256": self._cached_file_digest(tool),
                        "version": version_stdout,
                    },
                    "arguments": arguments,
                    "cwd": str(self.cwd or Path.cwd()),
                    # Compiler wrappers and drivers observe environment beyond
                    # CPATH and SDKROOT; hash every variable the tools can read
                    # (NativeToolEnvironment) without persisting their values.
                    "environment": self._effective_environment_digest(scan_env),
                    "preprocessed": self._file_digest(preprocessed),
                    "dependencies": [
                        {"path": str(path), "sha256": self._cached_file_digest(path)} for path in dependencies
                    ],
                }
            key = hashlib.sha256(PlanJson.encoded(manifest)).hexdigest()
            with self._probe_lock:
                self._manifests[key] = manifest
            result.key = key
            result.reason = "validated"
        except OSError, ValueError:
            pass
        return result

    # A file stamped this close before an observed compile began may have
    # changed after it (DirectRecords.may_postdate). A number replaces that
    # rule with a fixed slack, for tests that write files just before building.
    OBSERVED_SLACK_NS: int | None = None
    OBSERVED_FLAGS = ("-MD", "-MF", "{depfile}", "-MT", "btrc-object", "-Xclang", "-header-include-file")
    OBSERVED_FLAGS += ("-Xclang", "{headers}", "-Xclang", "-fshow-skipped-includes")

    def _may_postdate(self, stamp_ns: int, started_ns: int) -> bool:
        if self.OBSERVED_SLACK_NS is None:
            return DirectRecords.may_postdate(stamp_ns, started_ns)
        return stamp_ns >= started_ns - self.OBSERVED_SLACK_NS

    def observable(self, command: list[str]) -> bool:
        """Whether `command` can report the files it reads as it compiles:
        a Clang driver, and no input the dependency rule cannot describe."""
        try:
            arguments = compile_inputs(command)
        except ValueError:
            return False
        if not DirectRecords.supports(arguments):
            return False
        tool = Path(command[0])
        driver = next((prefix for prefix in self._drivers if tuple(command[: len(prefix)]) == prefix), (str(tool),))
        version_rc, version_stdout = self._driver_version(driver)
        return not version_rc and "clang" in version_stdout.lower()

    def observed_key(
        self,
        command: list[str],
        source: Path,
        before: str,
        started_ns: int,
        reported: tuple[Path, Path],
        prelude: Sequence[str],
    ) -> tuple[str | None, str]:
        """The key of an object compiled by `command` while it reported the
        files it read (OBSERVED_FLAGS into `reported`), and why there is none.

        It is the ordinary key with the files' contents in place of the
        preprocessed text, which they determine. No probe computes it, so only
        a direct record written for it names the object. The source must
        still have the digest `before` it had when the compile started, and
        every other file must have been last changed before then, so the
        contents hashed now are the ones the compile read. A precompiled
        prelude is the unit's own leading lines: its header and the PCH built
        from it are dropped, and the files they read stay listed."""
        depfile, headers = reported
        try:
            dependencies = self._clang_dependencies(
                depfile.read_text(encoding="utf-8", errors="surrogateescape"),
                headers.read_text(encoding="utf-8", errors="surrogateescape"),
                source,
                self.cwd,
            )
            if prelude:
                if "-include-pch" in prelude:
                    built = Path(prelude[prelude.index("-include-pch") + 1]).absolute()
                    drop = {built, self.prelude_sources.get(built, built.with_suffix(".h"))}
                elif "-include" in prelude:
                    hdr = Path(prelude[prelude.index("-include") + 1]).absolute()
                    drop = {hdr, Path(f"{hdr}.gch")}
                else:
                    drop = set()
                dependencies = [path for path in dependencies if path not in drop]
            if source.absolute() not in dependencies:
                return None, "invalid-dependencies"
            if any(self._has_gch(path) for path in dependencies):
                return None, "unsupported-input"
            rows = []
            for path in dependencies:
                if path == source.absolute():
                    if self._cached_file_digest(path) != before:
                        return None, "inputs-changed"
                else:
                    status = path.stat()
                    if any(self._may_postdate(stamp, started_ns) for stamp in (status.st_mtime_ns, status.st_ctime_ns)):
                        return None, "inputs-changed"
                rows.append({"path": str(path), "sha256": self._cached_file_digest(path)})
            tool = Path(command[0])
            driver = next((prefix for prefix in self._drivers if tuple(command[: len(prefix)]) == prefix), (str(tool),))
            _, version_stdout = self._driver_version(driver)
            manifest = {
                "schema": self.SCHEMA,
                "target": self._target,
                "driver": str(tool),
                "compiler": {
                    "path": str(tool.resolve()),
                    "sha256": self._cached_file_digest(tool),
                    "version": version_stdout,
                },
                "arguments": compile_inputs(command),
                "cwd": str(self.cwd or Path.cwd()),
                "environment": self._environment_digest(command),
                "observed": "compile",
                "dependencies": rows,
            }
        except OSError, ValueError:
            return None, "unreadable-input"
        key = hashlib.sha256(PlanJson.encoded(manifest)).hexdigest()
        with self._probe_lock:
            self._manifests[key] = manifest
        return key, "validated"

    def restore_prebuilt(
        self, commands: list[tuple[list[str], Path, Path]], jobs: int
    ) -> list[NativeCompileResult | None]:
        """Restore verified objects or headers without preparing any misses."""
        from concurrent.futures import ThreadPoolExecutor

        if not commands or self._direct is None:
            return [None] * len(commands)
        probes = self._direct_find([(command, source) for command, source, _ in commands], jobs, restore_only=True)

        def restore_one(index: int) -> NativeCompileResult | None:
            probe = probes[index]
            if probe is None or probe.key is None or probe.object_digest is None:
                return None
            command, source, destination = commands[index]
            result = NativeCompileResult(str(source), command, str(destination))
            if self.restore_probe(probe, destination, result) != "hit":
                return None
            result.cache_key = probe.key
            result.cache_status = "hit"
            result.preprocessing_status = "direct-hit"
            return result

        if jobs == 1 or len(commands) == 1:
            return [restore_one(index) for index in range(len(commands))]
        with ThreadPoolExecutor(max_workers=min(jobs, len(commands))) as pool:
            return list(pool.map(restore_one, range(len(commands))))

    def holds(self, key: str | None) -> bool:
        """Whether an object is stored under `key`, before validating it."""
        suffix = ".json" if self.cwd is not None else ".o"
        return key is not None and (self.directory / f"{key}{suffix}").is_file()

    def restore_probe(self, probe: CacheProbe, path: Path, result: NativeCompileResult) -> str:
        if probe.key is None:
            return probe.reason
        return self.restore(probe.key, path, probe.object_digest, result=result)

    def restore(
        self, key: str, object_path: Path, object_digest: str | None = None, *, result: NativeCompileResult | None = None
    ) -> str:
        """Link the object stored under `key` to `object_path`. A direct
        record's `object_digest` stands for the stored manifest: the record
        was written for this key after the manifest was validated."""
        try:
            metadata = self.directory / f"{key}.json"
            if metadata.stat().st_size > MAX_PLAN_BYTES:
                return "invalid-manifest"
            if object_digest is not None:
                record = {"object-sha256": object_digest}
            else:
                record = json.loads(metadata.read_bytes())
            if object_digest is None and (not isinstance(record, dict) or record.get("inputs") != self._manifests[key]):
                return "invalid-manifest"
            digest = record.get("object-sha256")
            if not isinstance(digest, str) or not SHA256_DIGEST.fullmatch(digest):
                return "invalid-manifest"
            object_name = digest if self.cwd is not None else key
            cached = self.directory / f"{object_name}.o"
            if not self._restore_object(cached, object_path, digest):
                return "object-checksum-mismatch"
            if result is not None:
                result.object_digest = record["object-sha256"]
            if not self.read_only:
                with contextlib.suppress(OSError):
                    os.utime(cached)
                    os.utime(metadata)
        except FileNotFoundError:
            return "missing-entry"
        except OSError:
            return "unreadable-entry"
        except NativePlanError:
            raise
        except ValueError, RecursionError:
            return "invalid-manifest"
        return "hit"

    def _restore_object(self, cached: Path, path: Path, expected: str | None) -> bool:
        # The compiler may immediately write to this path after any miss.
        # Never let it write through a partial restore into a shared cache.
        try:
            os.link(cached, path)
        except OSError:
            with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
                staged = Path(tmp) / "object.o"
                copy_object(cached, staged)
                if self._file_digest(staged) != expected:
                    return False
                os.replace(staged, path)
                return True
        verified = False
        try:
            verified = self._file_digest(path) == expected
            return verified
        finally:
            if not verified:
                try:
                    path.unlink(missing_ok=True)
                except OSError as error:
                    raise NativePlanError(f"cannot detach an invalid cached object: {path}") from error

    def publish_unit(self, unit: NativeCompileResult, path: Path) -> None:
        started = time.perf_counter()
        unit.object_digest = self.store(unit.cache_key, path)
        unit.publication_status = "stored" if unit.object_digest is not None else "failed"
        unit.publication_s = time.perf_counter() - started

    def store(self, key: str, object_path: Path) -> str | None:
        try:
            # Unique staging names work for threads as well as processes. Publish
            # metadata last; a racing or interrupted pair only causes a miss.
            with tempfile.TemporaryDirectory(prefix=".publish-", dir=self.directory) as temporary:
                staged = Path(temporary) / "object.o"
                metadata = Path(temporary) / "object.json"
                copy_object(object_path, staged)
                digest = self._file_digest(staged)
                metadata.write_bytes(PlanJson.encoded({"inputs": self._manifests[key], "object-sha256": digest}))
                # A shared build can race another producer of different valid
                # bytes for the same inputs. Commit one manifest pointing at
                # immutable content so either complete generation can win.
                object_name = digest if self.cwd is not None else key
                os.replace(staged, self.directory / f"{object_name}.o")
                os.replace(metadata, self.directory / f"{key}.json")
                return digest
        except OSError:
            return None

    def remember(self, units: Sequence[NativeCompileResult], jobs: int) -> int:
        """Publish each newly validated lookup once, sharing the header scans."""
        if self._direct is None:
            return 0
        shared = self._shared.remember(units, jobs) if self._shared is not None else 0
        pending = {}
        for unit in units:
            if unit.cache_key is None or unit.preprocessing_status == "direct-hit":
                continue
            if unit.cache_status != "hit" and unit.publication_status != "stored":
                continue
            lookup = self._lookups.get(tuple(unit.command))
            if lookup is not None:
                pending.setdefault(lookup, unit)

        def write(lookup: str) -> bool:
            unit = pending[lookup]
            if self._record(lookup, unit):
                return True
            if unit.preprocessing_status == "observed" and not self._direct.recorded(lookup):
                # An observed object has no other lookup. Preprocess next time.
                self._direct.unrecordable(lookup)
            return False

        if jobs <= 1 or len(pending) <= 1:
            return shared + sum(map(write, pending))
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=min(jobs, len(pending))) as pool:
            return shared + sum(pool.map(write, pending))

    def _object_inputs(self, key: str, object_digest: str) -> tuple[str, list[tuple[str, str]]]:
        """Read and hash one manifest image, even during competing publication."""
        data = PlanJson.read_regular(self.directory / f"{key}.json")
        stored = json.loads(data, object_pairs_hook=PlanJson.unique_object, parse_constant=PlanJson.reject_constant)
        manifest = stored["inputs"]
        if stored["object-sha256"] != object_digest or hashlib.sha256(PlanJson.encoded(manifest)).hexdigest() != key:
            raise ValueError("object manifest does not match its receipt")
        if "dependencies" in manifest:
            files = [(row["path"], row["sha256"]) for row in manifest["dependencies"]]
        else:
            files = [(row[0], row[1]) for row in manifest["observed_inputs"]["buffers"]]
        return hashlib.sha256(data).hexdigest(), files

    def _record(self, lookup: str, unit: NativeCompileResult) -> bool:
        key = unit.cache_key
        if key is None or unit.object_digest is None:
            return False
        try:
            manifest_digest, files = self._object_inputs(key, unit.object_digest)
            expected = self._emitted_digests.get(unit.source)
            if expected and (str(Path(unit.source).absolute()), expected) not in files:
                # A source replaced after the prologue scan must not displace
                # the direct record of the revision that scan saw.
                return False
        except OSError, ValueError, TypeError, KeyError, IndexError, RecursionError:
            return False
        recorded = self._direct.record(
            self._runner, unit.command, Path(unit.source), lookup, key, unit.object_digest,
            manifest_digest, files,
        )
        if recorded and self._abi_directories:
            with contextlib.suppress(OSError, ValueError):
                hint = self._abi_hint(unit.command, expected)
                if hint is not None:
                    name, _, directory = hint
                    self._direct._publish(name, {"revision": directory.parent.name})
        return recorded

    def prune(self) -> None:
        cutoff = time.time() - self.KEEP_SECONDS
        if self._shared is not None:
            # Only one project needs to walk the global directory each day.
            marker = self._shared.directory / ".last-prune"
            with contextlib.suppress(OSError):
                if not marker.exists() or marker.lstat().st_mtime < time.time() - 24 * 3600:
                    marker.touch(exist_ok=True)
                    self._shared.prune()
        try:
            for entry in os.scandir(self.directory):
                if entry.name == "links" and entry.is_dir(follow_symlinks=False):
                    with os.scandir(entry.path) as receipts:
                        for receipt in receipts:
                            if (
                                receipt.name.startswith("link-v1-")
                                and receipt.name.endswith(".json")
                                and receipt.stat(follow_symlinks=False).st_mtime < cutoff
                            ):
                                Path(receipt.path).unlink(missing_ok=True)
                elif (
                    entry.name.endswith((".o", ".json")) or re.fullmatch(r"prelude-[0-9a-f]{64}\.h", entry.name)
                ) and entry.stat().st_mtime < cutoff:
                    Path(entry.path).unlink(missing_ok=True)
        except OSError:
            pass
        if self._direct is not None:
            self._direct.prune(cutoff)


def main(argv: Sequence[str] | None = None, *, process_workers: bool = False) -> int:
    parser = argparse.ArgumentParser(prog="btrc-native-plan")
    parser.add_argument("--plan", required=True, type=Path)
    parser.add_argument("--generated-c", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--cc", default=None)
    parser.add_argument("--cxx", default=None)
    parser.add_argument(
        "--frontend-command", help="the consumer's BTRC frontend argv, quoted as one argument; no shell is used"
    )
    parser.add_argument("--pkg-config", default="pkg-config")
    parser.add_argument("--report-json", type=Path, help="write successful build timings and operation counts")
    parser.add_argument("--jobs", type=int, default=None, help="parallel translation-unit builds (default: CPU count)")
    parser.add_argument("--debug-info", action="store_true", help="compile with -g so binaries carry source locations")
    parser.add_argument(
        "--object-cache",
        type=Path,
        default=None,
        help="reuse objects of unchanged translation units from this directory",
    )
    parser.add_argument(
        "--optimization",
        type=int,
        choices=range(4),
        default=2,
        help="native optimization level (default: 2; use 0 for unoptimized debugging)",
    )
    parser.add_argument(
        "--hot-optimization",
        type=int,
        choices=range(4),
        default=None,
        help="level for hot units: units with @realtime, @dsp or @gpu sources, --hot-path sources or library code",
    )
    parser.add_argument(
        "--hot-path",
        action="append",
        type=Path,
        default=[],
        help="a file or directory whose units are hot (repeatable; requires --hot-optimization)",
    )
    parser.add_argument(
        "--workspace-path",
        action="append",
        type=Path,
        default=[],
        help=(
            "a directory of sources being edited (repeatable; requires --hot-optimization); units holding no"
            " code from one, such as the standard library and the runtime, are hot too"
        ),
    )
    parser.add_argument(
        "--library",
        choices=("static", "shared"),
        default=None,
        help="build a static (.a) or shared (.dylib/.so) library instead of an executable",
    )
    parser.add_argument(
        "--install-name",
        default=None,
        help="shared library install_name (Darwin) or SONAME (ELF)",
    )
    parser.add_argument("--ar", default="ar", help="archiver executable for --library static")
    parser.add_argument(
        "--package-archive",
        action="append",
        default=[],
        metavar="ARCHIVE_DIR=LIB_PATH",
        help="link against a precompiled package archive directory and its compiled library binary (repeatable)",
    )
    parser.add_argument(
        "--compile-flag",
        action="append",
        default=[],
        help="additional flag passed to the C/C++/ObjC compiler (repeatable)",
    )
    parser.add_argument(
        "--link-flag",
        action="append",
        default=[],
        help="additional flag passed to the linker (repeatable)",
    )
    parser.add_argument("--codesign-identity", help="Darwin signing certificate name or SHA-1; '-' for ad-hoc")
    parser.add_argument("--codesign-keychain", type=Path, help="already-unlocked signing keychain")
    parser.add_argument(
        "--codesign-identifier", help="explicit signature identifier; otherwise preserve codesign defaults"
    )
    parser.add_argument("--codesign-tool", default="/usr/bin/codesign", help="Darwin signing executable")
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    normalized_argv: list[str] = []
    index = 0
    while index < len(raw_argv):
        token = raw_argv[index]
        if token == "--":
            normalized_argv.extend(raw_argv[index:])
            break
        if token in {"--compile-flag", "--link-flag"} and index + 1 < len(raw_argv):
            normalized_argv.append(f"{token}={raw_argv[index + 1]}")
            index += 2
            continue
        normalized_argv.append(token)
        index += 1
    arguments = parser.parse_args(normalized_argv)
    if arguments.codesign_identity is None and (
        arguments.codesign_keychain is not None
        or arguments.codesign_identifier is not None
        or arguments.codesign_tool != "/usr/bin/codesign"
    ):
        parser.error("codesign options require --codesign-identity")
    if arguments.install_name is not None and arguments.library != "shared":
        parser.error("--install-name requires --library shared")
    if (arguments.hot_path or arguments.workspace_path) and arguments.hot_optimization is None:
        parser.error("--hot-path and --workspace-path require --hot-optimization")
    hot_units = (
        HotUnits(arguments.hot_optimization, arguments.hot_path, arguments.workspace_path)
        if arguments.hot_optimization is not None
        else None
    )
    package_archives: list[tuple[Path, Path]] = []
    for entry in arguments.package_archive:
        archive_text, sep, lib_text = entry.partition("=")
        if not sep or not archive_text or not lib_text:
            parser.error("--package-archive must be formatted as ARCHIVE_DIR=LIB_PATH")
        package_archives.append((Path(archive_text), Path(lib_text)))
    signing = (
        DarwinSigning(
            arguments.codesign_identity,
            arguments.codesign_keychain,
            arguments.codesign_identifier,
            arguments.codesign_tool,
        )
        if arguments.codesign_identity is not None
        else None
    )
    try:
        builder = NativePlanBuilder(process_workers=process_workers)
        if arguments.library is not None:
            report = builder.build_library(
                plan_path=arguments.plan,
                generated_c=arguments.generated_c,
                output=arguments.output,
                shared=arguments.library == "shared",
                install_name=arguments.install_name,
                ar=arguments.ar,
                cc=arguments.cc,
                cxx=arguments.cxx,
                pkg_config=arguments.pkg_config,
                optimization=arguments.optimization,
                jobs=arguments.jobs,
                debug_info=arguments.debug_info,
                object_cache=arguments.object_cache,
                report_path=arguments.report_json,
                signing=signing,
                compile_flags=arguments.compile_flag,
                link_flags=arguments.link_flag,
                package_archives=package_archives,
                hot_units=hot_units,
            )
        else:
            report = builder.build(
                plan_path=arguments.plan,
                generated_c=arguments.generated_c,
                output=arguments.output,
                cc=arguments.cc,
                cxx=arguments.cxx,
                pkg_config=arguments.pkg_config,
                optimization=arguments.optimization,
                jobs=arguments.jobs,
                debug_info=arguments.debug_info,
                object_cache=arguments.object_cache,
                report_path=arguments.report_json,
                signing=signing,
                compile_flags=arguments.compile_flag,
                link_flags=arguments.link_flag,
                package_archives=package_archives,
                hot_units=hot_units,
                frontend=shlex.split(arguments.frontend_command) if arguments.frontend_command is not None else None,
            )
    except (NativePlanError, OSError) as error:
        sys.stderr.write(f"btrc-native-plan: error: {error}\n")
        return 1
    for warning in report.warnings:
        sys.stderr.write(f"btrc-native-plan: warning: {warning}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(process_workers=True))
