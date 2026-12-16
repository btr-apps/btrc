"""Biased reference counting correctness, concurrency, and sanitizer tests."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from src.compiler.python.application.compiler import Compiler
from src.compiler.python.application.results import CompilerOptions
from src.compiler.python.runtime.catalog import RuntimeHelperCatalog
from tests.harness.toolchains import HOST_C_COMPILERS, requires_host_c_compiler, sanitizer_clang

_REQUIRED_HELPERS = {
    "__btrc_arc_retain",
    "__btrc_arc_try_retain",
    "__btrc_arc_release",
    "__btrc_arc_release_acyclic",
    "__btrc_arc_replace_edge",
    "__btrc_arc_destroy_slot",
    "__btrc_arc_topology_begin",
    "__btrc_arc_topology_complete",
    "__btrc_arc_abandon",
    "__btrc_arc_collect_idle",
    "__btrc_collect_cycles",
    "__btrc_flush_cycles",
    "__btrc_arc_thread_state_cleanup",
    "__btrc_cycle_state_cleanup",
    "__btrc_error_raise",
    "btrc_weak_retain",
    "btrc_weak_load",
    "btrc_weak_release",
    "__btrc_weak_detach",
}

_HARNESS_TEMPLATE = r"""
#include <assert.h>
#include <limits.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

/* BTRC_RUNTIME_HELPERS */

#ifdef __BTRC_ARC_BIASED
_Static_assert(
    _Alignof(__btrc_arc_bias_ctx) <= _Alignof(max_align_t),
    "__btrc_arc_bias_ctx is calloc-allocated and must not be over-aligned"
);
#endif

typedef struct Barrier {
    pthread_mutex_t mutex;
    pthread_cond_t cond;
    int parties;
    int arrived;
    int gen;
} Barrier;

static void barrier_init(Barrier* b, int parties) {
    assert(pthread_mutex_init(&b->mutex, NULL) == 0);
    assert(pthread_cond_init(&b->cond, NULL) == 0);
    b->parties = parties;
    b->arrived = 0;
    b->gen = 0;
}

static void barrier_wait(Barrier* b) {
    assert(pthread_mutex_lock(&b->mutex) == 0);
    int gen = b->gen;
    b->arrived++;
    if (b->arrived == b->parties) {
        b->arrived = 0;
        b->gen++;
        assert(pthread_cond_broadcast(&b->cond) == 0);
    } else {
        while (gen == b->gen) {
            assert(pthread_cond_wait(&b->cond, &b->mutex) == 0);
        }
    }
    assert(pthread_mutex_unlock(&b->mutex) == 0);
}

static void barrier_destroy(Barrier* b) {
    assert(pthread_cond_destroy(&b->cond) == 0);
    assert(pthread_mutex_destroy(&b->mutex) == 0);
}

typedef struct Leaf {
    __btrc_arc_header arc;
    int tag;
} Leaf;

static _Atomic int leaf_destroyed = 0;

static void leaf_destroy(void* raw) {
    __btrc_weak_detach(raw);
    atomic_fetch_add_explicit(&leaf_destroyed, 1, memory_order_relaxed);
    free(raw);
}

static const __btrc_arc_type leaf_type = {
    .destroy = leaf_destroy,
};

static Leaf* new_leaf(int tag) {
    Leaf* obj = (Leaf*)calloc(1, sizeof(Leaf));
    assert(obj != NULL);
    obj->arc.rc = 1;
    obj->arc.state = __BTRC_ARC_LIVE;
    obj->arc.type = &leaf_type;
    obj->tag = tag;
    return obj;
}

typedef struct Node {
    __btrc_arc_header arc;
    struct Node* next;
    int tag;
} Node;

static const __btrc_arc_type node_type;
static _Atomic int node_hooks = 0;
static _Atomic int node_destroyed = 0;

static void* node_slot_access(
        volatile void* raw, void* expected, void* replacement, int commit) {
    Node* volatile* slot = (Node* volatile*)raw;
    Node* cur = *slot;
    if (commit && cur == (Node*)expected) *slot = (Node*)replacement;
    return (void*)cur;
}

static void node_visit(void* raw, __btrc_field_visit_fn visit, void* ctx) {
    Node* node = (Node*)raw;
    visit((volatile void*)&node->next, node_slot_access, &node_type, ctx);
}

static void node_hook(void* raw) {
    (void)raw;
    atomic_fetch_add_explicit(&node_hooks, 1, memory_order_relaxed);
}

static int node_guard(__btrc_hook_fn hook, void* obj, char* err, size_t cap) {
    if (err && cap) err[0] = '\0';
    hook(obj);
    return 0;
}

static void node_raise(const char* msg) { __btrc_error_raise(msg); }

static void node_destroy(void* raw) {
    Node* node = (Node*)raw;
    __btrc_weak_detach(raw);
    __btrc_arc_replace_edge(
        (volatile void*)&node->next, node_slot_access,
        NULL, node, &node_type, 0);
    atomic_fetch_add_explicit(&node_destroyed, 1, memory_order_relaxed);
    free(node);
}

static const __btrc_arc_type node_type = {
    .visit = node_visit,
    .destroy = node_destroy,
    .hook = node_hook,
    .guard = node_guard,
    .raise = node_raise,
};

static Node* new_node(int tag) {
    Node* n = (Node*)calloc(1, sizeof(Node));
    assert(n != NULL);
    n->arc.rc = 1;
    n->arc.state = __BTRC_ARC_LIVE;
    n->arc.type = &node_type;
    n->tag = tag;
    return n;
}

static void* leaf_slot_access(
        volatile void* raw, void* expected, void* replacement, int commit) {
    Leaf* volatile* slot = (Leaf* volatile*)raw;
    Leaf* cur = *slot;
    if (commit && cur == (Leaf*)expected) *slot = (Leaf*)replacement;
    return (void*)cur;
}

/* 1. Single-threaded bias claiming + 16-bit biased_rc overflow into BIAS_SHARED. */
static void test_bias_claim_and_overflow(void) {
    int before = atomic_load_explicit(&leaf_destroyed, memory_order_acquire);
    Leaf* obj = new_leaf(1);
    assert(atomic_load_explicit(&obj->arc.bias_owner, memory_order_acquire) == __BTRC_BIAS_UNCLAIMED);
    __btrc_arc_retain(obj);
    unsigned int owner = atomic_load_explicit(&obj->arc.bias_owner, memory_order_acquire);
    assert(owner != __BTRC_BIAS_UNCLAIMED && owner != __BTRC_BIAS_SHARED);
    assert((owner & __BTRC_BIAS_STATE_MASK) == __BTRC_BIAS_OWNED);
    assert(atomic_load_explicit(&obj->arc.biased_rc, memory_order_relaxed) == 1u);
    for (int i = 1; i < 65535; i++) {
        __btrc_arc_retain(obj);
    }
    assert(atomic_load_explicit(&obj->arc.bias_owner, memory_order_acquire) == owner);
    assert(atomic_load_explicit(&obj->arc.biased_rc, memory_order_relaxed) == 0xFFFFu);
    /* 65536th retain overflows 16-bit biased_rc and merges cleanly to BIAS_SHARED. */
    __btrc_arc_retain(obj);
    assert(atomic_load_explicit(&obj->arc.bias_owner, memory_order_acquire) == __BTRC_BIAS_SHARED);
    assert(atomic_load_explicit(&obj->arc.rc, memory_order_acquire) == 65537);
    for (int i = 0; i < 65537; i++) {
        __btrc_arc_release_acyclic(obj, &leaf_type);
    }
    assert(atomic_load_explicit(&leaf_destroyed, memory_order_acquire) == before + 1);
}

/* 2. Concurrent owner + 4 remote threads on both acyclic and cyclic objects. */
typedef struct StressArgs {
    Barrier* start;
    Leaf** leaves;
    Node** nodes;
    int count;
} StressArgs;

static void* stress_remote_worker(void* raw) {
    StressArgs* a = (StressArgs*)raw;
    barrier_wait(a->start);
    for (int i = 0; i < a->count; i++) {
        for (int k = 0; k < 25; k++) {
            __btrc_arc_retain(a->leaves[i]);
            __btrc_arc_release_acyclic(a->leaves[i], &leaf_type);
            __btrc_arc_retain(a->nodes[i]);
            __btrc_arc_release(a->nodes[i], &node_type);
        }
        __btrc_arc_release_acyclic(a->leaves[i], &leaf_type);
        __btrc_arc_release(a->nodes[i], &node_type);
    }
    return NULL;
}

static void test_concurrent_owner_and_remote_stress(void) {
    enum { N = 160, THREADS = 4 };
    int leaf_before = atomic_load_explicit(&leaf_destroyed, memory_order_acquire);
    int node_before = atomic_load_explicit(&node_destroyed, memory_order_acquire);
    Leaf* leaves[N];
    Node* nodes[N];
    for (int i = 0; i < N; i++) {
        leaves[i] = new_leaf(i);
        nodes[i] = new_node(i);
        /* Owner claims bias and retains 1 ref per remote worker (biased_rc = 4, rc = 1). */
        for (int t = 0; t < THREADS; t++) {
            __btrc_arc_retain(leaves[i]);
            __btrc_arc_retain(nodes[i]);
        }
    }
    Barrier start;
    barrier_init(&start, THREADS + 1);
    pthread_t th[THREADS];
    StressArgs args = { &start, leaves, nodes, N };
    for (int t = 0; t < THREADS; t++) {
        assert(pthread_create(&th[t], NULL, stress_remote_worker, &args) == 0);
    }
    barrier_wait(&start);
    for (int i = 0; i < N; i++) {
        for (int k = 0; k < 25; k++) {
            __btrc_arc_retain(leaves[i]);
            __btrc_arc_release_acyclic(leaves[i], &leaf_type);
            __btrc_arc_retain(nodes[i]);
            __btrc_arc_release(nodes[i], &node_type);
        }
        __btrc_arc_release_acyclic(leaves[i], &leaf_type);
        __btrc_arc_release(nodes[i], &node_type);
    }
    for (int t = 0; t < THREADS; t++) {
        assert(pthread_join(th[t], NULL) == 0);
    }
    barrier_destroy(&start);
    __btrc_flush_cycles();
    assert(atomic_load_explicit(&leaf_destroyed, memory_order_acquire) == leaf_before + N);
    assert(atomic_load_explicit(&node_destroyed, memory_order_acquire) == node_before + N);
}

/* 3. Exiting-owner handoff (raw pthread, explicit cleanup, and cleanup + thread reuse). */
typedef struct HandoffArgs {
    Leaf* objs[120];
    int mode; /* 0 = raw pthread exit, 1 = explicit cleanup, 2 = cleanup + reuse */
} HandoffArgs;

static void* handoff_producer(void* raw) {
    HandoffArgs* a = (HandoffArgs*)raw;
    for (int i = 0; i < 60; i++) {
        Leaf* h = new_leaf(i);
        __btrc_arc_retain(h);
        if ((i & 1) == 0) {
            /* Leave biased_rc = 0, rc = 1, still owned by producer. */
            __btrc_arc_release_acyclic(h, &leaf_type);
        }
        /* Odd i: biased_rc = 1, rc = 1 (total 2 refs). */
        a->objs[i] = h;
    }
    if (a->mode >= 1) {
        __btrc_arc_thread_state_cleanup();
    }
    if (a->mode == 2) {
        /* Reuse the SAME OS thread after thread_state_cleanup (native_thread_invoke pattern). */
        for (int i = 60; i < 120; i++) {
            Leaf* h = new_leaf(i);
            __btrc_arc_retain(h);
            __btrc_arc_release_acyclic(h, &leaf_type);
            a->objs[i] = h;
        }
        __btrc_arc_thread_state_cleanup();
    }
    return NULL;
}

static void test_exiting_owner_handoff(void) {
    for (int mode = 0; mode < 3; mode++) {
        int before = atomic_load_explicit(&leaf_destroyed, memory_order_acquire);
        HandoffArgs args;
        memset(&args, 0, sizeof(args));
        args.mode = mode;
        pthread_t th;
        assert(pthread_create(&th, NULL, handoff_producer, &args) == 0);
        assert(pthread_join(th, NULL) == 0);
        int count = (mode == 2) ? 120 : 60;
        for (int i = 0; i < count; i++) {
            if (i < 60 && (i & 1) == 1) {
                __btrc_arc_release_acyclic(args.objs[i], &leaf_type);
            }
            __btrc_arc_release_acyclic(args.objs[i], &leaf_type);
        }
        __btrc_flush_cycles();
        assert(atomic_load_explicit(&leaf_destroyed, memory_order_acquire) == before + count);
    }
}

/* 4. Biased cyclic graph adopted on a remote thread while owner stays alive. */
typedef struct CycleArgs {
    Node* a;
    Node* b;
    Barrier* step;
} CycleArgs;

static void* remote_cycle_builder(void* raw) {
    CycleArgs* c = (CycleArgs*)raw;
    barrier_wait(c->step);
    /* Remote thread adopts owner-biased A and B into a cycle A <-> B and drops both roots! */
    assert(__btrc_arc_replace_edge(
        (volatile void*)&c->a->next, node_slot_access, c->b, c->a, &node_type, 1) == 0);
    assert(__btrc_arc_replace_edge(
        (volatile void*)&c->b->next, node_slot_access, c->a, c->b, &node_type, 1) == 0);
    barrier_wait(c->step);
    return NULL;
}

static void test_biased_remote_cycle_collection(void) {
    int before = atomic_load_explicit(&node_destroyed, memory_order_acquire);
    Node* a = new_node(700);
    Node* b = new_node(701);
    /* Main claims bias on A and B (rc = 1, biased_rc = 0, bias_owner = tag_main). */
    __btrc_arc_retain(a);
    __btrc_arc_release(a, &node_type);
    __btrc_arc_retain(b);
    __btrc_arc_release(b, &node_type);
    Barrier step;
    barrier_init(&step, 2);
    CycleArgs args = { a, b, &step };
    pthread_t th;
    assert(pthread_create(&th, NULL, remote_cycle_builder, &args) == 0);
    barrier_wait(&step);
    barrier_wait(&step);
    assert(pthread_join(th, NULL) == 0);
    barrier_destroy(&step);
    /* Main drains merge queue + collects cycles -> A and B MUST be reclaimed! */
    assert(__btrc_arc_collect_idle(0) == 0);
    assert(atomic_load_explicit(&node_destroyed, memory_order_acquire) == before + 2);
}

/* 5. Biased object + weak_retain/weak_load racing with remote release (zero resurrection). */
typedef struct WeakArgs {
    Barrier* start;
    void* weak;
    Leaf* strong;
    int is_releaser;
} WeakArgs;

static void* weak_race_worker(void* raw) {
    WeakArgs* w = (WeakArgs*)raw;
    barrier_wait(w->start);
    if (w->is_releaser) {
        __btrc_arc_release_acyclic(w->strong, &leaf_type);
    } else {
        for (int i = 0; i < 200; i++) {
            Leaf* loaded = (Leaf*)btrc_weak_load(w->weak);
            if (loaded) {
                assert(loaded->tag == 999);
                __btrc_arc_release_acyclic(loaded, &leaf_type);
            }
        }
    }
    return NULL;
}

static void test_biased_weak_no_resurrection(void) {
    int before = atomic_load_explicit(&leaf_destroyed, memory_order_acquire);
    for (int iter = 0; iter < 40; iter++) {
        Leaf* obj = new_leaf(999);
        /* Owner claims bias (biased_rc = 1, rc = 1). */
        __btrc_arc_retain(obj);
        void* weak = btrc_weak_retain(obj);
        assert(weak != NULL);
        Barrier start;
        barrier_init(&start, 4);
        WeakArgs w_rel = { &start, weak, obj, 1 };
        WeakArgs w_rd1 = { &start, weak, NULL, 0 };
        WeakArgs w_rd2 = { &start, weak, NULL, 0 };
        pthread_t t_rel, t_rd1, t_rd2;
        assert(pthread_create(&t_rel, NULL, weak_race_worker, &w_rel) == 0);
        assert(pthread_create(&t_rd1, NULL, weak_race_worker, &w_rd1) == 0);
        assert(pthread_create(&t_rd2, NULL, weak_race_worker, &w_rd2) == 0);
        barrier_wait(&start);
        __btrc_arc_release_acyclic(obj, &leaf_type);
        assert(pthread_join(t_rel, NULL) == 0);
        assert(pthread_join(t_rd1, NULL) == 0);
        assert(pthread_join(t_rd2, NULL) == 0);
        barrier_destroy(&start);
        __btrc_flush_cycles();
        assert(btrc_weak_load(weak) == NULL);
        btrc_weak_release(weak);
    }
    assert(atomic_load_explicit(&leaf_destroyed, memory_order_acquire) == before + 40);
}

/* 6. Biased object + destroy_slot linearizability (same-thread & cross-thread). */
typedef struct DeleteRaceArgs {
    Barrier* start;
    Leaf* volatile* slot;
    Leaf* obj;
    _Atomic int retained;
    _Atomic int deleted;
} DeleteRaceArgs;

static void* delete_race_worker(void* raw) {
    DeleteRaceArgs* d = (DeleteRaceArgs*)raw;
    void* volatile topo = __btrc_arc_topology_begin();
    barrier_wait(d->start);
    __btrc_arc_destroy_slot((volatile void*)d->slot, leaf_slot_access, &leaf_type);
    if (__btrc_tls.error_pending) {
        __btrc_tls.error_pending = 0;
    } else {
        atomic_store_explicit(&d->deleted, 1, memory_order_release);
    }
    barrier_wait(d->start);
    __btrc_arc_topology_complete(&topo);
    return NULL;
}

static void test_biased_destroy_slot(void) {
    int before = atomic_load_explicit(&leaf_destroyed, memory_order_acquire);
    /* Same-thread: biased with biased_rc == 0 -> destroy_slot MUST succeed. */
    Leaf* a = new_leaf(50);
    __btrc_arc_retain(a);
    __btrc_arc_release_acyclic(a, &leaf_type);
    Leaf* volatile slot_a = a;
    __btrc_arc_destroy_slot((volatile void*)&slot_a, leaf_slot_access, &leaf_type);
    assert(!__btrc_tls.error_pending && slot_a == NULL);

    /* Same-thread: biased with biased_rc == 1 -> destroy_slot MUST fail cleanly. */
    Leaf* b = new_leaf(51);
    __btrc_arc_retain(b);
    Leaf* volatile slot_b = b;
    __btrc_arc_destroy_slot((volatile void*)&slot_b, leaf_slot_access, &leaf_type);
    assert(__btrc_tls.error_pending && slot_b == b);
    __btrc_tls.error_pending = 0;
    __btrc_arc_release_acyclic(b, &leaf_type);
    __btrc_arc_destroy_slot((volatile void*)&slot_b, leaf_slot_access, &leaf_type);
    assert(!__btrc_tls.error_pending && slot_b == NULL);

    /* Cross-thread: try_retain vs destroy_slot on UNCLAIMED object -> strictly linearizable. */
    for (int iter = 0; iter < 40; iter++) {
        Leaf* c = new_leaf(52);
        Leaf* volatile slot_c = c;
        Barrier start;
        barrier_init(&start, 2);
        DeleteRaceArgs args = { &start, &slot_c, c, 0, 0 };
        pthread_t th;
        assert(pthread_create(&th, NULL, delete_race_worker, &args) == 0);
        void* volatile topo = __btrc_arc_topology_begin();
        barrier_wait(&start);
        int failed = __btrc_arc_try_retain(c);
        if (failed) {
            assert(__btrc_tls.error_pending);
            __btrc_tls.error_pending = 0;
        } else {
            atomic_store_explicit(&args.retained, 1, memory_order_release);
        }
        barrier_wait(&start);
        __btrc_arc_topology_complete(&topo);
        assert(pthread_join(th, NULL) == 0);
        barrier_destroy(&start);
        int ret = atomic_load_explicit(&args.retained, memory_order_acquire);
        int del = atomic_load_explicit(&args.deleted, memory_order_acquire);
        assert((ret == 1 && del == 0) || (ret == 0 && del == 1));
        if (ret) {
            assert(slot_c == c);
            __btrc_arc_release_acyclic(c, &leaf_type);
            __btrc_arc_destroy_slot((volatile void*)&slot_c, leaf_slot_access, &leaf_type);
            assert(!__btrc_tls.error_pending && slot_c == NULL);
        }
    }
    assert(atomic_load_explicit(&leaf_destroyed, memory_order_acquire) == before + 42);
}

/* 7. Partial construction __btrc_arc_abandon when remote live thread holds bias. */
typedef struct AbandonArgs {
    Node* leaked;
    Barrier* step;
} AbandonArgs;

static void* abandon_remote_holder(void* raw) {
    AbandonArgs* a = (AbandonArgs*)raw;
    /* Remote thread claims bias on leaked partially-constructed root (biased_rc = 1, rc = 1). */
    __btrc_arc_retain(a->leaked);
    barrier_wait(a->step);
    /* Wait for main thread to finish __btrc_arc_abandon(leaked). */
    barrier_wait(a->step);
    __btrc_arc_release(a->leaked, &node_type);
    return NULL;
}

static void test_biased_abandon_with_remote_bias(void) {
    int hooks_before = atomic_load_explicit(&node_hooks, memory_order_acquire);
    int destroyed_before = atomic_load_explicit(&node_destroyed, memory_order_acquire);
    Node* leaked = new_node(888);
    Barrier step;
    barrier_init(&step, 2);
    AbandonArgs args = { leaked, &step };
    pthread_t th;
    assert(pthread_create(&th, NULL, abandon_remote_holder, &args) == 0);
    barrier_wait(&step);
    /* Constructor fails while remote thread owns bias on leaked (rc == 1, biased_rc == 1)! */
    __btrc_arc_abandon(leaked);
    assert(atomic_load_explicit(&node_destroyed, memory_order_acquire) == destroyed_before);
    barrier_wait(&step);
    assert(pthread_join(th, NULL) == 0);
    barrier_destroy(&step);
    __btrc_flush_cycles();
    /* Abandoned root must be destroyed cleanly with suppress_hook (no destructor hook!). */
    assert(atomic_load_explicit(&node_hooks, memory_order_acquire) == hooks_before);
    assert(atomic_load_explicit(&node_destroyed, memory_order_acquire) == destroyed_before + 1);
}

/* 8. Issue #368: unrelated worker cycle collection must never steal a live
 * thread's suspects and execute their hooks/destructors on the worker thread. */
static pthread_t affinity_owner_thread;
static _Atomic int affinity_wrong_thread = 0;
static _Atomic int affinity_hooks = 0;
static _Atomic int affinity_destroyed = 0;
static _Atomic int affinity_worker_destroyed = 0;
static _Atomic int affinity_stop = 0;

typedef struct AffinityNode {
    __btrc_arc_header __arc;
    struct AffinityNode* peer;
    int worker_owned;
} AffinityNode;

static void* affinity_slot_access(
        volatile void* slot, void* expected, void* replacement, int write) {
    AffinityNode* volatile* p = (AffinityNode* volatile*)slot;
    AffinityNode* cur = *p;
    if (write && cur == (AffinityNode*)expected) *p = (AffinityNode*)replacement;
    return (void*)cur;
}

static void affinity_visit(void* object, __btrc_field_visit_fn visitor, void* ctx);
static void affinity_destroy(void* object);
static void affinity_hook(void* object);

static const __btrc_arc_type affinity_type = {
    .visit = affinity_visit,
    .destroy = affinity_destroy,
    .hook = affinity_hook,
    .guard = node_guard,
    .raise = __btrc_error_raise,
    .interfaces = NULL,
    .interface_count = 0,
};

static void affinity_visit(void* object, __btrc_field_visit_fn visitor, void* ctx) {
    AffinityNode* self = (AffinityNode*)object;
    visitor((volatile void*)&self->peer, affinity_slot_access, &affinity_type, ctx);
}

static void affinity_hook(void* object) {
    AffinityNode* self = (AffinityNode*)object;
    if (!self->worker_owned) {
        if (!pthread_equal(pthread_self(), affinity_owner_thread))
            atomic_fetch_add_explicit(&affinity_wrong_thread, 1, memory_order_relaxed);
        atomic_fetch_add_explicit(&affinity_hooks, 1, memory_order_relaxed);
    }
}

static void affinity_destroy(void* object) {
    AffinityNode* self = (AffinityNode*)object;
    if (!self->worker_owned) {
        if (!pthread_equal(pthread_self(), affinity_owner_thread))
            atomic_fetch_add_explicit(&affinity_wrong_thread, 1, memory_order_relaxed);
        atomic_fetch_add_explicit(&affinity_destroyed, 1, memory_order_relaxed);
    } else {
        atomic_fetch_add_explicit(&affinity_worker_destroyed, 1, memory_order_relaxed);
    }
    if (self->peer) {
        __btrc_arc_replace_edge(
            (volatile void*)&self->peer, affinity_slot_access,
            NULL, self, &affinity_type, 0);
    }
    free(self);
}

static AffinityNode* new_affinity_node(int worker_owned) {
    AffinityNode* n = (AffinityNode*)calloc(1, sizeof(AffinityNode));
    assert(n != NULL);
    n->__arc.rc = 1;
    n->__arc.type = &affinity_type;
    n->__arc.state = __BTRC_ARC_LIVE;
    n->worker_owned = worker_owned;
    return n;
}

static void* affinity_collector_worker(void* raw) {
    (void)raw;
    /* Also create a worker-owned cycle to confirm workers still reclaim their own cycles. */
    AffinityNode* wa = new_affinity_node(1);
    AffinityNode* wb = new_affinity_node(1);
    __btrc_arc_replace_edge(
        (volatile void*)&wa->peer, affinity_slot_access, wb, wa, &affinity_type, 0);
    __btrc_arc_replace_edge(
        (volatile void*)&wb->peer, affinity_slot_access, wa, wb, &affinity_type, 0);
    __btrc_arc_release(wa, &affinity_type);
    __btrc_arc_release(wb, &affinity_type);
    while (!atomic_load_explicit(&affinity_stop, memory_order_acquire)) {
        __btrc_collect_cycles();
        __btrc_flush_cycles();
        struct timespec ts = { 0, 200000L };
        nanosleep(&ts, NULL);
    }
    __btrc_arc_thread_state_cleanup();
    return NULL;
}

static void test_worker_collection_preserves_suspect_thread_affinity(void) {
    affinity_owner_thread = pthread_self();
    atomic_store_explicit(&affinity_wrong_thread, 0, memory_order_relaxed);
    atomic_store_explicit(&affinity_hooks, 0, memory_order_relaxed);
    atomic_store_explicit(&affinity_destroyed, 0, memory_order_relaxed);
    atomic_store_explicit(&affinity_worker_destroyed, 0, memory_order_relaxed);
    atomic_store_explicit(&affinity_stop, 0, memory_order_release);

    pthread_t workers[2];
    for (int i = 0; i < 2; i++)
        assert(pthread_create(&workers[i], NULL, affinity_collector_worker, NULL) == 0);

    for (int iter = 0; iter < 20; iter++) {
        AffinityNode* a = new_affinity_node(0);
        AffinityNode* b = new_affinity_node(0);
        __btrc_arc_replace_edge(
            (volatile void*)&a->peer, affinity_slot_access, b, a, &affinity_type, 0);
        __btrc_arc_replace_edge(
            (volatile void*)&b->peer, affinity_slot_access, a, b, &affinity_type, 0);
        __btrc_arc_release(a, &affinity_type);
        __btrc_arc_release(b, &affinity_type);
        struct timespec ts = { 0, 1000000L };
        nanosleep(&ts, NULL);
    }

    atomic_store_explicit(&affinity_stop, 1, memory_order_release);
    for (int i = 0; i < 2; i++) assert(pthread_join(workers[i], NULL) == 0);

    /* Workers must have reclaimed their own cycles (4 nodes) without touching main's 40 nodes. */
    assert(atomic_load_explicit(&affinity_worker_destroyed, memory_order_acquire) == 4);
    assert(atomic_load_explicit(&affinity_wrong_thread, memory_order_acquire) == 0);
    assert(atomic_load_explicit(&affinity_destroyed, memory_order_acquire) == 0);

    /* Now main collects its own suspects on the creating thread. */
    __btrc_flush_cycles();
    assert(atomic_load_explicit(&affinity_wrong_thread, memory_order_acquire) == 0);
    assert(atomic_load_explicit(&affinity_hooks, memory_order_acquire) == 40);
    assert(atomic_load_explicit(&affinity_destroyed, memory_order_acquire) == 40);
}

static void* unrelated_topology_worker(void* raw) {
    Barrier* step = raw;
    void* volatile token = __btrc_arc_topology_begin();
    barrier_wait(step);
    barrier_wait(step);
    __btrc_arc_topology_complete(&token);
    return NULL;
}

static void test_last_scope_leaves_foreign_cycles_to_their_owner(void) {
    int before = atomic_load(&node_destroyed);
    Barrier step;
    barrier_init(&step, 2);
    pthread_t worker;
    assert(pthread_create(&worker, NULL, unrelated_topology_worker, &step) == 0);
    barrier_wait(&step);

    Node* node = new_node(0);
    __btrc_arc_replace_edge(
        (volatile void*)&node->next, node_slot_access, node, node, &node_type, 0);
    __btrc_arc_release(node, &node_type);
    __btrc_collect_cycles();
    assert(atomic_load(&__btrc_arc_topology_flush_pending));
    barrier_wait(&step);
    assert(pthread_join(worker, NULL) == 0);
    barrier_destroy(&step);

    /* The last worker cannot collect our cycle, but must unblock new scopes. */
    assert(!atomic_load(&__btrc_arc_topology_flush_pending));
    assert(atomic_load(&node_destroyed) == before);
    void* volatile token = __btrc_arc_topology_begin();
    __btrc_arc_topology_complete(&token);
    __btrc_flush_cycles();
    assert(atomic_load(&node_destroyed) == before + 1);
}

int main(void) {
    test_bias_claim_and_overflow();
    test_concurrent_owner_and_remote_stress();
    test_exiting_owner_handoff();
    test_biased_remote_cycle_collection();
    test_biased_weak_no_resurrection();
    test_biased_destroy_slot();
    test_biased_abandon_with_remote_bias();
    test_worker_collection_preserves_suspect_thread_affinity();
    test_last_scope_leaves_foreign_cycles_to_their_owner();
    __btrc_cycle_state_cleanup();
    printf("PASS all biased RC scenarios\n");
    return 0;
}
"""


def _build_source() -> str:
    definitions = RuntimeHelperCatalog().definitions_for(_REQUIRED_HELPERS)
    runtime = "\n\n".join(helper.c_source for helper in definitions)
    return _HARNESS_TEMPLATE.replace("/* BTRC_RUNTIME_HELPERS */", runtime)


def _build_and_run(
    tmp_path: Path,
    compiler: str,
    *,
    extra_flags: tuple[str, ...] = (),
) -> subprocess.CompletedProcess[str]:
    source = tmp_path / "arc_biased_rc.c"
    output = tmp_path / f"arc-biased-{Path(compiler).name}"
    source.write_text(_build_source())
    environment = None
    if sys.platform == "darwin" and compiler == "/usr/bin/clang":
        environment = {"PATH": "/usr/bin:/bin", "TMPDIR": "/tmp"}
    build = subprocess.run(
        [
            compiler,
            "-std=c11",
            "-pedantic-errors",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-O1" if extra_flags else "-O2",
            *extra_flags,
            str(source),
            "-pthread",
            "-o",
            str(output),
        ],
        env=environment,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert build.returncode == 0, build.stderr
    run_env = dict(os.environ if environment is None else environment)
    tsan_options = ["halt_on_error=1"]
    asan_options = ["halt_on_error=1", "detect_leaks=0" if sys.platform == "darwin" else "detect_leaks=1"]
    if sys.platform == "darwin" and os.path.realpath(compiler) == "/usr/bin/clang":
        tsan_options.append("symbolize=0")
        asan_options.append("symbolize=0")
    run_env["TSAN_OPTIONS"] = ":".join(tsan_options)
    run_env["ASAN_OPTIONS"] = ":".join(asan_options)
    return subprocess.run(
        [str(output)],
        env=run_env,
        capture_output=True,
        text=True,
        timeout=60,
    )


def _sanitizer_unavailable(detail: str) -> bool:
    unavailable = (
        "cannot find -ltsan",
        "cannot find -lasan",
        "unsupported option '-fsanitize=",
        "unexpected memory mapping",
        "failed to mmap",
        "Library not loaded: @rpath/libclang_rt.",
        "undefined symbol: _dispatch_",
    )
    return any(message in detail for message in unavailable)


@requires_host_c_compiler
@pytest.mark.parametrize("c_compiler", HOST_C_COMPILERS, ids=lambda value: Path(value).name)
def test_biased_rc_scenarios_are_strict_c11_clean(tmp_path: Path, c_compiler: str) -> None:
    run = _build_and_run(tmp_path, c_compiler)
    assert run.returncode == 0, run.stderr
    assert "PASS all biased RC scenarios" in run.stdout


def test_biased_rc_scenarios_are_thread_sanitizer_clean(tmp_path: Path) -> None:
    compiler = sanitizer_clang()
    if compiler is None:
        pytest.skip("ThreadSanitizer requires clang")
    try:
        run = _build_and_run(
            tmp_path,
            compiler,
            extra_flags=("-g", "-fsanitize=thread", "-fno-omit-frame-pointer"),
        )
    except AssertionError as error:
        if _sanitizer_unavailable(str(error)):
            pytest.skip(f"ThreadSanitizer unavailable: {error}")
        raise
    if run.returncode != 0 and _sanitizer_unavailable(run.stderr):
        pytest.skip(f"ThreadSanitizer runtime unavailable: {run.stderr[:200]}")
    assert run.returncode == 0, run.stderr
    assert "PASS all biased RC scenarios" in run.stdout


def test_biased_rc_scenarios_are_asan_ubsan_clean(tmp_path: Path) -> None:
    compiler = sanitizer_clang()
    if compiler is None:
        pytest.skip("ASan/UBSan requires clang")
    try:
        run = _build_and_run(
            tmp_path,
            compiler,
            extra_flags=(
                "-g",
                "-fsanitize=address,undefined",
                "-fno-sanitize-recover=all",
                "-fno-omit-frame-pointer",
            ),
        )
    except AssertionError as error:
        if _sanitizer_unavailable(str(error)):
            pytest.skip(f"ASan/UBSan unavailable: {error}")
        raise
    if run.returncode != 0 and _sanitizer_unavailable(run.stderr):
        pytest.skip(f"ASan/UBSan runtime unavailable: {run.stderr[:200]}")
    assert run.returncode == 0, run.stderr
    assert "PASS all biased RC scenarios" in run.stdout


@requires_host_c_compiler
@pytest.mark.parametrize("batch_runtime", (False, True), ids=("threaded", "batch"))
def test_btrc_threaded_spawn_and_weak_program_compiles_and_runs(tmp_path: Path, batch_runtime: bool) -> None:
    spawn_body = (
        "var worker = spawn(() => root.value); int got = worker.join();"
        if not batch_runtime
        else "int got = root.value;"
    )
    source_text = f"""
class Box {{
    public int value;
    public Box(int v) {{ self.value = v; }}
}}
int main() {{
    Box root = new Box(42);
    int total = 0;
    for (int i = 0; i < 200; i++) {{
        Box alias = root;
        total += alias.value;
    }}
    {spawn_body}
    if (total != 8400 || got != 42) {{ return 1; }}
    return 0;
}}
""".lstrip()
    source = tmp_path / "biased_app.btrc"
    source.write_text(source_text)
    c_path = tmp_path / "biased_app.c"
    exe_path = tmp_path / "biased_app"
    result = Compiler().compile(
        source_text,
        str(source),
        CompilerOptions(batch_runtime=batch_runtime),
    )
    assert result.failure is None, result.diagnostics
    assert result.c_source is not None
    c_code = result.c_source
    c_path.write_text(c_code)
    if batch_runtime:
        assert "__BTRC_ARC_BIASED" not in c_code
    else:
        assert "__BTRC_ARC_BIASED" in c_code
    compiler = HOST_C_COMPILERS[0]
    built = subprocess.run(
        [compiler, "-std=c11", "-O2", str(c_path), "-pthread", "-o", str(exe_path)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert built.returncode == 0, built.stderr
    run = subprocess.run([str(exe_path)], capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stderr


@requires_host_c_compiler
def test_single_threaded_cyclic_program_uses_single_threaded_arc_while_export_stays_threaded(tmp_path: Path) -> None:
    cyclic_source = """
class Node {
    public int id;
    public Node? next = null;
    public Node(int id) { self.id = id; }
}
int main() {
    Node a = new Node(1);
    Node b = new Node(2);
    a.next = b;
    b.next = a;
    int sum = a.id + b.id;
    return sum == 3 ? 0 : 1;
}
""".lstrip()
    export_source = """
class Leaf {
    public int id;
    public Leaf(int id) { self.id = id; }
}
Leaf makeLeaf(int id) { return new Leaf(id); }
class Node {
    public int id;
    public Node? next = null;
    public Node(int id) { self.id = id; }
}
@noThrow
@export("btrc_test_st_gate_probe")
int probe() {
    Node a = new Node(3);
    Node b = new Node(4);
    a.next = b;
    b.next = a;
    return a.id + b.id;
}
int main() {
    Leaf result = makeLeaf(probe());
    return result.id == 7 ? 0 : 1;
}
""".lstrip()

    cyclic_path = tmp_path / "cyclic_st.btrc"
    cyclic_path.write_text(cyclic_source)
    st_result = Compiler().compile(cyclic_source, str(cyclic_path), CompilerOptions(use_cache=False))
    assert st_result.failure is None and not st_result.diagnostics, st_result.diagnostics
    assert st_result.ir_module is not None and st_result.ir_module.single_threaded_runtime
    assert st_result.c_source is not None
    assert "__btrc_arc_bias_init_thread" not in st_result.c_source
    assert "bias_tid_blocks" not in st_result.c_source
    assert "__btrc_collect_cycles_once" in st_result.c_source

    c_path = tmp_path / "cyclic_st.c"
    exe_path = tmp_path / "cyclic_st"
    c_path.write_text(st_result.c_source)
    compiler = HOST_C_COMPILERS[0]
    built = subprocess.run(
        [compiler, "-std=c11", "-Wall", "-Wextra", "-Werror", "-O2", str(c_path), "-o", str(exe_path)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert built.returncode == 0, built.stderr
    run = subprocess.run([str(exe_path)], capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stderr

    export_path = tmp_path / "export_mt.btrc"
    export_path.write_text(export_source)
    mt_result = Compiler().compile(export_source, str(export_path), CompilerOptions(use_cache=False))
    assert mt_result.failure is None and not mt_result.diagnostics, mt_result.diagnostics
    assert mt_result.ir_module is not None and not mt_result.ir_module.single_threaded_runtime
    assert mt_result.c_source is not None
    assert "__BTRC_ARC_BIASED" in mt_result.c_source

    # Web uses the threaded helpers without biased counting. Compile this
    # export with that feature gate, including its checked ARC configuration.
    export_c = tmp_path / "export_mt.c"
    export_c.write_text(mt_result.c_source)
    for checks in ([], ["-DBTRC_ARC_CHECKS=1"]):
        unbiased = subprocess.run(
            [
                compiler,
                "-std=c11",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-D__EMSCRIPTEN__=1",
                *checks,
                "-fsyntax-only",
                str(export_c),
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert unbiased.returncode == 0, unbiased.stderr
