"""Checks that every manifest says which C functions wait, with `blocking = "<kind>"`.

A function waits when it can keep its thread until something outside the thread has happened. `@ui` and `@realtime` code
may not call one, so a function that waits and doesn't say so is a hole in both. This file is the one place that says
which functions wait, by these kinds:

    io          a path that is looked up, a file, a socket, a pipe, a terminal, a device, a driver that is loaded, or
                a service of the system that answers from one of them
    threadWait  another thread or process, a lock, an event, a time to sleep, or an answer of the user
    gpuWait     work of the GPU, or a picture that the display gives back
    spawn       a new process
    compute     a long calculation in the C code, such as compiling a shader

It counts what a function can do, whatever this library gives it: `poll` waits, also where the time is 0. A new function
is in WAITS or in DOES_NOT_WAIT, or the test fails. In the large frameworks only names that sound like waiting have to be.

To write the marks of WAITS into a manifest:
    nix develop -c python3 -B tests/test_waiting_functions.py stdlib/System/btrc.toml ...
From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest tests.test_waiting_functions
"""

import re
import sys
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# A name with a module in front, `RawUnixSock:bind`, waits only as that module uses it.
WAITS = {
    "io": """
        open openat read write pread pwrite fsync ftruncate stat lstat fstat fstatat statfs faccessat realpath chdir
        unlink unlinkat rename renameat linkat symlink readlink readlinkat mkdir rmdir chmod fchmod fchown getxattr fsetxattr
        opendir readdir fflush RawDescriptors:syscall ioctl
        accept connect recv recvfrom send sendto poll epoll_wait kevent getaddrinfo RawUnixSock:bind WSAPoll

        CreateFileW ReadFile WriteFile DeleteFileW CreateDirectoryW RemoveDirectoryW MoveFileExW CreateHardLinkW
        CreateSymbolicLinkW NtOpenFile FlushFileBuffers SetEndOfFile GetFileSizeEx GetFileAttributesW GetFileAttributesExW
        SetFileAttributesW SetFileTime GetFileInformationByHandle GetFileInformationByHandleEx SetFileInformationByHandle
        GetFinalPathNameByHandleW GetNamedSecurityInfoW SetFileSecurityW FindFirstFileW FindNextFileW SetCurrentDirectoryW
        GetDiskFreeSpaceExW DeviceIoControl GetOverlappedResult ReadConsoleW WriteConsoleW
        CertOpenSystemStoreW CertOpenStore CertEnumCertificatesInStore CertGetCertificateChain

        NSProcessInfo.hostName NSURL.fileURLWithPath: SecTrustEvaluateWithError SecTrustSettingsCopyCertificates
        SecTrustSettingsCopyTrustSettings SecTrustCopyAnchorCertificates
        WebStorage.localStorage WebStorage.sessionStorage Storage.length Storage.key Storage.getItem Storage.setItem
        Storage.removeItem Storage.clear

        IOHIDManagerOpen IOHIDDeviceSetReport IOHIDDeviceGetReport IOCreatePlugInInterfaceForService
        HidD_GetAttributes HidD_GetManufacturerString HidD_GetProductString HidD_GetSerialNumberString HidD_SetFeature
        HidD_GetFeature HidD_GetPreparsedData WinUsb_Initialize WinUsb_GetDescriptor WinUsb_ReadPipe WinUsb_WritePipe
        SetupDiGetClassDevsW

        AAudioStreamBuilder_openStream AAudioStream_requestStart AAudioStream_requestStop
        AudioComponentInstanceNew AudioUnitInitialize AudioOutputUnitStart AudioObjectGetPropertyDataSize
        AudioObjectGetPropertyData AudioObjectSetPropertyData AVAudioSession.setActive:error:
        AVAudioSession.setCategory:mode:options:error:
        snd_card_next snd_ctl_open snd_ctl_card_info snd_ctl_pcm_next_device snd_ctl_pcm_info snd_pcm_open snd_pcm_hw_params
        snd_pcm_prepare snd_pcm_start snd_pcm_wait snd_pcm_recover snd_pcm_writei snd_pcm_readi pw_context_connect
        CoCreateInstance IMMDeviceEnumerator_EnumAudioEndpoints IMMDeviceEnumerator_GetDefaultAudioEndpoint
        IMMDeviceEnumerator_GetDevice IMMDevice_Activate IMMDevice_OpenPropertyStore IAudioClient_IsFormatSupported
        IAudioClient_Initialize tryInitialize IAudioClient3_InitializeSharedAudioStream IAudioClient_Start IAudioClient_Stop
        IOUSBDeviceInterface182_USBDeviceOpen IOUSBDeviceInterface182_SetConfiguration
        IOUSBInterfaceInterface190_USBInterfaceOpen IOUSBInterfaceInterface190_ClearPipeStallBothEnds
        IOUSBInterfaceInterface190_ReadPipeTO IOUSBInterfaceInterface190_WritePipeTO

        MTLCreateSystemDefaultDevice MTLDevice.newLibraryWithURL:error: vkCreateInstance vkEnumeratePhysicalDevices
        vkCreateDevice cuInit cuCtxCreate D3D12CreateDevice CreateDXGIFactory2
    """,
    "threadWait": """
        nanosleep waitpid waitid sigtimedwait dispatch_semaphore_wait CFRunLoopRunInMode Sleep WaitForSingleObject
        WaitForMultipleObjects NSSavePanel.runModal
        AAudioStream_close AAudioStream_waitForStateChange AudioUnitUninitialize AudioComponentInstanceDispose AudioOutputUnitStop
        snd_pcm_drop snd_pcm_close pw_thread_loop_destroy pw_thread_loop_stop pw_thread_loop_lock
        IMMDeviceEnumerator_UnregisterEndpointNotificationCallback
    """,
    "gpuWait": """
        MTLCommandBuffer.waitUntilCompleted CAMetalLayer.nextDrawable vkWaitForFences vkDeviceWaitIdle
        vkAcquireNextImageKHR vkQueuePresentKHR vkDestroySwapchainKHR cuStreamSynchronize cuEventSynchronize cuCtxDestroy
        WaitForSingleObjectEx ID3D12Fence_SetEventOnCompletion IDXGISwapChain3_Present
    """,
    "spawn": "posix_spawn posix_spawnp CreateProcessW",
    "compute": """
        MTLDevice.newLibraryWithSource:options:error: MTLDevice.newComputePipelineStateWithFunction:options:reflection:error:
        MTLDevice.newRenderPipelineStateWithDescriptor:options:reflection:error: vkCreateGraphicsPipelines
        vkCreateComputePipelines cuModuleLoadData ID3D12Device_CreateGraphicsPipelineState
        ID3D12Device_CreateComputePipelineState
    """,
}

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
    NSApplication.sendEvent: NSSearchField.setSendsSearchStringImmediately: NSGraphicsContext.flushGraphics pw_stream_connect NSAutoreleasePool.drain
    IDXGISwapChain3_GetFrameLatencyWaitableObject
""".split()

KINDS = {name: kind for kind, names in WAITS.items() for name in names.split()}
KNOWN = {*DOES_NOT_WAIT.split(), *SOUNDS_ONLY, *NOT_HERE}


def manifests() -> list[Path]:
    return [path for path in sorted((ROOT / "stdlib").rglob("btrc.toml")) if "build" not in path.relative_to(ROOT).parts]


def functions(binding: dict) -> list[str]:
    """The functions among a binding's symbols. The others are constants."""
    constant = re.compile(r"[A-Z][A-Z0-9_]*|k[A-Z]\w+|[A-Z]+_[A-Z0-9_]+|(_SC|SYS)_\w+"
                          r"|(e|AudioCategory_|AVAudio\w+Option|AVAudio\w+Permission)[A-Z]\w+"
                          r"|(File|JobObject)\w+Info(rmation|Ex)?|GetFileExInfoStandard")
    return [name for name in binding.get("symbols", ()) if not constant.fullmatch(name)]


def kind_of(binding: dict, name: str) -> str | None:
    return KINDS.get(f"{binding['module'].rpartition('.')[2]}:{name}") or KINDS.get(name)


def bindings(path: Path) -> list[dict]:
    return tomllib.loads(path.read_text()).get("native", {}).get("bindings", [])


def marks(binding: dict) -> dict[str, str]:
    overrides = binding.get("overrides", {})
    return {name: said["blocking"] for name, said in overrides.items() if isinstance(said, dict) and "blocking" in said}


def write(path: Path) -> int:
    """Writes the marks that a manifest doesn't have, one line for each function, and returns how many."""
    parts = re.split(r"(?m)^(?=\[\[native\.bindings\]\]$)", path.read_text())
    found, count = bindings(path), 0
    for number, binding in enumerate(found, len(parts) - len(found)):
        end = re.search(r"(?m)^(#.*\n)*\[(?!\[native\.bindings\]\]|\[?native\.bindings\.)", parts[number])
        body, rest = (parts[number][:end.start()], parts[number][end.start():]) if end else (parts[number], "")
        lines = []
        for name in functions(binding):
            kind = kind_of(binding, name)
            if kind is None or name in marks(binding):
                continue
            count += 1
            key = name if re.fullmatch(r"\w+", name) else f'"{name}"'
            head, inline = f"[native.bindings.overrides.{key}]\n", re.compile(rf"(?m)^{re.escape(key)} = \{{ ")
            if head in body:
                body = body.replace(head, f'{head}blocking = "{kind}"\n')
            elif inline.search(body):
                body = inline.sub(lambda at, kind=kind: f'{at[0]}blocking = "{kind}", ', body, count=1)
            elif f"[native.bindings.overrides.{key}." in body:
                below = f"[native.bindings.overrides.{key}."
                body = body.replace(below, f'{head}blocking = "{kind}"\n{below}', 1)
            else:
                lines.append(f'{key}.blocking = "{kind}"\n')
        table = "[native.bindings.overrides]\n"
        if lines and table in body:
            body = body.replace(table, table + "".join(lines))
        elif lines:
            first = re.search(r"(?m)^(#.*\n)*\[\[?native\.bindings\.", body)
            at = first.start() if first else len(body)
            body = f"{body[:at].rstrip()}\n\n{table}{''.join(lines)}\n{body[at:]}"
        parts[number] = body + rest
    path.write_text("".join(parts))
    return count


class WaitingFunctions(unittest.TestCase):
    def test_a_function_that_waits_says_so(self):
        for path in manifests():
            for binding in bindings(path):
                want = {name: kind for name in functions(binding) if (kind := kind_of(binding, name))}
                with self.subTest(manifest=str(path.relative_to(ROOT)), module=binding["module"], os=binding.get("os")):
                    self.assertEqual({name: kind for name, kind in marks(binding).items() if name in functions(binding)}, want)

    def test_every_function_is_known(self):
        """A new function of the system is in one of the lists, and so is one of a framework that sounds like waiting."""
        for path in manifests():
            package = path.relative_to(ROOT / "stdlib").parts[0]
            for binding in bindings(path):
                unknown = [name for name in functions(binding) if kind_of(binding, name) is None and name not in KNOWN
                           and (SOUNDS_LIKE_WAITING.search(name) or package in SYSTEM and re.fullmatch(r"\w+", name)
                                and not re.match(r"CF|NS|Sec|IOPS|IOPM|dispatch_|objc_|class_", name))]
                with self.subTest(manifest=str(path.relative_to(ROOT)), module=binding["module"]):
                    self.assertEqual(unknown, [])

    def test_a_function_is_in_one_list(self):
        self.assertEqual(KNOWN & set(KINDS), set())


if __name__ == "__main__":
    if len(sys.argv) > 1 and all(name.endswith(".toml") for name in sys.argv[1:]):
        for name in sys.argv[1:]:
            print(f"{name}: {write(Path(name).resolve())} marks written")
    else:
        unittest.main()
