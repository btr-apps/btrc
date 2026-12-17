"""The lowest runtime layer must compile independently of its own implementation."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from src.compiler.codegen.providers import NATIVE_PROVIDERS, native_provider_source
from src.compiler.python import Compiler, CompilerOptions
from src.compiler.python.ir.nodes import IRHelperDecl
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
            {"gpu_at_Float3", "gpu_at_Matrix4x4", "gpu_add_Float4", "gpu_swizzle3_Int2", "gpu_mix_float", "gpu_div_UInt3", "gpu_dot_Float4"},
            (
                "binary16_to_float_bits", "binary16_from_float_bits", "bfloat16_to_float_bits",
                "bfloat16_from_float_bits", "gpu_uintBitsToFloat_uint", "gpu_floatBitsToUint_float",
                "gpu_discarded", "pack_unorm8_channels", "decode_unorm8",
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
        (PROVIDER.with_name("Utf8.btrc"), {"unicodeDecode"}, ()),
        (
            PROVIDER.with_name("OsPolicy.btrc"),
            {
                "os_utf16_units", "os_stage_permissions", "os_bus_exchange", "encode_file_uri",
                "os_open_utf8", "os_snapshot_kind", "os_stream_fields", "os_preferred_languages",
                "os_desktop_path", "os_apple_desktop", "os_console", "os_environment",
            },
            (
                "os_apple_executable", "os_bus_connect", "os_bus_recv", "os_bus_send", "os_bus_wait",
                "os_console_error", "os_console_flush", "os_console_write", "os_getenv", "string_length", "string_slice",
                "os_close_library", "os_getcwd_result", "os_hostname_read", "os_language_bind",
                "os_load_library", "os_load_symbol",
                "os_open_readonly", "os_open_wide", "os_program_read", "os_resolve_path",
                "os_stat_probe", "os_stream_observe", "os_workspace_bind",
                "posix_path_exists", "process_close_one", "storage_copy", "storage_free",
                "storage_realloc", "strlen", "unicodeDecode",
            ),
        ),
        (
            PROVIDER.with_name("ProcessPolicy.btrc"),
            {
                "process_finite_bound", "process_scan_bound", "close_descriptor_range", "close_descriptors_except",
                "process_preserves_valid", "close_descriptors_except_many", "move_descriptor_outside_stdio", "process_prepare_pipe",
                "process_watcher_close", "process_redirect", "process_reset_signals", "process_terminate_group",
                "process_watch_parent", "process_reap", "process_read_status", "controlling_terminal_descriptor",
                "process_count_threads", "process_exit_status", "descriptor_close_bound", "process_watch_requested",
                "process_install_streams", "process_launch_pipe", "process_attach_monitor", "process_spawn_apple",
                "process_linux_exec", "process_spawn_linux", "validate_executable_descriptor",
                "validate_working_directory_descriptor",
            },
            (
                "exec_signal_guard_begin", "exec_signal_guard_parent_end", "process_actions_destroy", "process_actions_init",
                "process_apple_start", "process_attributes_destroy", "process_attributes_init", "process_bad_preservation",
                "process_child_exit", "process_cloexec", "process_close_error", "process_close_native",
                "process_close_one", "process_current_pid", "process_descriptor_observe",
                "process_dup_cloexec", "process_exec_image",
                "process_fd_action", "process_fork", "process_monitor_queue", "process_monitor_sink",
                "process_native_limit", "process_pipe", "process_read_native", "process_restore_error",
                "process_set_group", "process_signal_default", "process_spawn_directory", "process_terminal_absent",
                "process_thread_entry", "process_wait_native", "process_arm_parent_watch", "process_write_native", "process_watch_event",
                "process_watch_register", "process_watch_signal", "terminal_foreground_group",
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
                "string_chain_prepare", "string_chain_resize", "string_chain_dispose", "string_standard_register",
                "string_standard_retain", "string_standard_release", "string_standard_length", "string_table_double",
                "string_slab_register", "string_large_adopt", "string_batch_header", "string_slab_allocate",
                "string_batch_allocate", "string_batch_adopt", "string_batch_retain", "string_batch_release",
                "string_batch_length", "string_acquire_shard", "string_unlock_shard", "string_standard_live_count",
            },
            (
                "memcpy", "runtime_fatal", "safe_calloc", "safe_realloc",
                "storage_free", "storage_slab", "string_lock_shard", "string_publish_bound",
                "string_publish_count", "string_read_bound", "string_release_shard", "string_shard_count",
                "string_shard_population", "strlen",
            ),
        ),
        (
            PROVIDER.with_name("ArcMetadata.btrc"),
            {
                "interface_lookup", "arc_header_valid", "interface_try_methods",
                "cycle_trace_descriptor", "cycle_locked_visiting", "cycle_visits_edges",
            },
            ("arc_type_of", "strcmp"),
        ),
        (
            PROVIDER.with_name("ArcWeak.btrc"),
            {
                "weak_find", "weak_owned", "weak_retain", "weak_release",
                "weak_begin_read", "weak_promote", "weak_load", "weak_load_slot",
                "weak_store", "weak_detach", "ui_thread_token", "ui_should_dispatch",
                "weak_shard_index", "weak_bucket_index", "weak_slot_index",
            },
            (
                "ptr_hash", "runtime_fatal", "safe_calloc", "storage_free",
                "ui_raw_thread", "ui_registered_thread", "weak_active_boxes", "weak_add_reference",
                "weak_adjust_boxes", "weak_admit", "weak_bias", "weak_biased",
                "weak_box_bytes", "weak_clear_witness", "weak_count", "weak_depart",
                "weak_drop_box", "weak_enter", "weak_increment", "weak_init_box",
                "weak_keep_box", "weak_leave", "weak_live", "weak_local_owner",
                "weak_lock_bucket", "weak_lock_object", "weak_lock_slot", "weak_mark",
                "weak_pin", "weak_readers", "weak_relax", "weak_resolve_owner",
                "weak_traced", "weak_unlock_bucket", "weak_unlock_object", "weak_unlock_slot",
                "weak_witness",
            ),
        ),
        (
            PROVIDER.with_name("CycleGraph.btrc"),
            {
                "cycle_reset_context", "cycle_capture_target",
                "cycle_visit_fields", "cycle_capture_edge", "cycle_dispose_capture", "cycle_detach_current",
                "cycle_grow_vertices", "cycle_grow_edges", "cycle_graph_reset",
                "cycle_same_callbacks", "cycle_suspect_move", "cycle_append_vertex",
                "cycle_discover", "cycle_construction_root", "cycle_connect", "cycle_capture_link", "cycle_partial_clear", "cycle_visit",
                "cycle_construction_sample", "cycle_sample", "cycle_advance", "cycle_witness_live",
                "cycle_externally_owned", "cycle_seed", "cycle_snapshot", "cycle_plan", "cycle_publish",
                "cycle_commit", "cycle_detach_slot", "cycle_reclaim", "cycle_begin", "cycle_collect_pass", "collect_cycles_once",
                "cycle_release_graph", "cycle_construction_plan", "cycle_defer_exit", "cycle_construction_reclaim",
                "cycle_dispose_snapshot",
                "cycle_try_gate",
            },
            (
                "arc_type_of", "cycle_lookup", "cycle_insert", "cycle_index_object",
                "abandon_fail", "arc_unregister_incoming", "cycle_eligible", "cycle_select", "cycle_selection_complete",
                "cycle_borrow_snapshot", "cycle_candidates",
                "cycle_callbacks_for", "cycle_capacity_bytes", "cycle_reset_index", "cycle_close_gate", "cycle_construction_dead",
                "cycle_defer_frame", "cycle_detach_counts", "cycle_dispose_prepare", "cycle_drop_partial",
                "cycle_enqueue_partial", "cycle_expired", "cycle_flush_pending", "cycle_gate_busy",
                "cycle_gate_check", "cycle_gate_lock", "cycle_incoming_count", "cycle_invalidate_epoch",
                "cycle_invalidate_witness", "cycle_is_collecting", "cycle_leave_gate", "cycle_locked_threaded",
                "cycle_observe", "cycle_owner_ready", "cycle_publish_witness", "cycle_queue_dead",
                "cycle_prepare_reclaim", "cycle_reserve_capacity", "cycle_seen", "cycle_set_collecting",
                "cycle_set_flush", "cycle_snapshot_enter", "cycle_snapshot_leave", "cycle_topology_open",
                "cycle_wait_mutators", "cycle_witness", "cycle_witness_state",
                "forget_suspect", "runtime_fatal", "safe_realloc",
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
                "cycle_lock_set", "cycle_edge_change", "cycle_delete_owner", "cycle_adopted_root",
                "cycle_drop_local", "cycle_classify_drop", "cycle_scope_enter", "cycle_scope_leave",
                "cycle_require_unowned", "arc_topology_cleanup",
                "cycle_enqueue", "cycle_dequeue", "cycle_transfer", "cycle_pending",
                "cycle_retirement_sample", "ptr_hash", "cycle_next_capacity", "cycle_reserve_capacity",
                "cycle_capacity_bytes", "cycle_next_epoch", "cycle_due", "cycle_seed_limit",
                "cycle_budget_expired", "arc_cycle_step", "cycle_drain", "cycle_drain_batch",
                "cycle_reset_index", "cycle_release_index", "cycle_probe", "cycle_lookup",
                "cycle_grow_index", "cycle_insert", "cycle_defer_root", "cycle_take_roots",
                "cycle_forget", "cycle_reverse_add", "cycle_release_path", "cycle_release_suspects",
                "cycle_add_suspect", "cycle_repoint", "cycle_register_incoming", "cycle_unregister_incoming",
                "cycle_release_incoming", "cycle_drain_idle", "cycle_finish_thread", "cycle_incoming_count",
                "arc_incoming_teardown_pending", "cycle_release_candidate", "cycle_reverse_search", "cycle_repair_witnesses",
                "cycle_seen", "cycle_walk_next", "cycle_walk_locked", "arc_retain",
                "arc_retain_edge", "arc_adopt_edge", "arc_try_retain", "arc_try_retain_edge",
                "arc_try_adopt_edge", "collect_cycles", "poll_cycles", "flush_cycles",
                "program_cycle_boundary", "cycle_present", "cycle_idle", "cycle_slot_batch",
                "arc_stage_edge", "cycle_slot_replace", "cycle_slot_replace_leaf", "cycle_slot_result",
                "cycle_run_destroy", "cycle_dispose", "cycle_prepare_drain", "cycle_start_drain", "cycle_run_batch",
                "cycle_restore_drain", "cycle_release_thread", "cycle_finish_runtime", "cycle_release_owners",
                "cycle_delete_commit", "cycle_delete_result", "cycle_abandon_batch", "cycle_abandon_exits",
                "arc_abandon_many", "cycle_abandon_queue", "cycle_abandon_leaf", "cycle_abandon_object",
                "cycle_lock_wait", "cycle_slot_hash", "cycle_bias_settle", "cycle_take_objects",
                "cycle_drop_objects", "cycle_mutator_enter", "cycle_mutator_leave", "cycle_gate_check",
                "cycle_enter_topology", "cycle_leave_topology", "cycle_leave_batch", "cycle_snapshot_enter",
                "cycle_snapshot_leave", "arc_sample_candidate", "cycle_walk_external", "cycle_release_cached",
                "cycle_release_probe", "cycle_release_pinned", "cycle_release_single",
                "cycle_release_recheck", "cycle_release_remaining", "cycle_release_bias", "cycle_release_local_edges",
                "cycle_stack_destroy", "cycle_stack_release", "cycle_retain_refused", "cycle_retain_batch", "cycle_increment",
                "cycle_retain_root", "arc_prepare_edge", "cycle_retain_counts", "cycle_adopt_shared",
                "cycle_adopt_locked", "cycle_retain_edge", "cycle_adopt_edge", "cycle_check_header",
                "cycle_track_incoming", "cycle_unlink_edge", "cycle_invalidate", "arc_forget_terminal",
                "cycle_clear_root", "cycle_expire_root", "cycle_finish_terminal", "cycle_finish_leaf",
                "cycle_require_live", "cycle_drop_bias", "cycle_keep_bias", "cycle_nominate",
                "cycle_submit", "cycle_remove_suspect", "cycle_observe_root", "cycle_index_object",
                "cycle_drop_partial", "cycle_selection_complete", "cycle_prepare_reclaim",
                "cycle_locked_counts", "cycle_locked_leaf", "cycle_locked_drain", "cycle_locked_release",
                "cycle_locked_suspect", "cycle_locked_unlock", "cycle_locked_merge", "arc_release_impl", "cycle_locked_stripe",
                "cycle_fast_descriptor", "cycle_fast_try", "cycle_fast_recheck", "cycle_fast_release",
                "cycle_fast_single", "cycle_fast_edge", "cycle_fast_bias_drop", "cycle_fast_locked",
                "cycle_fast_acyclic", "cycle_fast_single_leaf", "cycle_host_acquire", "cycle_host_stripe",
                "cycle_host_sweep", "cycle_host_lookup", "cycle_host_register", "cycle_host_drain",
                "cycle_host_key_ready", "cycle_claim_destroy",
                "cycle_host_merge", "cycle_host_queue", "cycle_ref_validate", "cycle_ref_owned",
                "cycle_ref_private", "cycle_ref_try", "cycle_ref_retain", "cycle_ref_local_edges",
                "cycle_ref_shared_edges", "cycle_stack_retain", "cycle_stack_prepare", "cycle_stack_local",
                "cycle_stack_detach", "cycle_stack_batch", "cycle_stack_claim", "cycle_swap_require",
                "cycle_swap_batch", "cycle_swap_begin", "cycle_swap_refused", "cycle_swap_leave",
                "cycle_swap_graph", "cycle_swap_leaf", "cycle_dispose_retire", "cycle_dispose_batch",
                "cycle_dispose_unique", "cycle_dispose_delete", "cycle_final_run",
                "cycle_final_exit", "cycle_final_batch", "cycle_final_thread", "cycle_final_storage",
                "cycle_final_idle", "cycle_final_owners",
                "cycle_publish_witness", "cycle_detach_counts", "cycle_queue_dead",
                "cycle_witness_state", "cycle_ref_bias_state", "cycle_partial_owner", "cycle_suspect_external",
                "cycle_expired", "cycle_flush_request", "cycle_defer_frame",
            },
            (
                "abandon_fail", "arc_abandon_graph", "arc_abandon_queue_drain", "arc_topology_leave", "arc_adopt_edge_checked", "arc_auto_cycles_due",
                "arc_clock", "arc_drain", "arc_edge_counts", "arc_header_valid",
                "arc_lock_objs", "arc_record_walk", "arc_register_incoming", "arc_release_acyclic",
                "arc_retain_checked", "arc_retain_edge_checked", "arc_reverse_proves_live",
                "arc_stopped", "arc_unregister_incoming", "arc_validate", "btrcBoundedSize",
                "collect_cycles_once", "cycle_abandon_drop", "cycle_abandon_exit", "cycle_abandon_stage",
                "cycle_abandon_take", "cycle_additions", "cycle_adopt_target",
                "cycle_backoff", "cycle_bias_balance", "cycle_bias_drop_live",
                "cycle_bias_exchange", "cycle_bias_load", "cycle_bias_sample", "cycle_bias_store",
                "cycle_candidates", "cycle_destroy_pinned",
                "cycle_clear_total", "cycle_collections", "cycle_continue", "cycle_count_pass",
                "cycle_delete_clear", "cycle_delete_retire", "cycle_delete_root", "cycle_destroy", "cycle_destructor",
                "cycle_detach_visitor", "cycle_dispose_clear_witness", "cycle_dispose_close", "cycle_dispose_open",
                "cycle_dispose_unlink", "cycle_drain_adoption", "cycle_drop_edges", "cycle_drop_root",
                "cycle_edge_begin", "cycle_edge_references", "cycle_edge_root", "cycle_edge_witness",
                "cycle_enter_stripe", "cycle_exit_owner", "cycle_expire_witness",
                "cycle_fast_edges", "cycle_fast_exchange", "cycle_fast_owner", "cycle_fast_queue",
                "cycle_fast_ready", "cycle_fast_refs", "cycle_final_depart", "cycle_final_graph",
                "cycle_final_park", "cycle_final_track", "cycle_flush_requested", "cycle_forget_locked",
                "cycle_frame_due", "cycle_frame_open", "cycle_frame_requested", "cycle_gate_active",
                "cycle_gate_busy", "cycle_gate_lock", "cycle_gate_try", "cycle_host_balance", "cycle_host_create_key",
                "cycle_host_detach",
                "cycle_host_drop", "cycle_host_embedded", "cycle_host_exited", "cycle_host_head",
                "cycle_host_held", "cycle_host_install_page", "cycle_host_missing_owner", "cycle_host_next_stripe",
                "cycle_host_payload", "cycle_host_prepare", "cycle_host_publish", "cycle_host_push",
                "cycle_host_read_context", "cycle_host_read_page", "cycle_host_reserve", "cycle_host_share",
                "cycle_host_topology", "cycle_host_transfer", "cycle_host_try", "cycle_host_waiting",
                "cycle_mark_destroy",
                "cycle_in_suspects", "cycle_incoming", "cycle_invalidate_epoch", "cycle_is_collecting",
                "cycle_leave_gate", "cycle_leave_stripe", "cycle_locked_apply", "cycle_locked_deferred",
                "cycle_locked_drop", "cycle_locked_edge", "cycle_locked_epoch", "cycle_locked_forget",
                "cycle_locked_keep", "cycle_locked_pin", "cycle_locked_queue", "cycle_locked_queued",
                "cycle_locked_search", "cycle_locked_tag", "cycle_locked_threaded", "cycle_locked_validate",
                "cycle_locked_visiting", "cycle_mutation_active", "cycle_mutator_claim", "cycle_mutator_release",
                "cycle_next_merge", "cycle_notify_change", "cycle_object_lock", "cycle_release_counts",
                "cycle_partial_clear", "cycle_relaxed_edges", "cycle_partial_merge",
                "cycle_pause", "cycle_poll_merges", "cycle_publish_edge",
                "cycle_publish_membership", "cycle_publish_shutdown", "cycle_publish_step", "cycle_queue_adoption", "cycle_queue_terminal",
                "cycle_record_total", "cycle_ref_add_edge", "cycle_ref_add_root", "cycle_ref_bias",
                "cycle_ref_claim", "cycle_ref_exchange", "cycle_ref_init",
                "cycle_request_flush", "cycle_reset_owner", "cycle_reset_root",
                "cycle_resume", "cycle_retain_publish", "cycle_retain_raise", "cycle_retain_state",
                "cycle_retain_type",
                "cycle_set_flush", "cycle_shutdown_started", "cycle_slot_access", "cycle_slot_adopt",
                "cycle_slot_drop", "cycle_slot_increment", "cycle_slot_lock_target", "cycle_slot_merge_leaf",
                "cycle_slot_state", "cycle_slot_unlink_leaf", "cycle_slot_validate", "cycle_snapshot_intent",
                "cycle_snapshot_publish", "cycle_snapshot_waiting", "cycle_stack_clear",
                "cycle_stack_drop", "cycle_stack_enter", "cycle_stack_leave", "cycle_stack_live",
                "cycle_stack_share", "cycle_stack_store", "cycle_stack_suspect", "cycle_store_witness",
                "cycle_stripe_busy", "cycle_submit_locked", "cycle_suppress_hook",
                "cycle_suspect_move", "cycle_suspect_owner", "cycle_suspect_shared", "cycle_suspect_store",
                "cycle_suspect_unlink", "cycle_swap_drop", "cycle_swap_lock", "cycle_swap_unlock",
                "cycle_swap_valid", "cycle_take_block", "cycle_take_context", "cycle_take_merges",
                "cycle_tearing_down", "cycle_thread_stripe", "cycle_topology_claim", "cycle_topology_count",
                "cycle_topology_drop", "cycle_topology_flush", "cycle_topology_open", "cycle_topology_waiting",
                "cycle_trace_descriptor", "cycle_unbias_locked", "cycle_uncaught", "cycle_validate_retained",
                "cycle_visits_edges", "cycle_wait_host", "cycle_wait_mutators", "cycle_walk_current",
                "cycle_walk_epoch", "cycle_walk_references", "cycle_walk_mark", "cycle_walk_observe",
                "cycle_walk_pin", "cycle_walk_protect", "cycle_walk_publish", "cycle_walk_trylock",
                "cycle_walk_unlock", "cycle_walk_unpin", "cycle_watch_candidates", "cycle_witness",
                "error_keep", "error_raise", "forget_suspect",
                "error_take", "runtime_fatal", "safe_calloc", "safe_realloc",
                "storage_free",
            ),
        ),
        (
            PROVIDER.with_name("OwnedStrings.btrc"),
            {
                "substring", "capitalize", "zfill", "charLen",
                "integer_text", "ulongLongToString", "repeat", "strcat",
                "replace", "split", "charAt", "strdup",
                "string_alloc", "doubleToString", "floatToString", "longDoubleToString",
            },
            (
                "ascii_lower", "ascii_space", "ascii_upper", "btrcDigits",
                "memcpy", "runtime_fatal", "safe_calloc", "safe_realloc",
                "string_format_double", "string_format_long_double", "string_length", "string_storage",
                "strlen", "utf8_charlen",
            ),
        ),
        (
            PROVIDER.with_name("ThreadPolicy.btrc"),
            {
                "thread_prepare", "thread_complete", "thread_cancel_start", "thread_take",
                "thread_enter_foreign", "thread_leave_foreign",
            },
            (
                "arc_thread_state_cleanup", "copy_error_message", "runtime_fatal", "safe_realloc",
                "storage_copy", "storage_free",
            ),
        ),
        (
            PROVIDER.with_name("MutexPolicy.btrc"),
            {
                "mutex_validate", "mutex_copy_context", "mutex_initialize", "mutex_retain_value",
                "mutex_release_value", "mutex_arc_retain", "mutex_arc_release", "mutex_arc_finalize",
                "mutex_string_retain", "mutex_string_release", "mutex_val_get", "mutex_val_set",
                "mutex_enter", "mutex_finish", "mutex_snapshot", "mutex_exchange",
            },
            (
                "arc_release", "arc_release_edge", "arc_retain", "arc_retain_edge",
                "arc_topology_begin", "arc_topology_leave", "arc_unlink_edge", "mutex_dispose_lock",
                "flush_cycles", "mutex_lock", "mutex_state", "string_release", "string_retain",
                "mutex_unlock", "runtime_fatal", "safe_realloc", "storage_copy",
                "storage_free",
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


@pytest.mark.parametrize("provider", sorted(NATIVE_PROVIDERS), ids=lambda path: Path(path).stem)
def test_native_provider_emits_identical_c(provider, tmp_path, immutable_btrcc):
    text, imports, _ = native_provider_source(ROOT, provider)
    source = tmp_path / Path(provider).name
    source.write_text(text, encoding="utf-8")
    reference = Compiler().compile(
        text, str(source), CompilerOptions(bootstrap_runtime=True, runtime_imports=imports)
    )
    assert reference.successful, reference.failure
    output = source.with_suffix(".c")
    flags = [flag for name in imports for flag in ("--runtime-import", name)]
    result = _compile([str(immutable_btrcc)], source, output, "--no-stdlib", *flags)
    assert result.returncode == 0, result.stderr
    assert output.read_bytes() == reference.c_source.encode()


def test_bootstrap_atomic_proves_lock_freedom_in_both_stages(tmp_path, immutable_btrcc):
    source = tmp_path / "Signals.btrc"
    source.write_text(
        "@noThrow int observe(int next) {\n"
        "    Atomic<int> word;\n"
        "    word.init(0);\n"
        "    word.store(next, MemoryOrder.RELEASE);\n"
        "    return word.load(MemoryOrder.ACQUIRE);\n"
        "}\n"
    )
    outputs = []
    for command in ([sys.executable, "-m", "src.compiler.python.main"], [str(immutable_btrcc)]):
        output = tmp_path / f"{Path(command[0]).name}.c"
        result = _compile(command, source, output, "--no-stdlib")
        assert result.returncode == 0, result.stderr
        outputs.append(output.read_bytes())
    assert outputs[0] == outputs[1]
    assert b"stdatomic.h" in outputs[0]
    assert b"atomic_init(" in outputs[0]
    assert b"ATOMIC_INT_LOCK_FREE" in outputs[0]
    assert b"memory_order_release" in outputs[0] and b"memory_order_acquire" in outputs[0]


def test_bootstrap_anonymous_enum_is_self_contained_in_both_stages(tmp_path, immutable_btrcc):
    source = tmp_path / "Constants.btrc"
    source.write_text(
        "enum { FirstSlot = 3, NextSlot };\n"
        "enum { ReservedSlot = 7 };\n"
        "@noThrow\nint first_free(int used) { return used == ReservedSlot ? NextSlot : FirstSlot; }\n"
    )
    outputs = []
    for command in ([sys.executable, "-m", "src.compiler.python.main"], [str(immutable_btrcc)]):
        output = tmp_path / f"{Path(command[0]).name}.c"
        result = _compile(command, source, output, "--no-stdlib")
        assert result.returncode == 0, result.stderr
        outputs.append(output.read_bytes())
    assert outputs[0] == outputs[1]
    assert b"enum {" in outputs[0] and b"typedef enum" not in outputs[0]
    assert b"btrc_rt.h" not in outputs[0]
    assert not (tmp_path / "btrc_rt.h").exists()


@pytest.mark.parametrize("width", ["uint32_t", "uint64_t"])
def test_unsigned_bootstrap_division_requires_a_stable_nonzero_operand(tmp_path, immutable_btrcc, width):
    source = tmp_path / "Quotient.btrc"
    body = (
        f"@noThrow @realtime uint64_t quotient(uint64_t bytes, {width} stride) {{\n"
        f"    {width} divisor = stride;\n"
        "    if (divisor == 0) { return 0u; }\n"
        "    return bytes / divisor;\n"
        "}\n"
    )
    outputs = []
    for command in ([sys.executable, "-m", "src.compiler.python.main"], [str(immutable_btrcc)]):
        output = tmp_path / f"{Path(command[0]).name}.c"
        source.write_text(body)
        result = _compile(command, source, output, "--no-stdlib")
        assert result.returncode == 0, result.stderr
        outputs.append(output.read_bytes())
        source.write_text(body.replace("return bytes", "divisor = 0; return bytes"))
        rejected = _compile(command, source, output, "--no-stdlib")
        assert rejected.returncode != 0
        assert "checked '/' operator" in rejected.stderr
    assert outputs[0] == outputs[1]
    assert b"__btrc_div" not in outputs[0]


def test_single_threaded_leaf_release_omits_threaded_drop_classification():
    rows = {row.name: row for row in RuntimeHelperCatalog().definitions_in_category("cycles")}

    def reachable(*, single_threaded):
        seen = set()
        pending = ["__btrc_arc_release_acyclic"]
        while pending:
            name = pending.pop()
            if name in seen or name not in rows:
                continue
            seen.add(name)
            row = rows[name]
            dependencies = row.single_threaded_depends_on if single_threaded else None
            pending.extend(row.depends_on if dependencies is None else dependencies)
        return seen

    assert "__btrc_cycle_classify_drop" in reachable(single_threaded=False)
    assert "__btrc_cycle_classify_drop" not in reachable(single_threaded=True)
    assert not rows["__btrc_arc_header_valid"].batch_c_source
    assert "__btrc_arc_header_valid" not in rows["__btrc_arc_validate"].batch_c_source


def test_arc_drain_keeps_the_snapshot_collector_optional():
    catalog = RuntimeHelperCatalog()
    retirement = {row.name for row in catalog.definitions_for({"__btrc_arc_drain"})}
    collector = {"__btrc_arc_cycle_step", "__btrc_collect_cycles_once", "__btrc_cycle_commit"}
    assert {"__btrc_cycle_drain", "__btrc_cycle_destroy"} <= retirement
    assert collector.isdisjoint(retirement)
    assert collector <= {row.name for row in catalog.definitions_for({"__btrc_suspect"})}
    variants = {row.name: row for row in catalog.definitions_in_category("cycles")}
    batch = variants["__btrc_cycle_drain_batch"]
    assert IRHelperDecl.runtime_source(batch, batch_runtime=True)
    assert not IRHelperDecl.runtime_source(batch, batch_runtime=False, single_threaded_runtime=True)
    for name in ("__btrc_cycle_drain", *collector):
        row = variants[name]
        assert IRHelperDecl.runtime_source(row, batch_runtime=False)
        assert IRHelperDecl.runtime_source(row, batch_runtime=False, single_threaded_runtime=True)
        assert not IRHelperDecl.runtime_source(row, batch_runtime=True)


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
