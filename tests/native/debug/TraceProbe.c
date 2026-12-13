/* Called normally, outside a signal handler. The probe's own address lets
 * the test recover the PIE load bias without disabling randomization. */
#include <execinfo.h>
#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>

int captureTrace(int input) {
    void *frames[3];
    int count = backtrace(frames, 3);
    printf("%" PRIxPTR "\n", (uintptr_t)&captureTrace);
    for (int i = 1; i < count; ++i) {
        printf("%" PRIxPTR "\n", (uintptr_t)frames[i]);
    }
    return input;
}
