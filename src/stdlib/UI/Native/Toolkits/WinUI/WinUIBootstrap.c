/* Finding the Windows App Runtime and bootstrapping it into an unpackaged
 * process (WinUIPrivate.h), the newest runtime this toolkit can use first.
 * The Windows App SDK's bootstrapper,
 * Microsoft.WindowsAppRuntime.Bootstrap.dll, is used when it sits beside
 * this module or the program: MddBootstrapInitialize2 adds the runtime to
 * the process. Without it, Windows 11's own dynamic dependencies
 * (TryCreatePackageDependency, AddPackageDependency in kernelbase) add the
 * installed runtime package, which the runtime installer does not ship the
 * bootstrapper in. A bootstrapper inside an installed runtime package is
 * the last resort. Nothing of the Windows App SDK is linked. */
#include "../../Shim/ShimBuiltinNames.h"
#include "WinUIPrivate.h"
#include <appmodel.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* Microsoft's publisher ID, the suffix of every runtime package family. */
#define BTRC_XAML_PUBLISHER L"8wekyb3d8bbwe"
#define BTRC_XAML_BOOTSTRAPPER L"Microsoft.WindowsAppRuntime.Bootstrap.dll"

typedef union BtrcXamlPackageVersion {
	UINT64 version;
	struct { UINT16 revision, build, minor, major; } parts;
} BtrcXamlPackageVersion;
typedef HRESULT(WINAPI* BtrcMddBootstrapInitialize2Fn)(UINT32 majorMinorVersion, PCWSTR versionTag, BtrcXamlPackageVersion minVersion, INT32 options);
typedef void(WINAPI* BtrcMddBootstrapShutdownFn)(void);

/* Windows 11's dynamic dependencies (appmodel.h), looked up at run time:
 * Windows 10 has none. */
typedef HRESULT(WINAPI* BtrcTryCreatePackageDependencyFn)(PSID user, PCWSTR family, BtrcXamlPackageVersion minimum, INT32 architectures, INT32 lifetime, PCWSTR artifact, INT32 options, PWSTR* identity);
typedef HRESULT(WINAPI* BtrcAddPackageDependencyFn)(PCWSTR identity, INT32 rank, INT32 options, void** context, PWSTR* fullName);
typedef HRESULT(WINAPI* BtrcRemovePackageDependencyFn)(void* context);
enum {
	BTRC_DEPENDENCY_X86 = 0x2,
	BTRC_DEPENDENCY_X64 = 0x4,
	BTRC_DEPENDENCY_ARM64 = 0x10,
	BTRC_DEPENDENCY_LIFETIME_PROCESS = 0,
	BTRC_DEPENDENCY_OPTIONS_NONE = 0
};

static HMODULE localBootstrap(void);
static const wchar_t* processArchitecture(void);
static bool runtimePackage(unsigned int revision, wchar_t* family, UINT32* count, UINT32* length);
static HMODULE packageBootstrap(const wchar_t* name);
static HRESULT addRuntimePackage(const wchar_t* family, void** context, bool* available);
static HRESULT initializeVersion(HMODULE module, unsigned int version, bool* available);
static bool runtimeFailure(char* reason, size_t size, int problem, unsigned int oldest, unsigned int newest, unsigned long result);
static void removeDependency(void* context);
static void shutdownBootstrap(HMODULE module);
#include "WinUIBootstrapPolicy.generated.h"

static BootstrapState runtime;

/* The architecture as package full names spell it. */
static const wchar_t* processArchitecture(void) {
#if defined(_M_ARM64) || defined(__aarch64__)
	return L"arm64";
#elif defined(_M_X64) || defined(__x86_64__)
	return L"x64";
#else
	return L"x86";
#endif
}

/* The directory of this module, with its trailing separator. */
static bool moduleDirectory(wchar_t* directory, size_t size) {
	HMODULE self = NULL;
	if (!GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT, (LPCWSTR)(const void*)&runtime, &self)) { return false; }
	DWORD length = GetModuleFileNameW(self, directory, (DWORD)size);
	if (length == 0u || length >= size) { return false; }
	wchar_t* slash = wcsrchr(directory, L'\\');
	if (slash == NULL) { return false; }
	slash[1] = L'\0';
	return true;
}

static HMODULE loadFrom(const wchar_t* directory) {
	wchar_t path[MAX_PATH];
	if (_snwprintf(path, MAX_PATH, L"%ls%ls", directory, BTRC_XAML_BOOTSTRAPPER) < 0) { return NULL; }
	if (GetFileAttributesW(path) == INVALID_FILE_ATTRIBUTES) { return NULL; }
	return LoadLibraryExW(path, NULL, LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR | LOAD_LIBRARY_SEARCH_DEFAULT_DIRS);
}

static HMODULE localBootstrap(void) {
	wchar_t directory[MAX_PATH];
	HMODULE module = moduleDirectory(directory, MAX_PATH) ? loadFrom(directory) : NULL;
#if defined(_WIN32)
	if (module == NULL) { module = LoadLibraryExW(L"Microsoft.WindowsAppRuntime.Bootstrap.dll", NULL, LOAD_LIBRARY_SEARCH_APPLICATION_DIR); }
#endif
	return module;
}

static bool runtimePackage(unsigned int revision, wchar_t* family, UINT32* count, UINT32* length) {
	if (_snwprintf(family, 96, L"Microsoft.WindowsAppRuntime.1.%u_%ls", revision, BTRC_XAML_PUBLISHER) < 0) { return false; }
	return GetPackagesByPackageFamily(family, count, NULL, length, NULL) == ERROR_INSUFFICIENT_BUFFER && *count != 0u;
}

static HMODULE packageBootstrap(const wchar_t* name) {
	wchar_t directory[MAX_PATH];
	UINT32 size = MAX_PATH - 2u;
	if (GetPackagePathByFullName(name, &size, directory) != ERROR_SUCCESS) { return NULL; }
	wcscat(directory, L"\\");
	return loadFrom(directory);
}

static FARPROC systemEntry(const char* name) {
	HMODULE kernel = GetModuleHandleW(L"kernelbase.dll");
	return kernel == NULL ? NULL : GetProcAddress(kernel, name);
}

static HRESULT addRuntimePackage(const wchar_t* family, void** context, bool* available) {
	union { FARPROC procedure; BtrcTryCreatePackageDependencyFn function; } create;
	union { FARPROC procedure; BtrcAddPackageDependencyFn function; } add;
	create.procedure = systemEntry("TryCreatePackageDependency");
	add.procedure = systemEntry("AddPackageDependency");
	*available = create.function != NULL && add.function != NULL;
	if (!*available) { return E_NOTIMPL; }
#if defined(_M_ARM64) || defined(__aarch64__)
	INT32 architecture = BTRC_DEPENDENCY_ARM64;
#elif defined(_M_X64) || defined(__x86_64__)
	INT32 architecture = BTRC_DEPENDENCY_X64;
#else
	INT32 architecture = BTRC_DEPENDENCY_X86;
#endif
	BtrcXamlPackageVersion any = {0u};
	PWSTR identity = NULL;
	HRESULT result = create.function(NULL, family, any, architecture, BTRC_DEPENDENCY_LIFETIME_PROCESS, NULL, BTRC_DEPENDENCY_OPTIONS_NONE, &identity);
	if (SUCCEEDED(result)) {
		PWSTR fullName = NULL;
		result = add.function(identity, 0, BTRC_DEPENDENCY_OPTIONS_NONE, context, &fullName);
		HeapFree(GetProcessHeap(), 0u, identity);
		if (fullName != NULL) { HeapFree(GetProcessHeap(), 0u, fullName); }
	}
	return result;
}

static HRESULT initializeVersion(HMODULE module, unsigned int version, bool* available) {
	union { FARPROC procedure; BtrcMddBootstrapInitialize2Fn function; } entry;
	entry.procedure = GetProcAddress(module, "MddBootstrapInitialize2");
	*available = entry.function != NULL;
	BtrcXamlPackageVersion any = {0u};
	return *available ? entry.function(version, L"", any, 0) : E_NOTIMPL;
}

static bool runtimeFailure(char* reason, size_t size, int problem, unsigned int oldest, unsigned int newest, unsigned long result) {
	switch (problem) {
	case RUNTIME_OLD_WINDOWS:
		(void)snprintf(reason, size, "WinUI 3 needs Windows 10 1809 (build 17763) or later; this is build %lu", result);
		break;
	case RUNTIME_NO_ENTRY:
		(void)snprintf(reason, size, "%ls has no MddBootstrapInitialize2", BTRC_XAML_BOOTSTRAPPER);
		break;
	case RUNTIME_ADD_FAILED:
		(void)snprintf(reason, size, "Windows cannot add the Windows App Runtime 1.%u (%ls) to this process (0x%08lx)", oldest, processArchitecture(), result);
		break;
	case RUNTIME_INIT_FAILED:
		(void)snprintf(reason, size, "MddBootstrapInitialize2 found no Windows App Runtime 1.%u to 1.%u (0x%08lx)", oldest, newest, result);
		break;
	default:
		(void)snprintf(reason, size,
		               "the Windows App Runtime is not installed: no %ls beside the program and no package Microsoft.WindowsAppRuntime.1.%u to 1.%u (%ls)",
		               BTRC_XAML_BOOTSTRAPPER, oldest, newest, processArchitecture());
	}
	return false;
}

static void removeDependency(void* context) {
	union { FARPROC procedure; BtrcRemovePackageDependencyFn function; } remove;
	remove.procedure = systemEntry("RemovePackageDependency");
	if (remove.function != NULL) { remove.function(context); }
}

static void shutdownBootstrap(HMODULE module) {
	union { FARPROC procedure; BtrcMddBootstrapShutdownFn function; } entry;
	entry.procedure = GetProcAddress(module, "MddBootstrapShutdown");
	if (entry.function != NULL) { entry.function(); }
}

bool btrcXamlBootstrap(char* reason, size_t size) { return bootstrapRuntime(&runtime, reason, size); }

void btrcXamlBootstrapShutdown(void) { shutdownRuntime(&runtime); }
