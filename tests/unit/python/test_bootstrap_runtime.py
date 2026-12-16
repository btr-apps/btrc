"""The lowest runtime layer must compile independently of its own implementation."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from src.compiler.python import Compiler, CompilerOptions
from src.compiler.python.runtime.catalog import RuntimeHelperCatalog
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
            PROVIDER.with_name("GpuValues.btrc"),
            {"gpu_add_Float4", "gpu_swizzle3_Int2", "gpu_mix_float", "gpu_div_UInt3", "gpu_dot_Float4"},
            (
                "binary16_to_float_bits", "binary16_from_float_bits", "bfloat16_to_float_bits",
                "bfloat16_from_float_bits", "gpu_uintBitsToFloat_uint", "gpu_floatBitsToUint_float",
                "pack_unorm8_channels", "decode_unorm8",
                "gpu_abs_float", "gpu_acos_float", "gpu_asin_float", "gpu_atan2_float",
                "gpu_atan_float", "gpu_ceil_float", "gpu_cos_float", "gpu_cosh_float",
                "gpu_countOneBits_int", "gpu_countOneBits_uint", "gpu_exp2_float", "gpu_exp_float",
                "gpu_floor_float", "gpu_fma_float", "gpu_log2_float", "gpu_log_float",
                "gpu_max_float", "gpu_min_float", "gpu_pow_float", "gpu_reverseBits_int",
                "gpu_reverseBits_uint", "gpu_round_float", "gpu_sin_float", "gpu_sinh_float",
                "gpu_sqrt_float", "gpu_tan_float", "gpu_tanh_float", "gpu_trunc_float",
            ),
        ),
        (
            PROVIDER.with_name("GpuScalar.btrc"),
            {
                "gpu_reverseBits_uint", "gpu_countOneBits_int", "binary16_to_float_bits",
                "binary16_from_float_bits", "bfloat16_from_float_bits", "pack_unorm8_channels", "decode_unorm8",
            },
            (),
        ),
        (
            PROVIDER.with_name("OsPolicy.btrc"),
            {"os_utf16_units", "os_stage_permissions", "os_bus_exchange", "encode_file_uri"},
            (
                "memcpy", "os_bus_recv", "os_bus_send", "os_getcwd_result", "os_program_read",
                "storage_free", "storage_realloc", "strlen",
            ),
        ),
        (
            PROVIDER.with_name("ProcessPolicy.btrc"),
            {"move_descriptor_outside_stdio", "process_prepare_pipe", "process_reset_signals"},
            (
                "process_bad_preservation", "process_cloexec", "process_close_error", "process_close_native",
                "process_close_one", "process_dup_cloexec", "process_fd_action", "process_restore_error",
                "process_signal_default",
            ),
        ),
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
                "string_standard_register", "string_standard_retain", "string_standard_release", "string_standard_length",
                "string_table_double", "string_slab_register", "string_large_adopt",
                "string_batch_header", "string_slab_allocate", "string_batch_allocate",
                "string_batch_adopt", "string_batch_retain", "string_batch_release", "string_batch_length",
            },
            ("memcpy", "runtime_fatal", "safe_calloc", "safe_realloc", "storage_free", "storage_slab", "strlen",
             "string_acquire_shard", "string_unlock_shard"),
        ),
        (
            PROVIDER.with_name("ArcMetadata.btrc"),
            {"interface_lookup", "arc_header_valid"},
            ("strcmp",),
        ),
        (
            PROVIDER.with_name("ArcWeak.btrc"),
            {
                "weak_find", "weak_owned", "weak_retain", "weak_release", "weak_begin_read",
                "weak_promote", "weak_load", "weak_load_slot", "weak_store", "weak_detach",
                "ui_thread_token", "ui_should_dispatch",
            },
            (
                "ptr_hash", "safe_calloc", "storage_free", "runtime_fatal",
                "weak_lock_bucket", "weak_unlock_bucket", "weak_lock_slot", "weak_unlock_slot",
                "weak_active_boxes", "weak_adjust_boxes", "weak_box_bytes", "weak_init_box",
                "weak_keep_box", "weak_drop_box", "weak_readers", "weak_admit", "weak_depart",
                "weak_mark", "weak_relax", "weak_biased", "weak_traced", "weak_enter", "weak_leave",
                "weak_live", "weak_local_owner", "weak_count", "weak_bias", "weak_pin",
                "weak_add_reference", "weak_clear_witness", "ui_raw_thread", "ui_registered_thread",
            ),
        ),
        (
            PROVIDER.with_name("CycleGraph.btrc"),
            {
                "cycle_graph_reset", "cycle_vertex", "cycle_discover", "cycle_construction_root",
                "cycle_connect", "cycle_visit", "cycle_construction_sample", "cycle_sample", "cycle_advance",
                "cycle_grow_vertices", "cycle_grow_edges", "cycle_witness_live", "cycle_externally_owned",
                "cycle_snapshot", "cycle_plan", "cycle_publish", "cycle_commit", "cycle_reclaim", "cycle_construction_plan",
                "cycle_defer_exit", "cycle_construction_reclaim",
            },
            (
                "safe_realloc", "cycle_reserve_capacity", "cycle_capacity_bytes", "runtime_fatal",
                "cycle_observe", "cycle_witness", "cycle_witness_state", "cycle_seen",
                "cycle_visit_fields", "cycle_expired", "forget_suspect", "cycle_publish_witness",
                "cycle_detach_slot", "cycle_queue_dead", "cycle_incoming_count", "abandon_fail",
                "cycle_construction_add", "cycle_invalidate_witness", "cycle_invalidate_epoch",
                "cycle_construction_drop", "cycle_construction_dead", "cycle_enqueue_partial",
            ),
        ),
        (PROVIDER.with_name("ValueHash.btrc"), {"hash_real", "hash_str"}, ()),
        (PROVIDER.with_name("StringPrimitives.btrc"), {"string_or_empty", "ascii_upper", "utf8_charlen", "parseLong"}, ()),
        (
            PROVIDER.with_name("CycleOwners.btrc"),
            {
                "cycle_owner_push", "cycle_owner_unlink", "cycle_owner_remove", "cycle_owner_reset",
                "cycle_eligible", "cycle_has_owner", "cycle_select",
            },
            ("cycle_owner_exited", "cycle_seed_row", "cycle_seed_limit", "forget_suspect"),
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
                "arc_cycle_step", "cycle_drain", "cycle_drain_batch",
                "cycle_incoming_count", "arc_incoming_teardown_pending", "cycle_reverse_search",
                "cycle_repair_witnesses", "cycle_seen", "cycle_walk_next",
            },
            (
                "btrcBoundedSize", "runtime_fatal", "safe_calloc", "safe_realloc", "arc_validate",
                "arc_clock", "cycle_expired", "cycle_candidates", "cycle_flush_request", "arc_auto_cycles_due",
                "cycle_additions", "cycle_collections", "cycle_topology_open", "cycle_frame_open", "cycle_defer_frame",
                "collect_cycles_once", "cycle_backoff", "cycle_continue", "cycle_resume", "cycle_destroy",
                "cycle_witness", "cycle_witness_state", "cycle_incoming", "cycle_repoint", "cycle_tearing_down",
            ),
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


def test_arc_drain_keeps_the_snapshot_collector_optional():
    catalog = RuntimeHelperCatalog()
    retirement = {row.name for row in catalog.definitions_for({"__btrc_arc_drain"})}
    collector = {"__btrc_arc_cycle_step", "__btrc_collect_cycles_once", "__btrc_cycle_commit"}
    assert {"__btrc_cycle_drain", "__btrc_cycle_destroy"} <= retirement
    assert collector.isdisjoint(retirement)
    assert collector <= {row.name for row in catalog.definitions_for({"__btrc_suspect"})}
    variants = {row.name: row for row in catalog.definitions_in_category("cycles")}
    assert variants["__btrc_cycle_drain_batch"].batch_c_source
    assert not variants["__btrc_cycle_drain_batch"].single_threaded_c_source
    for name in ("__btrc_cycle_drain", "__btrc_arc_cycle_step", "__btrc_cycle_commit"):
        assert variants[name].single_threaded_c_source
        assert not variants[name].batch_c_source


@pytest.mark.parametrize("provider", ["OsPolicy", "ProcessPolicy"])
def test_native_boundary_policy(selfhost_driver, provider):
    executable = selfhost_driver(ROOT / f"tests/unit/btrc/fixtures/{provider}.btrc")
    subprocess.run([str(executable)], check=True, timeout=RUN_TIMEOUT)


def test_allocation_provider_counts_successes_and_preserves_resized_bytes(selfhost_driver):
    executable = selfhost_driver(ROOT / "tests/unit/btrc/fixtures/AllocationPolicy.btrc")
    subprocess.run([str(executable)], check=True, timeout=RUN_TIMEOUT)


def test_error_policy_parks_the_first_exception_and_handles_overlap(selfhost_driver):
    executable = selfhost_driver(ROOT / "tests/unit/btrc/fixtures/ErrorPolicy.btrc")
    subprocess.run([str(executable)], check=True, timeout=RUN_TIMEOUT)


def test_interface_lookup_and_arc_header_states(selfhost_driver):
    executable = selfhost_driver(ROOT / "tests/unit/btrc/fixtures/ArcMetadataPolicy.btrc")
    subprocess.run([str(executable)], check=True, timeout=RUN_TIMEOUT)


def test_weak_box_reuse_promotion_replacement_and_dispatch(selfhost_driver):
    executable = selfhost_driver(ROOT / "tests/unit/btrc/fixtures/ArcWeakLifetime.btrc")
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


def test_bootstrap_does_not_read_sdk_symbols(monkeypatch):
    from src.compiler.python.frontend.sources import StdlibRepository

    def unexpected(*args):
        pytest.fail("isolated compilation reached the installed SDK")

    monkeypatch.setattr(StdlibRepository, "symbol_files", unexpected)
    monkeypatch.setattr(StdlibRepository, "prelude_files", unexpected)
    source = "size_t slots(size_t bytes) { return bytes / sizeof(void*); }"
    result = Compiler().compile(source, "Count.btrc", CompilerOptions(bootstrap_runtime=True))
    assert result.successful, result.failure
    assert "__btrc_div" not in result.c_source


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
