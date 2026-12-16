/* btrc-runtime-helper:begin __btrc_fopen_utf8 */
static FILE* __btrc_fopen_utf8(const char* path, const char* mode) {
    if (path == NULL || mode == NULL) return NULL;
#if defined(_WIN32)
    wchar_t* wpath = (wchar_t*)__btrc_utf8_to_wide_strict(path);
    wchar_t* wmode = (wchar_t*)__btrc_utf8_to_wide_strict(mode);
    FILE* handle = NULL;
    if (wpath != NULL && wmode != NULL) handle = _wfopen(wpath, wmode);
    free(wpath);
    free(wmode);
    return handle;
#else
    return fopen(path, mode);
#endif
}
/* btrc-runtime-helper:end __btrc_fopen_utf8 */
/* btrc-runtime-helper:begin __btrc_trash_move */
struct BtrcTrashResultStorage {
    char* destination;
    char* message;
    const char* fallback;
};
extern struct BtrcTrashResultStorage* btrcMoveToTrash(const char* path);
static int __btrc_trash_move(const char* path, char** destination_out, char** error_out) {
    if (destination_out != NULL) *destination_out = NULL;
    if (error_out != NULL) *error_out = NULL;
    struct BtrcTrashResultStorage* result = btrcMoveToTrash(path);
    if (result == NULL) return -1;
    const char* error = result->message != NULL ? result->message : result->fallback;
    if (error != NULL) {
        if (error_out != NULL) {
            size_t len = strlen(error);
            char* copy = (char*)malloc(len + 1u);
            if (copy != NULL) memcpy(copy, error, len + 1u);
            *error_out = copy;
        }
        free(result->destination);
        free(result->message);
        free(result);
        return 1;
    }
    if (destination_out != NULL) {
        *destination_out = result->destination;
    } else {
        free(result->destination);
    }
    free(result->message);
    free(result);
    return 0;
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
static int __btrc_posix_path_exists(const char* path) {
    if (path == NULL) return 0;
    struct stat st;
    return stat(path, &st) == 0 ? 1 : 0;
}
/* btrc-runtime-helper:end __btrc_posix_path_exists */
/* btrc-runtime-helper:begin __btrc_posix_fill_snapshot_fields */
static void __btrc_posix_fill_snapshot_fields(
        const struct stat* status,
        int* kind_out,
        long long* size_out,
        unsigned long long* dev_out,
        unsigned long long* ino_out,
        unsigned long long* mode_out,
        unsigned long long* mtime_sec_out,
        unsigned long long* mtime_nsec_out,
        unsigned long long* ctime_sec_out,
        unsigned long long* ctime_nsec_out) {
#if defined(_WIN32)
    (void)status;
    *kind_out = 3;
    *size_out = 0LL;
    *dev_out = 0ULL;
    *ino_out = 0ULL;
    *mode_out = 0ULL;
    *mtime_sec_out = 0ULL;
    *mtime_nsec_out = 0ULL;
    *ctime_sec_out = 0ULL;
    *ctime_nsec_out = 0ULL;
#else
    int kind = 3;
    if (S_ISREG(status->st_mode)) kind = 0;
    else if (S_ISDIR(status->st_mode)) kind = 1;
    else if (S_ISLNK(status->st_mode)) kind = 2;
    const struct timespec* modified = (const struct timespec*)&status->st_mtime;
    const struct timespec* changed = (const struct timespec*)&status->st_ctime;
    *kind_out = kind;
    *size_out = (long long)status->st_size;
    *dev_out = (unsigned long long)status->st_dev;
    *ino_out = (unsigned long long)status->st_ino;
    *mode_out = (unsigned long long)status->st_mode;
    *mtime_sec_out = (unsigned long long)modified->tv_sec;
    *mtime_nsec_out = (unsigned long long)modified->tv_nsec;
    *ctime_sec_out = (unsigned long long)changed->tv_sec;
    *ctime_nsec_out = (unsigned long long)changed->tv_nsec;
#endif
}
/* btrc-runtime-helper:end __btrc_posix_fill_snapshot_fields */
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
#if defined(_WIN32)
    (void)stream; (void)kind_out; (void)size_out; (void)dev_out; (void)ino_out;
    (void)mode_out; (void)mtime_sec_out; (void)mtime_nsec_out; (void)ctime_sec_out; (void)ctime_nsec_out;
    *native_err = ENOSYS;
    return 1;
#else
    struct stat status;
    errno = 0;
    if (fstat(fileno(stream), &status) != 0) {
        *native_err = errno;
        return 1;
    }
    __btrc_posix_fill_snapshot_fields(
        &status, kind_out, size_out, dev_out, ino_out, mode_out,
        mtime_sec_out, mtime_nsec_out, ctime_sec_out, ctime_nsec_out);
    return 0;
#endif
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
    int kind = 3;
    long long size = 0LL;
    unsigned long long dev = 0ULL;
    unsigned long long ino = 0ULL;
    unsigned long long mode = 0ULL;
    unsigned long long mtime_sec = 0ULL;
    unsigned long long mtime_nsec = 0ULL;
    unsigned long long ctime_sec = 0ULL;
    unsigned long long ctime_nsec = 0ULL;
    __btrc_posix_fill_snapshot_fields(
        status, &kind, &size, &dev, &ino, &mode,
        &mtime_sec, &mtime_nsec, &ctime_sec, &ctime_nsec);
    __btrc_os_snapshot_words(fields, kind, size, dev, ino, mode,
        mtime_sec, mtime_nsec, ctime_sec, ctime_nsec);
}
/* btrc-runtime-helper:end __btrc_posix_snapshot_from_stat */
/* btrc-runtime-helper:begin __btrc_posix_stat_pair */
static int __btrc_posix_stat_pair(
        const char* path,
        int* found_out,
        int* mode_out,
        long long* size_out,
        int* uid_out,
        int* gid_out,
        long long* mtime_out,
        int* err_out,
        int* link_found_out,
        int* link_mode_out,
        int* link_err_out) {
#if defined(_WIN32)
    (void)path;
    *found_out = 0; *mode_out = 0; *size_out = 0LL; *uid_out = 0; *gid_out = 0;
    *mtime_out = 0LL; *err_out = ENOSYS; *link_found_out = 0; *link_mode_out = 0; *link_err_out = ENOSYS;
    return 0;
#else
    struct stat st;
    errno = 0;
    int ok = stat(path, &st) == 0 ? 1 : 0;
    *found_out = ok;
    *err_out = ok ? 0 : errno;
    *mode_out = ok ? (int)st.st_mode : 0;
    *size_out = ok ? (long long)st.st_size : 0LL;
    *uid_out = ok ? (int)st.st_uid : 0;
    *gid_out = ok ? (int)st.st_gid : 0;
    *mtime_out = ok ? (long long)st.st_mtime : 0LL;
    struct stat lst;
    errno = 0;
    int lok = lstat(path, &lst) == 0 ? 1 : 0;
    *link_found_out = lok;
    *link_err_out = lok ? 0 : errno;
    *link_mode_out = lok ? (int)lst.st_mode : 0;
    return ok;
#endif
}
/* btrc-runtime-helper:end __btrc_posix_stat_pair */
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
/* btrc-runtime-helper:begin __btrc_posix_hostname */
static int __btrc_posix_hostname(char* buffer, int capacity) {
#if defined(_WIN32)
    (void)buffer; (void)capacity;
    return -1;
#else
    if (buffer == NULL || capacity <= 1) return -1;
    if (gethostname(buffer, (size_t)(capacity - 1)) != 0) return -1;
    buffer[capacity - 1] = '\0';
    return 0;
#endif
}
/* btrc-runtime-helper:end __btrc_posix_hostname */
/* btrc-runtime-helper:begin __btrc_os_getcwd_result */
static int __btrc_os_getcwd_result(char* buffer, int capacity) {
    if (getcwd(buffer, (size_t)capacity) != NULL) return 0;
    return errno == ERANGE ? 1 : -1;
}
/* btrc-runtime-helper:end __btrc_os_getcwd_result */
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
/* btrc-runtime-helper:begin __btrc_os_program_name */
#if defined(__APPLE__)
#include <crt_externs.h>
#include <mach-o/dyld.h>
#endif
static char* __btrc_os_program_name(void) {
#if defined(_WIN32)
    return btrcWinProgramName();
#elif defined(__linux__)
    int open_flags = O_RDONLY;
#ifdef O_CLOEXEC
    open_flags |= O_CLOEXEC;
#endif
    int fd = open("/proc/self/cmdline", open_flags);
#ifndef O_CLOEXEC
    if (fd >= 0) (void)fcntl(fd, F_SETFD, FD_CLOEXEC);
#endif
    char* name = __btrc_os_linux_name(fd);
    if (fd >= 0) (void)close(fd);
    return name;
#elif defined(__APPLE__)
    char** arguments = *_NSGetArgv();
    if (arguments != NULL && arguments[0] != NULL)
        return __btrc_os_copy_argument(arguments[0]);
    uint32_t size = 0;
    (void)_NSGetExecutablePath(NULL, &size);
    if (size == 0 || size > 1048576u) return NULL;
    char* buffer = (char*)malloc((size_t)size);
    if (buffer == NULL) return NULL;
    if (_NSGetExecutablePath(buffer, &size) != 0) {
        free(buffer);
        return NULL;
    }
    return buffer;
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
/* btrc-runtime-helper:begin __btrc_apple_preferred_languages */
#if defined(__APPLE__)
#include <dlfcn.h>
#endif
static size_t __btrc_apple_preferred_languages(char* buf, size_t cap) {
    if (buf == NULL || cap == 0u) return 0u;
    buf[0] = '\0';
#if defined(__APPLE__)
    void* cf = dlopen("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation", RTLD_LAZY | RTLD_LOCAL);
    if (cf == NULL) return 0u;

    typedef const void* (*__btrc_cf_copy_preferred_fn)(void);
    typedef long (*__btrc_cf_array_count_fn)(const void*);
    typedef const void* (*__btrc_cf_array_value_fn)(const void*, long);
    typedef unsigned char (*__btrc_cf_string_cstr_fn)(const void*, char*, long, uint32_t);
    typedef void (*__btrc_cf_release_fn)(const void*);

    __btrc_cf_copy_preferred_fn copy_preferred = NULL;
    __btrc_cf_array_count_fn array_count = NULL;
    __btrc_cf_array_value_fn array_value = NULL;
    __btrc_cf_string_cstr_fn string_cstr = NULL;
    __btrc_cf_release_fn cf_release = NULL;

    void* sym_copy = dlsym(cf, "CFLocaleCopyPreferredLanguages");
    void* sym_count = dlsym(cf, "CFArrayGetCount");
    void* sym_value = dlsym(cf, "CFArrayGetValueAtIndex");
    void* sym_cstr = dlsym(cf, "CFStringGetCString");
    void* sym_release = dlsym(cf, "CFRelease");
    if (sym_copy == NULL || sym_count == NULL || sym_value == NULL || sym_cstr == NULL || sym_release == NULL)
        return 0u;
    memcpy(&copy_preferred, &sym_copy, sizeof(copy_preferred));
    memcpy(&array_count, &sym_count, sizeof(array_count));
    memcpy(&array_value, &sym_value, sizeof(array_value));
    memcpy(&string_cstr, &sym_cstr, sizeof(string_cstr));
    memcpy(&cf_release, &sym_release, sizeof(cf_release));

    const void* langs = copy_preferred();
    if (langs == NULL) return 0u;
    long count = array_count(langs);
    size_t used = 0u;
    for (long i = 0; i < count; i++) {
        const void* item = array_value(langs, i);
        if (item == NULL) continue;
        char tag[128];
        if (!string_cstr(item, tag, (long)sizeof(tag), 0x08000100u)) continue;
        if (!__btrc_os_append_language(buf, cap, &used, tag)) break;
    }
    cf_release(langs);
    return used;
#else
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
    if (pages > 0L && page_size > 0L) {
        return (unsigned long long)pages * (unsigned long long)page_size;
    }
    return 0ULL;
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
/* btrc-runtime-helper:begin __btrc_posix_desktop_open */
#if defined(__APPLE__)
#include <TargetConditionals.h>
#include <dlfcn.h>
#endif
#if defined(__linux__) && !defined(__ANDROID__)
static int __btrc_dbus_connect_session(void) {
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
}
#endif
static int __btrc_posix_desktop_open(const char* path, int reveal) {
    if (path == NULL || path[0] == '\0') return 0;
#if defined(__APPLE__) && !TARGET_OS_IPHONE
    char resolved[4096];
    if (realpath(path, resolved) == NULL) return 0;
    struct stat st;
    if (stat(resolved, &st) != 0) return 0;
    void* objc_lib = dlopen("/usr/lib/libobjc.A.dylib", RTLD_LAZY | RTLD_LOCAL);
    void* foundation_lib = dlopen("/System/Library/Frameworks/Foundation.framework/Foundation", RTLD_LAZY | RTLD_LOCAL);
    if (objc_lib == NULL || foundation_lib == NULL) return 0;
    void* get_class_sym = dlsym(objc_lib, "objc_getClass");
    void* sel_reg_sym = dlsym(objc_lib, "sel_registerName");
    void* msg_send_sym = dlsym(objc_lib, "objc_msgSend");
    if (get_class_sym == NULL || sel_reg_sym == NULL || msg_send_sym == NULL) return 0;
    typedef void* (*__btrc_objc_get_class_fn)(const char*);
    typedef void* (*__btrc_sel_reg_fn)(const char*);
    typedef void* (*__btrc_msg_id0_fn)(void*, void*);
    typedef void* (*__btrc_msg_id1_fn)(void*, void*, void*);
    typedef void* (*__btrc_msg_idcstr_fn)(void*, void*, const char*);
    typedef signed char (*__btrc_msg_bool0_fn)(void*, void*);
    typedef signed char (*__btrc_msg_bool1_fn)(void*, void*, void*);
    typedef void (*__btrc_msg_void0_fn)(void*, void*);
    typedef void (*__btrc_msg_void1_fn)(void*, void*, void*);
    __btrc_objc_get_class_fn get_class_fn = NULL;
    __btrc_sel_reg_fn sel_reg_fn = NULL;
    __btrc_msg_id0_fn msg_id0 = NULL;
    __btrc_msg_id1_fn msg_id1 = NULL;
    __btrc_msg_idcstr_fn msg_idcstr = NULL;
    __btrc_msg_bool0_fn msg_bool0 = NULL;
    __btrc_msg_bool1_fn msg_bool1 = NULL;
    __btrc_msg_void0_fn msg_void0 = NULL;
    __btrc_msg_void1_fn msg_void1 = NULL;
    memcpy(&get_class_fn, &get_class_sym, sizeof(get_class_fn));
    memcpy(&sel_reg_fn, &sel_reg_sym, sizeof(sel_reg_fn));
    memcpy(&msg_id0, &msg_send_sym, sizeof(msg_id0));
    memcpy(&msg_id1, &msg_send_sym, sizeof(msg_id1));
    memcpy(&msg_idcstr, &msg_send_sym, sizeof(msg_idcstr));
    memcpy(&msg_bool0, &msg_send_sym, sizeof(msg_bool0));
    memcpy(&msg_bool1, &msg_send_sym, sizeof(msg_bool1));
    memcpy(&msg_void0, &msg_send_sym, sizeof(msg_void0));
    memcpy(&msg_void1, &msg_send_sym, sizeof(msg_void1));
    void* pool_cls = get_class_fn("NSAutoreleasePool");
    void* str_cls = get_class_fn("NSString");
    void* url_cls = get_class_fn("NSURL");
    void* arr_cls = get_class_fn("NSArray");
    void* bundle_cls = get_class_fn("NSBundle");
    if (pool_cls == NULL || str_cls == NULL || url_cls == NULL || arr_cls == NULL || bundle_cls == NULL) return 0;
    void* pool = msg_id0(msg_id0(pool_cls, sel_reg_fn("alloc")), sel_reg_fn("init"));
    int ok = 0;
    void* ws_cls = get_class_fn("NSWorkspace");
    if (ws_cls == NULL) {
        void* appkit_path = msg_idcstr(str_cls, sel_reg_fn("stringWithUTF8String:"), "/System/Library/Frameworks/AppKit.framework");
        void* bundle = appkit_path != NULL ? msg_id1(bundle_cls, sel_reg_fn("bundleWithPath:"), appkit_path) : NULL;
        if (bundle != NULL && msg_bool0(bundle, sel_reg_fn("load")) != 0) ws_cls = get_class_fn("NSWorkspace");
    }
    if (ws_cls != NULL) {
        void* workspace = msg_id0(ws_cls, sel_reg_fn("sharedWorkspace"));
        void* path_str = msg_idcstr(str_cls, sel_reg_fn("stringWithUTF8String:"), resolved);
        void* file_url = path_str != NULL ? msg_id1(url_cls, sel_reg_fn("fileURLWithPath:"), path_str) : NULL;
        if (workspace != NULL && file_url != NULL) {
            if (reveal) {
                void* urls = msg_id1(arr_cls, sel_reg_fn("arrayWithObject:"), file_url);
                if (urls != NULL) {
                    msg_void1(workspace, sel_reg_fn("activateFileViewerSelectingURLs:"), urls);
                    ok = 1;
                }
            } else {
                ok = msg_bool1(workspace, sel_reg_fn("openURL:"), file_url) != 0 ? 1 : 0;
            }
        }
    }
    if (pool != NULL) msg_void0(pool, sel_reg_fn("drain"));
    return ok;
#elif defined(__linux__) && !defined(__ANDROID__)
    char resolved[4096];
    if (realpath(path, resolved) == NULL) return 0;
    int file_fd = -1;
    if (!reveal) {
        int flags = O_RDONLY;
#ifdef O_CLOEXEC
        flags |= O_CLOEXEC;
#endif
        file_fd = open(resolved, flags);
        if (file_fd < 0) return 0;
#ifndef O_CLOEXEC
        (void)fcntl(file_fd, F_SETFD, FD_CLOEXEC);
#endif
    }
    int bus_fd = __btrc_dbus_connect_session();
    int ok = bus_fd >= 0 && __btrc_os_bus_exchange(bus_fd, (unsigned int)geteuid(), file_fd, resolved);
    if (file_fd >= 0) close(file_fd);
    if (bus_fd >= 0) close(bus_fd);
    return ok;
#else
    (void)reveal;
    return 0;
#endif
}
/* btrc-runtime-helper:end __btrc_posix_desktop_open */
