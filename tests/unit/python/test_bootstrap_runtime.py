"""The lowest runtime layer must compile independently of its own implementation."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from src.compiler.python import Compiler, CompilerOptions
from tests.harness.toolchains import RUN_TIMEOUT

ROOT = Path(__file__).resolve().parents[3]
PROVIDER = ROOT / "src/runtime/core/Bootstrap.btrc"
FLAGS = ["--bootstrap-runtime", "--strict-imports"]
DEPENDENCY = "--bootstrap-runtime requires self-contained functions without helpers, externals or indirect calls"
IMPORT = "--bootstrap-runtime requires one source without imports or native providers"


def _compile(command, source, output, *extra):
    return subprocess.run(
        [*command, *FLAGS, *extra, str(source), "-o", str(output)],
        cwd=ROOT,
        env={**os.environ, "BTRC_HOME": str(ROOT / "src")},
        capture_output=True,
        text=True,
        timeout=RUN_TIMEOUT,
    )


@pytest.mark.parametrize(
    ("provider", "exports", "imports"),
    [
        (PROVIDER, {"memcmp", "memmove", "strlen", "isdigit", "btrcBoundedSize"}, ()),
        (
            PROVIDER.with_name("Allocation.btrc"),
            {"safe_calloc", "safe_realloc"},
            (
                "allocation_failed", "allocation_record", "btrcBoundedSize", "runtime_fatal",
                "storage_calloc", "storage_free", "storage_realloc",
            ),
        ),
        (
            PROVIDER.with_name("ErrorPolicy.btrc"),
            {"copy_error_message", "error_keep", "error_take"},
            ("memmove",),
        ),
        (
            PROVIDER.with_name("StringRegistry.btrc"),
            {
                "string_registry_hash", "string_chain_rehash", "string_slab_slot", "string_large_release",
                "string_chain_prepare", "string_chain_resize", "string_chain_dispose",
                "string_table_double", "string_slab_register", "string_large_adopt",
                "string_batch_header", "string_slab_allocate", "string_batch_allocate",
                "string_batch_adopt", "string_batch_retain", "string_batch_release", "string_batch_length",
            },
            ("memcpy", "runtime_fatal", "safe_calloc", "safe_realloc", "storage_free", "storage_slab", "strlen"),
        ),
        (
            PROVIDER.with_name("ArcMetadata.btrc"),
            {"interface_lookup", "arc_header_valid"},
            ("strcmp",),
        ),
        (
            PROVIDER.with_name("CycleGraph.btrc"),
            {
                "cycle_graph_reset", "cycle_vertex", "cycle_discover", "cycle_construction_root",
                "cycle_connect", "cycle_visit", "cycle_construction_sample", "cycle_sample", "cycle_advance",
            },
            (),
        ),
        (PROVIDER.with_name("ValueHash.btrc"), {"hash_real", "hash_str"}, ()),
        (PROVIDER.with_name("StringPrimitives.btrc"), {"string_or_empty", "ascii_upper", "utf8_charlen", "parseLong"}, ()),
        (
            PROVIDER.with_name("CycleOwners.btrc"),
            {"cycle_owner_push", "cycle_owner_unlink", "cycle_owner_remove", "cycle_owner_reset"},
            (),
        ),
        (
            PROVIDER.with_name("CyclePolicy.btrc"),
            {
                "ptr_hash", "cycle_next_capacity", "cycle_reserve_capacity", "cycle_capacity_bytes",
                "cycle_next_epoch", "cycle_due", "cycle_budget_expired", "cycle_seed_limit",
                "cycle_probe", "cycle_insert", "cycle_lookup", "cycle_grow_index", "cycle_forget",
                "cycle_reset_index", "cycle_release_index", "cycle_reverse_add", "cycle_release_path",
                "cycle_defer_root", "cycle_take_roots", "cycle_enqueue", "cycle_dequeue",
                "cycle_transfer", "cycle_pending", "cycle_retirement_sample",
            },
            ("btrcBoundedSize", "runtime_fatal", "safe_calloc", "safe_realloc"),
        ),
        (
            PROVIDER.with_name("OwnedStrings.btrc"),
            {
                "substring", "capitalize", "zfill", "charLen", "integer_text", "ulongLongToString",
                "repeat", "strcat", "replace", "split", "charAt", "strdup",
            },
            (
                "strlen", "memcpy", "safe_realloc",
                "string_length", "string_alloc", "runtime_fatal", "safe_calloc", "ascii_upper",
                "ascii_lower", "ascii_space", "utf8_charlen", "btrcDigits",
            ),
        ),
    ],
)
def test_actual_bootstrap_provider_has_identical_c_and_preserves_abi(
    tmp_path, immutable_btrcc, provider, exports, imports
):
    flags = [flag for name in imports for flag in ("--runtime-import", name)]
    options = CompilerOptions(bootstrap_runtime=True, runtime_imports=imports)
    reference = Compiler().compile(provider.read_text(), str(provider), options)
    assert reference.successful, reference.failure
    assert reference.native_plan.as_dict()["packages"] == []
    assert not reference.ir_module.helper_decls
    assert not reference.ir_module.needs_runtime
    assert exports <= {fn.name for fn in reference.ir_module.function_defs}
    for command in ([sys.executable, "-m", "src.compiler.python.main"], [str(immutable_btrcc)]):
        output = tmp_path / f"{Path(command[0]).name}.c"
        completed = _compile(command, provider, output, "--no-stdlib", *flags)
        assert completed.returncode == 0, completed.stderr
        assert output.read_bytes() == reference.c_source.encode()
        assert "btrc_rt.h" not in reference.c_source
        assert "__btrc_source_memcmp" not in reference.c_source
        assert not (tmp_path / "btrc_rt.h").exists()


def test_allocation_provider_counts_successes_and_preserves_resized_bytes(selfhost_driver):
    executable = selfhost_driver(ROOT / "tests/unit/btrc/fixtures/AllocationPolicy.btrc")
    subprocess.run([str(executable)], check=True, timeout=RUN_TIMEOUT)


def test_error_policy_parks_the_first_exception_and_handles_overlap(selfhost_driver):
    executable = selfhost_driver(ROOT / "tests/unit/btrc/fixtures/ErrorPolicy.btrc")
    subprocess.run([str(executable)], check=True, timeout=RUN_TIMEOUT)


def test_interface_lookup_and_arc_header_states(selfhost_driver):
    executable = selfhost_driver(ROOT / "tests/unit/btrc/fixtures/ArcMetadataPolicy.btrc")
    subprocess.run([str(executable)], check=True, timeout=RUN_TIMEOUT)


def test_cycle_owner_queues_survive_dense_row_moves(selfhost_driver):
    executable = selfhost_driver(ROOT / "tests/unit/btrc/fixtures/CycleOwnerQueues.btrc")
    subprocess.run([str(executable)], check=True, timeout=RUN_TIMEOUT)


def test_cycle_graph_resumes_and_rechecks_ownership(selfhost_driver):
    executable = selfhost_driver(ROOT / "tests/unit/btrc/fixtures/CycleGraphCursor.btrc")
    subprocess.run([str(executable)], check=True, timeout=RUN_TIMEOUT)


@pytest.mark.parametrize("imports", [(), ("other",), ("reserve", "reserve"), ("reserve", "copy")])
def test_provider_imports_must_match_the_declared_lower_layer(tmp_path, immutable_btrcc, imports):
    source = tmp_path / "Provider.btrc"
    source.write_text("@noThrow\nchar* reserve(int size);\nchar* allocate() { return reserve(1); }\n")
    flags = [flag for name in imports for flag in ("--runtime-import", name)]
    for command in ([sys.executable, "-m", "src.compiler.python.main"], [str(immutable_btrcc)]):
        output = tmp_path / "out.c"
        result = _compile(command, source, output, *flags)
        assert result.returncode != 0
        assert result.stderr.strip() == "error: --runtime-import must match the provider's declared dependencies exactly"
        assert not output.exists()


def test_bootstrap_never_discovers_enclosing_packages(tmp_path, immutable_btrcc):
    # The package cannot resolve, and a build is not allowed to repair its lock.
    (tmp_path / "btrc.toml").write_text(
        'manifest-version = 1\n[package]\nname = "workspace"\n[dependencies]\nother = {path = "missing"}\n'
    )
    lock = tmp_path / "btrc.lock"
    lock.write_text("must stay untouched\n")
    source = tmp_path / "Leaf.btrc"
    source.write_text(
        '@noThrow\nint isdigit(int n) { return n >= 48 && n <= 57 ? 1 : 0; }\n'
        '@noThrow\nint digit(int n) { return isdigit(n); }\n'
        '@noThrow\nint decimal(int n) { return n / 10 + n % 10; }\n'
    )
    reference = Compiler().compile(source.read_text(), str(source), CompilerOptions(bootstrap_runtime=True))
    assert reference.successful, reference.failure
    assert lock.read_text() == "must stay untouched\n"
    output = tmp_path / "out.c"
    compiled = _compile([str(immutable_btrcc)], source, output)
    assert compiled.returncode == 0, compiled.stderr
    assert output.read_bytes() == reference.c_source.encode()
    assert lock.read_text() == "must stay untouched\n"


@pytest.mark.parametrize(
    ("body", "diagnostic"),
    [
        ('import "./missing.c"\nint f() { return 0; }', IMPORT),
        ('import "./missing.btrc"\nint f() { return 0; }', IMPORT),
        ('#include "missing.h"\nint f() { return 0; }', DEPENDENCY),
        ("int dynamic(int n, int d) { return n / d; }", DEPENDENCY),
        ("int overflow(int n) { return n % -1; }", DEPENDENCY),
        ('string format(int x) { return f"{x}"; }', DEPENDENCY),
        ("int external(int c) { return isdigit(c); }", DEPENDENCY),
        ("int loop(int n) { return loop(n + 1); }", "--bootstrap-runtime forbids recursive provider calls"),
        (
            "int first(int n) { return second(n); }\nint second(int n) { return first(n); }",
            "--bootstrap-runtime forbids recursive provider calls",
        ),
    ],
)
def test_bootstrap_refuses_an_implicit_dependency_before_emission(tmp_path, immutable_btrcc, body, diagnostic):
    source = tmp_path / "Invalid.btrc"
    source.write_text(body + "\n")
    for command in ([sys.executable, "-m", "src.compiler.python.main"], [str(immutable_btrcc)]):
        output = tmp_path / "out.c"
        completed = _compile(command, source, output)
        assert completed.returncode != 0
        assert completed.stderr.strip() == f"error: {diagnostic}"
        assert not output.exists()
        assert not (tmp_path / "btrc_rt.h").exists()


@pytest.mark.parametrize("flag", ["--batch-runtime", "--emit-ir", "--relaxed-imports"])
def test_bootstrap_api_prevents_an_unchecked_output_path(flag):
    from src.compiler.python.application.results import CompilerOutput

    settings = {
        "--batch-runtime": {"batch_runtime": True},
        "--emit-ir": {"output": CompilerOutput.IR},
        "--relaxed-imports": {"strict_imports": False},
    }
    result = Compiler().compile("", "Leaf.btrc", CompilerOptions(bootstrap_runtime=True, **settings[flag]))
    assert not result.successful
    assert "--bootstrap-runtime requires strict single-unit C output" in result.failure.message
