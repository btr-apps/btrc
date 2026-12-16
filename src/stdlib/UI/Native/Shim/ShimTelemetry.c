#if defined(__linux__) || defined(__ANDROID__)
#ifndef _GNU_SOURCE
#define _GNU_SOURCE 1
#endif
#elif defined(__APPLE__)
#ifndef _DARWIN_C_SOURCE
#define _DARWIN_C_SOURCE 1
#endif
#endif

#if defined(_WIN32)
#ifndef _WIN32_WINNT
#define _WIN32_WINNT 0x0601
#endif
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <winsock2.h>
#include <ws2tcpip.h>
#if defined(__has_include)
#if __has_include(<afunix.h>)
#include <afunix.h>
#define BTRC_SHIM_WIN_HAS_AFUNIX 1
#endif
#endif
#include <windows.h>
#include "../../../System/Platform/Windows/PerformanceClock.h"
#else
#include <arpa/inet.h>
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <unistd.h>
#if defined(__APPLE__)
#include <TargetConditionals.h>
#include <mach/mach.h>
#include <mach/mach_time.h>
#elif defined(__linux__) || defined(__ANDROID__)
#include <elf.h>
#include <link.h>
#include <sys/ucontext.h>
#endif
#endif

#include "ShimTelemetry.h"

#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "../../../../runtime/gpu/gpu_telemetry_bridge.h"

#include "ShimTelemetryIO.h"

#include "ShimTelemetryHost.generated.h"
#if defined(__linux__) || defined(__ANDROID__)
#include "ShimTelemetryLinux.generated.h"
#endif

/* ------------------------------------------------------------------ */
/* Portable primitives: mutex, condvar, monotonic clock                */
/* ------------------------------------------------------------------ */

#if defined(_WIN32)
typedef SRWLOCK BtrcShimMutex;
typedef CONDITION_VARIABLE BtrcShimCond;
typedef HANDLE BtrcShimThread;
#define BTRC_SHIM_MUTEX_INIT SRWLOCK_INIT
#define BTRC_SHIM_COND_INIT CONDITION_VARIABLE_INIT

static void btrcShimMutexLock(BtrcShimMutex* m) { AcquireSRWLockExclusive(m); }
static void btrcShimMutexUnlock(BtrcShimMutex* m) { ReleaseSRWLockExclusive(m); }
static void btrcShimCondBroadcast(BtrcShimCond* c) { WakeAllConditionVariable(c); }
static void btrcShimCondTimedWaitMs(BtrcShimCond* c, BtrcShimMutex* m, unsigned int ms) {
	(void)SleepConditionVariableSRW(c, m, (DWORD)ms, 0u);
}

static uint64_t btrcShimNowNs(void) {
	uint64_t now = winPerformanceNow();
	return now ? now : winPerformanceNanos(GetTickCount64(), 1000u);
}

static int btrcShimPid(void) { return (int)GetCurrentProcessId(); }
#else
typedef pthread_mutex_t BtrcShimMutex;
typedef pthread_cond_t BtrcShimCond;
typedef pthread_t BtrcShimThread;
#define BTRC_SHIM_MUTEX_INIT PTHREAD_MUTEX_INITIALIZER
#define BTRC_SHIM_COND_INIT PTHREAD_COND_INITIALIZER

static void btrcShimMutexLock(BtrcShimMutex* m) { pthread_mutex_lock(m); }
static void btrcShimMutexUnlock(BtrcShimMutex* m) { pthread_mutex_unlock(m); }
static void btrcShimCondBroadcast(BtrcShimCond* c) { pthread_cond_broadcast(c); }
static void btrcShimCondTimedWaitMs(BtrcShimCond* c, BtrcShimMutex* m, unsigned int ms) {
	struct timespec ts;
	clock_gettime(CLOCK_REALTIME, &ts);
	uint64_t due = telemetryDeadlineNs((uint64_t)ts.tv_sec, (uint64_t)ts.tv_nsec, ms);
	ts.tv_sec = (time_t)(due / 1000000000u);
	ts.tv_nsec = (long)(due % 1000000000u);
	pthread_cond_timedwait(c, m, &ts);
}

static uint64_t btrcShimNowNs(void) {
	struct timespec now;
#if defined(CLOCK_MONOTONIC_RAW)
	if (clock_gettime(CLOCK_MONOTONIC_RAW, &now) != 0)
#endif
	{
		if (clock_gettime(CLOCK_MONOTONIC, &now) != 0) { return 0ULL; }
	}
	return telemetryClockNs((uint64_t)now.tv_sec, (uint64_t)now.tv_nsec);
}

static int btrcShimPid(void) { return (int)getpid(); }
#endif

/* ------------------------------------------------------------------ */
/* Thread-safe UI-thread posted work queue (`btrcShimPost`)            */
/* ------------------------------------------------------------------ */

static BtrcShimMutex gPostLock = BTRC_SHIM_MUTEX_INIT;
static BtrcShimPostQueue gPostQueue;

static BtrcShimPostQueue* telemetryPostLock(void) {
	btrcShimMutexLock(&gPostLock);
	return &gPostQueue;
}

static void telemetryPostUnlock(void) { btrcShimMutexUnlock(&gPostLock); }

/* ------------------------------------------------------------------ */
/* Telemetry service and platform sampler handles                       */
/* ------------------------------------------------------------------ */

typedef struct BtrcShimTelemetryState {
	BtrcShimMutex lock;
	BtrcShimCond stopCond;
	BtrcShimCond sampleDoneCond;
	BtrcShimThread watchdogThread;
	BtrcTelemetryService service;
	atomic_int active;
	_Atomic(uint64_t) gpuAllocatedBytes;
	_Atomic(uint64_t) inputEventsReceived;

	/* UI thread identity for mid-hitch stack sampling */
#if defined(_WIN32)
	HANDLE mainThreadHandle;
	DWORD mainThreadId;
#elif defined(__APPLE__)
	thread_port_t mainMachThread;
#else
	pthread_t mainPthread;
	bool hasMainPthread;
#endif
} BtrcShimTelemetryState;

static BtrcShimTelemetryState gTel = {
	.lock = BTRC_SHIM_MUTEX_INIT,
	.stopCond = BTRC_SHIM_COND_INIT,
	.sampleDoneCond = BTRC_SHIM_COND_INIT,
#if defined(_WIN32)
	.mainThreadHandle = NULL,
	.mainThreadId = 0u,
#elif defined(__APPLE__)
	.mainMachThread = MACH_PORT_NULL,
#else
	.hasMainPthread = false,
#endif
};

static void btrcShimTelCaptureCurrentUiThread(void) {
	btrcShimMutexLock(&gTel.lock);
#if defined(_WIN32)
	DWORD tid = GetCurrentThreadId();
	if (gTel.mainThreadHandle == NULL || gTel.mainThreadId != tid) {
		HANDLE dup = NULL;
		if (DuplicateHandle(
				GetCurrentProcess(),
				GetCurrentThread(),
				GetCurrentProcess(),
				&dup,
				THREAD_SUSPEND_RESUME | THREAD_GET_CONTEXT | THREAD_QUERY_INFORMATION,
				FALSE,
				0u
			)) {
			if (gTel.mainThreadHandle != NULL) {
				CloseHandle(gTel.mainThreadHandle);
			}
			gTel.mainThreadHandle = dup;
			gTel.mainThreadId = tid;
		}
	}
#elif defined(__APPLE__)
	if (gTel.mainMachThread == MACH_PORT_NULL) {
		gTel.mainMachThread = mach_thread_self();
	}
#else
	gTel.mainPthread = pthread_self();
	gTel.hasMainPthread = true;
#endif
	btrcShimMutexUnlock(&gTel.lock);
}

static double telemetrySystemRefreshHz(void) {
#if defined(_WIN32)
	DEVMODEW dm = {0};
	dm.dmSize = (WORD)sizeof(dm);
	if (EnumDisplaySettingsW(NULL, ENUM_CURRENT_SETTINGS, &dm)) { return (double)dm.dmDisplayFrequency; }
#endif
	return 0.0;
}

/* ------------------------------------------------------------------ */
/* Platform stack sampling (> 100 ms hitches)                         */
/* ------------------------------------------------------------------ */

#if defined(__linux__) || defined(__ANDROID__)
static atomic_int gSampleState = SAMPLE_IDLE;
static BtrcTelemetryTrace gSignalTrace;
static bool gLinuxSigInstalled = false;
static struct sigaction gLinuxPrevSigAction;

static void btrcShimLinuxSampleHandler(int signo, siginfo_t* info, void* uctxPtr) {
	(void)signo;
	(void)info;
	if (!sampleLinuxClaim()) { return; }
	gSignalTrace.count = 0;
	if (uctxPtr != NULL) {
		const ucontext_t* uc = (const ucontext_t*)uctxPtr;
		BtrcTelemetryRegisters regs = {0};
#if defined(__x86_64__)
		regs.pc = (uintptr_t)uc->uc_mcontext.gregs[REG_RIP];
		regs.frame = (uintptr_t)uc->uc_mcontext.gregs[REG_RBP];
		regs.stack = (uintptr_t)uc->uc_mcontext.gregs[REG_RSP];
#elif defined(__aarch64__)
		regs.pc = (uintptr_t)uc->uc_mcontext.pc;
		regs.frame = (uintptr_t)uc->uc_mcontext.regs[29];
		regs.link = (uintptr_t)uc->uc_mcontext.regs[30];
		regs.stack = (uintptr_t)uc->uc_mcontext.sp;
#elif defined(__i386__)
		regs.pc = (uintptr_t)uc->uc_mcontext.gregs[REG_EIP];
		regs.frame = (uintptr_t)uc->uc_mcontext.gregs[REG_EBP];
		regs.stack = (uintptr_t)uc->uc_mcontext.gregs[REG_ESP];
#else
		(void)uc;
#endif
		telemetryWalk(&gSignalTrace, regs);
	}
	sampleLinuxReady();
}

static atomic_int* telLinuxSample(void) { return &gSampleState; }
static bool telLinuxSignal(const void* thread) { return pthread_kill(*(const pthread_t*)thread, SIGPROF) == 0; }
static void telLinuxSleepMs(void) {
	const struct timespec delay = {0, 1000000L};
	nanosleep(&delay, NULL);
}
static void telLinuxCopyTrace(void* trace) { *(BtrcTelemetryTrace*)trace = gSignalTrace; }

static void btrcShimLinuxInstallSampler(void) {
	if (gLinuxSigInstalled) {
		return;
	}
	struct sigaction sa;
	memset(&sa, 0, sizeof(sa));
	sa.sa_sigaction = btrcShimLinuxSampleHandler;
	sa.sa_flags = SA_SIGINFO | SA_RESTART;
	sigemptyset(&sa.sa_mask);
	if (sigaction(SIGPROF, &sa, &gLinuxPrevSigAction) == 0) {
		gLinuxSigInstalled = true;
	}
}

static void btrcShimLinuxUninstallSampler(void) {
	if (!gLinuxSigInstalled) {
		return;
	}
	(void)sigaction(SIGPROF, &gLinuxPrevSigAction, NULL);
	gLinuxSigInstalled = false;
}
#endif

#if defined(__APPLE__)
static void sampleAppleThread(thread_port_t thread, BtrcTelemetryTrace* trace) {
	if (thread == MACH_PORT_NULL || thread_suspend(thread) != KERN_SUCCESS) { return; }
#if defined(__arm64__) || defined(__aarch64__)
	arm_thread_state64_t state;
	mach_msg_type_number_t stateCount = ARM_THREAD_STATE64_COUNT;
	if (thread_get_state(thread, ARM_THREAD_STATE64, (thread_state_t)&state, &stateCount) == KERN_SUCCESS) {
		telemetryWalk(trace, (BtrcTelemetryRegisters){
			.pc = (uintptr_t)arm_thread_state64_get_pc(state),
			.frame = (uintptr_t)arm_thread_state64_get_fp(state),
			.link = (uintptr_t)arm_thread_state64_get_lr(state),
			.mode = TRACE_MACH_ARM64,
		});
	}
#elif defined(__x86_64__)
	x86_thread_state64_t state;
	mach_msg_type_number_t stateCount = x86_THREAD_STATE64_COUNT;
	if (thread_get_state(thread, x86_THREAD_STATE64, (thread_state_t)&state, &stateCount) == KERN_SUCCESS) {
		telemetryWalk(trace, (BtrcTelemetryRegisters){
			.pc = (uintptr_t)state.__rip, .frame = (uintptr_t)state.__rbp, .mode = TRACE_MACH,
		});
	}
#endif
	thread_resume(thread);
}
#endif

#if defined(_WIN32)
static void sampleWinThread(HANDLE threadHandle, bool onSelf, BtrcTelemetryTrace* trace) {
	if (onSelf || threadHandle == NULL) {
		void* raw[sizeof(trace->pcs) / sizeof(uintptr_t)];
		USHORT capacity = (USHORT)(sizeof(raw) / sizeof(*raw));
		trace->count = CaptureStackBackTrace(0u, capacity, raw, NULL);
		memcpy(trace->pcs, raw, trace->count * sizeof(*raw));
		return;
	}
	if (SuspendThread(threadHandle) == (DWORD)-1) { return; }
	CONTEXT ctx;
	memset(&ctx, 0, sizeof(ctx));
	ctx.ContextFlags = CONTEXT_CONTROL;
	if (GetThreadContext(threadHandle, &ctx)) {
		BtrcTelemetryRegisters regs = {0};
#if defined(_M_AMD64) || defined(__x86_64__)
		regs.pc = (uintptr_t)ctx.Rip;
		regs.frame = (uintptr_t)ctx.Rbp;
		regs.stack = (uintptr_t)ctx.Rsp;
#elif defined(_M_ARM64) || defined(__aarch64__)
		regs.pc = (uintptr_t)ctx.Pc;
		regs.frame = (uintptr_t)ctx.Fp;
		regs.link = (uintptr_t)ctx.Lr;
		regs.stack = (uintptr_t)ctx.Sp;
#elif defined(_M_IX86) || defined(__i386__)
		regs.pc = (uintptr_t)ctx.Eip;
		regs.frame = (uintptr_t)ctx.Ebp;
		regs.stack = (uintptr_t)ctx.Esp;
#endif
		telemetryWalk(trace, regs);
	}
	ResumeThread(threadHandle);
}
#endif

static bool telemetryReadFrame(uintptr_t address, uintptr_t* pair) {
#if defined(_WIN32)
	SIZE_T bytes = 0;
	return ReadProcessMemory(GetCurrentProcess(), (LPCVOID)address, pair, 2 * sizeof(*pair), &bytes) &&
		bytes == 2 * sizeof(*pair);
#elif defined(__APPLE__)
	vm_size_t bytes = 0;
	return vm_read_overwrite(mach_task_self(), (vm_address_t)address, 2 * sizeof(*pair),
		(vm_address_t)pair, &bytes) == KERN_SUCCESS && bytes == 2 * sizeof(*pair);
#else
	const uintptr_t* frame = (const uintptr_t*)address;
	pair[0] = frame[0];
	pair[1] = frame[1];
	return true;
#endif
}

#if defined(__linux__) || defined(__ANDROID__)
/* These adapters borrow the loader's native-width ELF records. Keep the
 * dl_iterate_phdr callback free of file access and cache locking. */
static pthread_mutex_t gElfLock = PTHREAD_MUTEX_INITIALIZER;
static BtrcShimElfCache gElfModules;

static BtrcShimElfCache* telLinuxLockCache(void) {
	pthread_mutex_lock(&gElfLock);
	return &gElfModules;
}
static void telLinuxUnlockCache(void) { pthread_mutex_unlock(&gElfLock); }

static int btrcShimElfFindModule(struct dl_phdr_info* info, size_t size, void* data) {
	(void)size;
	for (ElfW(Half) i = 0; i < info->dlpi_phnum; i++) {
		const ElfW(Phdr)* ph = &info->dlpi_phdr[i];
		if (ph->p_type == PT_LOAD && telemetrySelectImage(data, info->dlpi_name,
				(uintptr_t)info->dlpi_addr, (uintptr_t)ph->p_vaddr, (uintptr_t)ph->p_memsz)) {
			return 1;
		}
	}
	return 0;
}

static bool telLinuxFindImage(BtrcTelemetryImage* image) {
	return dl_iterate_phdr(btrcShimElfFindModule, image) != 0;
}

static int telLinuxOpen(const char* path) { return open(path, O_RDONLY | O_CLOEXEC); }
static void telLinuxClose(int fd) { close(fd); }
static int telLinuxReadLink(const char* path, char* exe, size_t capacity) { return (int)readlink(path, exe, capacity); }
static int telLinuxRead(int fd, uint64_t offset, void* out, size_t bytes) {
	if ((off_t)offset < 0 || (uint64_t)(off_t)offset != offset) { return 0; }
	ssize_t n = pread(fd, out, bytes, (off_t)offset);
	return n < 0 ? (errno == EINTR ? -1 : 0) : (int)n;
}

static bool telLinuxHeader(BtrcShimElfFile* file) {
	ElfW(Ehdr) h;
	if (!btrcShimElfRead(file->fd, 0, &h, sizeof(h)) || memcmp(h.e_ident, ELFMAG, SELFMAG) != 0 ||
		h.e_ident[EI_CLASS] != (sizeof(void*) == 8 ? ELFCLASS64 : ELFCLASS32) ||
		h.e_shentsize != sizeof(ElfW(Shdr))) { return false; }
	file->offset = h.e_shoff;
	file->count = h.e_shnum;
	file->namesIndex = h.e_shstrndx;
	file->stride = sizeof(ElfW(Shdr));
	return true;
}

static BtrcElfSection telLinuxSection(const void* sections, unsigned int index) {
	const ElfW(Shdr)* section = &((const ElfW(Shdr)*)sections)[index];
	return (BtrcElfSection){
		.offset = section->sh_offset, .size = section->sh_size, .name = section->sh_name,
		.type = section->sh_type, .link = section->sh_link,
		.symbolLayout = section->sh_entsize == sizeof(ElfW(Sym)),
		.symbolCount = (size_t)(section->sh_size / sizeof(ElfW(Sym))),
	};
}

static int telLinuxSymbol(const void* table, size_t index, BtrcShimElfSymbol* symbol) {
	const ElfW(Sym)* entry = &((const ElfW(Sym)*)table)[index];
	symbol->start = (uintptr_t)entry->st_value;
	symbol->size = (uintptr_t)entry->st_size;
	symbol->name = entry->st_name;
	return entry->st_shndx == SHN_UNDEF ? -1 : ELF64_ST_TYPE(entry->st_info);
}

static void telLinuxSort(BtrcShimElfSymbol* symbols, size_t count) {
	qsort(symbols, count, sizeof(*symbols), btrcShimElfCompareSymbols);
}
#endif

static void btrcShimFormatPc(uintptr_t pc, char* out, size_t outCap) {
#if defined(__linux__) || defined(__ANDROID__)
	if (btrcShimElfSymbolize(pc, out, outCap)) {
		return;
	}
#endif
#if defined(_WIN32)
	HMODULE module = NULL;
	if (GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
			(LPCWSTR)pc, &module) && module != NULL) {
		wchar_t path[MAX_PATH];
		DWORD length = GetModuleFileNameW(module, path, MAX_PATH);
		char name[128];
		int bytes = 0;
		if (length > 0 && length < MAX_PATH) {
			const wchar_t* slash = wcsrchr(path, L'\\');
			bytes = WideCharToMultiByte(CP_UTF8, 0, slash ? slash + 1 : path, -1, name, (int)sizeof(name), NULL, NULL);
		}
		telemetryLocation(out, outCap, bytes > 0 ? name : "module", pc >= (uintptr_t)module ? pc - (uintptr_t)module : 0, NULL);
		return;
	}
#else
	Dl_info info = {0};
	if (dladdr((const void*)pc, &info) != 0) {
		telemetryResolvedPc(out, outCap, pc, (uintptr_t)info.dli_saddr, info.dli_sname, info.dli_fname);
		return;
	}
#endif
	telemetryLocation(out, outCap, NULL, pc, NULL);
}

static uintptr_t telemetryCollect(bool onUiThread, BtrcTelemetryTrace* trace, unsigned int waitMs) {
	btrcShimMutexLock(&gTel.lock);
#if defined(_WIN32)
	(void)waitMs;
	HANDLE target = gTel.mainThreadHandle;
	btrcShimMutexUnlock(&gTel.lock);
	sampleWinThread(target, onUiThread, trace);
#elif defined(__APPLE__)
	(void)waitMs;
	thread_port_t target = gTel.mainMachThread;
	btrcShimMutexUnlock(&gTel.lock);
	if (!onUiThread) { sampleAppleThread(target, trace); }
#else
	pthread_t target = gTel.mainPthread;
	bool sample = !onUiThread && gTel.hasMainPthread && gLinuxSigInstalled && !pthread_equal(target, pthread_self());
	btrcShimMutexUnlock(&gTel.lock);
	if (sample) { sampleLinuxThread(&target, trace, waitMs); }
#endif
#if defined(_WIN32)
	return 0;
#else
	return (uintptr_t)__builtin_return_address(0);
#endif
}

static BtrcTelemetryService* telemetryLock(void) {
	btrcShimMutexLock(&gTel.lock);
	return &gTel.service;
}

static void telemetryUnlock(void) { btrcShimMutexUnlock(&gTel.lock); }
static void telemetryWait(bool sampling, unsigned int ms) {
	btrcShimCondTimedWaitMs(sampling ? &gTel.sampleDoneCond : &gTel.stopCond, &gTel.lock, ms);
}
static void telemetryNotify(bool sampling) {
	btrcShimCondBroadcast(sampling ? &gTel.sampleDoneCond : &gTel.stopCond);
}

static bool telemetryPost(uintptr_t sequence) {
	return btrcShimPost(telemetryAck, (void*)sequence);
}

#if defined(_WIN32)
static DWORD WINAPI btrcShimWatchdogThreadMain(LPVOID unused) {
#else
static void* btrcShimWatchdogThreadMain(void* unused) {
#endif
	(void)unused;
	telemetryLoop();
	return 0;
}

static const BtrcGpuTelemetryHooks kShimGpuTelemetryHooks = {
	.record_acquire = telemetryGpuAcquire,
	.record_present = telemetryGpuPresent,
	.record_execution = telemetryGpuExecution,
	.record_error = telemetryGpuError,
	.record_memory = btrcShimTelemetryRecordGpuMemory,
};

static bool telemetryLaunch(void) {
#if defined(__linux__) || defined(__ANDROID__)
	btrcShimLinuxInstallSampler();
#endif

#if defined(_WIN32)
	gTel.watchdogThread = CreateThread(NULL, 0u, btrcShimWatchdogThreadMain, NULL, 0u, NULL);
	return gTel.watchdogThread != NULL;
#else
	if (pthread_create(&gTel.watchdogThread, NULL, btrcShimWatchdogThreadMain, NULL) != 0) {
#if defined(__linux__) || defined(__ANDROID__)
		btrcShimLinuxUninstallSampler();
#endif
		return false;
	}
	return true;
#endif
}

static void telemetryRegisterGpu(void) { btrcGpuTelemetryRegister(&kShimGpuTelemetryHooks); }
static atomic_int* telemetryActive(void) { return &gTel.active; }
static _Atomic(uint64_t)* telemetryGpuBytes(void) { return &gTel.gpuAllocatedBytes; }
static _Atomic(uint64_t)* telemetryInputs(void) { return &gTel.inputEventsReceived; }

static void joinThread(BtrcShimThread thread) {
#if defined(_WIN32)
	WaitForSingleObject(thread, INFINITE);
	CloseHandle(thread);
#else
	pthread_join(thread, NULL);
#endif
}
static void telemetryJoin(void) { joinThread(gTel.watchdogThread); }
static void telemetryDetach(void) {
#if defined(__linux__) || defined(__ANDROID__)
	btrcShimLinuxUninstallSampler();
#endif
#if defined(__APPLE__)
	if (gTel.mainMachThread != MACH_PORT_NULL) {
		mach_port_deallocate(mach_task_self(), gTel.mainMachThread);
		gTel.mainMachThread = MACH_PORT_NULL;
	}
#elif defined(_WIN32)
	if (gTel.mainThreadHandle != NULL) {
		CloseHandle(gTel.mainThreadHandle);
		gTel.mainThreadHandle = NULL;
		gTel.mainThreadId = 0u;
	}
#endif
}

/* ------------------------------------------------------------------ */
/* Statistics, OS memory/CPU query, and JSON snapshot                 */
/* ------------------------------------------------------------------ */

static void telemetryHostUsage(BtrcShimHostMetrics* host) {
#if defined(_WIN32)
	typedef struct BtrcWinProcMemCountersEx {
		DWORD cb;
		DWORD PageFaultCount;
		SIZE_T PeakWorkingSetSize;
		SIZE_T WorkingSetSize;
		SIZE_T QuotaPeakPagedPoolUsage;
		SIZE_T QuotaPagedPoolUsage;
		SIZE_T QuotaPeakNonPagedPoolUsage;
		SIZE_T QuotaNonPagedPoolUsage;
		SIZE_T PagefileUsage;
		SIZE_T PeakPagefileUsage;
		SIZE_T PrivateUsage;
	} BtrcWinProcMemCountersEx;
	typedef BOOL(WINAPI* BtrcK32GetProcMemInfoFn)(HANDLE, void*, DWORD);

	HMODULE k32 = GetModuleHandleW(L"kernel32.dll");
	if (k32 != NULL) {
		FARPROC rawProc = GetProcAddress(k32, "K32GetProcessMemoryInfo");
		if (rawProc != NULL) {
			BtrcK32GetProcMemInfoFn getMem = NULL;
			memcpy(&getMem, &rawProc, sizeof(getMem));
			BtrcWinProcMemCountersEx pmc;
			memset(&pmc, 0, sizeof(pmc));
			pmc.cb = (DWORD)sizeof(pmc);
			if (getMem(GetCurrentProcess(), &pmc, (DWORD)sizeof(pmc))) {
				telemetryMemoryBytes(host, pmc.WorkingSetSize, pmc.PrivateUsage, 0);
			}
		}
	}

	FILETIME creation, exitTime, kernelTime, userTime;
	if (GetProcessTimes(GetCurrentProcess(), &creation, &exitTime, &kernelTime, &userTime)) {
		host->cpuUserMs = telemetryFileTimeMs(userTime.dwHighDateTime, userTime.dwLowDateTime);
		host->cpuSysMs = telemetryFileTimeMs(kernelTime.dwHighDateTime, kernelTime.dwLowDateTime);
	}
#else
#if defined(__APPLE__)
	task_vm_info_data_t vmInfo;
	mach_msg_type_number_t count = TASK_VM_INFO_COUNT;
	memset(&vmInfo, 0, sizeof(vmInfo));
	if (task_info(mach_task_self(), TASK_VM_INFO, (task_info_t)&vmInfo, &count) == KERN_SUCCESS) {
		telemetryMemoryBytes(host, vmInfo.phys_footprint, vmInfo.internal, vmInfo.compressed);
	}
#else
	FILE* fp = fopen("/proc/self/statm", "r");
	if (fp != NULL) {
		char line[256];
		if (fgets(line, sizeof(line), fp)) { telemetryStatm(host, line, sysconf(_SC_PAGESIZE)); }
		fclose(fp);
	}
#endif
	struct rusage usage;
	if (getrusage(RUSAGE_SELF, &usage) == 0) {
		telemetryCpuUsage(host, usage.ru_utime.tv_sec, usage.ru_utime.tv_usec,
			usage.ru_stime.tv_sec, usage.ru_stime.tv_usec);
	}
#endif
}

/* ------------------------------------------------------------------ */
/* Live App-Driver Socket Server (AF_UNIX + tcp://host:port)          */
/* ------------------------------------------------------------------ */

#include "DriverSocket.h"

static BtrcShimMutex gDriverLock = BTRC_SHIM_MUTEX_INIT;
static BtrcShimCond gDriverResponse = BTRC_SHIM_COND_INIT;

static BtrcDriverChannel* driverLock(void) {
	btrcShimMutexLock(&gDriverLock);
	return &gDriver.channel;
}

static void driverUnlock(void) { btrcShimMutexUnlock(&gDriverLock); }
static void driverWait(void) { btrcShimCondTimedWaitMs(&gDriverResponse, &gDriverLock, 50u); }
static void driverSignal(void) { btrcShimCondBroadcast(&gDriverResponse); }
static void driverJoin(void) { joinThread(gDriver.thread); }
static bool driverPost(uintptr_t sequence) { return btrcShimPost(driverWakeOnUi, (void*)sequence); }

bool btrcShimDriverStart(const char* address, BtrcShimDriverWakeCallback wakeCallback) {
	return driverOpen(address, wakeCallback, true);
}
