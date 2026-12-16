#ifndef BTRC_RUNTIME_CORE_ARC_H
#define BTRC_RUNTIME_CORE_ARC_H

/* Public C11 declarations for btrc ARC zeroing weak references and
 * main-thread UI destructor affinity hooks.
 *
 * ArcWeak.btrc owns lifetime and dispatch policy. arc.c supplies atomic
 * access, thread identity and callback invocation for the C ABI. */

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Retain a borrowed live object as an opaque weak handle. A successful
 * load returns an owned strong reference. Keep the handle alive through
 * the load. Store replaces a slot's weak reference, releasing the old one. */
void* btrc_weak_retain(void* object);
void btrc_weak_release(void* weak_handle);
void* btrc_weak_load(void* weak_handle);
void btrc_weak_store(void** slot, void* new_strong_obj);

/* A zero token registers the calling thread. The dispatcher takes
 * responsibility for the destruction call on a different thread. */
typedef void (*BtrcUiDestroyDispatcher)(void (*destroy_fn)(void*), void* obj);

uint64_t btrc_current_thread_token(void);
void btrc_register_ui_destructor_dispatcher(
    BtrcUiDestroyDispatcher fn, uint64_t ui_thread_token);
void btrc_clear_ui_destructor_dispatcher(void);
void btrc_destroy_on_ui_thread(void (*destroy_fn)(void*), void* obj);

#ifdef __cplusplus
}
#endif

#endif /* BTRC_RUNTIME_CORE_ARC_H */
