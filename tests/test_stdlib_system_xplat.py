"""Comprehensive 7-target verification for `Library.System`, `Interop.Windows`, and `Interop.Web`.

Verifies real Win32 API bindings on `target="windows"` (strict ISO C11 `-pedantic-errors`
compilation with `--target=x86_64-pc-windows-gnu`), real W3C WebIDL bindings on `target="web"`
(`--target=wasm32` C11 compilation plus live host C11 oracle execution), and zero regressions on
`macos`, `ios`, `ipados`, `linux`, and `android`.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_stdlib_system_xplat.py
"""

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc import build  # noqa: E402
from tests.test_interop import LINUX_STUB_HEADERS, _unwrapped_clang, _write_tree  # noqa: E402

SPEC = ROOT / "spec"
STDLIB = ROOT / "stdlib"


WIN32_SYSTEM_SDK_HEADERS: dict[str, str] = {
    "usr/include/windows.h": (
        "#ifndef __BTRC_WINDOWS_H\n#define __BTRC_WINDOWS_H\n"
        "#include <stddef.h>\n#include <stdint.h>\n"
        "typedef unsigned long DWORD; typedef unsigned long ULONG; typedef unsigned int UINT; typedef unsigned short WORD;\n"
        "typedef uint8_t BYTE; typedef uint8_t UCHAR; typedef uint8_t BOOLEAN;\n"
        "typedef long LONG; typedef int BOOL; typedef int64_t LONGLONG;\n"
        "typedef uint64_t ULONGLONG; typedef uint64_t UINT_PTR; typedef uint64_t ULONG_PTR;\n"
        "typedef size_t SIZE_T; typedef uint16_t WCHAR;\n"
        "typedef const WCHAR *LPCWSTR; typedef WCHAR *LPWSTR; typedef WCHAR *LPWCH; typedef void *HANDLE;\n"
        "typedef HANDLE *PHANDLE; typedef void *HMODULE; typedef void *LPVOID; typedef const void *LPCVOID;\n"
        "typedef DWORD *LPDWORD; typedef LONG *PLONG; typedef UCHAR *PUCHAR;\n"
        "typedef struct { void *Ptr; } SRWLOCK; typedef struct { void *Ptr; } CONDITION_VARIABLE;\n"
        "typedef struct { LONGLONG QuadPart; } LARGE_INTEGER; typedef LARGE_INTEGER *PLARGE_INTEGER;\n"
        "typedef struct { ULONGLONG QuadPart; } ULARGE_INTEGER; typedef ULARGE_INTEGER *PULARGE_INTEGER;\n"
        "typedef struct { DWORD dwLowDateTime; DWORD dwHighDateTime; } FILETIME;\n"
        "typedef FILETIME *LPFILETIME;\n"
        "typedef struct { DWORD dwPageSize; DWORD dwNumberOfProcessors; } SYSTEM_INFO;\n"
        "typedef SYSTEM_INFO *LPSYSTEM_INFO;\n"
        "typedef struct { BYTE ACLineStatus; BYTE BatteryFlag; BYTE BatteryLifePercent; BYTE SystemStatusFlag; } SYSTEM_POWER_STATUS;\n"
        "typedef struct { DWORD nLength; LPVOID lpSecurityDescriptor; BOOL bInheritHandle; } SECURITY_ATTRIBUTES;\n"
        "typedef SECURITY_ATTRIBUTES *LPSECURITY_ATTRIBUTES;\n"
        "typedef struct { ULONG_PTR Internal; ULONG_PTR InternalHigh; union { struct { DWORD Offset; DWORD OffsetHigh; }; LPVOID Pointer; }; HANDLE hEvent; } OVERLAPPED;\n"
        "typedef OVERLAPPED *LPOVERLAPPED;\n"
        "typedef struct { DWORD dwFileAttributes; FILETIME ftCreationTime; FILETIME ftLastAccessTime; FILETIME ftLastWriteTime; DWORD dwVolumeSerialNumber; DWORD nFileSizeHigh; DWORD nFileSizeLow; DWORD nNumberOfLinks; DWORD nFileIndexHigh; DWORD nFileIndexLow; } BY_HANDLE_FILE_INFORMATION;\n"
        "typedef BY_HANDLE_FILE_INFORMATION *LPBY_HANDLE_FILE_INFORMATION;\n"
        "typedef struct { DWORD dwFileAttributes; FILETIME ftCreationTime; FILETIME ftLastAccessTime; FILETIME ftLastWriteTime; DWORD nFileSizeHigh; DWORD nFileSizeLow; } WIN32_FILE_ATTRIBUTE_DATA;\n"
        "typedef enum _FILE_INFO_BY_HANDLE_CLASS { FileDispositionInfo = 4, FileAttributeTagInfo = 9, FileDispositionInfoEx = 21 } FILE_INFO_BY_HANDLE_CLASS;\n"
        "typedef struct { DWORD FileAttributes; DWORD ReparseTag; } FILE_ATTRIBUTE_TAG_INFO;\n"
        "typedef struct { DWORD Flags; } FILE_DISPOSITION_INFO_EX;\n"
        "#define FILE_DISPOSITION_FLAG_DELETE 1U\n#define FILE_DISPOSITION_FLAG_POSIX_SEMANTICS 2U\n#define FILE_DISPOSITION_FLAG_IGNORE_READONLY_ATTRIBUTE 16U\n"
        "BOOL GetFileInformationByHandleEx(HANDLE hFile, FILE_INFO_BY_HANDLE_CLASS FileInformationClass, LPVOID lpFileInformation, DWORD dwBufferSize);\n"
        "BOOL SetFileInformationByHandle(HANDLE hFile, FILE_INFO_BY_HANDLE_CLASS FileInformationClass, LPVOID lpFileInformation, DWORD dwBufferSize);\n"
        "#define MAXIMUM_REPARSE_DATA_BUFFER_SIZE 16384\n#define ERROR_NOT_A_REPARSE_POINT 4390U\n#define ERROR_PATH_NOT_FOUND 3U\n"
        "#define IO_REPARSE_TAG_SYMLINK 2684354572U\n#define IO_REPARSE_TAG_MOUNT_POINT 2684354563U\n"
        "BOOL DeviceIoControl(HANDLE hDevice, DWORD dwIoControlCode, LPVOID lpInBuffer, DWORD nInBufferSize, LPVOID lpOutBuffer, DWORD nOutBufferSize, LPDWORD lpBytesReturned, LPOVERLAPPED lpOverlapped);\n"
        "BOOL ReplaceFileW(LPCWSTR lpReplacedFileName, LPCWSTR lpReplacementFileName, LPCWSTR lpBackupFileName, DWORD dwReplaceFlags, LPVOID lpExclude, LPVOID lpReserved);\n"
        "BOOL GetDiskFreeSpaceExW(LPCWSTR lpDirectoryName, PULARGE_INTEGER lpFreeBytesAvailableToCaller, PULARGE_INTEGER lpTotalNumberOfBytes, PULARGE_INTEGER lpTotalNumberOfFreeBytes);\n"
        "typedef enum _GET_FILEEX_INFO_LEVELS { GetFileExInfoStandard = 0, GetFileExMaxInfoLevel = 1 } GET_FILEEX_INFO_LEVELS;\n"
        "typedef struct { DWORD dwFileAttributes; FILETIME ftCreationTime; FILETIME ftLastAccessTime; FILETIME ftLastWriteTime; DWORD nFileSizeHigh; DWORD nFileSizeLow; DWORD dwReserved0; DWORD dwReserved1; WCHAR cFileName[260]; WCHAR cAlternateFileName[14]; } WIN32_FIND_DATAW;\n"
        "typedef WIN32_FIND_DATAW *LPWIN32_FIND_DATAW;\n"
        "typedef struct { DWORD cb; LPWSTR lpReserved; LPWSTR lpDesktop; LPWSTR lpTitle; DWORD dwX; DWORD dwY; DWORD dwXSize; DWORD dwYSize; DWORD dwXCountChars; DWORD dwYCountChars; DWORD dwFillAttribute; DWORD dwFlags; WORD wShowWindow; WORD cbReserved2; BYTE *lpReserved2; HANDLE hStdInput; HANDLE hStdOutput; HANDLE hStdError; } STARTUPINFOW;\n"
        "typedef STARTUPINFOW *LPSTARTUPINFOW;\n"
        "typedef void *PVOID;\ntypedef SIZE_T *PSIZE_T;\n"
        "typedef struct _PROC_THREAD_ATTRIBUTE_LIST *LPPROC_THREAD_ATTRIBUTE_LIST;\n"
        "typedef struct { STARTUPINFOW StartupInfo; LPPROC_THREAD_ATTRIBUTE_LIST lpAttributeList; } STARTUPINFOEXW;\n"
        "typedef enum { ProcThreadAttributeParentProcess = 0, ProcThreadAttributeHandleList = 2 } PROC_THREAD_ATTRIBUTE_NUM;\n"
        "#define PROC_THREAD_ATTRIBUTE_INPUT 0x00020000\n#define FALSE 0\n#define TRUE 1\n"
        "#define ProcThreadAttributeValue(Number, Input) (((Number) & 0x0000ffff) | ((Input != FALSE) ? PROC_THREAD_ATTRIBUTE_INPUT : 0))\n"
        "#define PROC_THREAD_ATTRIBUTE_HANDLE_LIST ProcThreadAttributeValue (ProcThreadAttributeHandleList, TRUE)\n#define EXTENDED_STARTUPINFO_PRESENT 0x00080000\n"
        "BOOL InitializeProcThreadAttributeList(LPPROC_THREAD_ATTRIBUTE_LIST lpAttributeList, DWORD dwAttributeCount, DWORD dwFlags, PSIZE_T lpSize);\n"
        "BOOL UpdateProcThreadAttribute(LPPROC_THREAD_ATTRIBUTE_LIST lpAttributeList, DWORD dwFlags, ULONG_PTR Attribute, PVOID lpValue, SIZE_T cbSize, PVOID lpPreviousValue, PSIZE_T lpReturnSize);\n"
        "void DeleteProcThreadAttributeList(LPPROC_THREAD_ATTRIBUTE_LIST lpAttributeList);\n"
        "typedef struct { HANDLE hProcess; HANDLE hThread; DWORD dwProcessId; DWORD dwThreadId; } PROCESS_INFORMATION;\n"
        "typedef PROCESS_INFORMATION *LPPROCESS_INFORMATION;\n"
        "#define WINAPI\n#define SRWLOCK_INIT { 0 }\n"
        "#define GENERIC_READ 2147483648U\n#define GENERIC_WRITE 1073741824U\n"
        "#define FILE_SHARE_READ 1U\n#define FILE_SHARE_WRITE 2U\n#define FILE_SHARE_DELETE 4U\n"
        "#define CREATE_NEW 1U\n#define CREATE_ALWAYS 2U\n#define OPEN_EXISTING 3U\n#define OPEN_ALWAYS 4U\n"
        "#define FILE_APPEND_DATA 4U\n#define FILE_READ_ATTRIBUTES 128U\n#define SYNCHRONIZE 1048576U\n"
        "#define FILE_ATTRIBUTE_READONLY 1U\n#define FILE_ATTRIBUTE_DIRECTORY 16U\n"
        "#define FILE_ATTRIBUTE_NORMAL 128U\n#define FILE_ATTRIBUTE_REPARSE_POINT 1024U\n"
        "#define DELETE 65536U\n#define FILE_LIST_DIRECTORY 1U\n#define FILE_FLAG_OPEN_REPARSE_POINT 2097152U\n"
        "#define FILE_FLAG_BACKUP_SEMANTICS 33554432U\n#define FILE_FLAG_OVERLAPPED 1073741824U\n#define FILE_FLAG_FIRST_PIPE_INSTANCE 524288U\n"
        "typedef enum _JOBOBJECTINFOCLASS { JobObjectBasicLimitInformation = 2, JobObjectExtendedLimitInformation = 9 } JOBOBJECTINFOCLASS;\n"
        "typedef struct { LARGE_INTEGER PerProcessUserTimeLimit; LARGE_INTEGER PerJobUserTimeLimit; DWORD LimitFlags; SIZE_T MinimumWorkingSetSize; SIZE_T MaximumWorkingSetSize; DWORD ActiveProcessLimit; ULONG_PTR Affinity; DWORD PriorityClass; DWORD SchedulingClass; } JOBOBJECT_BASIC_LIMIT_INFORMATION;\n"
        "typedef struct { ULONGLONG ReadOperationCount; ULONGLONG WriteOperationCount; ULONGLONG OtherOperationCount; ULONGLONG ReadTransferCount; ULONGLONG WriteTransferCount; ULONGLONG OtherTransferCount; } IO_COUNTERS;\n"
        "typedef struct { JOBOBJECT_BASIC_LIMIT_INFORMATION BasicLimitInformation; IO_COUNTERS IoInfo; SIZE_T ProcessMemoryLimit; SIZE_T JobMemoryLimit; SIZE_T PeakProcessMemoryUsed; SIZE_T PeakJobMemoryUsed; } JOBOBJECT_EXTENDED_LIMIT_INFORMATION;\n"
        "#define JOB_OBJECT_LIMIT_BREAKAWAY_OK 2048U\n#define CREATE_SUSPENDED 4U\n#define ERROR_ACCESS_DENIED 5U\n"
        "HANDLE CreateJobObjectW(LPSECURITY_ATTRIBUTES lpJobAttributes, LPCWSTR lpName);\n"
        "BOOL SetInformationJobObject(HANDLE hJob, JOBOBJECTINFOCLASS JobObjectInformationClass, LPVOID lpJobObjectInformation, DWORD cbJobObjectInformationLength);\n"
        "BOOL AssignProcessToJobObject(HANDLE hJob, HANDLE hProcess);\n"
        "BOOL TerminateJobObject(HANDLE hJob, UINT uExitCode);\n"
        "DWORD ResumeThread(HANDLE hThread);\n"
        "#define PIPE_ACCESS_OUTBOUND 2U\n#define PIPE_TYPE_BYTE 0U\n#define PIPE_WAIT 0U\n#define PIPE_REJECT_REMOTE_CLIENTS 8U\n"
        "#define FILE_BEGIN 0U\n#define FILE_CURRENT 1U\n#define FILE_END 2U\n"
        "#define MOVEFILE_REPLACE_EXISTING 1U\n#define MOVEFILE_WRITE_THROUGH 8U\n"
        "#define PAGE_READONLY 2U\n#define FILE_MAP_READ 4U\n"
        "#define SYMBOLIC_LINK_FLAG_DIRECTORY 1U\n#define SYMBOLIC_LINK_FLAG_ALLOW_UNPRIVILEGED_CREATE 2U\n"
        "#define VOLUME_NAME_DOS 0U\n"
        "#define ERROR_FILE_NOT_FOUND 2U\n#define ERROR_NO_MORE_FILES 18U\n#define ERROR_FILE_EXISTS 80U\n#define ERROR_BROKEN_PIPE 109U\n"
        "#define ERROR_BUFFER_OVERFLOW 111U\n#define ERROR_ALREADY_EXISTS 183U\n"
        "#define ERROR_ENVVAR_NOT_FOUND 203U\n#define ERROR_IO_INCOMPLETE 996U\n#define ERROR_IO_PENDING 997U\n#define ERROR_TIMEOUT 1460U\n"
        "#define INVALID_SET_FILE_POINTER 4294967295U\n"
        "#define INFINITE 4294967295U\n#define WAIT_OBJECT_0 0U\n#define WAIT_ABANDONED 128U\n#define WAIT_TIMEOUT 258U\n#define WAIT_FAILED 4294967295U\n"
        "#define CREATE_UNICODE_ENVIRONMENT 1024U\n"
        "#define PROCESS_TERMINATE 1U\n#define PROCESS_QUERY_LIMITED_INFORMATION 4096U\n"
        "#define PROCESS_SYNCHRONIZE 1048576U\n#define STILL_ACTIVE 259U\n"
        "#define STD_INPUT_HANDLE ((DWORD)-10)\n#define STD_OUTPUT_HANDLE ((DWORD)-11)\n#define STD_ERROR_HANDLE ((DWORD)-12)\n"
        "#define FILE_TYPE_CHAR 2U\n#define HANDLE_FLAG_INHERIT 1U\n#define STARTF_USESTDHANDLES 256U\n"
        "typedef DWORD (WINAPI *LPTHREAD_START_ROUTINE)(LPVOID);\n"
        "DWORD GetLastError(void);\n"
        "void SetLastError(DWORD dwErrCode);\n"
        "HANDLE CreateThread(LPVOID sa, size_t sz, LPTHREAD_START_ROUTINE fn, LPVOID arg, DWORD fl, LPDWORD tid);\n"
        "HANDLE LoadLibraryA(const char *name); void *GetProcAddress(HANDLE mod, const char *name);\n"
        "BOOL CloseHandle(HANDLE hObject);\n"
        "HANDLE CreateFileW(LPCWSTR lpFileName, DWORD dwDesiredAccess, DWORD dwShareMode, LPSECURITY_ATTRIBUTES lpSecurityAttributes, DWORD dwCreationDisposition, DWORD dwFlagsAndAttributes, HANDLE hTemplateFile);\n"
        "BOOL ReadFile(HANDLE hFile, LPVOID lpBuffer, DWORD nNumberOfBytesToRead, LPDWORD lpNumberOfBytesRead, LPOVERLAPPED lpOverlapped);\n"
        "BOOL WriteFile(HANDLE hFile, LPCVOID lpBuffer, DWORD nNumberOfBytesToWrite, LPDWORD lpNumberOfBytesWritten, LPOVERLAPPED lpOverlapped);\n"
        "BOOL GetFileSizeEx(HANDLE hFile, PLARGE_INTEGER lpFileSize);\n"
        "DWORD SetFilePointer(HANDLE hFile, LONG lDistanceToMove, PLONG lpDistanceToMoveHigh, DWORD dwMoveMethod);\n"
        "BOOL SetFilePointerEx(HANDLE hFile, LARGE_INTEGER liDistanceToMove, PLARGE_INTEGER lpNewFilePointer, DWORD dwMoveMethod);\n"
        "BOOL FlushFileBuffers(HANDLE hFile);\n"
        "BOOL SetEndOfFile(HANDLE hFile);\n"
        "BOOL GetFileInformationByHandle(HANDLE hFile, LPBY_HANDLE_FILE_INFORMATION lpFileInformation);\n"
        "BOOL DeleteFileW(LPCWSTR lpFileName);\n"
        "BOOL MoveFileExW(LPCWSTR lpExistingFileName, LPCWSTR lpNewFileName, DWORD dwFlags);\n"
        "BOOL SetFileAttributesW(LPCWSTR lpFileName, DWORD dwFileAttributes);\n"
        "BOOLEAN CreateSymbolicLinkW(LPCWSTR lpSymlinkFileName, LPCWSTR lpTargetFileName, DWORD dwFlags);\n"
        "DWORD GetFinalPathNameByHandleW(HANDLE hFile, LPWSTR lpszFilePath, DWORD cchFilePath, DWORD dwFlags);\n"
        "BOOL GetFileAttributesExW(LPCWSTR lpFileName, GET_FILEEX_INFO_LEVELS fInfoLevelId, LPVOID lpFileInformation);\n"
        "BOOL CreateDirectoryW(LPCWSTR lpPathName, LPSECURITY_ATTRIBUTES lpSecurityAttributes);\n"
        "BOOL RemoveDirectoryW(LPCWSTR lpPathName);\n"
        "DWORD GetCurrentDirectoryW(DWORD nBufferLength, LPWSTR lpBuffer);\n"
        "BOOL SetCurrentDirectoryW(LPCWSTR lpPathName);\n"
        "HANDLE FindFirstFileW(LPCWSTR lpFileName, LPWIN32_FIND_DATAW lpFindFileData);\n"
        "BOOL FindNextFileW(HANDLE hFindFile, LPWIN32_FIND_DATAW lpFindFileData);\n"
        "BOOL FindClose(HANDLE hFindFile);\n"
        "HANDLE CreateFileMappingW(HANDLE hFile, LPSECURITY_ATTRIBUTES lpFileMappingAttributes, DWORD flProtect, DWORD dwMaximumSizeHigh, DWORD dwMaximumSizeLow, LPCWSTR lpName);\n"
        "LPVOID MapViewOfFile(HANDLE hFileMappingObject, DWORD dwDesiredAccess, DWORD dwFileOffsetHigh, DWORD dwFileOffsetLow, SIZE_T dwNumberOfBytesToMap);\n"
        "BOOL UnmapViewOfFile(LPCVOID lpBaseAddress);\n"
        "BOOL QueryPerformanceCounter(LARGE_INTEGER *lpPerformanceCount);\n"
        "BOOL QueryPerformanceFrequency(LARGE_INTEGER *lpFrequency);\n"
        "void GetSystemTimePreciseAsFileTime(LPFILETIME lpSystemTimeAsFileTime);\n"
        "void Sleep(DWORD dwMilliseconds);\n"
        "void InitializeSRWLock(SRWLOCK *SRWLock);\n"
        "void AcquireSRWLockExclusive(SRWLOCK *SRWLock);\n"
        "void ReleaseSRWLockExclusive(SRWLOCK *SRWLock);\n"
        "void InitializeConditionVariable(CONDITION_VARIABLE *ConditionVariable);\n"
        "void WakeConditionVariable(CONDITION_VARIABLE *ConditionVariable);\n"
        "void WakeAllConditionVariable(CONDITION_VARIABLE *ConditionVariable);\n"
        "BOOL SleepConditionVariableSRW(CONDITION_VARIABLE *ConditionVariable, SRWLOCK *SRWLock, DWORD dwMilliseconds, ULONG Flags);\n"
        "BOOL GetSystemPowerStatus(SYSTEM_POWER_STATUS *lpSystemPowerStatus);\n"
        "DWORD GetEnvironmentVariableW(LPCWSTR lpName, LPWSTR lpBuffer, DWORD nSize);\n"
        "BOOL SetEnvironmentVariableW(LPCWSTR lpName, LPCWSTR lpValue);\n"
        "LPWCH GetEnvironmentStringsW(void);\n"
        "BOOL FreeEnvironmentStringsW(LPWCH penv);\n"
        "BOOL GetComputerNameW(LPWSTR lpBuffer, LPDWORD nSize);\n"
        "void GetSystemInfo(LPSYSTEM_INFO lpSystemInfo);\n"
        "DWORD GetModuleFileNameW(HMODULE hModule, LPWSTR lpFilename, DWORD nSize);\n"
        "DWORD WaitForSingleObject(HANDLE hHandle, DWORD dwMilliseconds);\n"
        "DWORD WaitForMultipleObjects(DWORD nCount, const HANDLE *lpHandles, BOOL bWaitAll, DWORD dwMilliseconds);\n"
        "BOOL CreatePipe(PHANDLE hReadPipe, PHANDLE hWritePipe, LPSECURITY_ATTRIBUTES lpPipeAttributes, DWORD nSize);\n"
        "HANDLE CreateNamedPipeW(LPCWSTR lpName, DWORD dwOpenMode, DWORD dwPipeMode, DWORD nMaxInstances, DWORD nOutBufferSize, DWORD nInBufferSize, DWORD nDefaultTimeOut, LPSECURITY_ATTRIBUTES lpSecurityAttributes);\n"
        "HANDLE CreateEventW(LPSECURITY_ATTRIBUTES lpEventAttributes, BOOL bManualReset, BOOL bInitialState, LPCWSTR lpName);\n"
        "BOOL ResetEvent(HANDLE hEvent);\n"
        "BOOL GetOverlappedResult(HANDLE hFile, LPOVERLAPPED lpOverlapped, LPDWORD lpNumberOfBytesTransferred, BOOL bWait);\n"
        "BOOL CancelIoEx(HANDLE hFile, LPOVERLAPPED lpOverlapped);\n"
        "BOOL PeekNamedPipe(HANDLE hNamedPipe, LPVOID lpBuffer, DWORD nBufferSize, LPDWORD lpBytesRead, LPDWORD lpTotalBytesAvail, LPDWORD lpBytesLeftThisMessage);\n"
        "BOOL SetHandleInformation(HANDLE hObject, DWORD dwMask, DWORD dwFlags);\n"
        "HANDLE GetStdHandle(DWORD nStdHandle);\n"
        "BOOL SetStdHandle(DWORD nStdHandle, HANDLE hHandle);\n"
        "DWORD GetFileType(HANDLE hFile);\n"
        "BOOL GetConsoleMode(HANDLE hConsoleHandle, LPDWORD lpMode);\n"
        "DWORD GetCurrentProcessId(void);\n"
        "DWORD GetCurrentThreadId(void);\n"
        "HANDLE GetCurrentProcess(void);\n"
        "HANDLE OpenProcess(DWORD dwDesiredAccess, BOOL bInheritHandle, DWORD dwProcessId);\n"
        "BOOL CreateProcessW(LPCWSTR lpApplicationName, LPWSTR lpCommandLine, LPSECURITY_ATTRIBUTES lpProcessAttributes, LPSECURITY_ATTRIBUTES lpThreadAttributes, BOOL bInheritHandles, DWORD dwCreationFlags, LPVOID lpEnvironment, LPCWSTR lpCurrentDirectory, LPSTARTUPINFOW lpStartupInfo, LPPROCESS_INFORMATION lpProcessInformation);\n"
        "BOOL GetExitCodeProcess(HANDLE hProcess, LPDWORD lpExitCode);\n"
        "BOOL TerminateProcess(HANDLE hProcess, UINT uExitCode);\n"
        "BOOL GetProcessTimes(HANDLE hProcess, LPFILETIME lpCreationTime, LPFILETIME lpExitTime, LPFILETIME lpKernelTime, LPFILETIME lpUserTime);\n"
        "#endif\n"
    ),
    "usr/include/tlhelp32.h": (
        "#ifndef __BTRC_TLHELP32_H\n#define __BTRC_TLHELP32_H\n"
        "#include <windows.h>\n"
        "#define TH32CS_SNAPPROCESS 2U\n"
        "typedef struct tagPROCESSENTRY32W { DWORD dwSize; DWORD cntUsage; DWORD th32ProcessID; ULONG_PTR th32DefaultHeapID; DWORD th32ModuleID; DWORD cntThreads; DWORD th32ParentProcessID; LONG pcPriClassBase; DWORD dwFlags; WCHAR szExeFile[260]; } PROCESSENTRY32W;\n"
        "typedef PROCESSENTRY32W *LPPROCESSENTRY32W;\n"
        "HANDLE CreateToolhelp32Snapshot(DWORD dwFlags, DWORD th32ProcessID);\n"
        "BOOL Process32FirstW(HANDLE hSnapshot, LPPROCESSENTRY32W lppe);\n"
        "BOOL Process32NextW(HANDLE hSnapshot, LPPROCESSENTRY32W lppe);\n"
        "#endif\n"
    ),
    "usr/include/processthreadsapi.h": (
        "#ifndef __BTRC_PROCESSTHREADSAPI_H\n#define __BTRC_PROCESSTHREADSAPI_H\n"
        "#include <windows.h>\n"
        "#endif\n"
    ),
    "usr/include/psapi.h": (
        "#ifndef __BTRC_PSAPI_H\n#define __BTRC_PSAPI_H\n"
        "#include <windows.h>\n"
        "typedef struct _PROCESS_MEMORY_COUNTERS {\n"
        "  DWORD cb;\n"
        "  DWORD PageFaultCount;\n"
        "  SIZE_T PeakWorkingSetSize;\n"
        "  SIZE_T WorkingSetSize;\n"
        "  SIZE_T QuotaPeakPagedPoolUsage;\n"
        "  SIZE_T QuotaPagedPoolUsage;\n"
        "  SIZE_T QuotaPeakNonPagedPoolUsage;\n"
        "  SIZE_T QuotaNonPagedPoolUsage;\n"
        "  SIZE_T PagefileUsage;\n"
        "  SIZE_T PeakPagefileUsage;\n"
        "} PROCESS_MEMORY_COUNTERS, *PPROCESS_MEMORY_COUNTERS;\n"
        "BOOL GetProcessMemoryInfo(HANDLE Process, PPROCESS_MEMORY_COUNTERS ppsmemCounters, DWORD cb);\n"
        "#endif\n"
    ),
    "usr/include/winioctl.h": "#define FSCTL_GET_REPARSE_POINT 589992U\n",
    "usr/include/bcrypt.h": (
        "#ifndef __BTRC_BCRYPT_H\n#define __BTRC_BCRYPT_H\n"
        "typedef void *BCRYPT_ALG_HANDLE;\n"
        "typedef int32_t NTSTATUS;\n"
        "#define BCRYPT_USE_SYSTEM_PREFERRED_RNG 2U\n"
        "NTSTATUS BCryptGenRandom(BCRYPT_ALG_HANDLE hAlgorithm, PUCHAR pbBuffer, ULONG cbBuffer, ULONG dwFlags);\n"
        "#endif\n"
    ),
    "usr/include/stdlib.h": LINUX_STUB_HEADERS["usr/include/stdlib.h"] + "double strtod(const char *s, char **endptr);\n",
    "usr/include/malloc.h": "#include <stddef.h>\nvoid *_aligned_malloc(size_t size, size_t alignment);\nvoid _aligned_free(void *memblock);\n",
    "usr/include/string.h": LINUX_STUB_HEADERS["usr/include/string.h"],
    "usr/include/stdio.h": LINUX_STUB_HEADERS["usr/include/stdio.h"],
    "usr/include/math.h": LINUX_STUB_HEADERS["usr/include/math.h"],
    "usr/include/inttypes.h": LINUX_STUB_HEADERS["usr/include/inttypes.h"],
    "usr/include/errno.h": LINUX_STUB_HEADERS["usr/include/errno.h"],
}


LINUX_SYSTEM_SDK_HEADERS: dict[str, str] = {
    **LINUX_STUB_HEADERS,
    "usr/include/unistd.h": (
        "#ifndef __BTRC_OFF_T\n#define __BTRC_OFF_T\ntypedef int64_t off_t;\n#endif\n"
        "#ifndef __BTRC_SSIZE_T\n#define __BTRC_SSIZE_T\ntypedef int64_t ssize_t;\n#endif\n"
        "#ifndef __BTRC_PID_T\n#define __BTRC_PID_T\ntypedef int32_t pid_t;\n#endif\n"
        + LINUX_STUB_HEADERS["usr/include/unistd.h"]
        .replace("typedef int64_t off_t; typedef int64_t ssize_t; ", "")
        .replace("typedef int32_t pid_t; ", "")
        + "#define _SC_PAGESIZE 30\nint unlinkat(int dir, const char *path, int flags); int fchown(int fd, uid_t owner, gid_t group);\n"
        + "ssize_t readlinkat(int dir, const char *path, char *buf, size_t bufsize);\n"
    ),
    "usr/include/dirent.h": LINUX_STUB_HEADERS["usr/include/dirent.h"] + "DIR *fdopendir(int fd);\n",
    "usr/include/sys/stat.h": (
        "#include <stdint.h>\ntypedef uint32_t mode_t;\n"
        + LINUX_STUB_HEADERS["usr/include/sys/stat.h"].replace(
            "int64_t st_mtime; }", "int64_t st_mtime; uint64_t st_dev; uint64_t st_ino; struct { int64_t tv_sec; long tv_nsec; } st_mtim; }")
        + "int fstatat(int dir, const char *path, struct stat *buf, int flags); int fchmod(int fd, mode_t mode);\n"
    ),
    "usr/include/sys/vfs.h": (
        "#include <stdint.h>\nstruct statfs { uint64_t f_bavail; int64_t f_bsize; int64_t f_frsize; };\n"
        "int statfs(const char *path, struct statfs *buf);\n"
    ),
    "usr/include/stdlib.h": LINUX_STUB_HEADERS["usr/include/stdlib.h"] + "double strtod(const char *s, char **endptr);\n",
    "usr/include/malloc.h": "#include <stddef.h>\nvoid *_aligned_malloc(size_t size, size_t alignment);\nvoid _aligned_free(void *memblock);\n",
    "usr/include/fcntl.h": (
        LINUX_STUB_HEADERS["usr/include/fcntl.h"]
        + "#include <stdint.h>\n#define O_EXCL 128\n#define O_NONBLOCK 2048\n"
        + "#define O_DIRECTORY 65536\n#define O_NOFOLLOW 131072\n#define O_CLOEXEC 524288\n"
        + "#define AT_SYMLINK_NOFOLLOW 256\n#define AT_REMOVEDIR 512\nint openat(int dir, const char *path, int oflag, ...);\n"
        + "#define F_SETFD 2\n#define F_GETFL 3\n#define F_SETFL 4\n"
        + "#define FD_CLOEXEC 1\n#define F_DUPFD_CLOEXEC 1030\n"
        + "int fcntl(int fd, int cmd, ...);\n"
    ),
    "usr/include/errno.h": (
        "#define EPERM 1\n#define ENOENT 2\n#define ESRCH 3\n#define EINTR 4\n#define EIO 5\n"
        "#define EBADF 9\n#define EAGAIN 11\n#define EWOULDBLOCK 11\n#define ENOMEM 12\n"
        "#define EACCES 13\n#define EBUSY 16\n#define EEXIST 17\n#define EXDEV 18\n"
        "#define ENOTDIR 20\n#define EISDIR 21\n#define EINVAL 22\n#define EMFILE 24\n"
        "#define ENOSPC 28\n#define EROFS 30\n#define EPIPE 32\n#define ERANGE 34\n"
        "#define EDEADLK 35\n#define ENAMETOOLONG 36\n#define ENOTEMPTY 39\n#define ELOOP 40\n"
        "#define EOPNOTSUPP 95\n#define EADDRINUSE 98\n#define EADDRNOTAVAIL 99\n"
        "#define ENETUNREACH 101\n#define ECONNRESET 104\n#define ENOTCONN 107\n"
        "#define ETIMEDOUT 110\n#define ECONNREFUSED 111\n#define EHOSTUNREACH 113\n"
        "#define EINPROGRESS 115\nextern int errno;\n"
    ),
    "usr/include/signal.h": (
        "#define SIGHUP 1\n#define SIGINT 2\n#define SIGQUIT 3\n#define SIGILL 4\n"
        "#define SIGTRAP 5\n#define SIGABRT 6\n#define SIGBUS 7\n#define SIGFPE 8\n"
        "#define SIGKILL 9\n#define SIGUSR1 10\n#define SIGSEGV 11\n#define SIGUSR2 12\n"
        "#define SIGPIPE 13\n#define SIGALRM 14\n#define SIGTERM 15\n#define SIGCHLD 17\n"
        "#define SIGCONT 18\n#define SIGSTOP 19\n#define SIGTSTP 20\n#define SIGTTIN 21\n"
        "#define SIGTTOU 22\n#define SIGURG 23\n#define SIGXCPU 24\n#define SIGXFSZ 25\n"
        "#define SIGVTALRM 26\n#define SIGPROF 27\n#define SIGWINCH 28\n"
        "int kill(pid_t pid, int sig);\n"
    ),
    "usr/include/spawn.h": (
        "#include <stdint.h>\n#ifndef __BTRC_PID_T\n#define __BTRC_PID_T\ntypedef int32_t pid_t;\n#endif\n"
        + LINUX_STUB_HEADERS["usr/include/spawn.h"]
        + "#define POSIX_SPAWN_SETPGROUP 2\n"
        + "int posix_spawn_file_actions_init(posix_spawn_file_actions_t *fa);\n"
        + "int posix_spawn_file_actions_destroy(posix_spawn_file_actions_t *fa);\n"
        + "int posix_spawn_file_actions_adddup2(posix_spawn_file_actions_t *fa, int fd, int newfd);\n"
        + "int posix_spawn_file_actions_addclose(posix_spawn_file_actions_t *fa, int fd);\n"
        + "int posix_spawn_file_actions_addchdir_np(posix_spawn_file_actions_t *fa, const char *path);\n"
        + "int posix_spawnattr_init(posix_spawnattr_t *attr);\n"
        + "int posix_spawnattr_destroy(posix_spawnattr_t *attr);\n"
        + "int posix_spawnattr_setflags(posix_spawnattr_t *attr, short flags);\n"
        + "int posix_spawnattr_setpgroup(posix_spawnattr_t *attr, pid_t pgroup);\n"
    ),
    "usr/include/stdio.h": (
        "#include <stdint.h>\n#ifndef __BTRC_OFF_T\n#define __BTRC_OFF_T\ntypedef int64_t off_t;\n#endif\n"
        + LINUX_STUB_HEADERS["usr/include/stdio.h"]
        + "int rename(const char *oldpath, const char *newpath);\n"
        + "int renameat(int olddir, const char *oldpath, int newdir, const char *newpath);\n"
        + "FILE *fmemopen(void *buf, size_t size, const char *mode);\n"
        + "int fseeko(FILE *stream, off_t offset, int whence);\n"
        + "size_t fread(void *ptr, size_t size, size_t nmemb, FILE *stream);\n"
        + "int fclose(FILE *stream);\n"
    ),
    "usr/include/time.h": (
        LINUX_STUB_HEADERS["usr/include/time.h"]
        + "#define CLOCK_PROCESS_CPUTIME_ID 2\n"
    ),
    "usr/include/sys/resource.h": (
        "#include <stdint.h>\n"
        "#define RUSAGE_SELF 0\n"
        "struct timeval { int64_t tv_sec; int64_t tv_usec; };\n"
        "struct rusage { struct timeval ru_utime; struct timeval ru_stime; int64_t ru_maxrss; };\n"
        "int getrusage(int who, struct rusage *usage);\n"
    ),
    "usr/include/sys/mman.h": (
        "#include <stddef.h>\n#include <stdint.h>\n#ifndef __BTRC_OFF_T\n#define __BTRC_OFF_T\ntypedef int64_t off_t;\n#endif\n"
        "#define PROT_READ 1\n#define MAP_PRIVATE 2\n"
        "void *mmap(void *addr, size_t length, int prot, int flags, int fd, off_t offset);\n"
        "int munmap(void *addr, size_t length);\n"
    ),
    "usr/include/sys/socket.h": (
        "#include <stddef.h>\n#include <stdint.h>\n"
        "#ifndef __BTRC_SSIZE_T\n#define __BTRC_SSIZE_T\ntypedef int64_t ssize_t;\n#endif\n"
        "#define AF_UNIX 1\n#define SOCK_STREAM 1\n#define MSG_NOSIGNAL 16384\n"
        "int socket(int domain, int type, int proto); int shutdown(int fd, int how);\n"
        "int socketpair(int domain, int type, int protocol, int sv[2]);\n"
        "ssize_t send(int sockfd, const void *buf, size_t len, int flags);\n"
    ),
    "usr/include/sys/epoll.h": (
        "#include <stdint.h>\n"
        "#define EPOLL_CLOEXEC 524288\n#define EPOLL_CTL_ADD 1\n#define EPOLL_CTL_DEL 2\n"
        "#define EPOLLIN 1\n#define EPOLLOUT 4\n#define EPOLLERR 8\n#define EPOLLHUP 16\n"
        "typedef union epoll_data { void *ptr; int fd; uint32_t u32; uint64_t u64; } epoll_data_t;\n"
        "struct epoll_event { uint32_t events; epoll_data_t data; };\n"
        "int epoll_create1(int flags);\n"
        "int epoll_ctl(int epfd, int op, int fd, struct epoll_event *event);\n"
        "int epoll_wait(int epfd, struct epoll_event *events, int maxevents, int timeout);\n"
    ),
}


def write_win32_system_sdk(root: Path) -> Path:
    """Writes realistic Win32 SDK headers (`windows.h`, `processthreadsapi.h`, `psapi.h`, `bcrypt.h`) into `root`."""
    _write_tree(root, WIN32_SYSTEM_SDK_HEADERS)
    return root


@contextlib.contextmanager
def win32_sdk_env(root: Path):
    """Temporarily sets `SDKROOT` to a realistic Win32 SDK header directory and restores it on exit."""
    write_win32_system_sdk(root)
    old = os.environ.get("SDKROOT")
    try:
        os.environ["SDKROOT"] = str(root)
        yield root
    finally:
        if old is None:
            os.environ.pop("SDKROOT", None)
        else:
            os.environ["SDKROOT"] = old


class TestLibrarySystemCrossPlatform(unittest.TestCase):
    def test_zero_fallback_modules_remain_in_stdlib_system(self):
        sys_dir = STDLIB / "System"
        fallbacks = [
            str(p.relative_to(ROOT))
            for p in sys_dir.rglob("*")
            if p.is_file() and "fallback" in p.name.lower()
        ]
        self.assertEqual(fallbacks, [], f"Fallback files still present in stdlib/System: {fallbacks}")

    def test_windows_native_system_and_interop_c11_cross_compile(self):
        unw = _unwrapped_clang()
        with tempfile.TemporaryDirectory(prefix="btrc-sys-win-") as raw:
            td = Path(raw)
            sys_copy = td / "SystemCopy"
            shutil.copytree(STDLIB / "System", sys_copy)
            app = td / "WinSysApp"
            app.mkdir()
            (app / "package.btrd").write_text(
                "package WinSysApp;\n"
                "dependency Library.Core;\n"
                "dependency Library.System;\n"
                "dependency Interop.Windows;\n"
            )
            (app / "Main.btrc").write_text("""import Interop.Windows.WideString;
import Interop.Windows.Win32;
import Library.System.AppDirs;
import Library.System.Clock;
import Library.System.Directory;
import Library.System.Env;
import Library.System.Error;
import Library.System.File;
import Library.System.MappedFile;
import Library.System.Path;
import Library.System.PlatformTable;
import Library.System.Power;
import Library.System.PowerTypes;
import Library.System.Process;
import Library.System.ProcessMetrics;
import Library.System.SignalTable;
import Library.System.Sync;
import Library.System.Terminal;
import Library.System.TerminalTable;
import Library.System.WorkScheduler;

void main() {
	i64 mono = Clock.monotonicNanos();
	i64 wall = Clock.realtimeNanos();
	Clock.sleepMillis(1);
	Clock.waitMillis(1);

	Mutex mu = Mutex();
	CondVar cv = CondVar();
	mu.withLock(() => { cv.wakeAll(); });
	BlockingQueue<i64> bq = BlockingQueue<i64>(4);
	bq.tryPush(7);
	bq.close();
	WorkScheduler ws = WorkScheduler(1, 2);
	try {
		ws.submit(WorkPriority.Visible, () => {});
	} finally {
		ws.close();
	}

	PowerState ps = PowerState.current();
	Env.set("BTRC_WIN_TEST", "1");
	bool hasVar = Env.getBool("BTRC_WIN_TEST", false);
	Env.unset("BTRC_WIN_TEST");
	string host = Env.hostName();
	i64 page = Env.pageSize();
	PlatformInfo plat = Env.platform();
	string cfg = ApplicationDirectories.configDir("btrc", TargetOs.Windows, {"APPDATA": "C:\\\\App"});

	File f = File.create("C:\\\\temp\\\\demo.txt");
	try {
		f.writeAll("hello".toBytes());
		f.sync();
		f.seek(0, SeekFrom.Start);
		f.truncate(5);
		FileInfo fi = f.fileInfo();
		Console.print(fi.size);
	} finally {
		f.close();
	}
	bool ex = File.exists("C:\\\\temp\\\\demo.txt");
	string linked = File.readLink("C:\\\\temp\\\\demo.txt");
	File.atomicWriteText("C:\\\\temp\\\\demo2.txt", "world", 0o600);
	File.rename("C:\\\\temp\\\\demo2.txt", "C:\\\\temp\\\\demo3.txt");
	File.remove("C:\\\\temp\\\\demo3.txt");

	Directory.createAll("C:\\\\temp\\\\sub\\\\leaf");
	Vector<DirEntry> entries = Directory.list("C:\\\\temp");
	string cwd = Directory.current();
	Directory.setCurrent(cwd);
	Directory.remove("C:\\\\temp\\\\sub\\\\leaf");

	MappedFile mf = MappedFile.openReadOnly("C:\\\\temp\\\\demo.txt");
	try {
		MemoryRange<u8> sl = mf.readSlice(0, 0);
		Console.print(sl.length);
	} finally {
		mf.close();
	}

	ProcessSnapshot snap = ProcessMetrics.sample();
	string exe = Process.executablePath();
	string? found = Process.findExecutable("cmd");
	ChildProcess ch = Process.spawn("cmd.exe", ["/c", "exit 0"]);
	try {
		ch.tryWait();
		ch.kill(Signal.SIGTERM);
		ch.wait();
	} finally {
		ch.close();
	}
	ProcessOutput out = Process.run("cmd.exe", ["/c", "echo hi"], {"A": "1"}, null, "in".toBytes(), 1000);

	bool tty = Terminal.isTty();
	Stdio.writeStdout(Terminal.style("ok", SgrStyle.Bold));
	u32 cpus = processorCount();
	PowerSnapshot pws = powerStatus();
	bool pwEq = pws == PowerSnapshot(pws.onAcPower, pws.batteryPercent);
	Console.print(f"{mono}:{wall}:{ps.isSupported}:{hasVar}:{host}:{page}:{plat.target == TargetOs.Windows}:{cfg}:{ex}:{linked}:{entries.length}:{snap.rssBytes}:{exe}:{found != null}:{out.isSuccess}:{tty}:{cpus}:{pwEq}");
}
""")
            with win32_sdk_env(td / "win_sdk") as win_sdk:
                r_sys = build.build(sys_copy, td / "store_sys", target="windows", jobs=2, check_only=True)
                self.assertEqual(r_sys.diagnostics, [], r_sys.diagnostics)
                r_app = build.build(app, td / "store_app", target="windows", jobs=2)
                self.assertEqual(r_app.diagnostics, [], r_app.diagnostics)
                self.assertTrue(r_app.outputs)

                joined_c = "\n".join(Path(p).read_text() for p in r_app.outputs if "Library.System" in p or "Interop.Windows" in p)
                for api in (
                    "QueryPerformanceCounter",
                    "QueryPerformanceFrequency",
                    "GetSystemTimePreciseAsFileTime",
                    "Sleep",
                    "InitializeSRWLock",
                    "AcquireSRWLockExclusive",
                    "ReleaseSRWLockExclusive",
                    "InitializeConditionVariable",
                    "SleepConditionVariableSRW",
                    "GetSystemPowerStatus",
                    "SystemStatusFlag",
                    "SetLastError",
                    "GetEnvironmentVariableW",
                    "SetEnvironmentVariableW",
                    "GetEnvironmentStringsW",
                    "FreeEnvironmentStringsW",
                    "GetComputerNameW",
                    "GetSystemInfo",
                    "GetModuleFileNameW",
                    "CreateProcessW",
                    "CreateNamedPipeW",
                    "PIPE_REJECT_REMOTE_CLIENTS",
                    "BCryptGenRandom",
                    "InitializeProcThreadAttributeList",
                    "UpdateProcThreadAttribute",
                    "DeleteProcThreadAttributeList",
                    "PROC_THREAD_ATTRIBUTE_HANDLE_LIST",
                    "CreateEventW",
                    "ResetEvent",
                    "WaitForMultipleObjects",
                    "CREATE_SUSPENDED",
                    "AssignProcessToJobObject",
                    "TerminateJobObject",
                    "JOB_OBJECT_LIMIT_BREAKAWAY_OK",
                    "ResumeThread",
                    "CreateToolhelp32Snapshot",
                    "WAIT_FAILED",
                    "GetOverlappedResult",
                    "CancelIoEx",
                    "FILE_FLAG_OVERLAPPED",
                    "FILE_READ_ATTRIBUTES",
                    "SYNCHRONIZE",
                    "STARTF_USESTDHANDLES",
                    "hStdInput",
                    "hStdOutput",
                    "hStdError",
                    "hProcess",
                    "hThread",
                    "WaitForSingleObject",
                    "GetExitCodeProcess",
                    "TerminateProcess",
                    "CreateFileMappingW",
                    "MapViewOfFile",
                    "UnmapViewOfFile",
                    "btrc__copy_bytes_at__",
                    "btrc__wstr_len_at__",
                    "sizeof(STARTUPINFOEXW)",
                    "sizeof(SECURITY_ATTRIBUTES)",
                    "sizeof(PROCESS_MEMORY_COUNTERS)",
                    "GetProcessMemoryInfo",
                    "GetProcessTimes",
                    "CreateFileW",
                    "SetFilePointerEx",
                    "FILE_FLAG_BACKUP_SEMANTICS",
                    "MoveFileExW",
                    "GetFileAttributesExW",
                    "FindFirstFileW",
                    "FindNextFileW",
                    "FindClose",
                    "GetConsoleMode",
                ):
                    self.assertIn(api, joined_c, f"Expected real Win32 API `{api}` in emitted C")
                for forbidden in ("SetStdHandle", "OpenProcess", "SetFilePointer(", "STILL_ACTIVE", "fmemopen", "__BTRC_TRACKED_ENV_KEYS"):
                    self.assertNotIn(forbidden, joined_c, f"Forbidden workaround `{forbidden}` still present in Windows C")

                if unw:
                    for c_file in r_app.outputs:
                        if "Library.System" in c_file or "Interop.Windows" in c_file or "WinSysApp" in c_file:
                            cp = subprocess.run(
                                [unw, "--target=x86_64-pc-windows-gnu", "-std=c11", "-pedantic-errors",
                                 "-isystem", str(win_sdk / "usr" / "include"), "-c", c_file,
                                 "-o", str(td / (Path(c_file).stem + ".win.o"))],
                                capture_output=True, text=True,
                            )
                            self.assertEqual(cp.returncode, 0, f"{c_file}:\n{cp.stderr}")

    def test_web_native_system_and_interop_wasm32_and_host_c11_oracle(self):
        unw = _unwrapped_clang()
        with tempfile.TemporaryDirectory(prefix="btrc-sys-web-") as raw:
            td = Path(raw)
            sys_copy = td / "SystemCopy"
            shutil.copytree(STDLIB / "System", sys_copy)
            app = td / "WebSysApp"
            app.mkdir()
            (app / "package.btrd").write_text(
                "package WebSysApp;\n"
                "dependency Library.Core;\n"
                "dependency Library.System;\n"
                "dependency Interop.Web;\n"
            )
            (app / "Main.btrc").write_text("""import Interop.Web.WebPlatform;
import Interop.Web.WebSystem;
import Library.System.AppDirs;
import Library.System.Clock;
import Library.System.Directory;
import Library.System.Env;
import Library.System.Error;
import Library.System.File;
import Library.System.MappedFile;
import Library.System.PlatformTable;
import Library.System.Power;
import Library.System.PowerTypes;
import Library.System.Process;
import Library.System.ProcessMetrics;
import Library.System.Sync;
import Library.System.Terminal;
import Library.System.TerminalTable;
import Library.System.WorkScheduler;

bool isUnsupported(Function<void()> action) {
	try {
		action();
	} catch (SystemError e) {
		return e.kind == SystemErrorKind.Unsupported;
	}
	return false;
}

void main() {
	i64 mono = Clock.monotonicNanos();
	i64 wall = Clock.realtimeNanos();
	Clock.waitMillis(1);
	bool sleepUnsupported = isUnsupported(() => { Clock.sleepMillis(1); });
	bool identityUnsupported = isUnsupported(() => { Process.pid(); }) && isUnsupported(() => { Process.parentPid(); })
		&& isUnsupported(() => { Process.uid(); }) && isUnsupported(() => { Process.effectiveUid(); });
	bool hostNameUnsupported = isUnsupported(() => { Env.hostName(); });
	bool cwdUnsupported = isUnsupported(() => { Directory.current(); });

	WorkScheduler ws = WorkScheduler(2, 2);
	bool singleThread = false;
	try {
		singleThread = ws.workerCount == 0;
		ws.submit(WorkPriority.Visible, () => {});
	} finally {
		ws.close();
	}

	Mutex mu = Mutex();
	CondVar cv = CondVar();
	bool waitUnsupported = false;
	mu.lock();
	try {
		cv.wait(mu);
	} catch (StateError e) {
		waitUnsupported = e.message().contains("unsupported");
	} finally {
		mu.unlock();
	}

	PowerState ps = PowerState.current();
	bool powerHonest = !ps.isSupported && ps.status == BatteryStatus.Unknown;
	bool powerStructEq = WebPowerState(false, 0) == WebPowerState(false, 0) && WebPowerState(false, 0) != WebPowerState(false, null);
	bool batteryOk = batteryPercent(0.0) == 0 && batteryPercent(0.505) == 51 && batteryPercent(1.0) == 100
		&& batteryPercent(Math.nan()) == null && batteryPercent(-0.5) == null && batteryPercent(1.5) == null;

	PlatformInfo plat = Env.platform();
	i64 page = Env.pageSize();
	string? ua = Env.get("USER_AGENT") || Env.get("LANG") || Env.get("HARDWARE_CONCURRENCY");
	bool envSetUnsupported = false;
	try {
		Env.set("BTRC_WEB_KEY", "ok");
	} catch (SystemError e) {
		envSetUnsupported = e.kind == SystemErrorKind.Unsupported;
	}
	bool envBadName = false;
	try {
		Env.set("BAD=KEY", "ok");
	} catch (InvalidArgumentError ignored) {
		envBadName = true;
	}
	Env.unset("BTRC_WEB_KEY");
	string cfg = ApplicationDirectories.configDir("btrc");

	bool fileUnsupported = !File.exists("demo.txt");
	try {
		File f = File.openRead("demo.txt");
		f.close();
		fileUnsupported = false;
	} catch (SystemError e) {
		fileUnsupported = fileUnsupported && e.kind == SystemErrorKind.Unsupported;
	}
	bool dirUnsupported = false;
	try {
		Directory.list("/");
	} catch (SystemError e) {
		dirUnsupported = e.kind == SystemErrorKind.Unsupported;
	}
	bool procUnsupported = false;
	try {
		Process.run("echo");
	} catch (SystemError e) {
		procUnsupported = e.kind == SystemErrorKind.Unsupported;
	}
	bool exeUnsupported = false;
	try {
		Process.executablePath();
	} catch (SystemError e) {
		exeUnsupported = e.kind == SystemErrorKind.Unsupported;
	}
	bool shellWordsOk = ShellWords.quote("a b") == "'a b'";

	bool mmapUnsupported = false;
	try {
		MappedFile mf = MappedFile.openReadOnly("demo.bin");
		mf.close();
	} catch (SystemError e) {
		mmapUnsupported = e.kind == SystemErrorKind.Unsupported;
	}

	ProcessSnapshot snap = ProcessMetrics.sample();
	bool usageUnknown = !snap.hasUsage && snap.toJSON().contains("\\"rss_bytes\\": null");
	bool ttyFalse = !Terminal.isTty();
	string styled = Terminal.style("web", SgrStyle.Bold);
	bool sec = isSecureOrigin("https://btr.dev");
	u32 cores = hardwareConcurrency();
	f64 pnow = performanceNowMillis();
	f64 dnow = dateNowMillis();
	Console.print(f"{mono >= 0}:{wall >= 0}:{singleThread}:{waitUnsupported}:{powerHonest}:{powerStructEq}:{plat.target == TargetOs.Web}:{page == 65536}:{hostNameUnsupported}:{ua == null}:{envSetUnsupported}:{envBadName}:{cfg == \"/config/btrc\"}:{fileUnsupported}:{dirUnsupported}:{procUnsupported}:{exeUnsupported}:{shellWordsOk}:{mmapUnsupported}:{snap.wallNanos >= 0}:{ttyFalse}:{styled.contains(\"web\")}:{sec}:{cores == 0}:{pnow >= 0.0 && dnow >= 0.0}:{sleepUnsupported}:{identityUnsupported}:{cwdUnsupported}:{batteryOk}:{usageUnknown}");
}
""")
            r_sys = build.build(sys_copy, td / "store_sys", target="web", jobs=2, check_only=True)
            self.assertEqual(r_sys.diagnostics, [], r_sys.diagnostics)
            r_app = build.build(app, td / "store_app", target="web", jobs=2)
            self.assertEqual(r_app.diagnostics, [], r_app.diagnostics)
            self.assertTrue(r_app.outputs)

            joined_c = "\n".join(Path(p).read_text() for p in r_app.outputs if "Interop.Web" in p or "Library.System" in p)
            for marker in (
                'import_module("Performance"), import_name("now")',
                'import_module("Performance"), import_name("timeOrigin")',
                'import_module("Date"), import_name("now")',
                'import_module("Navigator"), import_name("hardwareConcurrency")',
                'import_module("Navigator"), import_name("userAgent")',
                'import_module("Navigator"), import_name("language")',
                'import_module("BatteryManager"), import_name("charging")',
                'import_module("Storage"), import_name("getItem")',
            ):
                self.assertIn(marker, joined_c, f"Expected W3C WebIDL WASM import `{marker}` in emitted C")
            # What a page keeps in localStorage is not an environment variable.
            env_c = next(Path(p).read_text() for p in r_app.outputs if p.endswith("Library.System.HostEnvBackend.c"))
            self.assertNotIn("Interop__Web", env_c)

            if unw:
                lin_sdk = td / "wasm_sdk"
                _write_tree(lin_sdk, LINUX_SYSTEM_SDK_HEADERS)
                for c_file in r_app.outputs:
                    if "Library.System" in c_file or "Interop.Web" in c_file or "WebSysApp" in c_file:
                        cp = subprocess.run(
                            [unw, "--target=wasm32", "-std=c11", "-pedantic-errors",
                             "-isystem", str(lin_sdk / "usr" / "include"), "-c", c_file,
                             "-o", str(td / (Path(c_file).stem + ".wasm.o"))],
                            capture_output=True, text=True,
                        )
                        self.assertEqual(cp.returncode, 0, f"{c_file}:\n{cp.stderr}")

            cc = build.executable_on_path("cc")
            exe = td / "web_sys_oracle"
            comp = subprocess.run([cc, "-std=c11", "-pedantic-errors", *r_app.outputs, "-o", str(exe)],
                                  capture_output=True, text=True)
            self.assertEqual(comp.returncode, 0, comp.stderr)
            out = subprocess.check_output([str(exe)], text=True).strip()
            self.assertEqual(out, ":".join(["true"] * 30))

    def test_posix_five_targets_macos_ios_ipados_linux_android(self):
        unw = _unwrapped_clang()
        with tempfile.TemporaryDirectory(prefix="btrc-sys-posix-") as raw:
            td = Path(raw)
            sys_copy = td / "SystemCopy"
            shutil.copytree(STDLIB / "System", sys_copy)

            # 1. macOS, iOS, iPadOS (using host Apple SDK)
            for tgt in ("macos", "ios", "ipados"):
                with self.subTest(target=tgt):
                    res = build.build(sys_copy, td / f"store_{tgt}", target=tgt, jobs=2, check_only=True)
                    self.assertEqual(res.diagnostics, [], res.diagnostics)

            # 2. Linux and Android (with realistic Linux/Android POSIX SDK headers + strict C11 cross-compile)
            lin_sdk = td / "lin_sdk"
            _write_tree(lin_sdk, LINUX_SYSTEM_SDK_HEADERS)
            app = td / "PosixSysApp"
            app.mkdir()
            (app / "package.btrd").write_text(
                "package PosixSysApp;\n"
                "dependency Library.Core;\n"
                "dependency Library.System;\n"
            )
            (app / "Main.btrc").write_text(
                "import Library.System.{Clock, Directory, Env, File, MappedFile, Power, Process, ProcessMetrics, Sync, Terminal};\n"
                "void main() {\n"
                "\tConsole.print(f\"{Clock.monotonicNanos() >= 0}:{Env.pageSize() > 0}:{Process.pid() >= 0}:{Terminal.isTty() || !Terminal.isTty()}:{PowerState.current().isSupported || !PowerState.current().isSupported}:{ProcessMetrics.sample().wallNanos >= 0}\");\n"
                "}\n"
            )
            old_sdk = os.environ.get("SDKROOT")
            try:
                os.environ["SDKROOT"] = str(lin_sdk)
                for tgt, triple in (("linux", "x86_64-linux-gnu"), ("android", "aarch64-linux-android")):
                    with self.subTest(target=tgt):
                        r_sys = build.build(sys_copy, td / f"store_sys_{tgt}", target=tgt, jobs=2, check_only=True)
                        self.assertEqual(r_sys.diagnostics, [], r_sys.diagnostics)
                        r_app = build.build(app, td / f"store_app_{tgt}", target=tgt, jobs=2)
                        self.assertEqual(r_app.diagnostics, [], r_app.diagnostics)
                        if unw:
                            for c_file in r_app.outputs:
                                if "Library.System" in c_file or "PosixSysApp" in c_file:
                                    cp = subprocess.run(
                                        [unw, f"--target={triple}", "-std=c11", "-pedantic-errors",
                                         "-isystem", str(lin_sdk / "usr" / "include"), "-c", c_file,
                                         "-o", str(td / f"{Path(c_file).stem}.{tgt}.o")],
                                        capture_output=True, text=True,
                                    )
                                    self.assertEqual(cp.returncode, 0, f"{tgt} {c_file}:\n{cp.stderr}")
            finally:
                if old_sdk is None:
                    os.environ.pop("SDKROOT", None)
                else:
                    os.environ["SDKROOT"] = old_sdk


    def test_host_posix_mapped_file_direct_memory_view(self):
        """Verifies live host POSIX `MappedFile` direct memory reads with zero `fmemopen`/`snprintf`."""
        with tempfile.TemporaryDirectory(prefix="btrc-sys-mmap-") as raw:
            td = Path(raw)
            app = td / "MmapLiveApp"
            app.mkdir()
            (app / "package.btrd").write_text(
                "package MmapLiveApp;\ndependency Library.Core;\ndependency Library.System;\n"
            )
            (app / "Main.btrc").write_text("""import Library.System.{Directory, Error, File, MappedFile, Path};

void main() {
	string dir = Directory.makeTempDir("btrc_mmap_");
	try {
		string dataPath = Path.join(dir, "sample.bin");
		string emptyPath = Path.join(dir, "empty.bin");
		File.writeText(dataPath, "0123456789abcdef");
		File.writeText(emptyPath, "");

		MappedFile mf = MappedFile.openReadOnly(dataPath);
		bool lenOk = false;
		bool byteOk = false;
		bool sliceOk = false;
		bool copyOk = false;
		bool oobOk = false;
		bool negCountOk = false;
		try {
			lenOk = mf.length == 16 && !mf.isClosed;
			byteOk = mf.readByteAt(0) == '0' && mf.readByteAt(10) == 'a' && mf.readByteAt(15) == 'f';
			MemoryRange<u8> sl = mf.readSlice(4, 6);
			sliceOk = string.fromBytes(sl, sl.length) == "456789" && mf.readSlice(16, 0).length == 0;
			MemoryRange<u8> dst = MemoryRange.allocate<u8>(8);
			dst[0] = 'X';
			dst[7] = 'Y';
			mf.copyInto(10, dst, 1, 6);
			MemoryRange<u8> tail = MemoryRange.allocate<u8>(4);
			mf.copyInto(12, tail, 0, null);
			copyOk = string.fromBytes(dst, dst.length) == "XabcdefY" && string.fromBytes(tail, tail.length) == "cdef";
			try {
				mf.readByteAt(16);
			} catch (IndexError ignored) {
				oobOk = true;
			}
			try {
				mf.readSlice(0, -1);
			} catch (InvalidArgumentError ignored) {
				negCountOk = true;
			}
		} finally {
			mf.close();
		}

		MappedFile emptyMf = MappedFile.openReadOnly(emptyPath);
		bool emptyOk = false;
		try {
			emptyOk = emptyMf.length == 0 && emptyMf.readSlice(0, 0).length == 0;
		} finally {
			emptyMf.close();
		}

		bool dirErrOk = false;
		try {
			MappedFile bad = MappedFile.openReadOnly(dir);
			bad.close();
		} catch (SystemError e) {
			dirErrOk = e.kind == SystemErrorKind.IsDirectory;
		}

		Console.print(f"{lenOk}:{byteOk}:{sliceOk}:{copyOk}:{oobOk}:{negCountOk}:{emptyOk}:{dirErrOk}");
	} finally {
		Directory.removeAll(dir);
	}
}
""")
            res = build.build(app, td / "store", jobs=2)
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            mmap_files = [
                p for p in (app / "build").rglob("*.c")
                if "MappedFilePosix" in p.name or "RawPosixMmap" in p.name
            ]
            self.assertTrue(mmap_files, "Expected emitted POSIX MappedFile C files under app/build")
            mmap_c = "\n".join(p.read_text() for p in mmap_files)
            self.assertIn("btrc__copy_bytes_at__", mmap_c)
            self.assertNotIn("fmemopen", mmap_c)
            self.assertNotIn("snprintf", mmap_c)
            out = subprocess.check_output([res.executable], text=True, timeout=30).strip()
            self.assertEqual(out, ":".join(["true"] * 8))


if __name__ == "__main__":
    unittest.main()
