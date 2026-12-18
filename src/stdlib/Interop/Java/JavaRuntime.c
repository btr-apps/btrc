/* btrc-native-justification: bootstrap — ART enters a native library only through JNI_OnLoad, and the JNI runtime that compiler-generated Java adapters call must exist before any btrc code runs.
 *
 * The Android provider binds the NDK JNI interface in btrc.toml. */
#include "JavaRuntime.h"

/* An app's own JNI_OnLoad (the shim activity's, or a host's) adopts the VM
 * itself and wins over this one. A library of generated btrc code alone
 * still needs a loader entry point, so the Java projection has a VM. */
#ifdef __ANDROID__
JNIEXPORT __attribute__((weak)) jint JNICALL JNI_OnLoad(JavaVM* machine, void* reserved) {
	(void)reserved;
	return btrcJavaAdopt(machine) == JNI_OK ? JNI_VERSION_1_6 : JNI_ERR;
}
#endif
