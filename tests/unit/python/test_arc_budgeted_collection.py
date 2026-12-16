"""A single suspect can reach more objects than one display slice can scan."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from src.compiler.python.runtime.catalog import RuntimeHelperCatalog
from tests.harness.toolchains import C_COMPILE_TIMEOUT, HOST_C_COMPILERS, requires_host_c_compiler
from tests.unit.python.asan_toolchain import asan_environment

ROOTS = {
    "__btrc_arc_abandon",
    "__btrc_arc_collect_idle",
    "__btrc_arc_frame_begin",
    "__btrc_arc_frame_end",
    "__btrc_arc_release",
    "__btrc_arc_replace_edge",
    "__btrc_arc_retain",
    "__btrc_cycle_state_cleanup",
    "__btrc_safe_calloc",
    "__btrc_suspect",
}
RUNTIME = "\n\n".join(helper.c_source for helper in RuntimeHelperCatalog().definitions_for(ROOTS))
HEADERS = r"""
#include <limits.h>
#include <stdint.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#if !defined(BTRC_SINGLE_THREADED) && !defined(_WIN32)
#include <pthread.h>
#endif

/* Advance past either budget at every sample. No sleeping or scheduler races. */
static long long ticks = 0;
#define BTRC_ARC_CLOCK_NS() (ticks += 1000000LL)
#define BTRC_ARC_CHECKS 1
#define CHECK(condition) do { if (!(condition)) { \
    fprintf(stderr, "line %d: %s\n", __LINE__, #condition); abort(); \
} } while (0)
"""

HARNESS = r"""
enum { length = 257 };
typedef struct Node {
    __btrc_arc_header header;
    struct Node** slots;
    int visits;
    int dependent;
} Node;

static int destroyed;
static const __btrc_arc_type node_type;
static void* access_slot(volatile void* raw, void* expected, void* next, int commit) {
    Node* volatile* slot = (Node* volatile*)raw;
    Node* old = *slot;
    if (commit && old == expected) *slot = (Node*)next;
    return old;
}

static void store(Node* owner, int index, Node* next, int adopt) {
    __btrc_arc_replace_edge(&owner->slots[index], access_slot, next, owner, &node_type, adopt);
}

static void visit_node(void* object, __btrc_field_visit_fn visit, void* context) {
    Node* node = (Node*)object;
    node->visits++;
    for (int i = 0; i < 2; i++)
        visit(&node->slots[i], access_slot, &node_type, context);
}

static void destroy_node(void* object) {
    Node* node = (Node*)object;
    if (node->dependent) CHECK(node->slots[1] != NULL);
    store(node, 0, NULL, 0);
    store(node, 1, NULL, 0);
    free(node->slots);
    free(node);
    destroyed++;
}

static const __btrc_arc_type node_type = {
    .visit = visit_node, .destroy = destroy_node
};

static Node* make_node(void) {
    Node* node = (Node*)__btrc_safe_calloc(1, sizeof(Node));
    node->header.rc = 1;
    node->header.type = &node_type;
    node->header.state = __BTRC_ARC_LIVE;
    node->slots = (Node**)__btrc_safe_calloc(2, sizeof(Node*));
    return node;
}

static Node* ring(int count) {
    Node* first = make_node();
    Node* last = first;
    for (int i = 1; i < count; i++) {
        Node* next = make_node();
        store(last, 0, next, 1);
        last = next;
    }
    store(last, 0, first, 1);
    __btrc_suspect(first, visit_node, destroy_node);
    return first;
}

static void test_frame_resume(void) {
    Node* root = ring(length);
    Node* dependent = make_node();
    dependent->dependent = 1;
    store(dependent, 1, make_node(), 1);
    store(root, 1, dependent, 1);
    CHECK(__btrc_arc_collect_idle(1) == 1);
    CHECK(root->visits == 1 && destroyed == 0 && __btrc_arc_snapshotting == 0);
    CHECK(__btrc_cycle_scratch.graph.scan == 32);
    /* Relocating slots changes no ownership counts. A saved address is stale. */
    Node** old = root->slots;
    root->slots = (Node**)__btrc_safe_calloc(4, sizeof(Node*));
    memcpy(root->slots, old, 2 * sizeof(Node*));
    free(old);

    Node* unrelated = make_node();
    store(unrelated, 0, make_node(), 1);
    store(unrelated, 0, NULL, 0);
    __btrc_arc_release(unrelated, &node_type);
    CHECK(destroyed == 2);
    __btrc_arc_frame_begin();
    __btrc_arc_frame_begin();
    CHECK(__btrc_arc_collect_idle(0) == 1);
    __btrc_arc_frame_end();
    CHECK(__btrc_cycle_scratch.graph.scan == 32);
    __btrc_arc_frame_end();
    CHECK(__btrc_cycle_scratch.graph.scan == 64 && root->visits == 1);
    for (int round = 0; round < length && (__btrc_suspect_index.count || __btrc_tls.arc_retired.head); round++) {
        __btrc_arc_frame_begin();
        __btrc_arc_frame_end();
    }
    CHECK(__btrc_suspect_index.count == 0 && destroyed == length + 4);
}

static void test_retirement_boundary(void) {
    int initial = destroyed;
    ring(length);
    int waiting = 0;
    for (int step = 0; step < length && destroyed == initial; step++) {
        waiting = __btrc_arc_collect_idle(1);
    }
    CHECK(destroyed > initial && destroyed < initial + length);
    CHECK(__btrc_suspect_index.count == 0);
    CHECK(waiting == initial + length - destroyed);
    CHECK(__btrc_tls.arc_deferred.head == NULL);
    CHECK(__btrc_tls.arc_retired.count == (unsigned long long)waiting);
    void* parked = __btrc_tls.arc_retired.head;

    /* Compiler flushes and unrelated synchronous destruction inside a
     * frame must not consume the interrupted cycle's queue. */
    __btrc_arc_frame_begin();
    int before = destroyed;
    __btrc_arc_release(make_node(), &node_type);
    __btrc_flush_cycles();
    CHECK(destroyed == before + 1);
    CHECK(__btrc_tls.arc_retired.head == parked);
    CHECK(__btrc_arc_collect_idle(0) == waiting);
    __btrc_arc_frame_end();
    CHECK(destroyed > before + 1);
    CHECK(__btrc_arc_collect_idle(0) == 0);
    CHECK(destroyed == initial + length + 1);
    CHECK(!__btrc_tls.arc_retired.head && !__btrc_tls.arc_retired.tail);
    CHECK(!__btrc_tls.arc_retired.count && !__btrc_tls.arc_retire_cleanup);
}

static void test_retirement_on_exit(void) {
    int initial = destroyed;
    ring(length);
    for (int step = 0; step < length && !__btrc_tls.arc_retired.head; step++) {
        __btrc_arc_collect_idle(1);
    }
    CHECK(__btrc_tls.arc_retired.head && __btrc_tls.arc_retire_cleanup);
    __btrc_arc_thread_state_cleanup();
    CHECK(destroyed == initial + length);
    CHECK(!__btrc_tls.arc_retired.count && !__btrc_tls.arc_retire_cleanup);
}

static void* unlink_first(void* raw) {
    Node* first = (Node*)raw;
    store(first, 0, NULL, 0);
#if !defined(BTRC_SINGLE_THREADED) && !defined(_WIN32)
    __btrc_arc_thread_state_finalize();
#endif
    return NULL;
}

static void test_deleted_frontier(void) {
    int initial = destroyed;
    Node* first = ring(length);
    /* The external root is beyond the bounded reverse witness walk. */
    Node* held = first;
    for (int i = 0; i < 128; i++) held = held->slots[0];
    __btrc_arc_retain(held);
    CHECK(__btrc_arc_collect_idle(1) == 1 && first->visits == 1);
#if !defined(BTRC_SINGLE_THREADED) && !defined(_WIN32)
    pthread_t worker;
    CHECK(pthread_create(&worker, NULL, unlink_first, first) == 0);
    CHECK(pthread_join(worker, NULL) == 0);
#else
    unlink_first(first);
#endif
    CHECK(destroyed == initial + 127);
    CHECK(__btrc_arc_collect_idle(0) == 0);
    CHECK(destroyed == initial + 127);
    __btrc_arc_release(held, &node_type);
    CHECK(destroyed == initial + length);
}

static void test_new_root_and_abandon(void) {
    int initial = destroyed;
    Node* root = ring(length);
    CHECK(__btrc_arc_collect_idle(1) == 1);
    __btrc_arc_retain(root);
    CHECK(__btrc_arc_collect_idle(0) == 0 && destroyed == initial);
    __btrc_arc_release(root, &node_type);
    CHECK(__btrc_arc_collect_idle(1) == 1);
    __btrc_arc_abandon(make_node());
    CHECK(__btrc_arc_collect_idle(0) == 0 && destroyed == initial + length + 1);
}

static void test_batches(void) {
    int initial = destroyed;
    for (int i = 0; i < 70; i++) ring(1);
    CHECK(__btrc_arc_collect_idle(1) == 38 && destroyed == initial + 32);
    CHECK(__btrc_arc_collect_idle(1) == 6 && destroyed == initial + 64);
    CHECK(__btrc_arc_collect_idle(0) == 0 && destroyed == initial + 70);
}

static void test_deferred_request(void) {
    int initial = destroyed;
    __btrc_arc_frame_begin();
    ring(1);
    CHECK(__btrc_arc_collect_idle(0) == 1 && destroyed == initial);
    __btrc_arc_frame_end();
    CHECK(__btrc_suspect_index.count == 0 && destroyed == initial + 1);
}

static void test_temporary_root(void) {
    int initial = destroyed;
    Node* first = ring(length);
    ring(length);
    CHECK(__btrc_arc_collect_idle(1) == 2);
    __btrc_arc_retain(first);
    /* A witness now proves the next vertex of the first ring live. The
     * other ring keeps the snapshot open after that path is pruned. */
    CHECK(__btrc_arc_collect_idle(1) == 2 && destroyed == initial);
    __btrc_arc_release(first, &node_type);
    CHECK(__btrc_arc_collect_idle(0) == 0 && destroyed == initial + 2 * length);
}

int main(void) {
    test_frame_resume();
    test_retirement_boundary();
    test_deleted_frontier();
    test_new_root_and_abandon();
    test_temporary_root();
    test_batches();
    test_deferred_request();
    test_retirement_on_exit();
    __btrc_cycle_state_cleanup();
    return 0;
}
"""


@requires_host_c_compiler
@pytest.mark.parametrize("compiler", HOST_C_COMPILERS, ids=lambda path: Path(path).name)
@pytest.mark.parametrize("single", [False, True], ids=["shared", "single"])
def test_collection_resumes_after_mutation(tmp_path: Path, compiler: str, single: bool) -> None:
    source = tmp_path / "budget.c"
    binary = tmp_path / "budget"
    source.write_text(f"{HEADERS}\n{RUNTIME}\n{HARNESS}\n")
    flags = ["-std=c11", "-O2", "-pedantic-errors", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function"]
    if single:
        flags.append("-DBTRC_SINGLE_THREADED=1")
    elif sys.platform != "win32":
        flags.append("-pthread")
    environment = asan_environment(compiler)
    build = subprocess.run(
        [compiler, *flags, str(source), "-o", str(binary)],
        capture_output=True,
        text=True,
        timeout=C_COMPILE_TIMEOUT,
        env=environment,
    )
    assert build.returncode == 0, build.stderr
    subprocess.run([str(binary)], check=True, timeout=15, env=environment)
