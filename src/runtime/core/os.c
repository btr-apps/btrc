/* btrc-runtime-helper:begin __btrc_os_open_wide */
static inline void* __btrc_os_open_wide(const unsigned short* path, const unsigned short* mode) {
    return _wfopen((const wchar_t*)path, (const wchar_t*)mode);
}
/* btrc-runtime-helper:end __btrc_os_open_wide */
/* btrc-runtime-helper:begin __btrc_fopen_utf8 */
static FILE* __btrc_fopen_utf8(const char* path, const char* mode) {
    if (path == NULL || mode == NULL) return NULL;
#if defined(_WIN32)
    return (FILE*)__btrc_os_open_utf8(path, mode);
#else
    return fopen(path, mode);
#endif
}
/* btrc-runtime-helper:end __btrc_fopen_utf8 */
/* btrc-runtime-helper:begin __btrc_trash_move */
extern struct BtrcTrashResultStorage* btrcMoveToTrash(const char* path);
static int __btrc_trash_move(const char* path, char** destination_out, char** error_out) {
    return __btrc_os_finish_trash(btrcMoveToTrash(path), destination_out, error_out);
}
/* btrc-runtime-helper:end __btrc_trash_move */
/* btrc-runtime-helper:begin __btrc_posix_descriptor_cloexec */
static int __btrc_posix_descriptor_cloexec(int descriptor) {
#if defined(_WIN32)
    (void)descriptor;
    return 0;
#else
    int flags = fcntl(descriptor, F_GETFD, 0);
    return (flags >= 0 && fcntl(descriptor, F_SETFD, flags | FD_CLOEXEC) == 0) ? 1 : 0;
#endif
}
/* btrc-runtime-helper:end __btrc_posix_descriptor_cloexec */
/* btrc-runtime-helper:begin __btrc_posix_descriptor_nonblocking */
static int __btrc_posix_descriptor_nonblocking(int descriptor) {
#if defined(_WIN32)
    (void)descriptor;
    return 0;
#else
    int flags = fcntl(descriptor, F_GETFL, 0);
    return (flags >= 0 && fcntl(descriptor, F_SETFL, flags | O_NONBLOCK) == 0) ? 1 : 0;
#endif
}
/* btrc-runtime-helper:end __btrc_posix_descriptor_nonblocking */
/* btrc-runtime-helper:begin __btrc_posix_path_exists */
static inline int __btrc_posix_path_exists(const char* path) {
    if (path == NULL) return 0;
    struct stat st;
    return stat(path, &st) == 0 ? 1 : 0;
}
/* btrc-runtime-helper:end __btrc_posix_path_exists */
/* btrc-runtime-helper:begin __btrc_posix_fill_snapshot_fields */
static inline void __btrc_posix_fill_snapshot_fields(const struct stat* status, struct BtrcFileObservation* info) {
#if defined(_WIN32)
    (void)status;
    *info = (struct BtrcFileObservation){0};
#else
    info->regular = S_ISREG(status->st_mode);
    info->directory = S_ISDIR(status->st_mode);
    info->link = S_ISLNK(status->st_mode);
    info->bytes = (long long)status->st_size;
    info->device = (unsigned long long)status->st_dev;
    info->inode = (unsigned long long)status->st_ino;
    info->mode = (unsigned long long)status->st_mode;
#if defined(__APPLE__)
    const struct timespec* modified = &status->st_mtimespec;
    const struct timespec* changed = &status->st_ctimespec;
#else
    const struct timespec* modified = &status->st_mtim;
    const struct timespec* changed = &status->st_ctim;
#endif
    info->modified = (unsigned long long)modified->tv_sec;
    info->modifiedNanos = (unsigned long long)modified->tv_nsec;
    info->changed = (unsigned long long)changed->tv_sec;
    info->changedNanos = (unsigned long long)changed->tv_nsec;
#endif
}
/* btrc-runtime-helper:end __btrc_posix_fill_snapshot_fields */
/* btrc-runtime-helper:begin __btrc_os_stream_observe */
static inline int __btrc_os_stream_observe(void* stream, struct BtrcFileObservation* info, int* native_error) {
#if defined(_WIN32)
    (void)stream; (void)info;
    *native_error = ENOSYS;
    return 0;
#else
    struct stat status;
    errno = 0;
    if (fstat(fileno((FILE*)stream), &status) != 0) {
        *native_error = errno;
        return 0;
    }
    __btrc_posix_fill_snapshot_fields(&status, info);
    return 1;
#endif
}
/* btrc-runtime-helper:end __btrc_os_stream_observe */
/* btrc-runtime-helper:begin __btrc_posix_describe_stream */
static int __btrc_posix_describe_stream(
        FILE* stream,
        int* native_err,
        int* kind_out,
        long long* size_out,
        unsigned long long* dev_out,
        unsigned long long* ino_out,
        unsigned long long* mode_out,
        unsigned long long* mtime_sec_out,
        unsigned long long* mtime_nsec_out,
        unsigned long long* ctime_sec_out,
        unsigned long long* ctime_nsec_out) {
    return __btrc_os_stream_fields(stream, native_err, kind_out, size_out, dev_out, ino_out,
        mode_out, mtime_sec_out, mtime_nsec_out, ctime_sec_out, ctime_nsec_out);
}
/* btrc-runtime-helper:end __btrc_posix_describe_stream */
/* btrc-runtime-helper:begin __btrc_posix_protected_stage_source */
#if defined(__APPLE__)
#include <sys/acl.h>
static int __btrc_posix_stage_acl_protected(int descriptor) {
    filesec_t security = filesec_init();
    if (security == NULL) return 0;
    struct stat status;
    int present = 0;
    acl_t acl = NULL;
    int ok = fstatx_np(descriptor, &status, security) == 0
        && filesec_query_property(security, FILESEC_ACL, &present) == 0;
    if (ok && present) {
        ok = filesec_get_property(security, FILESEC_ACL, &acl) == 0 && acl != NULL;
        if (ok) {
            acl_entry_t entry;
            int index = ACL_FIRST_ENTRY;
            while (acl_get_entry(acl, index, &entry) == 0) {
                acl_tag_t tag;
                if (acl_get_tag_type(entry, &tag) != 0 || tag != ACL_EXTENDED_DENY) {
                    ok = 0;
                    break;
                }
                index = ACL_NEXT_ENTRY;
            }
        }
    }
    if (acl != NULL) acl_free(acl);
    filesec_free(security);
    return ok;
}
#endif
static int __btrc_posix_protected_stage_source(int descriptor, int private_area) {
#if defined(_WIN32)
    (void)descriptor; (void)private_area;
    return 0;
#else
    struct stat status;
    if (fstat(descriptor, &status) != 0 || !S_ISDIR(status.st_mode)) return 0;
    if (!__btrc_os_stage_permissions(status.st_uid, geteuid(), status.st_mode, private_area)) return 0;
#if defined(__APPLE__)
    return __btrc_posix_stage_acl_protected(descriptor);
#else
    return 1;
#endif
#endif
}
/* btrc-runtime-helper:end __btrc_posix_protected_stage_source */
/* btrc-runtime-helper:begin __btrc_posix_monotonic_seed */
static int __btrc_posix_monotonic_seed(void) {
#if defined(_WIN32)
    return 0;
#else
    struct timespec now;
    if (clock_gettime(CLOCK_MONOTONIC, &now) == 0) return (int)now.tv_nsec;
    return 0;
#endif
}
/* btrc-runtime-helper:end __btrc_posix_monotonic_seed */
/* btrc-runtime-helper:begin __btrc_posix_search_access_flag */
static int __btrc_posix_search_access_flag(void) {
#if defined(__linux__) || defined(__ANDROID__)
#ifdef O_PATH
    return (int)O_PATH;
#else
    return (int)O_RDONLY;
#endif
#elif defined(__APPLE__)
    return (int)O_SEARCH;
#else
    return (int)O_RDONLY;
#endif
}
/* btrc-runtime-helper:end __btrc_posix_search_access_flag */
/* btrc-runtime-helper:begin __btrc_posix_snapshot_from_stat */
static void __btrc_posix_snapshot_from_stat(const struct stat* status, long long* fields) {
    struct BtrcFileObservation info;
    __btrc_posix_fill_snapshot_fields(status, &info);
    __btrc_os_snapshot_words(fields, &info);
}
/* btrc-runtime-helper:end __btrc_posix_snapshot_from_stat */
/* btrc-runtime-helper:begin __btrc_os_stat_probe */
static int __btrc_os_stat_probe(const char* path, int follow, int* native_error,
        int* mode, long long* bytes, int* uid, int* gid, long long* mtime) {
#if defined(_WIN32)
    (void)path; (void)follow; (void)mode; (void)bytes; (void)uid; (void)gid; (void)mtime;
    *native_error = ENOSYS;
    return 0;
#else
    struct stat st;
    errno = 0;
    if ((follow ? stat(path, &st) : lstat(path, &st)) != 0) {
        *native_error = errno;
        return 0;
    }
    *mode = (int)st.st_mode;
    if (follow) {
        *bytes = (long long)st.st_size;
        *uid = (int)st.st_uid;
        *gid = (int)st.st_gid;
        *mtime = (long long)st.st_mtime;
    }
    return 1;
#endif
}
/* btrc-runtime-helper:end __btrc_os_stat_probe */
/* btrc-runtime-helper:begin __btrc_posix_stat_is_link */
static int __btrc_posix_stat_is_link(const struct stat* status) {
#if defined(_WIN32)
    (void)status;
    return 0;
#else
    return S_ISLNK(status->st_mode) ? 1 : 0;
#endif
}
/* btrc-runtime-helper:end __btrc_posix_stat_is_link */
/* btrc-runtime-helper:begin __btrc_posix_stat_is_reg */
static int __btrc_posix_stat_is_reg(const struct stat* status) {
    return S_ISREG(status->st_mode) ? 1 : 0;
}
/* btrc-runtime-helper:end __btrc_posix_stat_is_reg */
/* btrc-runtime-helper:begin __btrc_posix_stat_is_dir */
static int __btrc_posix_stat_is_dir(const struct stat* status) {
    return S_ISDIR(status->st_mode) ? 1 : 0;
}
/* btrc-runtime-helper:end __btrc_posix_stat_is_dir */
/* btrc-runtime-helper:begin __btrc_posix_stat_mode_perm */
static int __btrc_posix_stat_mode_perm(const struct stat* status) {
    return (int)(status->st_mode & (mode_t)0777);
}
/* btrc-runtime-helper:end __btrc_posix_stat_mode_perm */
/* btrc-runtime-helper:begin __btrc_posix_stat_mode */
static unsigned long long __btrc_posix_stat_mode(const struct stat* status) {
    return (unsigned long long)status->st_mode;
}
/* btrc-runtime-helper:end __btrc_posix_stat_mode */
/* btrc-runtime-helper:begin __btrc_posix_stat_uid */
static unsigned long long __btrc_posix_stat_uid(const struct stat* status) {
    return (unsigned long long)status->st_uid;
}
/* btrc-runtime-helper:end __btrc_posix_stat_uid */
/* btrc-runtime-helper:begin __btrc_posix_stat_size */
static long long __btrc_posix_stat_size(const struct stat* status) {
    return (long long)status->st_size;
}
/* btrc-runtime-helper:end __btrc_posix_stat_size */
/* btrc-runtime-helper:begin __btrc_posix_stat_nlink */
static long long __btrc_posix_stat_nlink(const struct stat* status) {
    return (long long)status->st_nlink;
}
/* btrc-runtime-helper:end __btrc_posix_stat_nlink */
/* btrc-runtime-helper:begin __btrc_posix_stat_same_identity */
static int __btrc_posix_stat_same_identity(const struct stat* left, const struct stat* right) {
    return (left->st_dev == right->st_dev && left->st_ino == right->st_ino) ? 1 : 0;
}
/* btrc-runtime-helper:end __btrc_posix_stat_same_identity */
/* btrc-runtime-helper:begin __btrc_posix_remove_empty_dir_at */
static int __btrc_posix_remove_empty_dir_at(int directory, const char* name) {
#if defined(_WIN32)
    (void)directory; (void)name;
    errno = ENOSYS;
    return -1;
#else
    return unlinkat(directory, name, AT_REMOVEDIR);
#endif
}
/* btrc-runtime-helper:end __btrc_posix_remove_empty_dir_at */
/* btrc-runtime-helper:begin __btrc_os_pid */
static int __btrc_os_pid(void) {
    return (int)getpid();
}
/* btrc-runtime-helper:end __btrc_os_pid */
/* btrc-runtime-helper:begin __btrc_posix_uid */
static int __btrc_posix_uid(void) {
#if defined(_WIN32)
    return 0;
#else
    return (int)getuid();
#endif
}
/* btrc-runtime-helper:end __btrc_posix_uid */
/* btrc-runtime-helper:begin __btrc_posix_euid */
static int __btrc_posix_euid(void) {
#if defined(_WIN32)
    return 0;
#else
    return (int)geteuid();
#endif
}
/* btrc-runtime-helper:end __btrc_posix_euid */
/* btrc-runtime-helper:begin __btrc_os_set_umask */
static int __btrc_os_set_umask(int mask) {
    return (int)umask((mode_t)mask);
}
/* btrc-runtime-helper:end __btrc_os_set_umask */
/* btrc-runtime-helper:begin __btrc_posix_disable_core_dumps */
static int __btrc_posix_disable_core_dumps(void) {
#if defined(_WIN32)
    return 1;
#else
    struct rlimit limit;
    limit.rlim_cur = 0;
    limit.rlim_max = 0;
    return setrlimit(RLIMIT_CORE, &limit) == 0 ? 1 : 0;
#endif
}
/* btrc-runtime-helper:end __btrc_posix_disable_core_dumps */
/* btrc-runtime-helper:begin __btrc_os_hostname_read */
static int __btrc_os_hostname_read(char* buffer, size_t count) {
#if defined(_WIN32)
    (void)buffer; (void)count;
    return -1;
#else
    return gethostname(buffer, count);
#endif
}
/* btrc-runtime-helper:end __btrc_os_hostname_read */
/* btrc-runtime-helper:begin __btrc_os_getcwd_result */
static int __btrc_os_getcwd_result(char* buffer, int capacity) {
    if (getcwd(buffer, (size_t)capacity) != NULL) return 0;
    return errno == ERANGE ? 1 : -1;
}
/* btrc-runtime-helper:end __btrc_os_getcwd_result */
/* btrc-runtime-helper:begin __btrc_os_open_readonly */
static inline int __btrc_os_open_readonly(const char* path) {
#if !defined(__linux__)
    (void)path;
    return -1;
#elif defined(O_CLOEXEC)
    return open(path, O_RDONLY | O_CLOEXEC);
#else
    int fd = open(path, O_RDONLY);
    if (fd >= 0) (void)fcntl(fd, F_SETFD, FD_CLOEXEC);
    return fd;
#endif
}
/* btrc-runtime-helper:end __btrc_os_open_readonly */
/* btrc-runtime-helper:begin __btrc_os_program_read */
static inline int __btrc_os_program_read(int descriptor, char* buffer, int available) {
#if defined(__linux__)
    if (descriptor < 0)
        return (int)readlink("/proc/self/exe", buffer, (size_t)available);
    ssize_t n = read(descriptor, buffer, (size_t)available);
    return n < 0 && errno == EINTR ? -2 : (int)n;
#else
    (void)descriptor; (void)buffer; (void)available;
    return -1;
#endif
}
/* btrc-runtime-helper:end __btrc_os_program_read */
/* btrc-runtime-helper:begin __btrc_os_apple_executable */
#if defined(__APPLE__)
#include <mach-o/dyld.h>
#endif
static inline int __btrc_os_apple_executable(char* path, unsigned int* length) {
#if defined(__APPLE__)
    return _NSGetExecutablePath(path, length);
#else
    (void)path; (void)length;
    return -1;
#endif
}
/* btrc-runtime-helper:end __btrc_os_apple_executable */
/* btrc-runtime-helper:begin __btrc_os_program_name */
#if defined(__APPLE__)
#include <crt_externs.h>
#endif
static char* __btrc_os_program_name(void) {
#if defined(_WIN32)
    return btrcWinProgramName();
#elif defined(__linux__)
    return __btrc_os_linux_name();
#elif defined(__APPLE__)
    char** arguments = *_NSGetArgv();
    return __btrc_os_copy_argument(arguments != NULL ? arguments[0] : NULL);
#else
    return NULL;
#endif
}
/* btrc-runtime-helper:end __btrc_os_program_name */
/* btrc-runtime-helper:begin __btrc_os_set_env */
static int __btrc_os_set_env(const char* name, const char* value, int overwrite) {
    return setenv(name, value, overwrite) == 0 ? 1 : 0;
}
/* btrc-runtime-helper:end __btrc_os_set_env */
/* btrc-runtime-helper:begin __btrc_os_unset_env */
static int __btrc_os_unset_env(const char* name) {
    return unsetenv(name) == 0 ? 1 : 0;
}
/* btrc-runtime-helper:end __btrc_os_unset_env */
/* btrc-runtime-helper:begin __btrc_os_language_tag */
struct BtrcLanguageSource {
    const void* languages;
    void (*dispose)(const void*);
    const void* (*value)(const void*, long);
    unsigned char (*convert)(const void*, char*, long, uint32_t);
};
static inline int __btrc_os_language_tag(void* source, long long index, char* tag, int capacity) {
    struct BtrcLanguageSource* cf = source;
    const void* item = cf->value(cf->languages, (long)index);
    return item != NULL && cf->convert(item, tag, (long)capacity, 0x08000100u);
}
/* btrc-runtime-helper:end __btrc_os_language_tag */
/* btrc-runtime-helper:begin __btrc_os_load_library */
#include <dlfcn.h>
static inline void* __btrc_os_load_library(const char* path) {
    return dlopen(path, RTLD_LAZY | RTLD_LOCAL);
}
/* btrc-runtime-helper:end __btrc_os_load_library */
/* btrc-runtime-helper:begin __btrc_os_load_symbol */
static inline void* __btrc_os_load_symbol(void* library, const char* name) {
    return dlsym(library, name);
}
/* btrc-runtime-helper:end __btrc_os_load_symbol */
/* btrc-runtime-helper:begin __btrc_os_close_library */
static inline void __btrc_os_close_library(void* library) { dlclose(library); }
/* btrc-runtime-helper:end __btrc_os_close_library */
/* btrc-runtime-helper:begin __btrc_os_language_bind */
static inline long long __btrc_os_language_bind(void* opaque, void* copy, void* count,
        void* value, void* convert, void* dispose) {
    struct BtrcLanguageSource* source = opaque;
    const void* (*preferred)(void);
    long (*length)(const void*);
    memcpy(&preferred, &copy, sizeof(preferred));
    memcpy(&length, &count, sizeof(length));
    memcpy(&source->value, &value, sizeof(source->value));
    memcpy(&source->convert, &convert, sizeof(source->convert));
    memcpy(&source->dispose, &dispose, sizeof(source->dispose));
    source->languages = preferred();
    return source->languages ? (long long)length(source->languages) : -1LL;
}
/* btrc-runtime-helper:end __btrc_os_language_bind */
/* btrc-runtime-helper:begin __btrc_os_language_finish */
static inline void __btrc_os_language_finish(void* opaque) {
    struct BtrcLanguageSource* source = opaque;
    source->dispose(source->languages);
}
/* btrc-runtime-helper:end __btrc_os_language_finish */
/* btrc-runtime-helper:begin __btrc_apple_preferred_languages */
static size_t __btrc_apple_preferred_languages(char* buf, size_t cap) {
#if defined(__APPLE__)
    struct BtrcLanguageSource source;
    return __btrc_os_preferred_languages(&source, buf, cap);
#else
    if (buf != NULL && cap != 0u) buf[0] = '\0';
    return 0u;
#endif
}
/* btrc-runtime-helper:end __btrc_apple_preferred_languages */
/* btrc-runtime-helper:begin __btrc_posix_dir_open */
static DIR* __btrc_posix_dir_open(const char* path) {
#if defined(_WIN32)
    (void)path;
    return NULL;
#else
    return path == NULL ? NULL : opendir(path);
#endif
}
/* btrc-runtime-helper:end __btrc_posix_dir_open */
/* btrc-runtime-helper:begin __btrc_posix_dir_fdopen */
static DIR* __btrc_posix_dir_fdopen(int descriptor) {
#if defined(_WIN32)
    (void)descriptor;
    return NULL;
#else
    return fdopendir(descriptor);
#endif
}
/* btrc-runtime-helper:end __btrc_posix_dir_fdopen */
/* btrc-runtime-helper:begin __btrc_posix_flock */
static int __btrc_posix_flock(int descriptor, int operation) {
#if defined(_WIN32) || defined(__EMSCRIPTEN__)
    /* Emscripten's flock succeeds without locking anything; a page has no
     * other process to exclude, so it says the call is not there. */
    (void)descriptor; (void)operation;
    errno = ENOSYS;
    return -1;
#else
    return flock(descriptor, operation);
#endif
}
/* btrc-runtime-helper:end __btrc_posix_flock */
/* btrc-runtime-helper:begin __btrc_posix_total_memory_bytes */
#if defined(__APPLE__)
#include <sys/sysctl.h>
#endif
static unsigned long long __btrc_posix_total_memory_bytes(void) {
#if defined(_WIN32)
    return 0ULL;
#elif defined(__APPLE__)
    uint64_t memsize = 0ULL;
    size_t size = sizeof(memsize);
    if (sysctlbyname("hw.memsize", &memsize, &size, NULL, (size_t)0) == 0 && memsize > 0ULL) {
        return (unsigned long long)memsize;
    }
    return 0ULL;
#elif defined(_SC_PHYS_PAGES) && defined(_SC_PAGE_SIZE)
    long pages = sysconf(_SC_PHYS_PAGES);
    long page_size = sysconf(_SC_PAGE_SIZE);
    return __btrc_os_memory_bytes(pages, page_size);
#else
    return 0ULL;
#endif
}
/* btrc-runtime-helper:end __btrc_posix_total_memory_bytes */
/* btrc-runtime-helper:begin __btrc_os_bus_send */
static inline int __btrc_os_bus_send(int fd, const unsigned char* bytes, size_t count, int attachment) {
#if defined(__linux__) && !defined(__ANDROID__)
    struct pollfd pfd = { fd, POLLOUT, 0 };
    if (poll(&pfd, 1, 2000) <= 0) return -1;
    struct msghdr msg;
    memset(&msg, 0, sizeof(msg));
    struct iovec iov = { (void*)bytes, count };
    msg.msg_iov = &iov;
    msg.msg_iovlen = 1;
    union {
        char buf[CMSG_SPACE(sizeof(int))];
        struct cmsghdr align;
    } ctrl;
    if (attachment >= 0) {
        memset(&ctrl, 0, sizeof(ctrl));
        msg.msg_control = ctrl.buf;
        msg.msg_controllen = sizeof(ctrl.buf);
        struct cmsghdr* control = CMSG_FIRSTHDR(&msg);
        control->cmsg_level = SOL_SOCKET;
        control->cmsg_type = SCM_RIGHTS;
        control->cmsg_len = CMSG_LEN(sizeof(int));
        memcpy(CMSG_DATA(control), &attachment, sizeof(int));
    }
    int flags = 0;
#ifdef MSG_NOSIGNAL
    flags = MSG_NOSIGNAL;
#endif
    ssize_t sent = sendmsg(fd, &msg, flags);
    return sent < 0 && errno == EINTR ? -2 : (int)sent;
#else
    (void)fd; (void)bytes; (void)count; (void)attachment;
    return -1;
#endif
}
/* btrc-runtime-helper:end __btrc_os_bus_send */
/* btrc-runtime-helper:begin __btrc_os_bus_recv */
static inline int __btrc_os_bus_recv(int fd, unsigned char* bytes, size_t count) {
#if defined(__linux__) && !defined(__ANDROID__)
    struct pollfd pfd = { fd, POLLIN, 0 };
    if (poll(&pfd, 1, 2000) <= 0) return -1;
    ssize_t got = recv(fd, bytes, count, 0);
    return got < 0 && errno == EINTR ? -2 : (int)got;
#else
    (void)fd; (void)bytes; (void)count;
    return -1;
#endif
}
/* btrc-runtime-helper:end __btrc_os_bus_recv */
/* btrc-runtime-helper:begin __btrc_os_bus_connect */
static inline int __btrc_os_bus_connect(void) {
#if defined(__linux__) && !defined(__ANDROID__)
    struct sockaddr_un sa;
    memset(&sa, 0, sizeof(sa));
    sa.sun_family = AF_UNIX;
    if (!__btrc_os_bus_address(sa.sun_path, sizeof(sa.sun_path),
            getenv("DBUS_SESSION_BUS_ADDRESS"), getenv("XDG_RUNTIME_DIR"))) return -1;
    int type = SOCK_STREAM;
#ifdef SOCK_CLOEXEC
    type |= SOCK_CLOEXEC;
#endif
    int fd = socket(AF_UNIX, type, 0);
    if (fd < 0) return -1;
#ifndef SOCK_CLOEXEC
    (void)fcntl(fd, F_SETFD, FD_CLOEXEC);
#endif
    if (connect(fd, (struct sockaddr*)&sa, sizeof(sa)) != 0) { close(fd); return -1; }
    return fd;
#else
    return -1;
#endif
}
/* btrc-runtime-helper:end __btrc_os_bus_connect */
/* btrc-runtime-helper:begin __btrc_os_workspace_class */
struct BtrcWorkspace {
    void* (*lookup)(const char*);
    void* (*selector)(const char*);
    void* (*id0)(void*, void*);
    void* (*id1)(void*, void*, void*);
    void* (*string)(void*, void*, const char*);
    signed char (*bool0)(void*, void*);
    signed char (*bool1)(void*, void*, void*);
    void (*send0)(void*, void*);
    void (*send1)(void*, void*, void*);
};
static inline void* __btrc_os_workspace_class(void* bridge, const char* name) {
    return ((struct BtrcWorkspace*)bridge)->lookup(name);
}
/* btrc-runtime-helper:end __btrc_os_workspace_class */
/* btrc-runtime-helper:begin __btrc_os_workspace_string */
static inline void* __btrc_os_workspace_string(void* bridge, void* text_class, const char* text) {
    struct BtrcWorkspace* api = bridge;
    return api->string(text_class, api->selector("stringWithUTF8String:"), text);
}
/* btrc-runtime-helper:end __btrc_os_workspace_string */
/* btrc-runtime-helper:begin __btrc_os_workspace_id */
static inline void* __btrc_os_workspace_id(void* bridge, void* receiver, const char* selector, void* argument) {
    struct BtrcWorkspace* api = bridge;
    void* sel = api->selector(selector);
    return argument ? api->id1(receiver, sel, argument) : api->id0(receiver, sel);
}
/* btrc-runtime-helper:end __btrc_os_workspace_id */
/* btrc-runtime-helper:begin __btrc_os_workspace_bool */
static inline int __btrc_os_workspace_bool(void* bridge, void* receiver, const char* selector, void* argument) {
    struct BtrcWorkspace* api = bridge;
    void* sel = api->selector(selector);
    return (argument ? api->bool1(receiver, sel, argument) : api->bool0(receiver, sel)) != 0;
}
/* btrc-runtime-helper:end __btrc_os_workspace_bool */
/* btrc-runtime-helper:begin __btrc_os_workspace_send */
static inline void __btrc_os_workspace_send(void* bridge, void* receiver, const char* selector, void* argument) {
    struct BtrcWorkspace* api = bridge;
    void* sel = api->selector(selector);
    if (argument) api->send1(receiver, sel, argument);
    else api->send0(receiver, sel);
}
/* btrc-runtime-helper:end __btrc_os_workspace_send */
/* btrc-runtime-helper:begin __btrc_os_workspace_bind */
static inline void __btrc_os_workspace_bind(void* bridge, void* lookup, void* selector, void* send) {
    struct BtrcWorkspace* api = bridge;
    memcpy(&api->lookup, &lookup, sizeof(api->lookup));
    memcpy(&api->selector, &selector, sizeof(api->selector));
    memcpy(&api->id0, &send, sizeof(api->id0));
    memcpy(&api->id1, &send, sizeof(api->id1));
    memcpy(&api->string, &send, sizeof(api->string));
    memcpy(&api->bool0, &send, sizeof(api->bool0));
    memcpy(&api->bool1, &send, sizeof(api->bool1));
    memcpy(&api->send0, &send, sizeof(api->send0));
    memcpy(&api->send1, &send, sizeof(api->send1));
}
/* btrc-runtime-helper:end __btrc_os_workspace_bind */
/* btrc-runtime-helper:begin __btrc_os_resolve_path */
static inline int __btrc_os_resolve_path(const char* path, char* resolved) {
#if defined(__APPLE__) || (defined(__linux__) && !defined(__ANDROID__))
    return realpath(path, resolved) != NULL;
#else
    (void)path; (void)resolved;
    return 0;
#endif
}
/* btrc-runtime-helper:end __btrc_os_resolve_path */
/* btrc-runtime-helper:begin __btrc_posix_desktop_open */
#if defined(__APPLE__)
#include <TargetConditionals.h>
#endif
static int __btrc_posix_desktop_open(const char* path, int reveal) {
#if (defined(__APPLE__) && !TARGET_OS_IPHONE) || (defined(__linux__) && !defined(__ANDROID__))
    char resolved[PATH_MAX];
    if (!__btrc_os_desktop_path(path, resolved)) return 0;
#if defined(__APPLE__)
    struct BtrcWorkspace api;
    return __btrc_os_apple_desktop(&api, resolved, reveal);
#else
    return __btrc_os_linux_desktop(resolved, reveal, (unsigned int)geteuid());
#endif
#else
    (void)path; (void)reveal;
    return 0;
#endif
}
/* btrc-runtime-helper:end __btrc_posix_desktop_open */

/* btrc-runtime-helper:begin __btrc_os_getenv */
#define __btrc_os_getenv getenv
/* btrc-runtime-helper:end __btrc_os_getenv */

/* btrc-runtime-helper:begin __btrc_os_console_write */
#define __btrc_os_console_write(text, count, error) fwrite((text), 1, (count), (error) ? stderr : stdout)
/* btrc-runtime-helper:end __btrc_os_console_write */

/* btrc-runtime-helper:begin __btrc_os_console_flush */
#define __btrc_os_console_flush(error) fflush((error) ? stderr : stdout)
/* btrc-runtime-helper:end __btrc_os_console_flush */

/* btrc-runtime-helper:begin __btrc_os_console_error */
#define __btrc_os_console_error(error) ferror((error) ? stderr : stdout)
/* btrc-runtime-helper:end __btrc_os_console_error */
