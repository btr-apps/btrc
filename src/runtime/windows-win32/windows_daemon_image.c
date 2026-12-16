/* Only this consumer object links the metadata and BCrypt. The policy
 * provider owns admission and startup order. The adapters translate the
 * Windows SDK, protocol and launch records at the ABI boundary. */
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "windows_os.h"
#include "windows_daemon_image.h"

static int imageFail(__btrc_windows_launch_error_t *error,
        uint32_t stage, uint32_t domain, uint32_t code) {
    if (error != NULL) {
        error->stage = stage;
        error->domain = domain;
        error->native_code = code;
    }
    return -1;
}

#if defined(_WIN32)
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <bcrypt.h>
#include <stdbool.h>
#include "windows_filesystem.h"
#include "windows_daemon_transfer.h"

static uint32_t imageOwnership(const __btrc_windows_launch_error_t *error) {
    return error->ownership_state;
}
static void imageSetOwnership(__btrc_windows_launch_error_t *error, uint32_t state) {
    if (error != NULL) error->ownership_state = state;
}
static void imageCopyError(__btrc_windows_launch_error_t *target, const __btrc_windows_launch_error_t *source) {
    if (target != NULL) *target = *source;
}
static bool imageSurrogate(long long tag) { return IsReparseTagNameSurrogate((DWORD)tag); }
static uint32_t imageModulePath(void *module, uint16_t *path, uint32_t capacity) {
    return module == NULL ? GetModuleFileNameW(NULL, path, capacity)
        : GetFinalPathNameByHandleW(module, path, capacity, FILE_NAME_NORMALIZED | VOLUME_NAME_DOS);
}
static void *imageOpenModule(const uint16_t *path) {
    HANDLE handle = CreateFileW(path, FILE_READ_ATTRIBUTES, FILE_SHARE_READ, NULL,
        OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
    return handle == INVALID_HANDLE_VALUE ? NULL : handle;
}
static int imageOpenChild(void *parent, const char *name, bool directory, void **handle, int32_t *native) {
    BtrcWinFileOpen policy = {
        (directory ? FILE_TRAVERSE : FILE_READ_DATA) | FILE_READ_ATTRIBUTES | SYNCHRONIZE,
        FILE_SHARE_READ | (directory ? FILE_SHARE_WRITE : 0), FILE_OPEN,
        directory ? BTRC_WIN_SHAPE_DIRECTORY : BTRC_WIN_SHAPE_FILE, NULL
    };
    if (parent == NULL) return btrcWinOpenPathOptions(name, &policy, handle);
    NTSTATUS code = 0;
    int status = btrcWinOpenAtOptions(parent, name, &policy, handle, &code);
    *native = (int32_t)code;
    return status;
}
static bool imageSeek(void *handle, uint32_t offset) {
    LARGE_INTEGER position;
    position.QuadPart = offset;
    return SetFilePointerEx(handle, position, NULL, FILE_BEGIN) != 0;
}
static int imageRead(void *handle, unsigned char *buffer, uint32_t size) {
    DWORD count = 0;
    return ReadFile(handle, buffer, size, &count, NULL) ? (int)count : -1;
}
static int32_t imageSha256(void **algorithm) {
    return BCryptOpenAlgorithmProvider(algorithm, BCRYPT_SHA256_ALGORITHM, NULL, 0);
}
static int32_t imageRandom(unsigned char *bytes, uint32_t length) {
    return BCryptGenRandom(NULL, bytes, length, BCRYPT_USE_SYSTEM_PREFERRED_RNG);
}
static void imageWipe(void *bytes, size_t length) { SecureZeroMemory(bytes, length); }

typedef struct {
    const __btrc_windows_daemon_startup *startup;
    btrc_wos_startup_snapshot *snapshot;
    btrc_daemon_handshake handshake;
    btrc_daemon_init init;
#if defined(BTRC_RUNTIME_DAEMON_FAULT_POINT)
    uint32_t pid;
    bool committed;
#endif
} ImageSession;

static btrc_daemon_text imageText(const char *text) {
    return (btrc_daemon_text){(const unsigned char *)text, strlen(text)};
}

static int imageSnapshot(ImageSession *session, const unsigned char *token, uint64_t budget,
        __btrc_windows_launch_error_t *error) {
    const __btrc_windows_daemon_startup *startup = session->startup;
    btrc_daemon_init *init = &session->init;
    memcpy(init->token, token, sizeof(init->token));
    init->remaining_startup_ms = budget;
    init->auto_restart = startup->auto_restart;
    init->name = imageText(startup->name_utf8);
    init->control_path = imageText(startup->control_path_utf8);
    init->log_path = imageText(startup->log_path_utf8);
    /* The daemon supplies its own NUL input and verified append log. */
    const __btrc_windows_launch_options_t *source = &startup->command;
    __btrc_windows_launch_options_t command = {
        .executable_utf8 = source->executable_utf8, .argv_utf8 = source->argv_utf8, .argc = source->argc,
        .cwd_utf8 = source->cwd_utf8, .environment_overrides_utf8 = source->environment_overrides_utf8,
        .override_count = source->override_count, .environment_unsets_utf8 = source->environment_unsets_utf8,
        .unset_count = source->unset_count
    };
    int status = btrc_wos_startup_snapshot_open(&command, init, &session->snapshot, error);
    SecureZeroMemory(&command, sizeof(command));
    if (status == 0) *init = *btrc_wos_startup_snapshot_get(session->snapshot);
    return status;
}
static int imageHandshake(ImageSession *session, uint32_t pid, uint32_t lifetime) {
#if defined(BTRC_RUNTIME_DAEMON_FAULT_POINT)
    session->pid = pid;
#endif
    session->init.lifetime = lifetime;
    return btrc_daemon_handshake_start(&session->handshake, BTRC_DAEMON_LAUNCHER,
        pid, lifetime, session->init.token);
}
static int imageSendInit(ImageSession *session, btrc_wos_transfer *launch, uint64_t deadline,
        __btrc_windows_launch_error_t *error) {
    return btrc_wos_bootstrap_send_init(btrc_wos_transfer_request(launch), &session->handshake,
        &session->init, deadline, error);
}

#if defined(BTRC_RUNTIME_DAEMON_FAULT_POINT)
extern void btrc_daemon_fault_terminate(uint32_t supervisor_pid);
static int btrc_wdi_fault(const char *point) {
    return strcmp(BTRC_RUNTIME_DAEMON_FAULT_POINT, point) == 0;
}
#endif

static int imageReceive(ImageSession *session, btrc_wos_transfer *launch, uint64_t deadline,
        __btrc_windows_launch_error_t *error) {
    btrc_wos_bootstrap_message message = {0};
    int status = btrc_wos_bootstrap_receive(btrc_wos_transfer_reply(launch),
        &session->handshake, &message, deadline, error);
    btrc_wos_bootstrap_message_release(&message);
#if defined(BTRC_RUNTIME_DAEMON_FAULT_POINT)
    if (status != 0) return status;
    if (!session->committed && btrc_wdi_fault("kill-before-commit")) {
        btrc_daemon_fault_terminate(session->pid);
        return imageFail(error, 12, 4, ERROR_PROCESS_ABORTED);
    }
    if (session->committed && (btrc_wdi_fault("drop-ack") || btrc_wdi_fault("drop-ack-kill"))) {
        if (btrc_wdi_fault("drop-ack-kill")) btrc_daemon_fault_terminate(session->pid);
        return imageFail(error, 12, 4, ERROR_BROKEN_PIPE);
    }
#endif
    return status;
}

static int imageCommit(ImageSession *session, btrc_wos_transfer *launch, uint64_t deadline,
        __btrc_windows_launch_error_t *error) {
    btrc_daemon_frame commit = {0};
    commit.type = BTRC_DAEMON_COMMIT;
    memcpy(commit.token, session->init.token, sizeof(commit.token));
#if defined(BTRC_RUNTIME_DAEMON_FAULT_POINT)
    if (btrc_wdi_fault("partial-commit")) {
        unsigned char bytes[BTRC_DAEMON_HEADER_BYTES + 16];
        size_t size = 0;
        int encoded = btrc_daemon_encode_signal(&commit, bytes, sizeof(bytes), &size);
        if (encoded == 0) (void)btrc_wos_bootstrap_write(btrc_wos_transfer_request(launch), bytes, size - 1, deadline, error);
        SecureZeroMemory(bytes, sizeof(bytes));
        SecureZeroMemory(&commit, sizeof(commit));
        return imageFail(error, 12, 4, ERROR_WRITE_FAULT);
    }
#endif
    int status = btrc_wos_bootstrap_send_signal(btrc_wos_transfer_request(launch),
        &session->handshake, &commit, deadline, error);
    SecureZeroMemory(&commit, sizeof(commit));
#if defined(BTRC_RUNTIME_DAEMON_FAULT_POINT)
    session->committed = status == 0;
    if (status == 0 && btrc_wdi_fault("commit-then-exit")) ExitProcess(73);
#endif
    return status;
}
static int imageRecord(ImageSession *session, uint32_t pid, void **out, __btrc_windows_launch_error_t *error) {
    __btrc_windows_daemon_file_owner *record = NULL;
    btrc_daemon_init *init = &session->init;
    int status = __btrc_windows_daemon_record_open(init->control_path.data, init->control_path.size,
        init->token, pid, &record, error);
    *out = record;
    return status;
}
static int imageVerified(ImageSession *session) {
    return btrc_daemon_handshake_record_verified(&session->handshake) != 0 ||
        btrc_daemon_handshake_result(&session->handshake) != 0;
}
static void imageSessionClose(ImageSession *session) {
    btrc_wos_startup_snapshot_close(&session->snapshot);
    btrc_daemon_handshake_clear(&session->handshake);
    SecureZeroMemory(&session->init, sizeof(session->init));
}

struct ImageTransfer;
static int imageCloseTransfer(struct ImageTransfer *state, uint64_t deadline, __btrc_windows_launch_error_t *error);

#define ImageLaunch btrc_wos_transfer
#define imageLaunchOpen btrc_wos_transfer_open
#define imageResume btrc_wos_transfer_resume
#define imageBeginCommit btrc_wos_transfer_begin_commit
#include "WindowsImagePolicy.generated.h"
#undef imageBeginCommit
#undef imageResume
#undef imageLaunchOpen
#undef ImageLaunch

_Static_assert(WI_KIND == BTRC_WIN_FIELD_KIND && WI_SIZE == BTRC_WIN_FIELD_SIZE &&
    WI_VOLUME == BTRC_WIN_FIELD_VOLUME && WI_ID == BTRC_WIN_FIELD_FILE_ID &&
    WI_TAG == BTRC_WIN_FIELD_REPARSE_TAG && WI_HIGH == BTRC_WIN_FIELD_FILE_ID_HIGH &&
    WI_PENDING == BTRC_WIN_FIELD_DELETE_PENDING && WI_FIELDS == BTRC_WIN_FIELD_COUNT &&
    WI_FILE == BTRC_WIN_KIND_REGULAR && WI_DIRECTORY == BTRC_WIN_KIND_DIRECTORY, "image identity fields");
_Static_assert(WI_INVALID_HANDLE == ERROR_INVALID_HANDLE && WI_NO_MEMORY == ERROR_NOT_ENOUGH_MEMORY &&
    WI_INVALID_DATA == ERROR_INVALID_DATA && WI_CRC == ERROR_CRC && WI_INVALID_PARAMETER == ERROR_INVALID_PARAMETER &&
    WI_INVALID_NAME == ERROR_INVALID_NAME && WI_BAD_EXE == ERROR_BAD_EXE_FORMAT && WI_LONG_PATH == ERROR_FILENAME_EXCED_RANGE &&
    WI_FILE_INVALID == ERROR_FILE_INVALID && WI_REVISION == ERROR_REVISION_MISMATCH && WI_TIMEOUT == ERROR_TIMEOUT &&
    WI_INACCESSIBLE == ERROR_CANT_ACCESS_FILE && WI_INVALID_STATE == ERROR_INVALID_STATE, "image error codes");

static int imageCloseTransfer(ImageTransfer *state, uint64_t deadline, __btrc_windows_launch_error_t *error) {
    __btrc_windows_launch_error_t launch_error = {0}, record_error = {0};
    __btrc_windows_daemon_file_owner *record = state->record;
    int launched = btrc_wos_transfer_close(&state->launch, deadline, &launch_error);
    int recorded = __btrc_windows_daemon_file_close(&record, &record_error);
    state->record = record;
    return imageCloseResult(state, launched, &launch_error, recorded, &record_error, error);
}

/* This is the actual C object's ABI, not the native host architecture: an
 * emulated x64 consumer must still admit only its built x64 companion. The
 * fixture derives metadata labels from the shared target table. */
static const char *btrc_wdi_abi(USHORT *machine) {
#if defined(__aarch64__) || defined(_M_ARM64)
    *machine = IMAGE_FILE_MACHINE_ARM64;
#if defined(_MSC_VER)
    return "windows-aarch64-msvc";
#else
    return "windows-aarch64";
#endif
#elif defined(__x86_64__) || defined(_M_X64)
    *machine = IMAGE_FILE_MACHINE_AMD64;
#if defined(_MSC_VER)
    return ""; /* No x64 MSVC target row is declared. */
#else
    return "windows-x86_64";
#endif
#else
    *machine = 0;
    return "";
#endif
}

int __btrc_windows_supervisor_image_verify(__btrc_windows_image_owner **out,
        __btrc_windows_launch_error_t *error) {
    if (error != NULL) memset(error, 0, sizeof(*error));
    if (out != NULL) *out = NULL;
    __btrc_windows_launch_error_t cleanup = {0};
    const __btrc_windows_daemon_metadata_t *metadata = &__btrc_windows_daemon_metadata;
    USHORT machine = 0;
    const char *abi = btrc_wdi_abi(&machine);
    ImageOwner *owner = NULL;
    int status = imageVerify(out == NULL ? NULL : &owner, machine, abi, metadata->abi_utf8,
        metadata->protocol, metadata->basename_utf8, metadata->sha256, error, &cleanup);
    if (out != NULL) *out = (__btrc_windows_image_owner *)(void *)owner;
    return status;
}

int __btrc_windows_supervisor_image_close(__btrc_windows_image_owner **slot,
        __btrc_windows_launch_error_t *error) {
    if (error != NULL) memset(error, 0, sizeof(*error));
    if (slot == NULL) return 0;
    int status = imageRelease((ImageOwner *)(void *)*slot, error);
    if (status == 0) *slot = NULL;
    return status;
}

int __btrc_windows_supervisor_transfer(const __btrc_windows_image_owner *image,
        const __btrc_windows_daemon_startup *startup, const unsigned char token[16],
        uint64_t startup_timeout_ms, __btrc_windows_transfer_result *result,
        __btrc_windows_launch_error_t *error) {
    __btrc_windows_launch_error_t local_error, cleanup = {0};
    if (error == NULL) error = &local_error;
    memset(error, 0, sizeof(*error));
    if (result != NULL) *result = (__btrc_windows_transfer_result){.state = 1};
    ImageSession session = {.startup = startup};
    bool populated = startup != NULL && startup->name_utf8 != NULL &&
        startup->control_path_utf8 != NULL && startup->log_path_utf8 != NULL;
    int status = imageTransfer((const ImageOwner *)(const void *)image, populated ? &session : NULL,
        token, startup_timeout_ms, result == NULL ? NULL : &result->state,
        result == NULL ? NULL : &result->supervisor_pid, result == NULL ? NULL : &result->lifetime,
        error, &cleanup);
    if (status == 0) memset(error, 0, sizeof(*error));
    return status;
}

#else
int __btrc_windows_supervisor_transfer(const __btrc_windows_image_owner *image,
        const __btrc_windows_daemon_startup *startup, const unsigned char token[16],
        uint64_t startup_timeout_ms, __btrc_windows_transfer_result *result,
        __btrc_windows_launch_error_t *error) {
    (void)image; (void)startup; (void)token; (void)startup_timeout_ms;
    if (result != NULL) { memset(result, 0, sizeof(*result)); result->state = 1; }
    if (error != NULL) memset(error, 0, sizeof(*error));
    return imageFail(error, 15, 4, 0);
}

int __btrc_windows_supervisor_image_verify(__btrc_windows_image_owner **out,
        __btrc_windows_launch_error_t *error) {
    if (out != NULL) *out = NULL;
    if (error != NULL) memset(error, 0, sizeof(*error));
    return imageFail(error, 15, 4, 0);
}

int __btrc_windows_supervisor_image_close(__btrc_windows_image_owner **slot,
        __btrc_windows_launch_error_t *error) {
    if (error != NULL) memset(error, 0, sizeof(*error));
    if (slot == NULL || *slot == NULL) return 0;
    return imageFail(error, 15, 4, 0);
}
#endif
