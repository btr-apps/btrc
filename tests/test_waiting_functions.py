"""Checks that every C function of the system that a package binds is known to wait, or known not to.

A function that waits says so in the convention of its system (`kind = "blocking"` in spec/conventions), or with
`blocking` in the package's manifest if it belongs to another library or is a method of a COM or IOKit interface.
`@ui` and `@realtime` code can't call it then, so a function that waits and doesn't say so is a hole in both. This file
lists those that don't wait. A new function that is in none of the lists fails here, until somebody has read what it
does. For the large frameworks that counts only for names that sound like waiting.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest tests.test_waiting_functions
"""

import re
import tomllib
import unittest
from functools import cache
from pathlib import Path

from btrc import conventions, loader

ROOT = Path(__file__).resolve().parents[1]

# What gives something back, asks the kernel for a number that it has, or works in the process's own memory.
DOES_NOT_WAIT = """
    close closedir lseek dup dup2 pipe pipe2 fcntl mmap munmap fdopendir getcwd isatty tcgetattr getpid getppid getuid geteuid getgid getsid setsid
    gethostname sysconf getenv setenv unsetenv environ clock_gettime clock_gettime_nsec_np mach_timebase_info kill eventfd
    epoll_create1 epoll_ctl kqueue prctl syscall uname android_get_device_api_level __system_property_get __android_log_write
    sigemptyset sigfillset sigaddset sigdelset sigismember sigpending pthread_sigmask sigaction sigignore sysctl memmove __errno _exit
    posix_spawn_file_actions_init posix_spawn_file_actions_destroy posix_spawn_file_actions_adddup2 posix_spawn_file_actions_addopen
    posix_spawn_file_actions_addclose posix_spawn_file_actions_addchdir_np posix_spawn_file_actions_addinherit_np
    posix_spawnattr_init posix_spawnattr_destroy posix_spawnattr_setflags posix_spawnattr_setsigdefault posix_spawnattr_setsigmask
    socket bind listen shutdown setsockopt getsockopt getsockname getpeername getpeereid freeaddrinfo gai_strerror ioctlsocket closesocket
    WSAStartup WSACleanup
    arc4random_buf BCryptGenRandom Crypto.getRandomValues
    proc_listallpids proc_pidinfo proc_pidfdinfo task_self_trap task_name_for_pid mach_port_deallocate task_info
    mach_host_self host_page_size host_processor_info host_statistics64 vm_deallocate
    proc_signal_with_audittoken dlopen dlsym _NSGetExecutablePath

    RtlGetVersion GetFullPathNameW GetSystemDirectoryW GetTempPathW GetCurrentDirectoryW GetModuleFileNameW GetFileType SetFilePointerEx
    ConvertStringSecurityDescriptorToSecurityDescriptorW GetSecurityDescriptorControl RtlNtStatusToDosError SetLastError GetLastError
    GetSystemPowerStatus GetSystemInfo GetComputerNameW GetEnvironmentVariableW SetEnvironmentVariableW GetEnvironmentStringsW
    GetCurrentProcess GetCurrentProcessId GetCurrentThreadId QueryPerformanceCounter QueryPerformanceFrequency
    CreateIoCompletionPort PostQueuedCompletionStatus
    CreateNamedPipeW CreateMutexW ReleaseMutex CredFree CreateEventW SetEvent ResetEvent CancelIoEx SetHandleInformation DuplicateHandle CloseHandle GetStdHandle
    InitializeProcThreadAttributeList UpdateProcThreadAttribute DeleteProcThreadAttributeList CreateJobObjectW
    SetInformationJobObject AssignProcessToJobObject IsProcessInJob TerminateJobObject TerminateProcess GetExitCodeProcess
    CreateToolhelp32Snapshot Process32FirstW Process32NextW OpenProcess OpenProcessToken GetTokenInformation GetProcessId
    GetProcessMemoryInfo GetProcessTimes GetSystemTimes GlobalMemoryStatusEx GetConsoleCP GetConsoleMode SetConsoleMode
    CreateFileMappingW MapViewOfFile
    CertCloseStore CertCreateCertificateContext CertAddEncodedCertificateToStore CertFreeCertificateContext CertFreeCertificateChain
    CertVerifyCertificateChainPolicy
    RoInitialize RoUninitialize RoGetActivationFactory TryCreatePackageDependency AddPackageDependency CoTaskMemAlloc
    CoInitializeEx CoUninitialize ILFree SetThreadExecutionState
    WindowsCreateString WindowsDuplicateString WindowsDeleteString WindowsGetStringLen WindowsGetStringRawBuffer
    IActivationFactory_ActivateInstance IInspectable_GetRuntimeClassName IInspectable_QueryInterface IWinRT_ChangeHandler_Invoke
    IWinRT_Object_QueryInterface WinRT_Iterable_QueryInterface WinRT_Iterator_QueryInterface WinRT_ObservableVector_QueryInterface
    WinRT_VectorChange_QueryInterface WinRT_VectorView_QueryInterface WinRT_Vector_QueryInterface

    qVersion _Znwm _Znam _ZdlPv _ZN7QString8fromUtf8E14QByteArrayView _ZN7QStringaSERKS_ _ZN6QEventC1ENS_4TypeE _ZN7QObjectC1EPS_
    _ZN7QObject11deleteLaterEv _ZN7QObject18installEventFilterEPS_ _ZN15QtSharedPointer20ExternalRefCountData9getAndRefEPK7QObject
    _ZN11QMetaObject7connectEPK7QObjectiS2_iiPi _ZN11QMetaObject10disconnectEPK7QObjectiS2_i _ZN11QMetaObject10ConnectionD1Ev
    _ZNK11QMetaObject13indexOfSignalEPKc _ZNK11QMetaObject9classNameEv _ZN16QCoreApplication4exitEi
    _ZN16QCoreApplication9postEventEP7QObjectP6QEventi QtSlot_metaObject_call QtSlot_ownEnd_call QtSlot_ownEvent_call
    QtSlot_ownCast_call _ZN11QAccessible24queryAccessibleInterfaceEP7QObject _ZN8QVariantC1E9QMetaTypePKv _ZN5QFont10setFeatureENS_3TagEj

    android/security/keystore/KeyGenParameterSpec$Builder.setBlockModes

    Performance.now Date.now Navigator.hardwareConcurrency Navigator.userAgent Navigator.language XMLHttpRequest.open
    Navigator.battery BatteryManager.charging BatteryManager.level BatteryManager.chargingTime BatteryManager.dischargingTime
"""

# These wait only in a case that this library doesn't have, or that nobody can help. Each says why.
NOT_HERE = {
    "getrandom": "waits only while the system starts",
    "NSApplication.nextEventMatchingMask:untilDate:inMode:dequeue:": "the event loop itself, which gives it a date that is over",
    "NSPasteboard.stringForType:": "asks the program that has the text, which has given it already unless it only promised it",
    "MsgWaitForMultipleObjectsEx": "the event loop itself, which sleeps there until there's something to do",
    "SendMessageW": "for a window of its own thread it's a call",
    "OpenClipboard": "fails at once while another program has the clipboard",
    "XMLHttpRequest.send": "waits only for a request that was opened to wait, and only `WaitingRequest.open` does that here, which is blocking",
}

# The packages of system functions, where each one has to be in a list, and the words that a waiting function of a framework has.
SYSTEM = ("Interop", "System", "Net", "Crypto")
SOUNDS_LIKE_WAITING = re.compile(r"wait|sync|modal|sleep|join|(?<!text)block|open|connect|accept|recv|send(?!Action)|flush|idle|acquire|"
                                 r"present|drain|poll|drawable$|compile(?!Options)|library(?!\.)|PipelineState(?=With)|Pipelines$|readPipe|writePipe", re.I)
SOUNDS_ONLY = """
    vkCreateDescriptorPool snd_pcm_nonblock pw_proxy_sync cuMemcpyAsync cuMemcpy3DAsync cuMemsetD8Async vkGetPhysicalDeviceSurfacePresentModesKHR
    MTLCommandBuffer.presentDrawable: MTLDrawable.present CAMetalLayer.setDisplaySyncEnabled: CAMetalLayer.setAllowsNextDrawableTimeout: CAMetalLayer.setPresentsWithTransaction:
    NSSavePanel.beginSheetModalForWindow:completionHandler: NSAlert.beginSheetModalForWindow:completionHandler: NSImage.addRepresentation:
    NSOpenPanel.openPanel NSOpenPanel.URLs NSOpenPanel.allowsMultipleSelection NSOpenPanel.canChooseDirectories
    NSOpenPanel.canChooseFiles NSOpenPanel.setAllowsMultipleSelection: NSOpenPanel.setCanChooseDirectories:
    NSOpenPanel.setCanChooseFiles: MTLLibrary.newFunctionWithName: MTLLibrary.newFunctionWithName:constantValues:error:
    NSNotificationCenter.addObserverForName:object:queue:usingBlock:
    NSApplication.sendEvent: NSSearchField.setSendsSearchStringImmediately: NSWindow.setAcceptsMouseMovedEvents: NSGraphicsContext.flushGraphics CGContextFlush pw_stream_connect NSAutoreleasePool.drain
    NSCursor.openHandCursor NSWindow.representedURL NSWindow.setRepresentedURL:
    IDXGISwapChain3_GetFrameLatencyWaitableObject HTMLDialogElement.open HTMLDialogElement.showModal HTMLInputElement.setAccept
    GdiFlush IFileOpenDialog_GetResults ShutdownBlockReasonCreate ShutdownBlockReasonDestroy
    UIApplication.openSessions UIApplication.setIdleTimerDisabled: UIDocumentPickerViewController.initForOpeningContentTypes:asCopy: UIGestureRecognizer.setDelaysTouchesEnded:
    UISceneWillConnectNotification UISceneDidDisconnectNotification UIView.setAccessibilityElementsBlock: UIView.setAccessibilityValueBlock:
    UIView.setAccessibilityViewIsModal:
    UIViewController.presentViewController:animated:completion: UIViewController.presentedViewController UIViewController.presentationController
    UIViewController.sheetPresentationController UIViewController.setModalPresentationStyle: UIPresentationController.setDelegate:
    UISheetPresentationController.setDetents: UISheetPresentationController.invalidateDetents
    UISheetPresentationController.setPrefersGrabberVisible: UISheetPresentationControllerDetent.customDetentWithIdentifier:resolver:
    adw_bottom_sheet_get_open adw_bottom_sheet_set_open g_application_get_dbus_connection g_signal_connect_closure g_signal_handler_disconnect
    gtk_file_dialog_open_finish gtk_file_dialog_open_multiple_finish gtk_window_present cairo_surface_flush adw_dialog_present
    android/os/Handler.sendEmptyMessage android/os/Handler.sendEmptyMessageDelayed android/view/View.sendAccessibilityEvent
    android/view/ViewGroup.setTouchscreenBlocksFocus android/graphics/Paint$Join.valueOf android/graphics/Paint.setStrokeJoin
    android/content/res/TypedArray.getDrawable android/widget/Switch.setThumbDrawable android/widget/Switch.setTrackDrawable
    android/widget/ProgressBar.setProgressDrawable android/widget/TextView.getTextCursorDrawable android/widget/ImageView.setImageDrawable
    android/media/midi/MidiSender.connect android/media/midi/MidiSender.disconnect
    Microsoft.UI.Xaml.Controls.ComboBox.IsDropDownOpen IWinRT_Microsoft_UI_Xaml_Controls_IComboBox_get_IsDropDownOpen
    IWinRT_Microsoft_UI_Xaml_Controls_IComboBox_put_IsDropDownOpen IWinRT_Inside_Microsoft_UI_Xaml_IUIElementOverrides_OnDisconnectVisualChildren
    Microsoft.UI.Xaml.Controls.ContentDialog.ShowAsync IWinRT_Microsoft_UI_Xaml_Controls_IContentDialog_ShowAsync
    Microsoft.UI.Xaml.Controls.TextBox.AcceptsReturn IWinRT_Microsoft_UI_Xaml_Controls_ITextBox_get_AcceptsReturn
    IWinRT_Microsoft_UI_Xaml_Controls_ITextBox_put_AcceptsReturn
    Microsoft.UI.Xaml.Controls.Primitives.FlyoutBase.IsOpen IWinRT_Microsoft_UI_Xaml_Controls_Primitives_IFlyoutBase_get_IsOpen
    Microsoft.UI.Xaml.Controls.Primitives.FlyoutBase.Opening() IWinRT_Microsoft_UI_Xaml_Controls_Primitives_IFlyoutBase_add_Opening
    IWinRT_Microsoft_UI_Xaml_Controls_Primitives_IFlyoutBase_remove_Opening
    Microsoft.UI.Xaml.Input.InputScopeName Microsoft.UI.Xaml.Input.InputScopeName.NameValue
    IWinRT_Microsoft_UI_Xaml_Input_IInputScopeName_get_NameValue IWinRT_Microsoft_UI_Xaml_Input_IInputScopeName_put_NameValue
    Windows.Foundation.Collections.IVector<Microsoft.UI.Xaml.Input.InputScopeName>
    IWinRT_Windows_Foundation_Collections_IVectorView_Microsoft_UI_Xaml_Input_InputScopeName_GetAt
    IWinRT_Windows_Foundation_Collections_IVectorView_Microsoft_UI_Xaml_Input_InputScopeName_IndexOf
    IWinRT_Windows_Foundation_Collections_IVectorView_Microsoft_UI_Xaml_Input_InputScopeName_get_Size
    IWinRT_Windows_Foundation_Collections_IVector_Microsoft_UI_Xaml_Input_InputScopeName_Append
    IWinRT_Windows_Foundation_Collections_IVector_Microsoft_UI_Xaml_Input_InputScopeName_Clear
    IWinRT_Windows_Foundation_Collections_IVector_Microsoft_UI_Xaml_Input_InputScopeName_GetAt
    IWinRT_Windows_Foundation_Collections_IVector_Microsoft_UI_Xaml_Input_InputScopeName_GetView
    IWinRT_Windows_Foundation_Collections_IVector_Microsoft_UI_Xaml_Input_InputScopeName_IndexOf
    IWinRT_Windows_Foundation_Collections_IVector_Microsoft_UI_Xaml_Input_InputScopeName_InsertAt
    IWinRT_Windows_Foundation_Collections_IVector_Microsoft_UI_Xaml_Input_InputScopeName_RemoveAt
    IWinRT_Windows_Foundation_Collections_IVector_Microsoft_UI_Xaml_Input_InputScopeName_RemoveAtEnd
    IWinRT_Windows_Foundation_Collections_IVector_Microsoft_UI_Xaml_Input_InputScopeName_SetAt
    IWinRT_Windows_Foundation_Collections_IVector_Microsoft_UI_Xaml_Input_InputScopeName_get_Size
    QDialog.open QtSlot_QDialog_open_call QEvent.setAccepted QtSlot_QEvent_setAccepted_call QLibraryInfo.path
    QFileDialog.setAcceptMode _ZN11QFileDialog13setAcceptModeENS_10AcceptModeE _ZN12QLibraryInfo4pathENS_11LibraryPathE
    _ZN4QPenC2ERK6QBrushdN2Qt8PenStyleENS3_11PenCapStyleENS3_12PenJoinStyleE
    AudioWorkletNode.connect AudioWorkletNode.disconnect MediaStreamAudioSourceNode.connect MediaStreamAudioSourceNode.disconnect
    MIDIPort.open MIDIPort.send IWinRT_Windows_Media_ISystemMediaTransportControls_put_IsStopEnabled
""".split()

KNOWN = {*DOES_NOT_WAIT.split(), *SOUNDS_ONLY, *NOT_HERE, "QPen.QPen(QBrush, qreal, Qt::PenStyle, Qt::PenCapStyle, Qt::PenJoinStyle)"}


def manifests() -> list[Path]:
    return [path for path in sorted((ROOT / "stdlib").rglob("btrc.toml")) if "build" not in path.relative_to(ROOT).parts]


def functions(binding: dict):
    """Each function's name in the header and the overrides for its name in the manifest."""
    types = {"addrinfo", "sockaddr_in", "timespec", "epoll_event", "posix_spawn_file_actions_t", "posix_spawnattr_t", "QtWords2",
             "QtWords3", "QtWords4"}
    constant = re.compile(r"[A-Z][A-Z0-9_]*|k[A-Z]\w+|[A-Z]+_[A-Z0-9_]+|(_SC|SYS)_\w+"
                          r"|(e|AudioCategory_|AVAudio\w+(Option|Permission|Reason))[A-Z]\w+"
                          r"|(File|JobObject)\w+Info(rmation|Ex)?|GetFileExInfoStandard|Token(User|Owner)")
    for name in binding.get("symbols", ()):
        override = binding.get("overrides", {}).get(name, {})
        symbol = override.get("of", name)
        if symbol not in types and not constant.fullmatch(symbol):
            yield symbol, override


def bindings(path: Path) -> list[dict]:
    return tomllib.loads(path.read_text()).get("native", {}).get("bindings", [])


@cache
def spec() -> tuple[dict, conventions.Surface]:
    language = loader.load(ROOT / "spec")
    return conventions.load_conventions(language), conventions.load_surface(language)


def waiting(convention: conventions.Convention, kinds: str) -> dict[str, str]:
    """The functions that the convention marks, each with the kind of its work. A name goes with each of the rule's `endings` too."""
    words = lambda rule, key: [word.strip() for word in rule.get(key, "").split(",") if word.strip()]
    found = {}
    for rule in reversed(convention.rules_of("blocking")):
        if rule.get("to") not in kinds.split(","):
            raise AssertionError(f"rule '{rule['_id']}' needs one of these as `to`: {kinds}")
        found |= {name + end: rule["to"] for name in words(rule, "symbols") for end in ("", *words(rule, "endings"))}
    return found


def each_function():
    """Each bound function, what its convention says and what the manifest says."""
    known, surface = spec()
    own = dict(each.strip().split(":") for each in surface.part("host", "conventions").split(","))
    kinds = surface.part("host", "blockingKinds")
    marks = {name: waiting(convention, kinds) for name, convention in known.items()}
    for path in manifests():
        package = path.relative_to(ROOT / "stdlib").parts[0]
        for binding in bindings(path):
            for system in binding["os"]:
                waits = marks[binding.get("conventions", own[system])]
                where = f"{binding['module']} on {system}"
                for name, override in functions(binding):
                    yield package, where, name, waits.get(name), override


class WaitingFunctions(unittest.TestCase):
    def test_every_function_is_known(self):
        """A function of the system waits or is in one of the lists, and so is one of a framework that sounds like it."""
        unknown = {(name, where) for package, where, name, kind, override in each_function()
                   if not override.get("blocking", kind) and name not in KNOWN
                   and (SOUNDS_LIKE_WAITING.search(name) or package in SYSTEM and re.fullmatch(r"\w+", name)
                        and not re.match(r"CF|NS|Sec|IOPS|IOPM|dispatch_|objc_|class_", name))}
        self.assertEqual(sorted(unknown), [])

    def test_a_function_that_waits_is_in_no_list(self):
        """Only a function that one manifest marks can be in a list: it waits as that package uses it."""
        both = {(name, where) for _, where, name, kind, override in each_function()
                if kind and name in KNOWN and "blocking" not in override}
        self.assertEqual(sorted(both), [])

    def test_a_manifest_repeats_no_convention(self):
        same = {(name, where) for _, where, name, kind, override in each_function()
                if kind and override.get("blocking") == kind}
        self.assertEqual(sorted(same), [])


if __name__ == "__main__":
    unittest.main()
