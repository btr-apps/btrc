"""Checks that every C function of the system that a package binds is known to wait, or known not to.

A function that waits says so in the convention of its system (`kind = "blocking"` in spec/conventions), or with
`blocking` in the package's manifest if it belongs to another library or is a method of a COM or IOKit interface. `@ui` and `@realtime` code can't call it then, so
a function that waits and doesn't say so is a hole in both. This file lists those that don't wait. A new function that
is in none of the lists fails here, until somebody has read what it does. For the large frameworks that counts only for
names that sound like waiting.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest tests.test_waiting_functions
"""

import re
import tomllib
import unittest
from functools import cache
from pathlib import Path

from btrc import bind_waits, conventions, loader

ROOT = Path(__file__).resolve().parents[1]

# What gives something back, asks the kernel for a number that it has, or works in the process's own memory.
DOES_NOT_WAIT = """
    close closedir lseek dup dup2 pipe pipe2 fcntl mmap munmap fdopendir getcwd isatty getpid getppid getuid geteuid getgid getsid
    gethostname sysconf getenv setenv unsetenv environ clock_gettime clock_gettime_nsec_np mach_timebase_info kill eventfd
    epoll_create1 epoll_ctl kqueue prctl syscall android_get_device_api_level __android_log_write
    sigemptyset sigaddset sigismember sigpending pthread_sigmask
    posix_spawn_file_actions_init posix_spawn_file_actions_destroy posix_spawn_file_actions_adddup2 posix_spawn_file_actions_addopen
    posix_spawn_file_actions_addclose posix_spawn_file_actions_addchdir_np posix_spawn_file_actions_addinherit_np
    posix_spawnattr_init posix_spawnattr_destroy posix_spawnattr_setflags
    socket bind listen shutdown setsockopt getsockopt getsockname getpeername freeaddrinfo gai_strerror ioctlsocket
    WSAStartup WSACleanup
    arc4random_buf BCryptGenRandom WebCrypto.getRandomValues
    proc_listallpids proc_pidinfo proc_pidfdinfo task_self_trap mach_port_deallocate task_info _NSGetExecutablePath

    GetFullPathNameW GetSystemDirectoryW GetTempPathW GetCurrentDirectoryW GetModuleFileNameW GetFileType SetFilePointerEx
    ConvertStringSecurityDescriptorToSecurityDescriptorW GetSecurityDescriptorControl RtlNtStatusToDosError SetLastError GetLastError
    GetSystemPowerStatus GetSystemInfo GetComputerNameW GetEnvironmentVariableW SetEnvironmentVariableW GetEnvironmentStringsW
    GetCurrentProcess GetCurrentProcessId GetCurrentThreadId QueryPerformanceCounter QueryPerformanceFrequency
    CreateNamedPipeW CreateEventW SetEvent ResetEvent CancelIoEx SetHandleInformation DuplicateHandle CloseHandle GetStdHandle
    InitializeProcThreadAttributeList UpdateProcThreadAttribute DeleteProcThreadAttributeList CreateJobObjectW
    SetInformationJobObject TerminateJobObject TerminateProcess GetExitCodeProcess CreateToolhelp32Snapshot Process32FirstW
    Process32NextW GetProcessMemoryInfo GetProcessTimes GetConsoleCP GetConsoleMode SetConsoleMode CreateFileMappingW MapViewOfFile
    CertCloseStore CertCreateCertificateContext CertAddEncodedCertificateToStore

    Performance.now Performance.timeOrigin Date.now Navigator.hardwareConcurrency Navigator.userAgent Navigator.language
    Navigator.battery BatteryManager.charging BatteryManager.level BatteryManager.chargingTime BatteryManager.dischargingTime
"""

# These wait only in a case that this library doesn't have, or that nobody can help. Each says why.
NOT_HERE = {
    "getrandom": "waits only while the system starts",
    "NSApplication.nextEventMatchingMask:untilDate:inMode:dequeue:": "the event loop itself, which gives it a date that is over",
    "NSPasteboard.stringForType:": "asks the program that has the text, which has given it already unless it only promised it",
}

# The packages of system functions, where each one has to be in a list, and the words that a waiting function of a framework has.
SYSTEM = ("Interop", "System", "Net", "Crypto")
SOUNDS_LIKE_WAITING = re.compile(r"wait|sync|modal|sleep|join|block|open|connect|accept|recv|send(?!Action)|flush|idle|acquire|"
                                 r"present|drain|poll|drawable$|compile(?!Options)|library(?!\.)|PipelineState(?=With)|Pipelines$|readPipe|writePipe", re.I)
SOUNDS_ONLY = """
    vkCreateDescriptorPool snd_pcm_nonblock pw_proxy_sync cuMemcpyAsync vkGetPhysicalDeviceSurfacePresentModesKHR
    MTLCommandBuffer.presentDrawable: CAMetalLayer.setDisplaySyncEnabled: CAMetalLayer.setAllowsNextDrawableTimeout:
    NSOpenPanel.openPanel NSOpenPanel.URLs NSOpenPanel.allowsMultipleSelection NSOpenPanel.canChooseDirectories
    NSOpenPanel.canChooseFiles NSOpenPanel.setAllowsMultipleSelection: NSOpenPanel.setCanChooseDirectories:
    NSOpenPanel.setCanChooseFiles: MTLLibrary.newFunctionWithName: MTLLibrary.newFunctionWithName:constantValues:error:
    NSApplication.sendEvent: NSSearchField.setSendsSearchStringImmediately: NSGraphicsContext.flushGraphics CGContextFlush pw_stream_connect NSAutoreleasePool.drain
    IDXGISwapChain3_GetFrameLatencyWaitableObject
""".split()

KNOWN = {*DOES_NOT_WAIT.split(), *SOUNDS_ONLY, *NOT_HERE}


def manifests() -> list[Path]:
    return [path for path in sorted((ROOT / "stdlib").rglob("btrc.toml")) if "build" not in path.relative_to(ROOT).parts]


def functions(binding: dict) -> list[str]:
    """The functions among a binding's symbols. The others are constants."""
    constant = re.compile(r"[A-Z][A-Z0-9_]*|k[A-Z]\w+|[A-Z]+_[A-Z0-9_]+|(_SC|SYS)_\w+"
                          r"|(e|AudioCategory_|AVAudio\w+Option|AVAudio\w+Permission)[A-Z]\w+"
                          r"|(File|JobObject)\w+Info(rmation|Ex)?|GetFileExInfoStandard")
    return [name for name in binding.get("symbols", ()) if not constant.fullmatch(name)]


def bindings(path: Path) -> list[dict]:
    return tomllib.loads(path.read_text()).get("native", {}).get("bindings", [])


@cache
def spec() -> tuple[dict, conventions.Surface]:
    language = loader.load(ROOT / "spec")
    return conventions.load_conventions(language), conventions.load_surface(language)


def waits(binding: dict, system: str) -> dict[str, str]:
    """The functions of a binding that wait on `system`, each with its kind."""
    known, surface = spec()
    own = dict(each.strip().split(":") for each in surface.part("host", "conventions").split(","))
    marks = bind_waits.waiting(known[binding.get("conventions", own[system])], surface.part("host", "blockingKinds"))
    said = {name: each["blocking"] for name, each in binding.get("overrides", {}).items()
            if isinstance(each, dict) and "blocking" in each}
    return {name: kind for name in functions(binding) if (kind := said.get(name, marks.get(name, "")))}


def each_binding():
    """Every binding of the stdlib on every system that it's for, with where it is."""
    for path in manifests():
        for binding in bindings(path):
            for system in binding["os"]:
                yield path.relative_to(ROOT / "stdlib").parts[0], f"{binding['module']} on {system}", binding, waits(binding, system)


class WaitingFunctions(unittest.TestCase):
    def test_every_function_is_known(self):
        """A function of the system waits or is in one of the lists, and so is one of a framework that sounds like it."""
        unknown = {(name, where) for package, where, binding, waiting in each_binding() for name in functions(binding)
                   if name not in waiting and name not in KNOWN
                   and (SOUNDS_LIKE_WAITING.search(name) or package in SYSTEM and re.fullmatch(r"\w+", name)
                        and not re.match(r"CF|NS|Sec|IOPS|IOPM|dispatch_|objc_|class_", name))}
        self.assertEqual(sorted(unknown), [])

    def test_a_function_that_waits_is_in_no_list(self):
        """Only a function that one manifest marks can be in a list: it waits as that package uses it."""
        both = {(name, where) for _, where, binding, waiting in each_binding() for name in waiting.keys() & KNOWN
                if "blocking" not in binding.get("overrides", {}).get(name, {})}
        self.assertEqual(sorted(both), [])

    def test_a_manifest_repeats_no_convention(self):
        same = {(name, where) for _, where, binding, _ in each_binding()
                for name, kind in waits({**binding, "overrides": {}}, where.rpartition(" ")[2]).items()
                if binding.get("overrides", {}).get(name, {}).get("blocking") == kind}
        self.assertEqual(sorted(same), [])


if __name__ == "__main__":
    unittest.main()
