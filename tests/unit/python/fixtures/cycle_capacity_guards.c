#include <limits.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* BTRC_RUNTIME_HELPERS */

static int run_success_paths(void) {
    int failures = __btrc_exercise_failure_batch();
    if (failures) return failures;

    __btrc_cycle_context context = {0};
    __btrc_cycle_reserve_vertices(&context, 257);
    __btrc_cycle_reserve_edges(&context, 257);
    __btrc_cycle_reset_context(&context);
    int ids[300];
    for (int i = 0; i < 300; i++) {
        if (__btrc_cycle_insert(&context.objects, &ids[i], i) != -1
                || __btrc_cycle_insert(&context.locations, &ids[i], 299 - i) != -1) return 13;
    }
    __btrc_cycle_reset_index(&context.locations);
    for (int i = 0; i < 300; i++) {
        if (__btrc_cycle_insert(&context.objects, &ids[i], 0) != i
                || __btrc_cycle_lookup(&context.locations, &ids[i]) != -1) return 18;
    }
    if (context.vertex_cap != 512 || context.edge_cap != 512
            || !context.graph.queue || context.objects.count != 300
            || context.locations.count != 0) return 19;

    unsigned int marks[4] = {1, 2, 3, 4};
    unsigned int epoch = UINT_MAX;
    __btrc_cycle_next_epoch(&epoch, marks, 4);
    if (epoch != 1 || marks[0] || marks[1] || marks[2] || marks[3])
        return 14;

    free(context.graph.vertices);
    free(context.graph.edges);
    free(context.callbacks);
    free(context.slots);
    free(context.graph.queue);
    __btrc_cycle_release_index(&context.objects);
    __btrc_cycle_release_index(&context.locations);

    __btrc_cycle_reset_index(&__btrc_reverse_seen);
    for (int i = 0; i < 300; i++) {
        if (!__btrc_reverse_add(&ids[i], i - 1)
                || __btrc_reverse_add(&ids[i], i - 1)) return 15;
    }
    __btrc_reverse_seen.epoch = UINT_MAX;
    if (__btrc_arc_reverse_proves_live(NULL) != 0
            || __btrc_reverse_seen.epoch != 1
            || __btrc_reverse_seen.count != 0
            || !__btrc_reverse_add(&ids[0], -1)) return 16;
    __btrc_cycle_release_path(&__btrc_reverse_path);
    __btrc_cycle_release_index(&__btrc_reverse_seen);

    void* dense[300];
    for (int i = 0; i < 300; i++) {
        dense[i] = &ids[i];
        if (__btrc_cycle_insert(&__btrc_suspect_index, dense[i], i) != -1) return 17;
    }
    for (int i = 0; i < 300; i++) {
        int row = __btrc_cycle_forget(&__btrc_suspect_index, dense, &ids[i]);
        if (row < 0 || __btrc_suspect_index.count != 299 - i
                || __btrc_cycle_forget(&__btrc_suspect_index, dense, &ids[i]) != -1) return 20;
        for (int j = 0; j < __btrc_suspect_index.count; j++)
            if (__btrc_cycle_lookup(&__btrc_suspect_index, dense[j]) != j) return 21;
    }
    __btrc_cycle_release_index(&__btrc_suspect_index);
    return 0;
}

int main(int argc, char** argv) {
    if (argc != 2) return 2;
    if (strcmp(argv[1], "ok") == 0) return run_success_paths();
    if (strcmp(argv[1], "cycle-capacity") == 0)
        (void)__btrc_cycle_next_capacity(
            INT_MAX, "btrc: cycle capacity boundary");
    if (strcmp(argv[1], "cycle-bytes") == 0)
        (void)__btrc_cycle_capacity_bytes(
            2, SIZE_MAX, "btrc: cycle byte boundary");
    if (strcmp(argv[1], "reverse-capacity") == 0)
        (void)__btrc_cycle_next_capacity(
            -1, "btrc: reverse capacity boundary");
    if (strcmp(argv[1], "reverse-bytes") == 0)
        (void)__btrc_cycle_capacity_bytes(
            -1, sizeof(int), "btrc: reverse byte boundary");
    if (strcmp(argv[1], "suspect-capacity") == 0)
        (void)__btrc_cycle_reserve_capacity(
            0, INT_MAX, "btrc: suspect capacity boundary");
    if (strcmp(argv[1], "suspect-bytes") == 0)
        (void)__btrc_cycle_capacity_bytes(
            INT_MAX, SIZE_MAX / 2, "btrc: suspect byte boundary");
    return 3;
}
