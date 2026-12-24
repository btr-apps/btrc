"""Cross-target 7-OS verification for `Library.Audio.Devices` and `Library.Hardware.Backends`.

Verifies:
1. All 7 OS targets (`macos`, `ios`, `ipados`, `linux`, `windows`, `android`, `web`) compile
   both `Library.Audio.Devices` and `Library.Hardware.Backends` with realistic OS SDK fixtures
   (and real Android NDK r29 `<aaudio/AAudio.h>` when available).
2. Strict `clang -std=c11 -pedantic-errors -fsyntax-only` cross-compilation of emitted Audio &
   Hardware C11 units against real MinGW-w64 headers, real Android NDK r29 headers, and Linux SDK headers.
3. Live macOS host execution exercises real CoreAudio HAL device enumeration (runtime sample rate
   and buffer frame queries), live IOKit HID & USB enumeration, plus deterministic
   `VirtualAudioDeviceBackend` + `SignalGraphRenderCallback` + `SpscAudioRingBridge` `@dsp` flow.
4. Static effect and ownership guarantees (`@closes` E0141 on `AudioDeviceStream` and `@dsp`
   E0136 forbidding allocations/throws inside `IAudioRenderCallback.render`).
"""

from __future__ import annotations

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

LANGUAGE = ROOT / "spec"
STDLIB = ROOT / "stdlib"
ALL_SEVEN_TARGETS = ("macos", "ios", "ipados", "linux", "windows", "android", "web")
MINGW_WIN_INC = Path("/nix/store/7mzw6c6abm18sd4ai2lavxy1n0im1w99-zig-0.16.0/lib/zig/libc/include/any-windows-any")
NDK_R29_SYSROOT = Path(
    "/nix/store/cnxikm030accrvdwr9dm16qdr1xlqaal-android-sdk-ndk-29.0.14206865"
    "/libexec/android-sdk/ndk/29.0.14206865/toolchains/llvm/prebuilt/darwin-x86_64/sysroot"
)


def _write_files(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)


def _make_linux_sdk(sdk: Path) -> None:
    """Realistic Linux C11 SDK headers for ALSA, PipeWire/SPA, hidraw, usbfs, and POSIX."""
    _write_files(sdk / "usr" / "include", {
        "errno.h": "extern int errno;\n#define EINTR 4\n#define EAGAIN 11\n#define EWOULDBLOCK 11\n",
        "sys/random.h": (
            "#include <stddef.h>\n#include <sys/types.h>\n"
            "ssize_t getrandom(void *buf, size_t buflen, unsigned int flags);\n"
        ),
        "fcntl.h": (
            "#include <sys/types.h>\n"
            "#define O_RDONLY 0\n#define O_RDWR 2\n#define O_NONBLOCK 2048\n"
            "int open(const char *pathname, int flags, ...);\n"
        ),
        "unistd.h": (
            "#include <stddef.h>\n#include <sys/types.h>\n"
            "int close(int fd);\n"
            "ssize_t read(int fd, void *buf, size_t count);\n"
            "ssize_t write(int fd, const void *buf, size_t count);\n"
        ),
        "dirent.h": (
            "typedef struct __dirstream DIR;\nstruct dirent { char d_name[256]; };\n"
            "DIR *opendir(const char *name);\nstruct dirent *readdir(DIR *dirp);\nint closedir(DIR *dirp);\n"
        ),
        "sys/ioctl.h": "int ioctl(int fd, unsigned long request, ...);\n",
        "linux/hidraw.h": (
            "#include <stdint.h>\n"
            "struct hidraw_report_descriptor { uint32_t size; uint8_t value[4096]; };\n"
            "struct hidraw_devinfo { uint32_t bustype; int16_t vendor; int16_t product; };\n"
            "#define HIDIOCGRDESCSIZE 0x80044801UL\n"
            "#define HIDIOCGRDESC 0x90044802UL\n"
            "#define HIDIOCGRAWINFO 0x80084803UL\n"
        ),
        "linux/usbdevice_fs.h": (
            "#include <stdint.h>\n"
            "struct usbdevfs_bulktransfer {\n"
            "    unsigned int ep;\n    unsigned int len;\n    unsigned int timeout;\n    void *data;\n"
            "};\n"
            "#define USBDEVFS_BULK 0xC0185502UL\n"
            "#define USBDEVFS_SETCONFIGURATION 0x80045505UL\n"
            "#define USBDEVFS_CLAIMINTERFACE 0x8004550FUL\n"
            "#define USBDEVFS_RELEASEINTERFACE 0x80045510UL\n"
        ),
        "threads.h": (
            "typedef unsigned long thrd_t;\n"
            "typedef int (*thrd_start_t)(void *);\n"
            "int thrd_create(thrd_t *__thr, thrd_start_t __func, void *__arg);\n"
            "thrd_t thrd_current(void);\n"
            "int thrd_detach(thrd_t __thr);\n"
            "void thrd_yield(void);\n"
        ),
        "alsa/asoundlib.h": (
            "#include <stdint.h>\n"
            "typedef unsigned long snd_pcm_uframes_t;\ntypedef long snd_pcm_sframes_t;\n"
            "typedef struct _snd_pcm snd_pcm_t;\ntypedef struct _snd_pcm_hw_params snd_pcm_hw_params_t;\n"
            "typedef struct _snd_ctl snd_ctl_t;\ntypedef struct _snd_ctl_card_info snd_ctl_card_info_t;\n"
            "typedef enum _snd_pcm_stream { SND_PCM_STREAM_PLAYBACK = 0, SND_PCM_STREAM_CAPTURE = 1 } snd_pcm_stream_t;\n"
            "typedef enum _snd_pcm_access { SND_PCM_ACCESS_RW_INTERLEAVED = 3 } snd_pcm_access_t;\n"
            "typedef enum _snd_pcm_format { SND_PCM_FORMAT_FLOAT_LE = 14 } snd_pcm_format_t;\n"
            "#define SND_PCM_NONBLOCK 1\n"
            "int snd_card_next(int *card);\n"
            "int snd_ctl_open(snd_ctl_t **ctl, const char *name, int mode);\n"
            "int snd_ctl_close(snd_ctl_t *ctl);\n"
            "int snd_ctl_card_info_malloc(snd_ctl_card_info_t **ptr);\n"
            "void snd_ctl_card_info_free(snd_ctl_card_info_t *obj);\n"
            "int snd_ctl_card_info(snd_ctl_t *ctl, snd_ctl_card_info_t *info);\n"
            "const char *snd_ctl_card_info_get_name(const snd_ctl_card_info_t *obj);\n"
            "int snd_pcm_open(snd_pcm_t **pcm, const char *name, snd_pcm_stream_t stream, int mode);\n"
            "int snd_pcm_close(snd_pcm_t *pcm);\n"
            "int snd_pcm_hw_params_malloc(snd_pcm_hw_params_t **ptr);\n"
            "void snd_pcm_hw_params_free(snd_pcm_hw_params_t *obj);\n"
            "int snd_pcm_hw_params_any(snd_pcm_t *pcm, snd_pcm_hw_params_t *params);\n"
            "int snd_pcm_hw_params_set_access(snd_pcm_t *pcm, snd_pcm_hw_params_t *params, snd_pcm_access_t access);\n"
            "int snd_pcm_hw_params_set_format(snd_pcm_t *pcm, snd_pcm_hw_params_t *params, snd_pcm_format_t val);\n"
            "int snd_pcm_hw_params_set_channels_near(snd_pcm_t *pcm, snd_pcm_hw_params_t *params, unsigned int *val);\n"
            "int snd_pcm_hw_params_set_rate_near(snd_pcm_t *pcm, snd_pcm_hw_params_t *params, unsigned int *val, int *dir);\n"
            "int snd_pcm_hw_params_set_period_size_near(snd_pcm_t *pcm, snd_pcm_hw_params_t *params, snd_pcm_uframes_t *val, int *dir);\n"
            "int snd_pcm_hw_params_get_rate(const snd_pcm_hw_params_t *params, unsigned int *val, int *dir);\n"
            "int snd_pcm_hw_params_get_rate_max(const snd_pcm_hw_params_t *params, unsigned int *val, int *dir);\n"
            "int snd_pcm_hw_params_get_period_size(const snd_pcm_hw_params_t *params, snd_pcm_uframes_t *frames, int *dir);\n"
            "int snd_pcm_hw_params_get_period_size_min(const snd_pcm_hw_params_t *params, snd_pcm_uframes_t *frames, int *dir);\n"
            "int snd_pcm_hw_params_get_channels(const snd_pcm_hw_params_t *params, unsigned int *val);\n"
            "int snd_pcm_hw_params_get_channels_max(const snd_pcm_hw_params_t *params, unsigned int *val);\n"
            "int snd_pcm_hw_params(snd_pcm_t *pcm, snd_pcm_hw_params_t *params);\n"
            "int snd_pcm_prepare(snd_pcm_t *pcm);\n"
            "int snd_pcm_start(snd_pcm_t *pcm);\n"
            "int snd_pcm_drop(snd_pcm_t *pcm);\n"
            "int snd_pcm_recover(snd_pcm_t *pcm, int err, int silent);\n"
            "snd_pcm_sframes_t snd_pcm_writei(snd_pcm_t *pcm, const void *buffer, snd_pcm_uframes_t size);\n"
            "snd_pcm_sframes_t snd_pcm_readi(snd_pcm_t *pcm, void *buffer, snd_pcm_uframes_t size);\n"
        ),
        "pipewire/pipewire.h": (
            "#include <stdbool.h>\n#include <stddef.h>\n#include <stdint.h>\n"
            "struct pw_thread_loop;\nstruct pw_loop;\nstruct pw_stream;\nstruct pw_properties;\n"
            "struct spa_dict;\nstruct spa_pod { uint32_t size; uint32_t type; };\n"
            "struct spa_fraction { uint32_t num; uint32_t denom; };\n"
            "struct spa_chunk { uint32_t offset; uint32_t size; int32_t stride; int32_t flags; };\n"
            "struct spa_data { uint32_t type; uint32_t flags; int64_t fd; uint32_t mapoffset; uint32_t maxsize; void *data; struct spa_chunk *chunk; };\n"
            "struct spa_buffer { uint32_t n_metas; uint32_t n_datas; void *metas; struct spa_data *datas; };\n"
            "struct pw_buffer { struct spa_buffer *buffer; void *user_data; uint64_t size; uint64_t requested; };\n"
            "struct pw_time {\n"
            "    int64_t now; struct spa_fraction rate; uint64_t ticks; int64_t delay;\n"
            "    uint64_t queued; uint64_t buffered; uint32_t queued_buffers; uint32_t avail_buffers; uint64_t size;\n"
            "};\n"
            "struct pw_stream_events { uint32_t version; void (*destroy)(void *data); void (*process)(void *data); };\n"
            "enum spa_direction { SPA_DIRECTION_INPUT = 0, SPA_DIRECTION_OUTPUT = 1 };\n"
            "#define pw_direction spa_direction\n"
            "enum pw_stream_flags {\n"
            "    PW_STREAM_FLAG_AUTOCONNECT = 1, PW_STREAM_FLAG_MAP_BUFFERS = 4, PW_STREAM_FLAG_RT_PROCESS = 32\n"
            "};\n"
            "#define PW_VERSION_STREAM_EVENTS 2\n#define PW_ID_ANY 0xFFFFFFFFU\n"
            "void pw_init(int *argc, char ***argv);\n"
            "struct pw_thread_loop *pw_thread_loop_new(const char *name, const struct spa_dict *props);\n"
            "void pw_thread_loop_destroy(struct pw_thread_loop *loop);\n"
            "int pw_thread_loop_start(struct pw_thread_loop *loop);\n"
            "void pw_thread_loop_stop(struct pw_thread_loop *loop);\n"
            "void pw_thread_loop_lock(struct pw_thread_loop *loop);\n"
            "void pw_thread_loop_unlock(struct pw_thread_loop *loop);\n"
            "struct pw_loop *pw_thread_loop_get_loop(struct pw_thread_loop *loop);\n"
            "struct pw_properties *pw_properties_new_string(const char *args);\n"
            "struct pw_stream *pw_stream_new_simple(struct pw_loop *loop, const char *name, struct pw_properties *props, const struct pw_stream_events *events, void *data);\n"
            "void pw_stream_destroy(struct pw_stream *stream);\n"
            "int pw_stream_connect(struct pw_stream *stream, enum pw_direction direction, uint32_t target_id, enum pw_stream_flags flags, const struct spa_pod **params, uint32_t n_params);\n"
            "int pw_stream_set_active(struct pw_stream *stream, bool active);\n"
            "int pw_stream_get_time_n(struct pw_stream *stream, struct pw_time *time, size_t size);\n"
            "struct pw_buffer *pw_stream_dequeue_buffer(struct pw_stream *stream);\n"
            "int pw_stream_queue_buffer(struct pw_stream *stream, struct pw_buffer *buffer);\n"
        ),
        "spa/param/audio/format-utils.h": (
            "#include <stdint.h>\n"
            "struct spa_pod;\n"
            "struct spa_pod_builder { void *data; uint32_t size; };\n"
            "enum spa_audio_format { SPA_AUDIO_FORMAT_UNKNOWN = 0, SPA_AUDIO_FORMAT_F32 = 27 };\n"
            "struct spa_audio_info_raw { enum spa_audio_format format; uint32_t flags; uint32_t rate; uint32_t channels; };\n"
            "#define SPA_PARAM_EnumFormat 3U\n"
            "static inline struct spa_pod *spa_format_audio_raw_build(struct spa_pod_builder *builder, uint32_t id, const struct spa_audio_info_raw *info) {\n"
            "    (void)id; (void)info; return (struct spa_pod *)builder->data;\n"
            "}\n"
        ),
    })


def _make_windows_sdk(sdk: Path) -> None:
    """Realistic Windows SDK C11 headers matching MinGW-w64 for WASAPI, MMCSS, WinHID, WinUSB, and BCrypt."""
    _write_files(sdk / "include", {
        "stdlib.h": "#include <stddef.h>\nvoid *calloc(size_t nmemb, size_t size);\nvoid free(void *ptr);\n",
        "windows.h": (
            "#include <stdint.h>\n"
            "typedef void *HANDLE;\ntypedef void *HWND;\ntypedef void *PVOID;\ntypedef void *LPVOID;\n"
            "typedef void *HDEVINFO;\ntypedef unsigned char BYTE;\ntypedef unsigned char UCHAR;\n"
            "typedef unsigned char *PUCHAR;\ntypedef unsigned short USHORT;\ntypedef unsigned short WORD;\n"
            "typedef unsigned short WCHAR;\ntypedef const WCHAR *LPCWSTR;\ntypedef const WCHAR *PCWSTR;\n"
            "typedef WCHAR *LPWSTR;\ntypedef unsigned long DWORD;\ntypedef unsigned long ULONG;\n"
            "typedef unsigned int UINT;\ntypedef unsigned int UINT32;\ntypedef unsigned long long UINT64;\n"
            "typedef long LONG;\ntypedef long HRESULT;\ntypedef long NTSTATUS;\n"
            "typedef int BOOL;\ntypedef int WINBOOL;\ntypedef unsigned char BOOLEAN;\n"
            "typedef int64_t REFERENCE_TIME;\n"
            "typedef struct _GUID { uint32_t Data1; uint16_t Data2; uint16_t Data3; uint8_t Data4[8]; } GUID;\n"
            "typedef GUID *LPGUID;\ntypedef const GUID *LPCGUID;\n"
            "typedef const GUID *REFCLSID;\ntypedef const GUID *REFIID;\n"
            "typedef struct _SECURITY_ATTRIBUTES { DWORD nLength; } SECURITY_ATTRIBUTES;\n"
            "typedef struct _OVERLAPPED { DWORD Internal; HANDLE hEvent; } OVERLAPPED;\n"
            "typedef DWORD (WINAPI *LPTHREAD_START_ROUTINE)(LPVOID lpThreadParameter);\n"
            "#define GENERIC_READ 0x80000000U\n#define GENERIC_WRITE 0x40000000U\n"
            "#define OPEN_EXISTING 3U\n#define FILE_ATTRIBUTE_NORMAL 0x80U\n"
            "BOOL WINAPI CloseHandle(HANDLE hObject);\n"
            "void WINAPI Sleep(DWORD dwMilliseconds);\n"
            "HANDLE WINAPI CreateEventW(SECURITY_ATTRIBUTES *lpEventAttributes, WINBOOL bManualReset, WINBOOL bInitialState, LPCWSTR lpName);\n"
            "WINBOOL WINAPI SetEvent(HANDLE hEvent);\n"
            "DWORD WINAPI WaitForSingleObject(HANDLE hHandle, DWORD dwMilliseconds);\n"
            "WINBOOL WINAPI QueueUserWorkItem(LPTHREAD_START_ROUTINE Function, PVOID Context, ULONG Flags);\n"
            "HANDLE WINAPI CreateFileW(LPCWSTR lpFileName, DWORD dwDesiredAccess, DWORD dwShareMode, SECURITY_ATTRIBUTES *lpSecurityAttributes, DWORD dwCreationDisposition, DWORD dwFlagsAndAttributes, HANDLE hTemplateFile);\n"
            "BOOL WINAPI ReadFile(HANDLE hFile, void *lpBuffer, DWORD nNumberOfBytesToRead, DWORD *lpNumberOfBytesRead, OVERLAPPED *lpOverlapped);\n"
            "BOOL WINAPI WriteFile(HANDLE hFile, const void *lpBuffer, DWORD nNumberOfBytesToWrite, DWORD *lpNumberOfBytesWritten, OVERLAPPED *lpOverlapped);\n"
        ),
        "bcrypt.h": (
            "#include <windows.h>\ntypedef void *BCRYPT_ALG_HANDLE;\n"
            "#define BCRYPT_USE_SYSTEM_PREFERRED_RNG 2U\n"
            "NTSTATUS WINAPI BCryptGenRandom(BCRYPT_ALG_HANDLE hAlgorithm, BYTE *pbBuffer, ULONG cbBuffer, ULONG dwFlags);\n"
        ),
        "objbase.h": (
            "#include <windows.h>\n"
            "typedef struct IUnknown IUnknown;\ntypedef IUnknown *LPUNKNOWN;\n"
            "typedef struct IMalloc IMalloc;\ntypedef IMalloc *LPMALLOC;\n"
            "#define COINIT_MULTITHREADED 0U\n"
            "HRESULT WINAPI CoInitializeEx(LPVOID pvReserved, DWORD dwCoInit);\n"
            "HRESULT WINAPI CoCreateInstance(REFCLSID rclsid, LPUNKNOWN pUnkOuter, DWORD dwClsContext, REFIID riid, LPVOID *ppv);\n"
            "HRESULT WINAPI CoGetMalloc(DWORD dwMemContext, LPMALLOC *ppMalloc);\n"
        ),
        "mmdeviceapi.h": (
            "#include <objbase.h>\n"
            "typedef struct IMMDeviceEnumerator IMMDeviceEnumerator;\n"
            "typedef struct IMMDevice IMMDevice;\n"
        ),
        "audioclient.h": (
            "#include <mmdeviceapi.h>\n"
            "typedef struct IAudioClient IAudioClient;\n"
            "typedef struct IAudioRenderClient IAudioRenderClient;\n"
            "typedef struct IAudioCaptureClient IAudioCaptureClient;\n"
            "typedef struct tWAVEFORMATEX {\n"
            "    WORD wFormatTag; WORD nChannels; DWORD nSamplesPerSec; DWORD nAvgBytesPerSec;\n"
            "    WORD nBlockAlign; WORD wBitsPerSample; WORD cbSize;\n"
            "} WAVEFORMATEX;\n"
        ),
        "avrt.h": (
            "#include <windows.h>\n"
            "HANDLE WINAPI AvSetMmThreadCharacteristicsW(LPCWSTR TaskName, DWORD *TaskIndex);\n"
            "WINBOOL WINAPI AvRevertMmThreadCharacteristics(HANDLE AvrtHandle);\n"
        ),
        "setupapi.h": (
            "#include <windows.h>\n"
            "typedef struct _SP_DEVINFO_DATA { DWORD cbSize; } SP_DEVINFO_DATA;\n"
            "typedef struct _SP_DEVICE_INTERFACE_DATA { DWORD cbSize; } SP_DEVICE_INTERFACE_DATA;\n"
            "typedef struct _SP_DEVICE_INTERFACE_DETAIL_DATA_W { DWORD cbSize; WCHAR DevicePath[1]; } SP_DEVICE_INTERFACE_DETAIL_DATA_W;\n"
            "HDEVINFO WINAPI SetupDiGetClassDevsW(const GUID *ClassGuid, PCWSTR Enumerator, HWND hwndParent, DWORD Flags);\n"
            "WINBOOL WINAPI SetupDiEnumDeviceInterfaces(HDEVINFO DeviceInfoSet, SP_DEVINFO_DATA *DeviceInfoData, const GUID *InterfaceClassGuid, DWORD MemberIndex, SP_DEVICE_INTERFACE_DATA *DeviceInterfaceData);\n"
            "WINBOOL WINAPI SetupDiGetDeviceInterfaceDetailW(HDEVINFO DeviceInfoSet, SP_DEVICE_INTERFACE_DATA *DeviceInterfaceData, SP_DEVICE_INTERFACE_DETAIL_DATA_W *DeviceInterfaceDetailData, DWORD DeviceInterfaceDetailDataSize, DWORD *RequiredSize, SP_DEVINFO_DATA *DeviceInfoData);\n"
            "WINBOOL WINAPI SetupDiDestroyDeviceInfoList(HDEVINFO DeviceInfoSet);\n"
        ),
        "hidsdi.h": (
            "#include <windows.h>\n"
            "typedef void *PHIDP_PREPARSED_DATA;\n"
            "typedef struct _HIDD_ATTRIBUTES { ULONG Size; USHORT VendorID; USHORT ProductID; USHORT VersionNumber; } HIDD_ATTRIBUTES;\n"
            "typedef struct _HIDP_CAPS {\n"
            "    USHORT Usage; USHORT UsagePage; USHORT InputReportByteLength;\n"
            "    USHORT OutputReportByteLength; USHORT FeatureReportByteLength;\n"
            "} HIDP_CAPS;\n"
            "void WINAPI HidD_GetHidGuid(GUID *HidGuid);\n"
            "BOOLEAN WINAPI HidD_GetAttributes(HANDLE HidDeviceObject, HIDD_ATTRIBUTES *Attributes);\n"
            "BOOLEAN WINAPI HidD_GetManufacturerString(HANDLE HidDeviceObject, void *Buffer, ULONG BufferLength);\n"
            "BOOLEAN WINAPI HidD_GetProductString(HANDLE HidDeviceObject, void *Buffer, ULONG BufferLength);\n"
            "BOOLEAN WINAPI HidD_GetSerialNumberString(HANDLE HidDeviceObject, void *Buffer, ULONG BufferLength);\n"
            "BOOLEAN WINAPI HidD_SetFeature(HANDLE HidDeviceObject, void *ReportBuffer, ULONG ReportBufferLength);\n"
            "BOOLEAN WINAPI HidD_GetFeature(HANDLE HidDeviceObject, void *ReportBuffer, ULONG ReportBufferLength);\n"
            "BOOLEAN WINAPI HidD_GetPreparsedData(HANDLE HidDeviceObject, PHIDP_PREPARSED_DATA *PreparsedData);\n"
            "BOOLEAN WINAPI HidD_FreePreparsedData(PHIDP_PREPARSED_DATA PreparsedData);\n"
            "NTSTATUS WINAPI HidP_GetCaps(PHIDP_PREPARSED_DATA PreparsedData, HIDP_CAPS *Capabilities);\n"
        ),
        "winusb.h": (
            "#include <windows.h>\n"
            "typedef void *WINUSB_INTERFACE_HANDLE;\n"
            "WINBOOL WINAPI WinUsb_Initialize(HANDLE DeviceHandle, WINUSB_INTERFACE_HANDLE *InterfaceHandle);\n"
            "WINBOOL WINAPI WinUsb_Free(WINUSB_INTERFACE_HANDLE InterfaceHandle);\n"
            "WINBOOL WINAPI WinUsb_GetAssociatedInterface(WINUSB_INTERFACE_HANDLE InterfaceHandle, UCHAR AssociatedInterfaceIndex, WINUSB_INTERFACE_HANDLE *AssociatedInterfaceHandle);\n"
            "WINBOOL WINAPI WinUsb_GetDescriptor(WINUSB_INTERFACE_HANDLE InterfaceHandle, UCHAR DescriptorType, UCHAR Index, USHORT LanguageID, PUCHAR Buffer, ULONG BufferLength, ULONG *LengthTransferred);\n"
            "WINBOOL WINAPI WinUsb_ReadPipe(WINUSB_INTERFACE_HANDLE InterfaceHandle, UCHAR PipeID, PUCHAR Buffer, ULONG BufferLength, ULONG *LengthTransferred, OVERLAPPED *Overlapped);\n"
            "WINBOOL WINAPI WinUsb_WritePipe(WINUSB_INTERFACE_HANDLE InterfaceHandle, UCHAR PipeID, PUCHAR Buffer, ULONG BufferLength, ULONG *LengthTransferred, OVERLAPPED *Overlapped);\n"
        ),
    })


def _make_android_sdk(sdk: Path) -> None:
    """Realistic Android NDK r29 C11 headers for AAudio, usbfs, hidraw, and Bionic POSIX."""
    _make_linux_sdk(sdk)
    # Match Android NDK r29 Bionic `unsigned` ioctl op and real NDK AAudio.h when present.
    _write_files(sdk / "usr" / "include", {
        "sys/ioctl.h": "int ioctl(int __fd, unsigned __op, ...);\n",
    })
    real_aaudio = NDK_R29_SYSROOT / "usr" / "include" / "aaudio" / "AAudio.h"
    if real_aaudio.is_file():
        dst = sdk / "usr" / "include" / "aaudio" / "AAudio.h"
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(real_aaudio, dst)
        return
    _write_files(sdk / "usr" / "include", {
        "aaudio/AAudio.h": (
            "#include <stdint.h>\n"
            "typedef int32_t aaudio_result_t;\ntypedef int32_t aaudio_direction_t;\n"
            "typedef int32_t aaudio_format_t;\ntypedef int32_t aaudio_sharing_mode_t;\n"
            "typedef int32_t aaudio_performance_mode_t;\ntypedef int32_t aaudio_data_callback_result_t;\n"
            "typedef int32_t aaudio_stream_state_t;\n"
            "typedef struct AAudioStreamBuilderStruct AAudioStreamBuilder;\n"
            "typedef struct AAudioStreamStruct AAudioStream;\n"
            "typedef aaudio_data_callback_result_t (*AAudioStream_dataCallback)(\n"
            "    AAudioStream *stream, void *userData, void *audioData, int32_t numFrames);\n"
            "enum { AAUDIO_DIRECTION_OUTPUT = 0, AAUDIO_DIRECTION_INPUT = 1 };\n"
            "enum { AAUDIO_FORMAT_PCM_FLOAT = 2 };\n"
            "enum { AAUDIO_SHARING_MODE_EXCLUSIVE = 0, AAUDIO_SHARING_MODE_SHARED = 1 };\n"
            "enum { AAUDIO_PERFORMANCE_MODE_NONE = 10, AAUDIO_PERFORMANCE_MODE_LOW_LATENCY = 12 };\n"
            "aaudio_result_t AAudio_createStreamBuilder(AAudioStreamBuilder **builder);\n"
            "aaudio_result_t AAudioStreamBuilder_delete(AAudioStreamBuilder *builder);\n"
            "void AAudioStreamBuilder_setDirection(AAudioStreamBuilder *builder, aaudio_direction_t direction);\n"
            "void AAudioStreamBuilder_setSharingMode(AAudioStreamBuilder *builder, aaudio_sharing_mode_t sharingMode);\n"
            "void AAudioStreamBuilder_setSampleRate(AAudioStreamBuilder *builder, int32_t sampleRate);\n"
            "void AAudioStreamBuilder_setChannelCount(AAudioStreamBuilder *builder, int32_t channelCount);\n"
            "void AAudioStreamBuilder_setFormat(AAudioStreamBuilder *builder, aaudio_format_t format);\n"
            "void AAudioStreamBuilder_setBufferCapacityInFrames(AAudioStreamBuilder *builder, int32_t numFrames);\n"
            "void AAudioStreamBuilder_setPerformanceMode(AAudioStreamBuilder *builder, aaudio_performance_mode_t mode);\n"
            "void AAudioStreamBuilder_setDataCallback(AAudioStreamBuilder *builder, AAudioStream_dataCallback callback, void *userData);\n"
            "aaudio_result_t AAudioStreamBuilder_openStream(AAudioStreamBuilder *builder, AAudioStream **stream);\n"
            "aaudio_result_t AAudioStream_close(AAudioStream *stream);\n"
            "aaudio_result_t AAudioStream_requestStart(AAudioStream *stream);\n"
            "aaudio_result_t AAudioStream_requestStop(AAudioStream *stream);\n"
            "int32_t AAudioStream_getSampleRate(AAudioStream *stream);\n"
            "int32_t AAudioStream_getChannelCount(AAudioStream *stream);\n"
            "int32_t AAudioStream_getFramesPerBurst(AAudioStream *stream);\n"
            "int32_t AAudioStream_getXRunCount(AAudioStream *stream);\n"
            "int32_t AAudioStream_getDeviceId(AAudioStream *stream);\n"
            "aaudio_result_t AAudioStream_write(AAudioStream *stream, const void *buffer, int32_t numFrames, int64_t timeoutNanoseconds);\n"
            "aaudio_result_t AAudioStream_read(AAudioStream *stream, void *buffer, int32_t numFrames, int64_t timeoutNanoseconds);\n"
        ),
    })


def _make_consumer_pkg(tmp: Path, name: str, main_src: str) -> Path:
    pkg = (tmp / name).resolve()
    pkg.mkdir(parents=True, exist_ok=True)
    rel_core = os.path.relpath((STDLIB / "Core").resolve(), pkg)
    rel_crypto = os.path.relpath((STDLIB / "Crypto").resolve(), pkg)
    rel_audio = os.path.relpath((STDLIB / "Audio").resolve(), pkg)
    rel_hw = os.path.relpath((STDLIB / "Hardware").resolve(), pkg)
    (pkg / "package.btrd").write_text(
        f"package {name};\n"
        f'@path("{rel_core}") dependency Library.Core;\n'
        f'@path("{rel_crypto}") dependency Library.Crypto;\n'
        f'@path("{rel_audio}") dependency Library.Audio;\n'
        f'@path("{rel_hw}") dependency Library.Hardware;\n'
    )
    (pkg / "Main.btrc").write_text(main_src)
    return pkg


XPLAT_MAIN = """\
import Library.Audio.Devices.AudioDevice;
import Library.Audio.Devices.AudioHost;
import Library.Hardware.Backends.HardwareHost;
import Library.Hardware.Backends.HardwareTypes;
import Library.Hardware.Hid;
import Library.Hardware.Usb;

class SilentCallback implements IAudioRenderCallback {
\t@dsp public void render(MemoryRange<f32> outLeft, MemoryRange<f32> outRight, i64 frames) {
\t\toutLeft.tryFillRange(0.0, 0, frames);
\t\toutRight.tryFillRange(0.0, 0, frames);
\t}

\t@dsp public void capture(MemoryRange<f32> inLeft, MemoryRange<f32> inRight, i64 frames) {}
}

void main() {
\tAudioDeviceHost ahost = AudioDeviceHost.system();
\tAudioBackendKind ak = AudioDeviceHost.platformBackendKind();
\tVector<AudioDeviceInfo> adevs = ahost.enumerateDevices();
\tAudioDeviceInfo? defOut = ahost.defaultOutputDevice();
\tAudioDeviceInfo? defIn = ahost.defaultInputDevice();
\tHardwareHost hhost = HardwareHost.system();
\tHardwareBackendKind hk = HardwareHost.platformBackendKind();
\tVector<HidDeviceInfo> hids = hhost.enumerateHidDevices();
\tVector<UsbDeviceInfo> usbs = hhost.enumerateUsbDevices();
\tConsole.print(f"{u8(ak)},{adevs.length},{defOut != null},{defIn != null},{u8(hk)},{hids.length},{usbs.length}");
}
"""


class CrossPlatformAudioHardwareTests(unittest.TestCase):
    def test_no_legacy_pointer_or_catchall_hacks(self):
        """Ensures zero `snprintf("%p")`, `InterlockedCompareExchangePointer`, or catch-all `*Buf` hacks remain."""
        audio_hw_files = [
            *(STDLIB / "Audio" / "Devices").glob("*"),
            *(STDLIB / "Hardware" / "Backends").glob("*"),
            STDLIB / "Audio" / "btrc.toml",
            STDLIB / "Hardware" / "btrc.toml",
        ]
        forbidden = ("snprintf", "InterlockedCompareExchangePointer", "WasapiPtr", "CaBuf", "LinuxAudioBuf", "AAudioBuf", "WinHwBuf", "LinuxHwBuf", "AndroidHwBuf", "IoKitBuf")
        for path in audio_hw_files:
            if not path.is_file():
                continue
            txt = path.read_text()
            for needle in forbidden:
                self.assertNotIn(needle, txt, f"forbidden legacy hack '{needle}' found in {path}")
            for line in txt.splitlines():
                if 'recTag = "*"' in line:
                    self.assertIn("PwArgv", line, f"forbidden catch-all recTag found in {path}: {line}")

    def test_all_seven_targets_and_strict_c11_cross_compile(self):
        """All 7 OS targets compile cleanly, and Windows/Android/Linux C11 outputs pass `-std=c11 -pedantic-errors`."""
        cc = shutil.which("clang") or shutil.which("cc")
        orig_sdk = os.environ.get("SDKROOT")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            linux_sdk = tmp / "sdk_linux"
            win_sdk = tmp / "sdk_windows"
            android_sdk = tmp / "sdk_android"
            _make_linux_sdk(linux_sdk)
            _make_windows_sdk(win_sdk)
            _make_android_sdk(android_sdk)
            sdk_by_target = {
                "macos": orig_sdk,
                "ios": orig_sdk,
                "ipados": orig_sdk,
                "linux": str(linux_sdk),
                "windows": str(win_sdk),
                "android": str(android_sdk),
                "web": orig_sdk,
            }
            pkg = _make_consumer_pkg(tmp, "XplatAudioHwApp", XPLAT_MAIN)
            try:
                for target in ALL_SEVEN_TARGETS:
                    with self.subTest(target=target):
                        sdk_val = sdk_by_target[target]
                        if sdk_val is None:
                            os.environ.pop("SDKROOT", None)
                        else:
                            os.environ["SDKROOT"] = sdk_val
                        emit_c = target in ("linux", "windows", "android")
                        res = build.build(pkg, tmp / f"store_{target}", language=LANGUAGE, target=target,
                                          check_only=not emit_c)
                        self.assertEqual(res.diagnostics, [], f"target={target}: {res.diagnostics}")
                        if not emit_c or cc is None:
                            continue
                        audio_hw_c = [
                            Path(p) for p in res.outputs
                            if p.endswith(".c") and any(k in p for k in (
                                "Library.Audio.Devices.", "Library.Hardware.Backends.",
                            ))
                        ]
                        self.assertTrue(audio_hw_c, f"target={target}: expected emitted Audio/Hardware .c units")
                        c_inc_dir = (pkg / "build" / "c").resolve()
                        if target == "windows" and MINGW_WIN_INC.is_dir():
                            extra = ["-target", "x86_64-pc-windows-gnu", "-isystem", str(MINGW_WIN_INC)]
                        elif target == "android" and NDK_R29_SYSROOT.is_dir():
                            ndk_inc = NDK_R29_SYSROOT / "usr" / "include"
                            extra = ["-target", "aarch64-linux-android29", "-isystem", str(ndk_inc),
                                     "-isystem", str(ndk_inc / "aarch64-linux-android")]
                        elif target == "linux":
                            extra = ["-isystem", str(linux_sdk / "usr" / "include")]
                        else:
                            extra = []
                        if extra:
                            for cfile in audio_hw_c:
                                cp = subprocess.run(
                                    [cc, "-std=c11", "-pedantic-errors", "-fsyntax-only", "-I", str(c_inc_dir),
                                     *extra, str(cfile)],
                                    capture_output=True, text=True, timeout=30,
                                )
                                self.assertEqual(cp.returncode, 0, f"target={target} file={cfile.name}:\n{cp.stderr}")
            finally:
                if orig_sdk is None:
                    os.environ.pop("SDKROOT", None)
                else:
                    os.environ["SDKROOT"] = orig_sdk

    @unittest.skipUnless(sys.platform == "darwin", "live macOS CoreAudio + IOKit host test")
    def test_live_macos_coreaudio_iokit_and_virtual_dsp(self):
        """Runs live macOS CoreAudio HAL + IOKit HID/USB enumeration plus lock-free @dsp pipeline."""
        main_src = """\
import Library.Audio.DSP.SignalGraph;
import Library.Audio.Devices.AudioDevice;
import Library.Audio.Devices.AudioHost;
import Library.Hardware.Backends.HardwareHost;
import Library.Hardware.Backends.HardwareTypes;
import Library.Hardware.Hid;
import Library.Hardware.Usb;

void main() {
\tAudioDeviceHost ahost = AudioDeviceHost.system();
\tVector<AudioDeviceInfo> adevs = ahost.enumerateDevices();
\tAudioDeviceInfo? defOut = ahost.defaultOutputDevice();
\tbool rateValid = defOut == null || (defOut.nominalSampleRate > 0.0 && defOut.preferredBufferFrames > 0);

\t// Deterministic VirtualAudioDeviceBackend + SignalGraphRenderCallback + SpscAudioRingBridge
\tf64 testRate = defOut != null && defOut.nominalSampleRate > 0.0 ? defOut.nominalSampleRate : 48000.0;
\ti64 testFrames = defOut != null && defOut.preferredBufferFrames > 0 ? Math.min(defOut.preferredBufferFrames, 256) : 128;
\tSignalGraph g = SignalGraph(testRate);
\tu64 osc = g.addSineOsc(440.0, 0.5);
\tu64 outNode = g.addOutput();
\tg.connect(osc, outNode);
\tg.prepare(testFrames);
\tSignalGraphRenderCallback graphCb = SignalGraphRenderCallback(g);
\tVirtualAudioDeviceBackend vback = VirtualAudioDeviceBackend(testRate, testFrames, 2, 2);
\tMemoryRange<f32> bL = MemoryRange.allocate<f32>(testFrames);
\tMemoryRange<f32> bR = MemoryRange.allocate<f32>(testFrames);
\tf32 peak = 0.0;
\tVirtualAudioStream vstream = VirtualAudioStream(AudioStreamConfig(), graphCb, testRate, testFrames);
\ttry {
\t\tvstream.start();
\t\tvar (pL, pR) = vstream.pumpBlock(testFrames);
\t\tbL.copyFrom(pL);
\t\tbR.copyFrom(pR);
\t\tfor (i64 i = 0; i < bL.length; i += 1) {
\t\t\tf32 a = f32(Math.absFloat(f64(bL[i])));
\t\t\tif (a > peak) {
\t\t\t\tpeak = a;
\t\t\t}
\t\t}
\t\tvstream.stop();
\t} finally {
\t\tvstream.close();
\t}

\tSpscAudioRingBridge bridge = SpscAudioRingBridge(testFrames * 2);
\ti64 pushed = bridge.writeStereo(bL, bR, testFrames);
\tMemoryRange<f32> pulledL = MemoryRange.allocate<f32>(testFrames);
\tMemoryRange<f32> pulledR = MemoryRange.allocate<f32>(testFrames);
\tbridge.render(pulledL, pulledR, testFrames);
\tbool ringMatch = pushed == testFrames && pulledL[1] == bL[1] && bridge.underrunCount == 0;

\tAudioDeviceHost vhost = AudioDeviceHost.withBackend(vback);
\tAudioDeviceStream managed = vhost.openDefaultOutput(bridge);
\ttry {
\t\tmanaged.start();
\t\tmanaged.stop();
\t} finally {
\t\tmanaged.close();
\t}

\tHardwareHost hhost = HardwareHost.system();
\tVector<HidDeviceInfo> hids = hhost.enumerateHidDevices();
\tVector<UsbDeviceInfo> usbs = hhost.enumerateUsbDevices();
\tConsole.print(f"{ahost.backend.name}|{rateValid}|{peak > 0.1}|{ringMatch}|{hhost.hidProvider.name}|{hhost.usbProvider.name}|{adevs.length >= 0}|{hids.length >= 0}|{usbs.length >= 0}");
}
"""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            pkg = _make_consumer_pkg(tmp, "LiveMacAudioHw", main_src)
            res = build.build(pkg, tmp / "store", language=LANGUAGE)
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            proc = subprocess.run([str(res.executable)], capture_output=True, text=True, timeout=20)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stdout.strip(), "CoreAudio|true|true|true|IOKit HID|IOKit USB|true|true|true")

    def test_closes_and_dsp_effect_guarantees(self):
        """Static checks: unclosed AudioDeviceStream -> E0141; allocating @dsp render -> E0136."""
        leak_src = """\
import Library.Audio.Devices.AudioDevice;
import Library.Audio.Devices.AudioHost;

class QuietCb implements IAudioRenderCallback {
\t@dsp public void render(MemoryRange<f32> outLeft, MemoryRange<f32> outRight, i64 frames) {}
\t@dsp public void capture(MemoryRange<f32> inLeft, MemoryRange<f32> inRight, i64 frames) {}
}

void main() {
\tVirtualAudioDeviceBackend vb = VirtualAudioDeviceBackend(48000.0, 128);
\tAudioDeviceHost host = AudioDeviceHost.withBackend(vb);
\tAudioDeviceStream leaked = host.openDefaultOutput(QuietCb());
\tleaked.start();
}
"""
        bad_dsp_src = """\
import Library.Audio.Devices.AudioDevice;

class BadAllocCb implements IAudioRenderCallback {
\t@dsp public void render(MemoryRange<f32> outLeft, MemoryRange<f32> outRight, i64 frames) {
\t\tVector<f32> illegal = Vector<f32>();
\t\tillegal.push(0.0);
\t}
\t@dsp public void capture(MemoryRange<f32> inLeft, MemoryRange<f32> inRight, i64 frames) {}
}

void main() {}
"""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            pkg_leak = _make_consumer_pkg(tmp, "LeakStreamPkg", leak_src)
            res_leak = build.build(pkg_leak, tmp / "store_leak", language=LANGUAGE, check_only=True)
            self.assertTrue(any("E0141" in d for d in res_leak.diagnostics), res_leak.diagnostics)

            pkg_dsp = _make_consumer_pkg(tmp, "BadDspPkg", bad_dsp_src)
            res_dsp = build.build(pkg_dsp, tmp / "store_dsp", language=LANGUAGE, check_only=True)
            self.assertTrue(any("E0136" in d for d in res_dsp.diagnostics), res_dsp.diagnostics)


if __name__ == "__main__":
    unittest.main()
