/* The first join is the cache's planning thread. It must remain owned
 * until the second close has joined it successfully. */
#include <errno.h>
#include <pthread.h>
#include <stdatomic.h>

int __real_pthread_join(pthread_t thread, void **value);

int __wrap_pthread_join(pthread_t thread, void **value) {
    static atomic_int once;
    if (!atomic_exchange(&once, 1)) { return EAGAIN; }
    return __real_pthread_join(thread, value);
}
