"""btrc shared libraries with `@export` functions, loaded by a foreign C program.

tests/native/shared_lib holds a fake Vulkan ICD and a second library that
declares the same internal names. Host.c loads both with dlopen or
LoadLibrary, runs the loader's handshake, resolves commands by name, calls
exports from its own threads and checks that nothing but the exports is
visible. The libraries are built through both frontends for the host and,
with zig's MinGW-w64 toolchain, as Windows DLLs whose export tables are read
here.
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.runtime.link_plan.native_plan import NativePlanBuilder, NativePlanError, NativePlanReader, SharedExports
from tests.harness.toolchains import configured_c_compiler
from tests.unit.python.native_import_fixtures import zig_libc
from tests.unit.python.test_crypto_runtime import _transpile_for
from tests.unit.python.test_network_runtime import _transpile

ROOT = Path(__file__).resolve().parents[3]
FIXTURE = ROOT / "tests" / "native" / "shared_lib"
RUN_TIMEOUT = 120
EXPORTS = {
    "FakeIcd": [
        "fake_icd_count_words",
        "fake_icd_label",
        "fake_icd_state",
        "vk_icdGetInstanceProcAddr",
        "vk_icdNegotiateLoaderICDInterfaceVersion",
    ],
    "Twin": ["twin_bump", "twin_label"],
}
SUFFIX = ".dylib" if sys.platform == "darwin" else ".so"
STRICT = ["-std=c11", "-pedantic-errors", "-Wall", "-Wextra", "-Werror"]

ENTRY_LIBRARY = """\
import Library.Media.Audio.ClapAbi;
import Library.Media.Audio.ClapStereoEffect;

@noThrow float fixtureLevel(double value) { return (float)value; }
@noThrow bool fixtureFirstBlock() { return true; }
const ClapText fixtureFeatures[] = {"audio-effect", "stereo", null};
const struct ClapStereoEffect fixture = {
    {clapStereoCount, clapStereoDescribe, clapStereoCreate},
    {{1u, 2u, 0u}, "test.fixture", "Fixture", "Test", "", "", "", "1", "Gain", fixtureFeatures},
    "Gain", 0.0, 2.0, 1.0, fixtureLevel, fixtureFirstBlock
};
@noThrow ClapExtension fixtureLookup(ClapText id) { return clapStereoFactory(id, &fixture); }
@export("clap_entry")
const struct ClapEntry clap_entry = {{1u, 2u, 0u}, clapStereoInit, clapStereoDeinit, fixtureLookup};
"""


class _Version(ctypes.Structure):
    _fields_ = [(name, ctypes.c_uint32) for name in ("major", "minor", "revision")]


class _Entry(ctypes.Structure):
    _fields_ = [
        ("version", _Version),
        ("init", ctypes.CFUNCTYPE(ctypes.c_bool, ctypes.c_char_p)),
        ("deinit", ctypes.CFUNCTYPE(None)),
        ("get_factory", ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_char_p)),
    ]


def _library(compiler: str, name: str, tmp_path: Path, request: pytest.FixtureRequest) -> Path:
    generated = tmp_path / f"{name}-{compiler}.c"
    _transpile(compiler, FIXTURE / f"{name}.btrc", generated, request)
    library = tmp_path / f"lib{name}-{compiler}{SUFFIX}"
    NativePlanBuilder().build_library(
        plan_path=generated.with_suffix(".json"), generated_c=generated, output=library, shared=True
    )
    return library


def _defined_dynamic_symbols(library: Path) -> list[str]:
    """The global symbols the library defines for a loader to find."""
    if sys.platform == "darwin":
        listed = subprocess.run(["nm", "-gU", str(library)], capture_output=True, text=True, check=True, timeout=30)
        return sorted(line.split()[-1].removeprefix("_") for line in listed.stdout.splitlines() if line.strip())
    listed = subprocess.run(
        ["nm", "-D", "--defined-only", str(library)], capture_output=True, text=True, check=True, timeout=30
    )
    return sorted(line.split()[-1] for line in listed.stdout.splitlines() if line.strip())


def _pe_exports(image: bytes) -> list[str]:
    """The names in a PE image's export table."""
    header = struct.unpack_from("<I", image, 0x3C)[0]
    assert image[header : header + 4] == b"PE\0\0"
    sections, optional_size = struct.unpack_from("<H12xH", image, header + 6)
    optional = header + 24
    directories = optional + (112 if struct.unpack_from("<H", image, optional)[0] == 0x20B else 96)
    export_rva = struct.unpack_from("<I", image, directories)[0]
    table = optional + optional_size

    def offset(rva: int) -> int:
        for index in range(sections):
            size, address, _, raw = struct.unpack_from("<IIII", image, table + 40 * index + 8)
            if address <= rva < address + max(size, 1):
                return raw + rva - address
        raise AssertionError(f"RVA {rva:#x} is in no section")

    if export_rva == 0:
        return []
    directory = offset(export_rva)
    count, names = struct.unpack_from("<I4xI", image, directory + 24)
    exported = []
    for index in range(count):
        start = offset(struct.unpack_from("<I", image, offset(names) + 4 * index)[0])
        exported.append(image[start : image.index(b"\0", start)].decode())
    return sorted(exported)


def test_libraries_are_the_same_c_and_plan_on_both_frontends(
    compiler: str, tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    """The plan lists the exports, sorted; btrcc writes the reference compiler's bytes."""
    for name, symbols in EXPORTS.items():
        generated = tmp_path / f"{name}-{compiler}.c"
        plan = _transpile(compiler, FIXTURE / f"{name}.btrc", generated, request)
        assert json.loads(plan.read_text())["exports"] == symbols
        defined = re.findall(r"^__BTRC_EXPORT .*?(\w+)\(.*\) \{$", generated.read_text(), re.MULTILINE)
        assert sorted(defined) == symbols
        if compiler == "btrc":
            reference = tmp_path / f"{name}-reference.c"
            reference_plan = _transpile("python", FIXTURE / f"{name}.btrc", reference, request)
            assert generated.read_bytes() == reference.read_bytes()
            assert plan.read_bytes() == reference_plan.read_bytes()


def test_loader_finds_one_immutable_data_symbol_with_private_callbacks(
    tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    """No main function or direct calls keep the table and its callbacks alive."""
    source = tmp_path / "Entry.btrc"
    source.write_text(ENTRY_LIBRARY)
    reference = tmp_path / "reference.c"
    generated = tmp_path / "entry.c"
    reference_plan = _transpile("python", source, reference, request)
    plan = _transpile("btrc", source, generated, request)
    assert reference.read_bytes() == generated.read_bytes()
    assert reference_plan.read_bytes() == plan.read_bytes()
    assert json.loads(plan.read_text())["exports"] == ["clap_entry"]
    definitions = re.findall(r"^__BTRC_EXPORT (.+)", generated.read_text(), re.MULTILINE)
    assert len(definitions) == 1 and definitions[0].startswith("const struct ClapEntry clap_entry = {")
    path = tmp_path / f"libentry{SUFFIX}"
    NativePlanBuilder().build_library(
        plan_path=plan, generated_c=generated, output=path, shared=True, compile_flags=STRICT
    )
    assert _defined_dynamic_symbols(path) == ["clap_entry"]
    library = ctypes.CDLL(str(path))
    entry = _Entry.in_dll(library, "clap_entry")
    assert (entry.version.major, entry.version.minor, entry.version.revision) == (1, 2, 0)
    assert entry.init(b"fixture")
    try:
        assert entry.get_factory(b"unknown") is None
        factory = entry.get_factory(b"clap.plugin-factory")
        assert factory
        count = ctypes.CFUNCTYPE(ctypes.c_uint32, ctypes.c_void_p).from_address(factory)
        assert count(factory) == 1
    finally:
        entry.deinit()


def test_host_loads_both_libraries_and_sees_only_their_exports(
    compiler: str, tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    """dlopen both, call every export from the host's threads, and find nothing else."""
    icd = _library(compiler, "FakeIcd", tmp_path, request)
    twin = _library(compiler, "Twin", tmp_path, request)
    assert _defined_dynamic_symbols(icd) == EXPORTS["FakeIcd"]
    assert _defined_dynamic_symbols(twin) == EXPORTS["Twin"]

    host = tmp_path / "host"
    built = subprocess.run(
        [*configured_c_compiler(), *STRICT, "-pthread", str(FIXTURE / "Host.c"), "-o", str(host), "-ldl"],
        capture_output=True,
        text=True,
        timeout=RUN_TIMEOUT,
    )
    assert built.returncode == 0, built.stderr
    ran = subprocess.run([str(host), str(icd), str(twin)], capture_output=True, text=True, timeout=RUN_TIMEOUT)
    assert (ran.returncode, ran.stdout, ran.stderr) == (0, "PASS\n", "")


@pytest.mark.parametrize("target", ["windows-x86_64", "windows-aarch64"])
def test_windows_dlls_export_only_the_marked_functions(
    compiler: str, target: str, tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    """MinGW-w64 DLLs carry exactly the @export names in their export tables."""
    triple = {"windows-x86_64": "x86_64-w64-windows-gnu", "windows-aarch64": "aarch64-w64-windows-gnu"}[target]
    environment = {
        **os.environ,
        "BTRC_CACHE_DIR": str(tmp_path / "cache"),
        "BTRC_HOME": str(ROOT / "src"),
        "BTRC_NATIVE_TARGET": triple,
        "BTRC_NATIVE_SYSROOT": str(zig_libc()),
    }
    for name, symbols in {**EXPORTS, "Entry": ["clap_entry"]}.items():
        source = tmp_path / f"{name}.btrc"
        if name == "Entry":
            source.write_text(ENTRY_LIBRARY)
        else:
            shutil.copyfile(FIXTURE / f"{name}.btrc", source)
        built = _transpile_for(compiler, source, target, request, environment)
        assert built.returncode == 0, built.stderr
        library = tmp_path / f"{name}.dll"
        with pytest.MonkeyPatch.context() as patched:
            patched.setenv("BTRC_NATIVE_TARGET", triple)
            patched.setenv("BTRC_NATIVE_SYSROOT", environment["BTRC_NATIVE_SYSROOT"])
            NativePlanBuilder().build_library(
                plan_path=source.with_suffix(".json"),
                generated_c=source.with_suffix(".c"),
                output=library,
                shared=True,
                compile_flags=STRICT,
            )
        assert _pe_exports(library.read_bytes()) == symbols


def test_plan_reader_accepts_only_sorted_distinct_c_identifiers() -> None:
    assert NativePlanReader._exports(["a", "b_2"]) == ("a", "b_2")
    for exports in ([], ["b", "a"], ["a", "a"], ["vk-icd"], [3]):
        with pytest.raises(NativePlanError):
            NativePlanReader._exports(exports)


def test_shared_link_flags_hide_everything_but_the_exports(tmp_path: Path) -> None:
    linux = SimpleNamespace(exports=("a", "b"), operating_system="linux")
    flags = SharedExports.link_flags(linux, False, tmp_path)
    assert flags == [f"-Wl,--version-script={tmp_path / 'exports.map'}"]
    assert (tmp_path / "exports.map").read_text() == "{\n  global:\n    a;\n    b;\n  local: *;\n};\n"
    apple = SimpleNamespace(exports=("a", "b"), operating_system="macos")
    assert SharedExports.link_flags(apple, True, tmp_path) == ["-Wl,-exported_symbol,_a", "-Wl,-exported_symbol,_b"]
    windows = SimpleNamespace(exports=("a",), operating_system="windows")
    assert SharedExports.link_flags(windows, False, tmp_path) == []
    assert SharedExports.link_flags(SimpleNamespace(exports=(), operating_system="web"), False, tmp_path) == []
    with pytest.raises(NativePlanError, match="cannot export C symbols"):
        SharedExports.link_flags(SimpleNamespace(exports=("a",), operating_system="web"), False, tmp_path)
