/* JNI handles, thread keys and locking are process-wide. The bootstrap
 * provider owns slot growth, claim accounting and string conversion.
 *
 * The VM is created by the optional desktop host or adopted
 * (btrcJavaAdopt, from the JNI_OnLoad of a library a running VM loaded: an
 * Android application or a host `java` process). An adopted VM belongs to its
 * host: it is never destroyed here, and the threads it attached are never
 * detached here. Its application ClassLoader, read at JNI_OnLoad, resolves
 * every class, so threads this runtime attaches see the application's
 * classes.
 *
 * Java natives registrations (RegisterNatives thunks, interop step 7) install
 * the environment Java called them with for the duration of each call, raise
 * their Java exceptions here, and count their holders. JavaWeak owners count
 * their weak global references here, and `executor = "main"` adapters check
 * their thread against the main Looper's, which this file captures once.
 *
 * Locking: javaLock guards every field below and is never held across a JNI
 * call except JNI_CreateJavaVM and the cache teardown in btrcJavaDestroy,
 * neither of which calls back into this file. */
#include "JNI.h"
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static pthread_mutex_t javaLock = PTHREAD_MUTEX_INITIALIZER;
static JavaVM* javaMachine;
static int javaDestroyed;
static int javaAdopted;
static pthread_t javaCreator;
static long long javaClaims;
static int javaAttached;
#ifdef BTRC_JAVA_DESKTOP_HOST
static char** javaOptions;
static int javaOptionCount;
#endif
static pthread_once_t javaKeyOnce = PTHREAD_ONCE_INIT;
static pthread_key_t javaKey;
static _Thread_local JNIEnv* javaThreadEnvironment;
/* An adopted VM's application ClassLoader and its loadClass, or NULL. */
static jobject javaLoader;
static jmethodID javaLoadClass;
static int javaNatives;
static long long javaWeaks;
/* The main Looper's Thread, a global reference outside the user count, and
 * whether the calling thread is it: 0 not checked yet, 1 yes, -1 no. */
static jobject javaMain;
static _Thread_local int javaOnMain;

static void javaAbort(const char* message) {
	fprintf(stderr, "Library.Java: %s\n", message);
	abort();
}

static void javaClearSlot(void* environment, int kind, void* slot);
#include "JavaRuntimePolicy.generated.h"

static JavaSlots javaClasses, javaMethods, javaFields;

static void javaClearSlot(void* environment, int kind, void* slot) {
	JNIEnv* env = environment;
	if (kind == JAVA_CLASS_SLOT) {
		jclass* entry = slot;
		(*env)->DeleteGlobalRef(env, *entry);
		*entry = NULL;
	} else if (kind == JAVA_METHOD_SLOT) {
		*(jmethodID*)slot = NULL;
	} else {
		*(jfieldID*)slot = NULL;
	}
}

/* Runs at the exit of a thread this runtime attached, after BTRC's thread
 * cleanup has released that thread's claims; Java's own threads, the creating
 * thread, the thread that adopted the VM and threads Java attached never have
 * a key value. */
static void javaDetach(void* environment) {
	(void)environment;
	pthread_mutex_lock(&javaLock);
	JavaVM* machine = javaMachine;
	pthread_mutex_unlock(&javaLock);
	if (machine != NULL && (*machine)->DetachCurrentThread(machine) != JNI_OK) { javaAbort("cannot detach a thread from the Java VM"); }
	javaThreadEnvironment = NULL;
	pthread_mutex_lock(&javaLock);
	javaAttached--;
	pthread_mutex_unlock(&javaLock);
}

static void javaCreateKey(void) {
	if (pthread_key_create(&javaKey, javaDetach) != 0) { javaAbort("cannot create the Java environment key"); }
}

/* The context class loader of the thread running JNI_OnLoad, as a global
 * reference, and ClassLoader.loadClass. Returns 0 when reading them fails,
 * with no exception left pending; *loader stays NULL when the thread has no
 * context class loader, and classes then resolve through FindClass. */
static int javaReadLoader(JNIEnv* env, jobject* loader, jmethodID* loadClass) {
	*loader = NULL;
	*loadClass = NULL;
	if ((*env)->PushLocalFrame(env, 4) != 0) {
		(*env)->ExceptionClear(env);
		return 0;
	}
	int read = 0;
	jvalue none[1];
	none[0].j = 0;
	jclass threads = (*env)->FindClass(env, "java/lang/Thread");
	if ((*env)->ExceptionCheck(env) || threads == NULL) { goto done; }
	jmethodID current = (*env)->GetStaticMethodID(env, threads, "currentThread", "()Ljava/lang/Thread;");
	if ((*env)->ExceptionCheck(env) || current == NULL) { goto done; }
	jobject thread = (*env)->CallStaticObjectMethodA(env, threads, current, none);
	if ((*env)->ExceptionCheck(env) || thread == NULL) { goto done; }
	jmethodID context = (*env)->GetMethodID(env, threads, "getContextClassLoader", "()Ljava/lang/ClassLoader;");
	if ((*env)->ExceptionCheck(env) || context == NULL) { goto done; }
	jobject found = (*env)->CallObjectMethodA(env, thread, context, none);
	if ((*env)->ExceptionCheck(env)) { goto done; }
	if (found == NULL) {
		read = 1;
		goto done;
	}
	jclass loaders = (*env)->FindClass(env, "java/lang/ClassLoader");
	if ((*env)->ExceptionCheck(env) || loaders == NULL) { goto done; }
	jmethodID load = (*env)->GetMethodID(env, loaders, "loadClass", "(Ljava/lang/String;)Ljava/lang/Class;");
	if ((*env)->ExceptionCheck(env) || load == NULL) { goto done; }
	jobject global = (*env)->NewGlobalRef(env, found);
	if ((*env)->ExceptionCheck(env) || global == NULL) { goto done; }
	*loader = global;
	*loadClass = load;
	read = 1;
done:
	if ((*env)->ExceptionCheck(env)) { (*env)->ExceptionClear(env); }
	(*env)->PopLocalFrame(env, NULL);
	return read;
}

int btrcJavaAdopt(JavaVM* machine) {
	if (machine == NULL) { javaAbort("an adopted Java VM cannot be null"); }
	/* JNI_OnLoad runs on a thread the VM attached, so GetEnv answers without
	 * attaching; this thread's JNI calls run outside javaLock. */
	JNIEnv* environment = NULL;
	jint status = (*machine)->GetEnv(machine, (void**)&environment, JNI_VERSION_1_6);
	if (status != JNI_OK || environment == NULL) { return status != JNI_OK ? (int)status : JNI_ERR; }
	jobject loader = NULL;
	jmethodID loadClass = NULL;
	if (!javaReadLoader(environment, &loader, &loadClass)) { return JNI_ERR; }
	pthread_mutex_lock(&javaLock);
	if (javaMachine != NULL || javaDestroyed) {
		pthread_mutex_unlock(&javaLock);
		javaAbort("a process runs at most one Java VM");
	}
#ifdef BTRC_JAVA_DESKTOP_HOST
	if (javaOptionCount != 0) {
		pthread_mutex_unlock(&javaLock);
		javaAbort("Java VM options apply only to a VM this library creates, not to an adopted one");
	}
#endif
	javaMachine = machine;
	javaAdopted = 1;
	javaLoader = loader;
	javaLoadClass = loadClass;
	pthread_mutex_unlock(&javaLock);
	javaThreadEnvironment = environment;
	return JNI_OK;
}

int btrcJavaRunning(void) {
	pthread_mutex_lock(&javaLock);
	int running = javaMachine != NULL;
	pthread_mutex_unlock(&javaLock);
	return running;
}

int btrcJavaAdopted(void) {
	pthread_mutex_lock(&javaLock);
	int adopted = javaAdopted;
	pthread_mutex_unlock(&javaLock);
	return adopted;
}

long long btrcJavaLiveClaims(void) {
	pthread_mutex_lock(&javaLock);
	long long claims = javaClaims;
	pthread_mutex_unlock(&javaLock);
	return claims;
}

int btrcJavaAttachedThreads(void) {
	pthread_mutex_lock(&javaLock);
	int attached = javaAttached;
	pthread_mutex_unlock(&javaLock);
	return attached;
}

JNIEnv* btrcJavaEnvironment(void) {
	if (javaThreadEnvironment != NULL) { return javaThreadEnvironment; }
	pthread_mutex_lock(&javaLock);
	JavaVM* machine = javaMachine;
	pthread_mutex_unlock(&javaLock);
	if (machine == NULL) { javaAbort("no Java VM is running; create one with JavaVirtualMachine"); }
	JNIEnv* environment = NULL;
	jint status = (*machine)->GetEnv(machine, (void**)&environment, JNI_VERSION_1_6);
	if (status == JNI_EDETACHED) {
		pthread_once(&javaKeyOnce, javaCreateKey);
		/* A daemon thread never holds DestroyJavaVM back. */
#ifdef __ANDROID__
		status = (*machine)->AttachCurrentThreadAsDaemon(machine, &environment, NULL);
#else
		status = (*machine)->AttachCurrentThreadAsDaemon(machine, (void**)&environment, NULL);
#endif
		if (status != JNI_OK || environment == NULL) { javaAbort("cannot attach this thread to the Java VM"); }
		if (pthread_setspecific(javaKey, environment) != 0) { javaAbort("cannot mark an attached thread"); }
		pthread_mutex_lock(&javaLock);
		javaAttached++;
		pthread_mutex_unlock(&javaLock);
	} else if (status != JNI_OK || environment == NULL) {
		javaAbort("the Java VM does not support JNI 1.6");
	}
	javaThreadEnvironment = environment;
	return environment;
}

static void javaReference(bool weak, bool claim) {
	pthread_mutex_lock(&javaLock);
	const char* problem = javaReferenceChange(weak ? &javaWeaks : &javaClaims, javaMachine != NULL, weak, claim);
	pthread_mutex_unlock(&javaLock);
	if (problem != NULL) { javaAbort(problem); }
}

void btrcJavaClaim(void) { javaReference(false, true); }
void btrcJavaUnclaim(void) { javaReference(false, false); }
void btrcJavaWeakClaim(void) { javaReference(true, true); }
void btrcJavaWeakUnclaim(void) { javaReference(true, false); }

long long btrcJavaLiveWeaks(void) {
	pthread_mutex_lock(&javaLock);
	long long weaks = javaWeaks;
	pthread_mutex_unlock(&javaLock);
	return weaks;
}

/* Formats Throwable.toString() in its own local frame. A second exception
 * while doing so has no meaningful translation, so it terminates. */
static void javaDescribe(JNIEnv* env, jthrowable thrown, const char* prefix, char* message, size_t capacity) {
	if ((*env)->PushLocalFrame(env, 4) != 0) { javaAbort("out of memory while describing a Java exception"); }
	jclass object = (*env)->FindClass(env, "java/lang/Object");
	if ((*env)->ExceptionCheck(env) || object == NULL) { javaAbort("cannot describe a Java exception"); }
	jmethodID toString = (*env)->GetMethodID(env, object, "toString", "()Ljava/lang/String;");
	if ((*env)->ExceptionCheck(env) || toString == NULL) { javaAbort("cannot describe a Java exception"); }
	jvalue none[1];
	none[0].j = 0;
	jstring text = (jstring)(*env)->CallObjectMethodA(env, thrown, toString, none);
	if ((*env)->ExceptionCheck(env) || text == NULL) { javaAbort("a Java exception's toString failed"); }
	jsize count = (*env)->GetStringLength(env, text);
	if ((*env)->ExceptionCheck(env)) { javaAbort("cannot describe a Java exception"); }
	jchar* units = malloc((count > 0 ? (size_t)count : 1u) * sizeof *units);
	if (units == NULL) { javaAbort("out of memory"); }
	(*env)->GetStringRegion(env, text, 0, count, units);
	if ((*env)->ExceptionCheck(env)) { javaAbort("cannot describe a Java exception"); }
	long long length;
	char* encoded = javaCopyUtf8(units, count, true, &length);
	if (encoded == NULL) { javaAbort("a Java exception description is too long"); }
	snprintf(message, capacity, "%s%s", prefix, encoded);
	free(encoded);
	free(units);
	(*env)->PopLocalFrame(env, NULL);
}

void btrcJavaDiscardLocalFrame(void* frame) {
	if (frame == NULL) { return; }
	JNIEnv* env = (JNIEnv*)frame;
	if ((*env)->ExceptionCheck(env)) { (*env)->ExceptionClear(env); }
	(*env)->PopLocalFrame(env, NULL);
}

void btrcJavaTakeException(JNIEnv* env, int pop, char* message, size_t capacity) {
	jthrowable thrown = (*env)->ExceptionOccurred(env);
	if (thrown == NULL) { javaAbort("no Java exception is pending"); }
	(*env)->ExceptionClear(env);
	javaDescribe(env, thrown, "JavaException: ", message, capacity);
	(*env)->DeleteLocalRef(env, thrown);
	if (pop) { (*env)->PopLocalFrame(env, NULL); }
}

/* The class file and the running VM disagree about a member or class: no
 * program can recover, so this terminates naming both. Any other pending
 * exception (a static initializer's failure) is thrown again for the adapter
 * to translate. */
static void javaRequireLinked(JNIEnv* env, const char* owner, const char* name, const char* descriptor) {
	jthrowable thrown = (*env)->ExceptionOccurred(env);
	(*env)->ExceptionClear(env);
	static const char* const linkage[] = {"java/lang/NoSuchMethodError", "java/lang/NoSuchFieldError", "java/lang/NoClassDefFoundError", "java/lang/ClassNotFoundException"};
	int mismatch = 0;
	for (size_t index = 0; index < sizeof linkage / sizeof linkage[0] && !mismatch; index++) {
		jclass type = (*env)->FindClass(env, linkage[index]);
		if ((*env)->ExceptionCheck(env) || type == NULL) { javaAbort("cannot classify a Java linkage failure"); }
		mismatch = (*env)->IsInstanceOf(env, thrown, type) == JNI_TRUE;
		(*env)->DeleteLocalRef(env, type);
	}
	if (mismatch) {
		char detail[512];
		javaDescribe(env, thrown, "", detail, sizeof detail);
		fprintf(stderr, "Library.Java: metadata/runtime API mismatch for %s%s%s%s: %s\n", owner, name[0] ? "." : "", name, descriptor, detail);
		abort();
	}
	if ((*env)->Throw(env, thrown) != 0) { javaAbort("cannot rethrow a Java exception"); }
	(*env)->DeleteLocalRef(env, thrown);
}

/* An adopted VM's application classes resolve through its cached ClassLoader,
 * so a thread this runtime attached sees them too; FindClass there would
 * search the system class loader (native-interop-ownership.md 2.3, "VM
 * lifetime"). A class that loader does not know falls back to FindClass, for
 * a host whose JNI_OnLoad thread had an unrelated context class loader.
 * Returns a local reference, or NULL with an exception pending. */
static jclass javaLoadClassNamed(JNIEnv* env, jobject loader, jmethodID loadClass, const char* binaryName) {
	char* dotted = javaDottedName(binaryName);
	jstring name = btrcJavaNewString(env, dotted);
	free(dotted);
	if ((*env)->ExceptionCheck(env)) { return NULL; }
	jvalue argument[1];
	argument[0].l = name;
	jclass local = (jclass)(*env)->CallObjectMethodA(env, loader, loadClass, argument);
	int failed = (*env)->ExceptionCheck(env);
	(*env)->DeleteLocalRef(env, name);
	if (!failed) { return local; }
	(*env)->ExceptionClear(env);
	return (*env)->FindClass(env, binaryName);
}

jclass btrcJavaClass(JNIEnv* env, jclass* slot, const char* binaryName) {
	pthread_mutex_lock(&javaLock);
	jclass cached = *slot;
	jobject loader = javaLoader;
	jmethodID loadClass = javaLoadClass;
	pthread_mutex_unlock(&javaLock);
	if (cached != NULL) { return cached; }
	jclass local = loader != NULL ? javaLoadClassNamed(env, loader, loadClass, binaryName) : (*env)->FindClass(env, binaryName);
	if ((*env)->ExceptionCheck(env)) {
		javaRequireLinked(env, binaryName, "", "");
		return NULL;
	}
	if (local == NULL) { javaAbort("FindClass returned null without an exception"); }
	jclass global = (jclass)(*env)->NewGlobalRef(env, local);
	(*env)->DeleteLocalRef(env, local);
	if (global == NULL) { javaAbort("out of memory for a global class reference"); }
	pthread_mutex_lock(&javaLock);
	if (*slot == NULL) {
		javaRemember(&javaClasses, slot);
		*slot = global;
		global = NULL;
	}
	cached = *slot;
	pthread_mutex_unlock(&javaLock);
	if (global != NULL) { (*env)->DeleteGlobalRef(env, global); }
	return cached;
}

jmethodID btrcJavaMethod(JNIEnv* env, jclass owner, jmethodID* slot, const char* name, const char* descriptor, int isStatic) {
	pthread_mutex_lock(&javaLock);
	jmethodID cached = *slot;
	pthread_mutex_unlock(&javaLock);
	if (cached != NULL) { return cached; }
	jmethodID found = isStatic ? (*env)->GetStaticMethodID(env, owner, name, descriptor) : (*env)->GetMethodID(env, owner, name, descriptor);
	if ((*env)->ExceptionCheck(env)) {
		javaRequireLinked(env, "", name, descriptor);
		return NULL;
	}
	if (found == NULL) { javaAbort("a method ID lookup returned null without an exception"); }
	pthread_mutex_lock(&javaLock);
	if (*slot == NULL) {
		javaRemember(&javaMethods, slot);
		*slot = found;
	}
	cached = *slot;
	pthread_mutex_unlock(&javaLock);
	return cached;
}

jfieldID btrcJavaField(JNIEnv* env, jclass owner, jfieldID* slot, const char* name, const char* descriptor, int isStatic) {
	pthread_mutex_lock(&javaLock);
	jfieldID cached = *slot;
	pthread_mutex_unlock(&javaLock);
	if (cached != NULL) { return cached; }
	jfieldID found = isStatic ? (*env)->GetStaticFieldID(env, owner, name, descriptor) : (*env)->GetFieldID(env, owner, name, descriptor);
	if ((*env)->ExceptionCheck(env)) {
		javaRequireLinked(env, "", name, descriptor);
		return NULL;
	}
	if (found == NULL) { javaAbort("a field ID lookup returned null without an exception"); }
	pthread_mutex_lock(&javaLock);
	if (*slot == NULL) {
		javaRemember(&javaFields, slot);
		*slot = found;
	}
	cached = *slot;
	pthread_mutex_unlock(&javaLock);
	return cached;
}

static void javaNoMain(void) { javaAbort("the main thread is not established: this Java VM has no main Looper (android.os.Looper.getMainLooper() is null or absent)"); }

/* The thread of android.os.Looper.getMainLooper() (native-interop-ownership.md
 * 2.3, "Executors"), resolved through the application ClassLoader like every
 * class, read once and cached as a global reference outside the user count.
 * A VM whose Looper class is absent (a host JVM) or whose main Looper is not
 * prepared yet has no main thread, which terminates. */
static jobject javaMainThread(JNIEnv* env) {
	pthread_mutex_lock(&javaLock);
	jobject cached = javaMain;
	jobject loader = javaLoader;
	jmethodID loadClass = javaLoadClass;
	pthread_mutex_unlock(&javaLock);
	if (cached != NULL) { return cached; }
	if ((*env)->PushLocalFrame(env, 4) != 0) { javaAbort("out of memory while finding the main thread"); }
	jclass looper = loader != NULL ? javaLoadClassNamed(env, loader, loadClass, "android/os/Looper") : (*env)->FindClass(env, "android/os/Looper");
	if ((*env)->ExceptionCheck(env) || looper == NULL) {
		(*env)->ExceptionClear(env);
		javaNoMain();
	}
	jmethodID getMainLooper = (*env)->GetStaticMethodID(env, looper, "getMainLooper", "()Landroid/os/Looper;");
	if ((*env)->ExceptionCheck(env) || getMainLooper == NULL) {
		(*env)->ExceptionClear(env);
		javaNoMain();
	}
	jvalue none[1];
	none[0].j = 0;
	jobject mainLooper = (*env)->CallStaticObjectMethodA(env, looper, getMainLooper, none);
	if ((*env)->ExceptionCheck(env)) { javaAbort("android.os.Looper.getMainLooper() threw"); }
	if (mainLooper == NULL) { javaNoMain(); }
	jmethodID getThread = (*env)->GetMethodID(env, looper, "getThread", "()Ljava/lang/Thread;");
	if ((*env)->ExceptionCheck(env) || getThread == NULL) { javaAbort("android.os.Looper has no getThread()"); }
	jobject thread = (*env)->CallObjectMethodA(env, mainLooper, getThread, none);
	if ((*env)->ExceptionCheck(env) || thread == NULL) { javaAbort("the main Looper has no thread"); }
	jobject global = (*env)->NewGlobalRef(env, thread);
	if ((*env)->ExceptionCheck(env) || global == NULL) { javaAbort("out of memory for the main thread's global reference"); }
	(*env)->PopLocalFrame(env, NULL);
	pthread_mutex_lock(&javaLock);
	if (javaMain == NULL) {
		javaMain = global;
		global = NULL;
	}
	cached = javaMain;
	pthread_mutex_unlock(&javaLock);
	if (global != NULL) { (*env)->DeleteGlobalRef(env, global); }
	return cached;
}

void btrcJavaRequireMain(JNIEnv* env, const char* what) {
	if (javaOnMain == 0) {
		if ((*env)->ExceptionCheck(env)) { javaAbort("a Java exception is pending at a main-thread check"); }
		jobject mainThread = javaMainThread(env);
		if ((*env)->PushLocalFrame(env, 2) != 0) { javaAbort("out of memory while checking the main thread"); }
		jclass threads = (*env)->FindClass(env, "java/lang/Thread");
		if ((*env)->ExceptionCheck(env) || threads == NULL) { javaAbort("cannot find java.lang.Thread"); }
		jmethodID current = (*env)->GetStaticMethodID(env, threads, "currentThread", "()Ljava/lang/Thread;");
		if ((*env)->ExceptionCheck(env) || current == NULL) { javaAbort("cannot find Thread.currentThread()"); }
		jvalue none[1];
		none[0].j = 0;
		jobject thread = (*env)->CallStaticObjectMethodA(env, threads, current, none);
		if ((*env)->ExceptionCheck(env) || thread == NULL) { javaAbort("Thread.currentThread() failed"); }
		javaOnMain = (*env)->IsSameObject(env, thread, mainThread) == JNI_TRUE ? 1 : -1;
		(*env)->PopLocalFrame(env, NULL);
	}
	if (javaOnMain < 0) {
		fprintf(stderr, "%s: called off the main thread\n", what);
		abort();
	}
}

jstring btrcJavaNewString(JNIEnv* env, const char* text) {
	if (text == NULL) { return NULL; }
	jsize count;
	jchar* units = javaUtf16(text, &count);
	jstring result = (*env)->NewString(env, units, count);
	free(units);
	return result;
}

long long btrcJavaStringLength(const jchar* units, jsize count) {
	return javaUtf8(units, count, NULL, false);
}

void btrcJavaEncodeString(const jchar* units, jsize count, char* text) {
	javaUtf8(units, count, text, false);
}

JNIEnv* btrcJavaEnter(JNIEnv* env) {
	if (env == NULL) { javaAbort("a Java native thunk requires its environment"); }
	JNIEnv* previous = javaThreadEnvironment;
	javaThreadEnvironment = env;
	return previous;
}

void btrcJavaLeave(JNIEnv* previous) { javaThreadEnvironment = previous; }

void btrcJavaThrow(JNIEnv* env, const char* className, const char* message) {
	if ((*env)->ExceptionCheck(env)) { return; }
	if ((*env)->PushLocalFrame(env, 3) != 0) { return; }
	jclass type = (*env)->FindClass(env, className);
	if ((*env)->ExceptionCheck(env) || type == NULL) {
		(*env)->PopLocalFrame(env, NULL);
		return;
	}
	jmethodID create = (*env)->GetMethodID(env, type, "<init>", "(Ljava/lang/String;)V");
	if ((*env)->ExceptionCheck(env) || create == NULL) {
		(*env)->PopLocalFrame(env, NULL);
		return;
	}
	jstring text = btrcJavaNewString(env, message);
	if ((*env)->ExceptionCheck(env)) {
		(*env)->PopLocalFrame(env, NULL);
		return;
	}
	jvalue argument[1];
	argument[0].l = text;
	jthrowable thrown = (jthrowable)(*env)->NewObjectA(env, type, create, argument);
	if ((*env)->ExceptionCheck(env) || thrown == NULL) {
		(*env)->PopLocalFrame(env, NULL);
		return;
	}
	if ((*env)->Throw(env, thrown) != 0) { javaAbort("cannot throw a Java exception"); }
	(*env)->PopLocalFrame(env, NULL);
}

char* btrcJavaCopyString(JNIEnv* env, jstring value) {
	jsize count = (*env)->GetStringLength(env, value);
	if ((*env)->ExceptionCheck(env)) { return NULL; }
	jchar* units = malloc((count > 0 ? (size_t)count : 1u) * sizeof *units);
	if (units == NULL) { javaAbort("out of memory"); }
	(*env)->GetStringRegion(env, value, 0, count, units);
	if ((*env)->ExceptionCheck(env)) {
		free(units);
		return NULL;
	}
	long long length;
	char* text = javaCopyUtf8(units, count, false, &length);
	free(units);
	if (text == NULL) {
		btrcJavaThrow(env, "java/lang/IllegalArgumentException", length < 0 ? "Java string contains U+0000, which a BTRC string cannot hold" : "Java string is too long for a BTRC string");
	}
	return text;
}

void btrcJavaNativeMethod(JNINativeMethod* entry, const char* name, const char* signature, void (*function)(void)) {
	_Static_assert(sizeof(void (*)(void)) == sizeof(void*), "JNI stores a native function as void*");
	entry->name = (char*)name;
	entry->signature = (char*)signature;
	memcpy(&entry->fnPtr, &function, sizeof entry->fnPtr);
}

jint btrcJavaRegisterNatives(JNIEnv* env, jclass owner, const JNINativeMethod* methods, jint count, const char* binaryName) {
	jint status = (*env)->RegisterNatives(env, owner, methods, count);
	if ((*env)->ExceptionCheck(env)) {
		javaRequireLinked(env, binaryName, "", "");
		return JNI_ERR;
	}
	if (status != JNI_OK) { javaAbort("RegisterNatives failed without an exception"); }
	return status;
}

void btrcJavaNativesOpened(void) {
	pthread_mutex_lock(&javaLock);
	javaNatives++;
	pthread_mutex_unlock(&javaLock);
}

void btrcJavaNativesClosed(void) {
	pthread_mutex_lock(&javaLock);
	if (javaNatives <= 0) {
		pthread_mutex_unlock(&javaLock);
		javaAbort("a Java natives holder was freed twice");
	}
	javaNatives--;
	pthread_mutex_unlock(&javaLock);
}

int btrcJavaLiveNatives(void) {
	pthread_mutex_lock(&javaLock);
	int natives = javaNatives;
	pthread_mutex_unlock(&javaLock);
	return natives;
}

void btrcJavaDestroy(void) {
	pthread_mutex_lock(&javaLock);
	JavaVM* machine = javaMachine;
	char problem[160] = "";
	if (machine == NULL) { snprintf(problem, sizeof problem, "no Java VM is running"); }
	else if (javaAdopted) { snprintf(problem, sizeof problem, "an adopted Java VM belongs to its host and is never destroyed"); }
	else if (!pthread_equal(javaCreator, pthread_self())) { snprintf(problem, sizeof problem, "only the thread that created the Java VM can destroy it"); }
	else if (javaClaims != 0) { snprintf(problem, sizeof problem, "the Java VM was destroyed with %lld live references", javaClaims); }
	else if (javaWeaks != 0) { snprintf(problem, sizeof problem, "the Java VM was destroyed with %lld live weak references", javaWeaks); }
	else if (javaAttached != 0) { snprintf(problem, sizeof problem, "the Java VM was destroyed with %d attached threads", javaAttached); }
	pthread_mutex_unlock(&javaLock);
	if (problem[0]) { javaAbort(problem); }
	JNIEnv* env = btrcJavaEnvironment();
	/* The cache is outside the user count: its global class references go
	 * first, and its IDs die with the VM. */
	pthread_mutex_lock(&javaLock);
	javaForgetAll(env, JAVA_CLASS_SLOT, &javaClasses);
	if (javaMain != NULL) {
		(*env)->DeleteGlobalRef(env, javaMain);
		javaMain = NULL;
	}
	javaForgetAll(env, JAVA_METHOD_SLOT, &javaMethods);
	javaForgetAll(env, JAVA_FIELD_SLOT, &javaFields);
	javaMachine = NULL;
	javaDestroyed = 1;
	pthread_mutex_unlock(&javaLock);
	javaThreadEnvironment = NULL;
	if ((*machine)->DestroyJavaVM(machine) != JNI_OK) { javaAbort("the Java VM did not shut down"); }
}
