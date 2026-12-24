"""End-to-end live and cross-target ISO C11 verification for the 5 shared platform interop
packages under `stdlib/Interop/{Posix, Apple, Windows, Android, Web}` (Step 15.4).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc import build  # noqa: E402
from native_macos import live_macos  # noqa: E402
from tests.test_bindings import build_synthetic_classfile  # noqa: E402
from manifests import manifest  # noqa: E402

SPEC = ROOT / "spec"
CORE = ROOT / "stdlib" / "Core"
STDLIB = ROOT / "stdlib"


def _unwrapped_clang() -> str | None:
    """Finds the unwrapped clang binary (Nix's cc-wrapper injects host-only flags on cross targets)."""
    for cand in ("clang", "cc"):
        exe = build.executable_on_path(cand)
        if not exe:
            continue
        out = subprocess.run([exe, "--version"], capture_output=True, text=True).stdout
        for line in out.splitlines():
            if line.startswith("InstalledDir:"):
                raw = Path(line.split(":", 1)[1].strip()) / "clang"
                if raw.is_file():
                    return str(raw)
    return None


def _make_consumer(tmp: Path, name: str, deps: list[tuple[str, Path]], files: dict[str, str]) -> Path:
    pkg = (tmp / name).resolve()
    pkg.mkdir(parents=True, exist_ok=True)
    folders = {other: os.path.relpath(path.resolve(), pkg) for other, path in (("Library.Core", CORE), *deps)}
    files = {**files, "btrc.toml": f"{files.get('btrc.toml', '')}\n" + manifest(name, folders=folders)}
    for rel, text in files.items():
        p = pkg / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return pkg


def _write_tree(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("#pragma once\n" + text if p.suffix == ".h" else text)  # like real headers, they are included more than once


LINUX_STUB_HEADERS = {
    "usr/include/unistd.h": (
        "#include <stddef.h>\n#include <stdint.h>\n"
        "typedef int32_t pid_t; typedef uint32_t uid_t; typedef uint32_t gid_t;\n"
        "typedef int64_t off_t; typedef int64_t ssize_t; typedef uint32_t mode_t;\n"
        "#define SEEK_SET 0\n#define SEEK_CUR 1\n#define SEEK_END 2\n#define _SC_NPROCESSORS_ONLN 84\n"
        "#define STDIN_FILENO 0\n#define STDOUT_FILENO 1\n#define STDERR_FILENO 2\n"
        "int close(int fd);\n"
        "ssize_t read(int fd, void *buf, size_t nbyte);\n"
        "ssize_t write(int fd, const void *buf, size_t nbyte);\n"
        "ssize_t pread(int fd, void *buf, size_t nbyte, off_t offset);\n"
        "ssize_t pwrite(int fd, const void *buf, size_t nbyte, off_t offset);\n"
        "off_t lseek(int fd, off_t offset, int whence);\n"
        "int fsync(int fd); int ftruncate(int fd, off_t length);\n"
        "int dup(int fd); int dup2(int oldfd, int newfd); int pipe(int fds[2]);\n"
        "int unlink(const char *path); int rmdir(const char *path);\n"
        "int symlink(const char *target, const char *linkpath);\n"
        "ssize_t readlink(const char *path, char *buf, size_t bufsize);\n"
        "char *getcwd(char *buf, size_t size); int chdir(const char *path);\n"
        "int isatty(int fd); pid_t getpid(void); pid_t getppid(void);\n"
        "uid_t getuid(void); uid_t geteuid(void); gid_t getgid(void);\n"
        "int gethostname(char *name, size_t len); long sysconf(int name);\n"
    ),
    "usr/include/fcntl.h": (
        "#define O_RDONLY 0\n#define O_WRONLY 1\n#define O_RDWR 2\n"
        "#define O_CREAT 64\n#define O_TRUNC 512\n#define O_APPEND 1024\n"
        "int open(const char *path, int oflag, ...);\n"
    ),
    "usr/include/sys/stat.h": (
        "#include <stdint.h>\n#include <time.h>\n#include <unistd.h>\n"
        "#define S_IFMT 61440\n#define S_IFDIR 16384\n#define S_IFREG 32768\n#define S_IFLNK 40960\n"
        "struct stat { int64_t st_size; uint32_t st_mode; uint32_t st_uid; uint32_t st_gid; uint64_t st_nlink; uint64_t st_dev; uint64_t st_ino; "
        "struct timespec st_mtim; };\n"
        "int stat(const char *path, struct stat *buf);\n"
        "int lstat(const char *path, struct stat *buf);\n"
        "int fstat(int fd, struct stat *buf); int fstatat(int fd, const char *path, struct stat *buf, int flags);\n"
        "int mkdir(const char *path, mode_t mode);\n"
        "int chmod(const char *path, mode_t mode);\n"
    ),
    "usr/include/sys/vfs.h": (
        "#include <stdint.h>\n"
        "struct statfs { int64_t f_bsize; uint64_t f_bavail; int64_t f_frsize; };\n"
        "int statfs(const char *path, struct statfs *buf);\n"
    ),
    "usr/include/dirent.h": (
        "#include <stdint.h>\n"
        "typedef struct __dirstream DIR;\n"
        "struct dirent { uint8_t d_type; char d_name[256]; };\n"
        "DIR *opendir(const char *name); DIR *fdopendir(int fd); struct dirent *readdir(DIR *dirp); int closedir(DIR *dirp);\n"
    ),
    "usr/include/stdlib.h": (
        "#include <stddef.h>\n"
        "void *calloc(size_t n, size_t s); void *malloc(size_t s); void *realloc(void *p, size_t s);\n"
        "void *aligned_alloc(size_t a, size_t s);\n"
        "void free(void *p); void abort(void); void exit(int code);\n"
        "char *getenv(const char *name); int setenv(const char *name, const char *value, int overwrite);\n"
        "int unsetenv(const char *name);\n"
    ),
    "usr/include/time.h": (
        "#include <stdint.h>\n"
        "typedef int64_t time_t; typedef int32_t clockid_t;\n"
        "#define CLOCK_REALTIME 0\n#define CLOCK_MONOTONIC 1\n"
        "struct timespec { time_t tv_sec; long tv_nsec; };\n"
        "int clock_gettime(clockid_t clk, struct timespec *tp);\n"
        "int nanosleep(const struct timespec *req, struct timespec *rem);\n"
    ),
    "usr/include/pthread.h": (
        "typedef struct { int __opaque; } pthread_mutex_t;\n"
        "typedef struct { int __opaque; } pthread_mutexattr_t;\n"
        "typedef struct { int __opaque; } pthread_cond_t;\n"
        "typedef struct { int __opaque; } pthread_condattr_t;\n"
        "typedef struct { int __opaque; } pthread_t;\n"
        "int pthread_create(pthread_t *t, const void *a, void *(*fn)(void *), void *arg);\n"
        "int pthread_join(pthread_t t, void **ret);\n"
        "int pthread_detach(pthread_t t); pthread_t pthread_self(void); int pthread_equal(pthread_t a, pthread_t b);\n"
        "int pthread_mutex_init(pthread_mutex_t *m, const pthread_mutexattr_t *a);\n"
        "int pthread_mutex_destroy(pthread_mutex_t *m);\n"
        "int pthread_mutex_lock(pthread_mutex_t *m);\n"
        "int pthread_mutex_unlock(pthread_mutex_t *m);\n"
        "int pthread_cond_init(pthread_cond_t *c, const pthread_condattr_t *a);\n"
        "int pthread_cond_destroy(pthread_cond_t *c);\n"
        "int pthread_cond_signal(pthread_cond_t *c);\n"
        "int pthread_cond_broadcast(pthread_cond_t *c);\n"
        "int pthread_cond_wait(pthread_cond_t *c, pthread_mutex_t *m);\n"
        "typedef unsigned int pthread_key_t;\n"
        "typedef int pthread_once_t;\n"
        "#define PTHREAD_ONCE_INIT 0\n"
        "int pthread_key_create(pthread_key_t *k, void (*dtor)(void *));\n"
        "int pthread_once(pthread_once_t *o, void (*init)(void));\n"
        "int pthread_setspecific(pthread_key_t k, const void *val);\n"
    ),
    "usr/include/spawn.h": (
        "typedef struct { int __opaque; } posix_spawn_file_actions_t;\n"
        "typedef struct { int __opaque; } posix_spawnattr_t;\n"
        "int posix_spawn(pid_t *pid, const char *path, const posix_spawn_file_actions_t *fa, const posix_spawnattr_t *attr, char *const argv[], char *const envp[]);\n"
        "int posix_spawnp(pid_t *pid, const char *file, const posix_spawn_file_actions_t *fa, const posix_spawnattr_t *attr, char *const argv[], char *const envp[]);\n"
    ),
    "usr/include/sys/wait.h": (
        "#include <signal.h>\n"
        "#define WNOHANG 1\n#define WEXITED 4\n#define WNOWAIT 0x01000000\n"
        "typedef enum { P_ALL, P_PID, P_PGID } idtype_t;\n"
        "pid_t waitpid(pid_t pid, int *status, int options);\n"
        "int waitid(idtype_t type, unsigned int id, siginfo_t *info, int options);\n"
    ),
    "usr/include/signal.h": (
        "#ifndef _SIGNAL_H\n#define _SIGNAL_H\n#include <unistd.h>\n"
        "typedef struct { int si_signo; int others[31]; } siginfo_t;\n"
        "int kill(pid_t pid, int sig);\n#endif\n"
    ),
    "usr/include/sys/socket.h": "int socket(int domain, int type, int proto); int shutdown(int fd, int how);\n",
    "usr/include/poll.h": (
        "#include <stdint.h>\n"
        "typedef uint32_t nfds_t;\n"
        "struct pollfd { int fd; short events; short revents; };\n"
        "int poll(struct pollfd *fds, nfds_t nfds, int timeout);\n"
    ),
    "usr/include/sys/eventfd.h": (
        "#define EFD_NONBLOCK 2048\n#define EFD_CLOEXEC 524288\n"
        "int eventfd(unsigned int initval, int flags);\n"
    ),
    "usr/include/sys/epoll.h": "#define EPOLL_CLOEXEC 524288\nint epoll_create1(int flags);\n",
    "usr/include/sys/random.h": (
        "#include <stddef.h>\n#include <stdint.h>\n"
        "typedef int64_t ssize_t;\n"
        "ssize_t getrandom(void *buf, size_t buflen, unsigned int flags);\n"
    ),
    "usr/include/android/log.h": (
        "#define ANDROID_LOG_DEBUG 3\n#define ANDROID_LOG_INFO 4\n"
        "#define ANDROID_LOG_WARN 5\n#define ANDROID_LOG_ERROR 6\n"
        "int __android_log_write(int prio, const char *tag, const char *text);\n"
    ),
    "usr/include/jni.h": (
        "#include <stdint.h>\n"
        "#define JNI_VERSION_1_6 0x00010006\n#define JNI_OK 0\n#define JNI_EDETACHED (-2)\n"
        "#define JNIEXPORT\n#define JNICALL\n"
        "typedef uint8_t jboolean; typedef int8_t jbyte; typedef uint16_t jchar; typedef int16_t jshort;\n"
        "typedef int32_t jint; typedef int64_t jlong; typedef float jfloat; typedef double jdouble; typedef jint jsize;\n"
        "typedef void *jobject; typedef jobject jclass; typedef jobject jstring; typedef jobject jarray;\n"
        "typedef jarray jbyteArray; typedef void *jmethodID;\n"
        "typedef union jvalue { jboolean z; jbyte b; jchar c; jshort s; jint i; jlong j; jfloat f; jdouble d; jobject l; } jvalue;\n"
        "struct JNINativeInterface_;\n"
        "typedef const struct JNINativeInterface_ *JNIEnv;\n"
        "struct JNIInvokeInterface_;\n"
        "typedef const struct JNIInvokeInterface_ *JavaVM;\n"
        "struct JNIInvokeInterface_ {\n"
        "  jint (*AttachCurrentThread)(JavaVM *, JNIEnv **, void *);\n"
        "  jint (*DetachCurrentThread)(JavaVM *);\n"
        "  jint (*GetEnv)(JavaVM *, void **, jint);\n"
        "};\n"
        "struct JNINativeInterface_ {\n"
        "  jclass (*FindClass)(JNIEnv *, const char *);\n"
        "  jobject (*NewGlobalRef)(JNIEnv *, jobject);\n"
        "  void (*DeleteGlobalRef)(JNIEnv *, jobject);\n"
        "  void (*DeleteLocalRef)(JNIEnv *, jobject);\n"
        "  jobject (*NewObjectA)(JNIEnv *, jclass, jmethodID, const jvalue *);\n"
        "  jmethodID (*GetMethodID)(JNIEnv *, jclass, const char *, const char *);\n"
        "  jmethodID (*GetStaticMethodID)(JNIEnv *, jclass, const char *, const char *);\n"
        "  jboolean (*ExceptionCheck)(JNIEnv *);\n"
        "  void (*ExceptionClear)(JNIEnv *);\n"
        "  jstring (*NewString)(JNIEnv *, const jchar *, jsize);\n"
        "  jsize (*GetStringLength)(JNIEnv *, jstring);\n"
        "  const jchar *(*GetStringChars)(JNIEnv *, jstring, jboolean *);\n"
        "  void (*ReleaseStringChars)(JNIEnv *, jstring, const jchar *);\n"
        "  jstring (*NewStringUTF)(JNIEnv *, const char *);\n"
        "  jsize (*GetStringUTFLength)(JNIEnv *, jstring);\n"
        "  const char *(*GetStringUTFChars)(JNIEnv *, jstring, jboolean *);\n"
        "  void (*ReleaseStringUTFChars)(JNIEnv *, jstring, const char *);\n"
        "  jbyteArray (*NewByteArray)(JNIEnv *, jsize);\n"
        "  jsize (*GetArrayLength)(JNIEnv *, jarray);\n"
        "  void (*GetByteArrayRegion)(JNIEnv *, jbyteArray, jsize, jsize, jbyte *);\n"
        "  void (*SetByteArrayRegion)(JNIEnv *, jbyteArray, jsize, jsize, const jbyte *);\n"
        "  void (*CallVoidMethodA)(JNIEnv *, jobject, jmethodID, const jvalue *);\n"
        "  jobject (*CallObjectMethodA)(JNIEnv *, jobject, jmethodID, const jvalue *);\n"
        "  jboolean (*CallBooleanMethodA)(JNIEnv *, jobject, jmethodID, const jvalue *);\n"
        "  jbyte (*CallByteMethodA)(JNIEnv *, jobject, jmethodID, const jvalue *);\n"
        "  jchar (*CallCharMethodA)(JNIEnv *, jobject, jmethodID, const jvalue *);\n"
        "  jshort (*CallShortMethodA)(JNIEnv *, jobject, jmethodID, const jvalue *);\n"
        "  jint (*CallIntMethodA)(JNIEnv *, jobject, jmethodID, const jvalue *);\n"
        "  jlong (*CallLongMethodA)(JNIEnv *, jobject, jmethodID, const jvalue *);\n"
        "  jfloat (*CallFloatMethodA)(JNIEnv *, jobject, jmethodID, const jvalue *);\n"
        "  jdouble (*CallDoubleMethodA)(JNIEnv *, jobject, jmethodID, const jvalue *);\n"
        "  void (*CallStaticVoidMethodA)(JNIEnv *, jclass, jmethodID, const jvalue *);\n"
        "  jobject (*CallStaticObjectMethodA)(JNIEnv *, jclass, jmethodID, const jvalue *);\n"
        "  jboolean (*CallStaticBooleanMethodA)(JNIEnv *, jclass, jmethodID, const jvalue *);\n"
        "  jbyte (*CallStaticByteMethodA)(JNIEnv *, jclass, jmethodID, const jvalue *);\n"
        "  jchar (*CallStaticCharMethodA)(JNIEnv *, jclass, jmethodID, const jvalue *);\n"
        "  jshort (*CallStaticShortMethodA)(JNIEnv *, jclass, jmethodID, const jvalue *);\n"
        "  jint (*CallStaticIntMethodA)(JNIEnv *, jclass, jmethodID, const jvalue *);\n"
        "  jlong (*CallStaticLongMethodA)(JNIEnv *, jclass, jmethodID, const jvalue *);\n"
        "  jfloat (*CallStaticFloatMethodA)(JNIEnv *, jclass, jmethodID, const jvalue *);\n"
        "  jdouble (*CallStaticDoubleMethodA)(JNIEnv *, jclass, jmethodID, const jvalue *);\n"
        "};\n"
    ),
    "usr/include/errno.h": "#define EINTR 4\n#define ERANGE 34\nextern int errno;\n",
    "usr/include/string.h": (
        "#include <stddef.h>\n"
        "void *memcpy(void *d, const void *s, size_t n); void *memmove(void *d, const void *s, size_t n);\n"
        "void *memset(void *d, int c, size_t n);\n"
        "int memcmp(const void *a, const void *b, size_t n); size_t strlen(const char *s);\n"
        "int strcmp(const char *a, const char *b);\n"
    ),
    "usr/include/stdio.h": (
        "#include <stddef.h>\n"
        "typedef struct __file FILE;\n"
        "extern FILE *stdout; extern FILE *stderr;\n"
        "size_t fwrite(const void *p, size_t s, size_t n, FILE *f); int fputc(int c, FILE *f);\n"
        "int fputs(const char *s, FILE *f); int fflush(FILE *f);\n"
        "int printf(const char *fmt, ...); int fprintf(FILE *f, const char *fmt, ...);\n"
        "int snprintf(char *b, size_t n, const char *fmt, ...);\n"
    ),
    "usr/include/math.h": "double fabs(double x); double floor(double x); double ceil(double x); double sqrt(double x);\n",
    "usr/include/inttypes.h": (
        "#include <stdint.h>\n"
        "#if defined(__LP64__) || defined(_LP64)\n"
        "#define PRId64 \"ld\"\n#define PRIu64 \"lu\"\n"
        "#else\n"
        "#define PRId64 \"lld\"\n#define PRIu64 \"llu\"\n"
        "#endif\n"
        "#define PRId8 \"d\"\n#define PRId16 \"d\"\n#define PRId32 \"d\"\n"
        "#define PRIu8 \"u\"\n#define PRIu16 \"u\"\n#define PRIu32 \"u\"\n"
    ),
}

WIN32_STUB_HEADERS = {
    # gcc's own header goes on to the one of the system.
    "usr/include/stdint.h": "".join(
        f"typedef __INT{bits}_TYPE__ int{bits}_t; typedef __UINT{bits}_TYPE__ uint{bits}_t;\n" for bits in (8, 16, 32, 64)
    ) + "typedef __INTPTR_TYPE__ intptr_t; typedef __UINTPTR_TYPE__ uintptr_t;\n",
    "usr/include/windows.h": (
        "#include <stddef.h>\n#include <stdint.h>\n"
        "typedef uint32_t DWORD; typedef uint32_t ULONG; typedef uint32_t UINT; typedef uint16_t WORD;\n"
        "typedef uint8_t BYTE; typedef uint8_t UCHAR; typedef int32_t LONG; typedef int32_t BOOL;\n"
        "typedef int64_t LONGLONG; typedef uint64_t UINT_PTR; typedef uint16_t WCHAR;\n"
        "typedef const WCHAR *LPCWSTR; typedef WCHAR *LPWSTR; typedef void *HANDLE; typedef void *LPVOID;\n"
        "typedef const void *LPCVOID; typedef DWORD *LPDWORD; typedef UCHAR *PUCHAR;\n"
        "typedef struct { void *Ptr; } SRWLOCK; typedef struct { void *Ptr; } CONDITION_VARIABLE;\n"
        "typedef struct { LONGLONG QuadPart; } LARGE_INTEGER;\n"
        "typedef struct { BYTE ACLineStatus; BYTE BatteryFlag; BYTE BatteryLifePercent; } SYSTEM_POWER_STATUS;\n"
        "typedef struct { DWORD nLength; } SECURITY_ATTRIBUTES; typedef SECURITY_ATTRIBUTES *LPSECURITY_ATTRIBUTES;\n"
        "typedef struct { DWORD Internal; } OVERLAPPED; typedef OVERLAPPED *LPOVERLAPPED;\n"
        "#define GENERIC_READ 2147483648U\n#define GENERIC_WRITE 1073741824U\n"
        "#define CREATE_ALWAYS 2U\n#define OPEN_EXISTING 3U\n#define FILE_ATTRIBUTE_NORMAL 128U\n#define ERROR_TIMEOUT 1460U\n"
        "#define WINAPI\n#define INFINITE 0xFFFFFFFFU\n#define SRWLOCK_INIT { 0 }\n"
        "typedef struct { DWORD dwNumberOfProcessors; } SYSTEM_INFO;\n"
        "typedef DWORD (WINAPI *LPTHREAD_START_ROUTINE)(LPVOID);\n"
        "DWORD GetLastError(void); DWORD GetCurrentThreadId(void);\n"
        "HANDLE CreateThread(LPVOID sa, size_t sz, LPTHREAD_START_ROUTINE fn, LPVOID arg, DWORD fl, LPDWORD tid);\n"
        "DWORD WaitForSingleObject(HANDLE h, DWORD ms);\n"
        "void GetSystemInfo(SYSTEM_INFO *info);\n"
        "HANDLE LoadLibraryA(const char *name); void *GetProcAddress(HANDLE mod, const char *name);\n"
        "HANDLE CreateFileW(LPCWSTR lpFileName, DWORD dwDesiredAccess, DWORD dwShareMode, LPSECURITY_ATTRIBUTES lpSecurityAttributes, DWORD dwCreationDisposition, DWORD dwFlagsAndAttributes, HANDLE hTemplateFile);\n"
        "BOOL ReadFile(HANDLE hFile, LPVOID lpBuffer, DWORD nNumberOfBytesToRead, LPDWORD lpNumberOfBytesRead, LPOVERLAPPED lpOverlapped);\n"
        "BOOL WriteFile(HANDLE hFile, LPCVOID lpBuffer, DWORD nNumberOfBytesToWrite, LPDWORD lpNumberOfBytesWritten, LPOVERLAPPED lpOverlapped);\n"
        "BOOL CloseHandle(HANDLE hObject);\n"
        "BOOL DeleteFileW(LPCWSTR lpFileName);\n"
        "BOOL CreateDirectoryW(LPCWSTR lpPathName, LPSECURITY_ATTRIBUTES lpSecurityAttributes);\n"
        "BOOL RemoveDirectoryW(LPCWSTR lpPathName);\n"
        "DWORD GetCurrentProcessId(void);\n"
        "DWORD GetFullPathNameW(LPCWSTR lpFileName, DWORD nBufferLength, LPWSTR lpBuffer, LPWSTR *lpFilePart);\n"
        "UINT GetSystemDirectoryW(LPWSTR lpBuffer, UINT uSize); DWORD GetTempPathW(DWORD nBufferLength, LPWSTR lpBuffer);\n"
        "BOOL QueryPerformanceCounter(LARGE_INTEGER *lpPerformanceCount);\n"
        "BOOL QueryPerformanceFrequency(LARGE_INTEGER *lpFrequency);\n"
        "void Sleep(DWORD dwMilliseconds);\n"
        "void InitializeSRWLock(SRWLOCK *SRWLock);\n"
        "void AcquireSRWLockExclusive(SRWLOCK *SRWLock);\n"
        "void ReleaseSRWLockExclusive(SRWLOCK *SRWLock);\n"
        "void InitializeConditionVariable(CONDITION_VARIABLE *ConditionVariable);\n"
        "void WakeConditionVariable(CONDITION_VARIABLE *ConditionVariable);\n"
        "void WakeAllConditionVariable(CONDITION_VARIABLE *ConditionVariable);\n"
        "BOOL SleepConditionVariableSRW(CONDITION_VARIABLE *ConditionVariable, SRWLOCK *SRWLock, DWORD dwMilliseconds, ULONG Flags);\n"
        "BOOL GetSystemPowerStatus(SYSTEM_POWER_STATUS *lpSystemPowerStatus);\n"
        "#define CP_UTF8 65001\n"
        "int MultiByteToWideChar(UINT CodePage, DWORD dwFlags, const char *lpMultiByteStr, int cbMultiByte, LPWSTR lpWideCharStr, int cchWideChar);\n"
        "BOOL GetConsoleMode(HANDLE console_handle, LPDWORD mode);\n"
        "BOOL WriteConsoleW(HANDLE console_output, const void *buffer, DWORD number_of_chars_to_write, LPDWORD number_of_chars_written, LPVOID reserved);\n"
    ),
    "usr/include/winsock2.h": (
        "typedef UINT_PTR SOCKET;\n"
        "typedef struct { WORD wVersion; } WSADATA;\n"
        "int WSAGetLastError(void);\n"
        "int WSAStartup(WORD wVersionRequested, WSADATA *lpWSAData);\n"
        "int WSACleanup(void);\n"
        "SOCKET socket(int af, int type, int protocol);\n"
        "int closesocket(SOCKET s);\n"
    ),
    "usr/include/winhttp.h": (
        "typedef void *HINTERNET;\n"
        "HINTERNET WinHttpOpen(LPCWSTR pszAgentW, DWORD dwAccessType, LPCWSTR pszProxyW, LPCWSTR pszProxyBypassW, DWORD dwFlags);\n"
        "BOOL WinHttpCloseHandle(HINTERNET hInternet);\n"
    ),
    "usr/include/bcrypt.h": (
        "typedef void *BCRYPT_ALG_HANDLE;\n"
        "typedef int32_t NTSTATUS;\n"
        "#define BCRYPT_USE_SYSTEM_PREFERRED_RNG 2U\n"
        "NTSTATUS BCryptGenRandom(BCRYPT_ALG_HANDLE hAlgorithm, PUCHAR pbBuffer, ULONG cbBuffer, ULONG dwFlags);\n"
    ),
    "usr/include/fcntl.h": "#define _O_BINARY 0x8000\n",
    "usr/include/io.h": (
        "#include <stdint.h>\nintptr_t _get_osfhandle(int _FileHandle); int _setmode(int _FileHandle, int _Mode);\n"
    ),
    "usr/include/wchar.h": "#include <stddef.h>\nsize_t wcslen(const wchar_t *_Str);\n",
    "usr/include/malloc.h": (
        "#include <stddef.h>\n"
        "void *_aligned_malloc(size_t s, size_t a); void _aligned_free(void *p);\n"
    ),
    "usr/include/stdlib.h": LINUX_STUB_HEADERS["usr/include/stdlib.h"],
    "usr/include/string.h": LINUX_STUB_HEADERS["usr/include/string.h"],
    "usr/include/stdio.h": LINUX_STUB_HEADERS["usr/include/stdio.h"] + "int _fileno(FILE *_File);\n",
    "usr/include/math.h": LINUX_STUB_HEADERS["usr/include/math.h"],
    "usr/include/inttypes.h": LINUX_STUB_HEADERS["usr/include/inttypes.h"],
    "usr/include/errno.h": LINUX_STUB_HEADERS["usr/include/errno.h"],
}


class InteropPackagesTests(unittest.TestCase):
    @live_macos
    def test_live_macos_posix_and_apple_interop(self):
        """Live build and execute on macOS exercising `Library.Interop.Posix` and `Library.Interop.Apple`."""
        with tempfile.TemporaryDirectory(prefix="btrc-interop-mac-") as td:
            tmp = Path(td)
            work = tmp / "work"
            work.mkdir()
            true_bin = shutil.which("true") or "/usr/bin/true"
            main_src = (
                "import Library.Interop.Posix.Fd;\n"
                "import Library.Interop.Posix.FileSystem;\n"
                "import Library.Interop.Posix.Process;\n"
                "import Library.Interop.Posix.RawStat;\n"
                "import Library.Interop.Apple.CoreFoundation;\n"
                "import Library.Interop.Apple.Foundation;\n"
                "import Library.Interop.Apple.MacPower;\n"
                "void main() {\n"
                f'\tstring root = "{work}";\n'
                '\tstring sub = f"{root}/sub";\n'
                '\tstring fpath = f"{sub}/data.txt";\n'
                '\tstring lpath = f"{sub}/link.txt";\n'
                "\tcreateDirectory(sub);\n"
                "\tMemoryRange<u8> payload = \"hello-posix\".toNullTerminatedBytes();\n"
                "\tFileDescriptor fd = createFile(fpath);\n"
                "\ttry {\n"
                "\t\tfd.writeAll(payload.slice(0, 11));\n"
                "\t\tfd.sync();\n"
                "\t\tfd.seek(0, 0);\n"
                "\t\tMemoryRange<u8> rb = MemoryRange.allocate<u8>(16);\n"
                "\t\ti64 got = fd.readBytes(rb.slice(0, 11));\n"
                "\t\tstring back = string.fromBytes(rb, got);\n"
                "\t\tFileStat fi = fstat(fd.raw());\n"
                "\t\tConsole.print(f\"file={back}:{fi.size}:{(fi.mode & u32(S_IFMT())) == u32(S_IFREG())}\");\n"
                "\t} finally {\n"
                "\t\tfd.close();\n"
                "\t}\n"
                "\tsymlinkPath(fpath, lpath);\n"
                "\tFileStat li = lstat(lpath);\n"
                "\tstring target = readLink(lpath);\n"
                "\tVector<string> names = listDirectory(sub);\n"
                "\tremoveFile(lpath);\n"
                "\tremoveFile(fpath);\n"
                "\tremoveDirectory(sub);\n"
                "\tstring pback = \"\";\n"
                "\tPipePair pp = PipePair.create();\n"
                "\ttry {\n"
                "\t\tpp.writer.writeAll(payload.slice(0, 5));\n"
                "\t\tMemoryRange<u8> pb = MemoryRange.allocate<u8>(8);\n"
                "\t\ti64 pn = pp.reader.readBytes(pb.slice(0, 5));\n"
                "\t\tpback = string.fromBytes(pb, pn);\n"
                "\t} finally {\n"
                "\t\tpp.close();\n"
                "\t}\n"
                "\tsetEnv(\"BTRC_INTEROP_TEST\", \"ok42\");\n"
                "\tstring? ev = getEnv(\"BTRC_INTEROP_TEST\");\n"
                "\tstring evStr = ev != null ? ev : \"missing\";\n"
                "\tunsetEnv(\"BTRC_INTEROP_TEST\");\n"
                "\tstring? ev2 = getEnv(\"BTRC_INTEROP_TEST\");\n"
                "\tVector<string> argv = Vector<string>();\n"
                f'\targv.push("{true_bin}");\n'
                f'\ti32 child = spawnProcess("{true_bin}", argv);\n'
                "\tvar (wp, wst) = waitProcess(child);\n"
                "\ti64 t0 = monotonicNanos();\n"
                "\tsleepNanos(1000000);\n"
                "\ti64 t1 = monotonicNanos();\n"
                "\ti64 wall = wallNanos();\n"
                "\tMutex<i32> mu = Mutex<i32>(0);\n"
                "\tCondVar cv = CondVar();\n"
                "\ti32 locked = 0;\n"
                "\tMutexGuard<i32> held = mu.lock(); held.value = 1; locked = held.value; cv.wakeOne();\n"
                "\tbool errOk = false;\n"
                "\ttry { stat(\"/nonexistent/btrc_missing_path\"); } catch (PlatformError e) { errOk = e.code > 0; }\n"
                "\tbool dirErrOk = false;\n"
                "\ttry { listDirectory(\"/nonexistent/btrc_missing_dir\"); } catch (PlatformError e) { dirErrOk = e.code > 0; }\n"
                "\tbool waitErrOk = false;\n"
                "\ttry { waitProcess(-99999); } catch (PlatformError e) { waitErrOk = e.code > 0; }\n"
                "\tbool semErrOk = false;\n"
                "\ttry { Semaphore.create(-1); } catch (InvalidArgumentError e) { semErrOk = true; }\n"
                "\tvar cfs = createCFString(\"apple-interop\");\n"
                "\tvar cfd = createCFData(payload.slice(0, 5));\n"
                "\tMemoryRange<u8> rnd = MemoryRange.allocate<u8>(32);\n"
                "\tfillRandomBytes(rnd);\n"
                "\tbool anyNz = false;\n"
                "\tfor (i64 i = 0; i < rnd.length; i += 1) { if (rnd[i] != 0) { anyNz = true; } }\n"
                "\tvar dq = createDispatchQueue(\"btrc.interop.q\");\n"
                "\tSemaphore sem = Semaphore.create(0);\n"
                "\tsem.signal();\n"
                "\tsem.waitForever();\n"
                "\tvar nss = createNSString(\"foundation-ok\");\n"
                "\tstring nsu = nsStringToUtf8(nss);\n"
                "\tstring pname = nsProcessName();\n"
                "\tstring hname = nsHostName();\n"
                "\tbool paOk = false;\n"
                "\ttry {\n"
                "\t\tPowerAssertion pa = PowerAssertion.preventDisplaySleep(\"btrc-interop-test\");\n"
                "\t\ttry { paOk = !pa.isClosed; } finally { pa.close(); }\n"
                "\t} catch (PlatformError e) {\n"
                "\t\tpaOk = e.code != 0;\n"
                "\t}\n"
                "\tbool ps = hasPowerSourcesInfo();\n"
                "\tConsole.print(f\"posix={(li.mode & u32(S_IFMT())) == u32(S_IFLNK())}:{target == fpath}:{names.length}:{pback}:{evStr}:{ev2 == null}:{wp == child && wst == 0}:{t1 >= t0}:{wall > 0}:{locked}:{errOk && dirErrOk && waitErrOk}:{processId() > 0}:{currentDirectory().length > 0}\");\n"
                "\tConsole.print(f\"apple={cfStringLength(cfs)}:{cfDataLength(cfd)}:{anyNz}:{nsStringLength(nss)}:{nsu}:{pname.length > 0}:{hname.length > 0}:{paOk && semErrOk}:{ps || !ps}\");\n"
                "}\n"
            )
            pkg = _make_consumer(tmp, "MacInteropApp", [
                ("Library.Interop.Posix", STDLIB / "Interop" / "Posix"),
                ("Library.Interop.Apple", STDLIB / "Interop" / "Apple"),
            ], {"Main.btrc": main_src})
            res = build.build(pkg, tmp / "store", jobs=2, language=SPEC, target="macos")
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            self.assertIsNotNone(res.executable)
            out = subprocess.check_output([res.executable], text=True).strip().splitlines()
            self.assertEqual(out[0], "file=hello-posix:11:true")
            self.assertEqual(out[1], "posix=true:true:2:hello:ok42:true:true:true:true:1:true:true:true")
            self.assertEqual(out[2], "apple=13:5:true:13:foundation-ok:true:true:true:true")
            # Raw release functions for unique handles must NOT be exported publicly (prevents double-free).
            raw_posix = next((pkg / "build").rglob("*Library.Interop.Posix.Raw.btrc")).read_text()
            self.assertNotIn("public i32 closedir(", raw_posix)
            raw_mac = next((pkg / "build").rglob("*Library.Interop.Apple.RawMac.btrc")).read_text()
            self.assertNotIn("public void IOPMAssertionRelease(", raw_mac)

            # Verify iOS target excludes macOS-only MacPower.btrc cleanly.
            ios_pkg = _make_consumer(tmp, "IosInteropApp", [
                ("Library.Interop.Apple", STDLIB / "Interop" / "Apple"),
            ], {
                "Main.btrc": (
                    "import Library.Interop.Apple.CoreFoundation;\n"
                    "import Library.Interop.Apple.Foundation;\n"
                    "void main() {\n"
                    "\tvar s = createCFString(\"ios-ok\");\n"
                    "\tConsole.print(cfStringLength(s));\n"
                    "}\n"
                ),
            })
            rios = build.build(ios_pkg, tmp / "store_ios", jobs=2, language=SPEC, target="ios")
            self.assertEqual(rios.diagnostics, [], rios.diagnostics)
            self.assertFalse(any("MacPower" in p for p in rios.outputs), rios.outputs)

    def test_pure_btrc_windows_android_web_helpers_live(self):
        """Live host execution of pure-btrc modules across Windows, Android, and Web interop packages."""
        with tempfile.TemporaryDirectory(prefix="btrc-interop-pure-") as td:
            tmp = Path(td)
            main_src = (
                "import Library.Core.Text.Locale;\n"
                "import Library.Interop.Windows.WideString;\n"
                "import Library.Interop.Android.AndroidTypes;\n"
                "import Library.Interop.Web.WebPlatform;\n"
                "void main() {\n"
                "\tMemoryRange<u8> bmp = MemoryRange.allocate<u8>(6);\n"
                "\tbmp[0] = 65; bmp[1] = 195; bmp[2] = 169; bmp[3] = 228; bmp[4] = 184; bmp[5] = 173;\n"
                "\tstring s1 = string.fromBytes(bmp, 6);\n"
                "\tMemoryRange<u16> w1 = utf8ToWideNullTerminated(s1);\n"
                "\tstring r1 = wideToUtf8(w1);\n"
                "\tMemoryRange<u8> em = MemoryRange.allocate<u8>(4);\n"
                "\tem[0] = 240; em[1] = 159; em[2] = 154; em[3] = 128;\n"
                "\tstring rocket = string.fromBytes(em, 4);\n"
                "\tMemoryRange<u16> wr = utf8ToWideNullTerminated(rocket);\n"
                "\tstring r2 = wideToUtf8(wr);\n"
                "\tMemoryRange<u16> bad = MemoryRange.allocate<u16>(2);\n"
                "\tbad[0] = 55296; bad[1] = 0;\n"
                "\tstring r3 = wideToUtf8(bad);\n"
                "\tMemoryRange<u16> badAgain = utf8ToWideNullTerminated(r3);\n"
                "\tbool halfOk = badAgain.length == 2 && badAgain[0] == 55296 && badAgain[1] == 0;\n"
                '\tMemoryRange<u16> wempty = utf8ToWideNullTerminated("");\n'
                '\tstring half = "é".slice(0, 1);\n'
                "\tMemoryRange<u16> wovl = utf8ToWideNullTerminated(half + half);\n"
                "\tbool ovlOk = wovl.length == 3 && wovl[0] == 65533 && wovl[1] == 65533 && wovl[2] == 0;\n"
                '\tstring loc = Locale.normalizeTag("EN_us");\n'
                '\tstring loc2 = Locale.normalizeTag("zh_Hans_cn");\n'
                '\tstring loc3 = Locale.normalizeTag("de_DE_x_FOO");\n'
                '\tstring loc4 = Locale.normalizeTag("x_ab_cd");\n'
                '\tbool sec1 = isSecureOrigin("https://example.com") && isSecureOrigin("http://localhost:8080/a") && isSecureOrigin("https://[::1]:443");\n'
                '\tbool sec2 = isSecureOrigin("http://example.com") || isSecureOrigin("http://localhost.evil.com") || isSecureOrigin("http://127.0.0.1.evil.com") || isSecureOrigin("http://localhost@evil.com") || isSecureOrigin("https://") || isSecureOrigin("https://?foo") || isSecureOrigin("https://#bar") || isSecureOrigin("http://localhost:99999") || isSecureOrigin("https://[not!ipv6]");\n'
                '\tWebPowerState wps = WebPowerState(true, 90);\n'
                '\tConsole.print(f"{w1.length}:{w1[0]}:{w1[1]}:{w1[2]}:{w1[3]}:{r1 == s1}:{wr.length}:{wr[0]}:{wr[1]}:{r2 == rocket}:{halfOk && ovlOk}:{wempty.length == 1 && wempty[0] == 0}:{loc}:{loc2}:{loc3}:{loc4}:{sec1}:{sec2}:{wps.charging}");\n'
                "}\n"
            )
            pkg = _make_consumer(tmp, "PureInteropApp", [
                ("Library.Interop.Windows", STDLIB / "Interop" / "Windows"),
                ("Library.Interop.Android", STDLIB / "Interop" / "Android"),
                ("Library.Interop.Web", STDLIB / "Interop" / "Web"),
            ], {"Main.btrc": main_src})
            res = build.build(pkg, tmp / "store", jobs=2, language=SPEC)
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            self.assertIsNotNone(res.executable)
            out = subprocess.check_output([res.executable], text=True).strip()
            self.assertEqual(out, "4:65:233:20013:0:true:3:55357:56960:true:true:true:en-US:zh-Hans-CN:de-DE-x-foo:x-ab-cd:true:false:true")

    def test_cross_emit_and_c11_oracle_for_linux_windows_android_web(self):
        """Cross-emits Interop.{Posix, Windows, Android, Web} and verifies strict ISO C11
        `-pedantic-errors` compilation with unwrapped clang across foreign target triples."""
        unw = _unwrapped_clang()
        with tempfile.TemporaryDirectory(prefix="btrc-interop-cross-") as td:
            tmp = Path(td)
            old_sdk = os.environ.get("SDKROOT")
            try:
                # 1. Linux target (`Library.Interop.Posix` incl. `LinuxExtra.btrc` + `RawLinux`).
                lin_sdk = tmp / "linux_sdk"
                _write_tree(lin_sdk, LINUX_STUB_HEADERS)
                os.environ["SDKROOT"] = str(lin_sdk)
                lin_pkg = _make_consumer(tmp, "LinuxApp", [("Library.Interop.Posix", STDLIB / "Interop" / "Posix")], {
                    "Main.btrc": (
                        "import Library.Interop.Posix.Fd;\n"
                        "import Library.Interop.Posix.FileSystem;\n"
                        "import Library.Interop.Posix.Process;\n"
                        "import Library.Interop.Posix.RawStat;\n"
                        "import Library.Interop.Posix.LinuxExtra;\n"
                        "void main() {\n"
                        "\tFileDescriptor ev = createEventFd(1);\n"
                        "\ttry {\n"
                        "\t\tFileDescriptor ep = createEpoll();\n"
                        "\t\ttry {\n"
                        "\t\t\tMemoryRange<u8> r = MemoryRange.allocate<u8>(8);\n"
                        "\t\t\tfillRandomBytes(r);\n"
                        "\t\t\tConsole.print(processId());\n"
                        "\t\t} finally { ep.close(); }\n"
                        "\t} finally { ev.close(); }\n"
                        "}\n"
                    ),
                })
                r_lin = build.build(lin_pkg, tmp / "store_lin", jobs=2, language=SPEC, target="linux")
                self.assertEqual(r_lin.diagnostics, [], r_lin.diagnostics)
                # A Linux host also links the program. Either way, the C is in the target's folder.
                lin_c = sorted(str(p) for p in (lin_pkg / "build" / "linux").rglob("*.c"))
                self.assertTrue(any("LinuxExtra" in p for p in lin_c), lin_c)
                if unw:
                    for c_file in lin_c:
                        if "Library.Interop.Posix" in c_file or "LinuxApp" in c_file:
                            cp = subprocess.run(
                                [unw, "--target=x86_64-linux-gnu", "-std=c11", "-pedantic-errors",
                                 "-isystem", str(lin_sdk / "usr" / "include"), "-c", c_file,
                                 "-o", str(tmp / (Path(c_file).stem + ".lin.o"))],
                                capture_output=True, text=True,
                            )
                            self.assertEqual(cp.returncode, 0, f"{c_file}: {cp.stderr}")

                # 2. Windows target (`Library.Interop.Windows` incl. `Win32.btrc` + `WideString.btrc` + `Raw`).
                win_sdk = tmp / "win_sdk"
                _write_tree(win_sdk, WIN32_STUB_HEADERS)
                os.environ["SDKROOT"] = str(win_sdk)
                win_pkg = _make_consumer(tmp, "WinApp", [("Library.Interop.Windows", STDLIB / "Interop" / "Windows")], {
                    "Main.btrc": (
                        "import Library.Interop.Windows.Win32;\n"
                        "import Library.Interop.Windows.WideString;\n"
                        "void main() {\n"
                        '\tvar h = createFile("C:/test.txt");\n'
                        "\ttry {\n"
                        "\t\tMemoryRange<u8> buf = MemoryRange.allocate<u8>(16);\n"
                        "\t\tfillRandomBytes(buf);\n"
                        "\t\twriteFile(h, buf);\n"
                        "\t\tMutex<i32> mu = Mutex<i32>(0);\n"
                        "\t\tCondVar cv = CondVar();\n"
                        "\t\tsleepMillis(1);\n"
                        "\t\tvar wt = spawn(() => { MutexGuard<i32> held = mu.lock(); held.value += 1; cv.wakeOne(); cv.wakeAll(); });\n"
                        "\t\twt.join();\n"
                        "\t\tPowerSnapshot ps = powerStatus();\n"
                        "\t\tConsole.print(f\"{processId()}:{performanceCounter()}:{ps.onAcPower}\");\n"
                        "\t} finally { h.close(); }\n"
                        "}\n"
                    ),
                })
                r_win = build.build(win_pkg, tmp / "store_win", jobs=2, language=SPEC, target="windows")
                self.assertEqual(r_win.diagnostics, [], r_win.diagnostics)
                self.assertTrue(any("Win32" in p for p in r_win.outputs), r_win.outputs)
                if unw:
                    for c_file in r_win.outputs:
                        if "Library.Interop.Windows" in c_file or "WinApp" in c_file:
                            cp = subprocess.run(
                                [unw, "--target=x86_64-pc-windows-gnu", "-std=c11", "-pedantic-errors",
                                 "-isystem", str(win_sdk / "usr" / "include"), "-c", c_file,
                                 "-o", str(tmp / (Path(c_file).stem + ".win.o"))],
                                capture_output=True, text=True,
                            )
                            self.assertEqual(cp.returncode, 0, f"{c_file}: {cp.stderr}")

                # 3. Android target (`Library.Interop.Android` incl. `AndroidLog.btrc` + `RawNdk` + live `@externJni` `__ANDROID__` check).
                os.environ["SDKROOT"] = str(lin_sdk)
                and_pkg = _make_consumer(tmp, "AndroidApp", [("Library.Interop.Android", STDLIB / "Interop" / "Android")], {
                    "btrc.toml": (
                        '[[native.bindings]]\n'
                        'module = "AndroidApp.Power"\n'
                        'conventions = "android"\n'
                        'jar = ["android.jar"]\n'
                        'symbols = ["PowerManager.newWakeLock", "PowerManager.PARTIAL_WAKE_LOCK"]\n'
                    ),
                    "Main.btrc": (
                        "import Library.Core.Text.Locale;\n"
                        "import Library.Interop.Android.AndroidTypes;\n"
                        "import Library.Interop.Android.AndroidLog;\n"
                        "import AndroidApp.Power;\n"
                        "void main() {\n"
                        '\tlogWrite(LogPriority.Info, "btrc", Locale.normalizeTag("fr_fr"));\n'
                        "\tMemoryRange<u8> r = MemoryRange.allocate<u8>(8);\n"
                        "\tfillRandomBytes(r);\n"
                        "\tConsole.print(f\"{processId()}:{PARTIAL_WAKE_LOCK()}\");\n"
                        "}\n"
                    ),
                })
                with zipfile.ZipFile(and_pkg / "android.jar", "w") as zf:
                    zf.writestr("android/os/PowerManager.class", build_synthetic_classfile())
                r_and = build.build(and_pkg, tmp / "store_and", jobs=2, language=SPEC, target="android")
                self.assertEqual(r_and.diagnostics, [], r_and.diagnostics)
                self.assertTrue(any("AndroidLog" in p for p in r_and.outputs), r_and.outputs)
                if unw:
                    for c_file in r_and.outputs:
                        if "Library.Interop.Android" in c_file or "AndroidApp" in c_file:
                            cp = subprocess.run(
                                [unw, "--target=aarch64-linux-android", "-std=c11", "-pedantic-errors",
                                 "-isystem", str(lin_sdk / "usr" / "include"), "-c", c_file,
                                 "-o", str(tmp / (Path(c_file).stem + ".and.o"))],
                                capture_output=True, text=True,
                            )
                            self.assertEqual(cp.returncode, 0, f"{c_file}: {cp.stderr}")

                # 4. Web target (`Library.Interop.Web` + synthetic WebIDL binding compiled to WASM32 + live host C11 oracle).
                web_pkg = _make_consumer(tmp, "WebApp", [("Library.Interop.Web", STDLIB / "Interop" / "Web")], {
                    "host.webidl": (
                        "namespace WebHost {\n"
                        "  undefined logCode(long code);\n"
                        "  double nowMillis();\n"
                        "};\n"
                    ),
                    "btrc.toml": (
                        '[[native.bindings]]\n'
                        'module = "WebApp.Host"\n'
                        'conventions = "web"\n'
                        'idl = ["host.webidl"]\n'
                        'symbols = ["WebHost.logCode", "WebHost.nowMillis"]\n'
                    ),
                    "Main.btrc": (
                        "import Library.Interop.Web.WebPlatform;\n"
                        "import WebApp.Host;\n"
                        "void main() {\n"
                        "\tWebHost_logCode(42);\n"
                        "\tf64 t = WebHost_nowMillis();\n"
                        '\tbool sec = isSecureOrigin("https://btr.dev");\n'
                        '\tConsoleLevel lvl = ConsoleLevel.Log;\n'
                        '\tConsole.print(f"{lvl == ConsoleLevel.Log}:{sec}:{t >= 0.0}");\n'
                        "}\n"
                    ),
                })
                r_web = build.build(web_pkg, tmp / "store_web", jobs=2, language=SPEC, target="web")
                self.assertEqual(r_web.diagnostics, [], r_web.diagnostics)
                self.assertTrue(r_web.outputs)
                if unw:
                    for c_file in r_web.outputs:
                        if "Library.Interop.Web" in c_file or "WebApp" in c_file:
                            cp = subprocess.run(
                                [unw, "--target=wasm32", "-std=c11", "-pedantic-errors",
                                 "-isystem", str(lin_sdk / "usr" / "include"), "-c", c_file,
                                 "-o", str(tmp / (Path(c_file).stem + ".wasm.o"))],
                                capture_output=True, text=True,
                            )
                            self.assertEqual(cp.returncode, 0, f"{c_file}: {cp.stderr}")
                # Live host ISO C11 oracle on the Web cross-emitted outputs.
                cc = build.executable_on_path("cc")
                exe = tmp / "web_app_oracle"
                comp = subprocess.run([cc, "-std=c11", "-pedantic-errors", *r_web.outputs, "-o", str(exe)],
                                      capture_output=True, text=True)
                self.assertEqual(comp.returncode, 0, comp.stderr)
                wout = subprocess.check_output([str(exe)], text=True).strip()
                self.assertEqual(wout, "true:true:true")
            finally:
                if old_sdk is None:
                    os.environ.pop("SDKROOT", None)
                else:
                    os.environ["SDKROOT"] = old_sdk


if __name__ == "__main__":
    unittest.main()
