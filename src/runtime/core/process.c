/* btrc-native-justification: abi — these leaves fill and read target records (rlimit, sigaction, sigset_t, kevent, stat, dirent, posix_spawn state), pass argv vectors to exec and decode wait status macros, which no runtime projection expresses yet. */
/* ProcessPolicy.btrc owns the launch sequencing, descriptor sweeps, signal
 * reset order and status reporting. Each leaf here is one target call. */
/* btrc-runtime-helper:begin __btrc_process_native_limit */
#if defined(__APPLE__)
#include <sys/sysctl.h>
#endif
static unsigned long long __btrc_process_native_limit(int maximum, int unavailable, int invalid) {
    struct rlimit limit;
    if (getrlimit(RLIMIT_NOFILE, &limit) != 0) return (unsigned long long)unavailable;
#if defined(__APPLE__)
    if (limit.rlim_max == RLIM_INFINITY || limit.rlim_max > (rlim_t)maximum) {
        int bound = 0;
        size_t size = sizeof(bound);
        if (sysctlbyname("kern.maxfilesperproc", &bound, &size, NULL, (size_t)0) != 0
                || size != sizeof(bound) || bound < 3) return (unsigned long long)invalid;
        return (unsigned long long)bound;
    }
#else
    (void)maximum; (void)invalid;
#endif
    return limit.rlim_max == RLIM_INFINITY ? ~0ULL : (unsigned long long)limit.rlim_max;
}
/* btrc-runtime-helper:end __btrc_process_native_limit */
/* btrc-runtime-helper:begin __btrc_process_close_native */
#if defined(__linux__)
#include <sys/syscall.h>
#endif
#if defined(__linux__) && defined(SYS_close_range)
extern long syscall(long number, ...);
#endif
static int __btrc_process_close_native(unsigned int first, unsigned int last) {
#if defined(__linux__) && defined(SYS_close_range)
    return syscall((long)SYS_close_range, first, last, 0U) == 0L ? 0 : -1;
#else
    (void)first; (void)last;
    return -1;
#endif
}
/* btrc-runtime-helper:end __btrc_process_close_native */
/* btrc-runtime-helper:begin __btrc_process_close_one */
static int __btrc_process_close_one(int descriptor) {
    return close(descriptor) == 0 || errno == EBADF ? 0 : -1;
}
/* btrc-runtime-helper:end __btrc_process_close_one */
/* btrc-runtime-helper:begin __btrc_process_bad_preservation */
static int __btrc_process_bad_preservation(void) {
    errno = EINVAL;
    return -1;
}
/* btrc-runtime-helper:end __btrc_process_bad_preservation */
/* btrc-runtime-helper:begin __btrc_close_descriptors_from */
static int __btrc_close_descriptors_from(int bound) {
#if defined(__FreeBSD__) || defined(__OpenBSD__) || defined(__NetBSD__) || defined(__DragonFly__)
    closefrom(3);
    return 0;
#else
    return __btrc_close_descriptor_range(3U, ~0U, bound);
#endif
}
/* btrc-runtime-helper:end __btrc_close_descriptors_from */
/* btrc-runtime-helper:begin __btrc_process_cloexec */
static int __btrc_process_cloexec(int descriptor) {
    int flags = fcntl(descriptor, F_GETFD, 0);
    if (flags < 0) return -1;
    return fcntl(descriptor, F_SETFD, flags | FD_CLOEXEC);
}
/* btrc-runtime-helper:end __btrc_process_cloexec */
/* btrc-runtime-helper:begin __btrc_process_dup_cloexec */
static int __btrc_process_dup_cloexec(int descriptor) {
    return fcntl(descriptor, F_DUPFD_CLOEXEC, 3);
}
/* btrc-runtime-helper:end __btrc_process_dup_cloexec */
/* btrc-runtime-helper:begin __btrc_process_close_error */
static int __btrc_process_close_error(int descriptor) {
    return close(descriptor) == 0 ? 0 : errno;
}
/* btrc-runtime-helper:end __btrc_process_close_error */
/* btrc-runtime-helper:begin __btrc_process_restore_error */
static int __btrc_process_restore_error(int error) {
    errno = error;
    return -1;
}
/* btrc-runtime-helper:end __btrc_process_restore_error */
/* btrc-runtime-helper:begin __btrc_process_fd_action */
#if defined(__APPLE__)
#include <spawn.h>
#endif
static int __btrc_process_fd_action(void* destination, int source, int target) {
    /* destination is NULL on the fork path, else posix_spawn_file_actions_t. */
#if defined(__APPLE__) && defined(POSIX_SPAWN_CLOEXEC_DEFAULT)
    if (destination == NULL) return dup2(source, target) < 0 ? -1 : 0;
    posix_spawn_file_actions_t* actions = (posix_spawn_file_actions_t*)destination;
    if (target < 0) return posix_spawn_file_actions_addclose(actions, source);
    if (source < 0) return posix_spawn_file_actions_addinherit_np(actions, target);
    return posix_spawn_file_actions_adddup2(actions, source, target);
#elif defined(__linux__)
    (void)destination;
    return dup2(source, target) < 0 ? -1 : 0;
#else
    (void)destination; (void)source; (void)target;
    return -1;
#endif
}
/* btrc-runtime-helper:end __btrc_process_fd_action */
/* btrc-runtime-helper:begin __btrc_process_signal_default */
static int __btrc_process_signal_default(int number) {
    struct sigaction current;
    if (sigaction(number, NULL, &current) != 0) return errno == EINVAL ? 0 : -1;
    if (current.sa_handler == SIG_DFL) return 0;
    /* exec retains SIG_IGN, so ignored signals need resetting too. */
    struct sigaction reset;
    memset(&reset, 0, sizeof(reset));
    reset.sa_handler = SIG_DFL;
    if (sigemptyset(&reset.sa_mask) != 0 || sigaction(number, &reset, NULL) != 0)
        return errno == EINVAL ? 0 : -1;
    return 0;
}
/* btrc-runtime-helper:end __btrc_process_signal_default */
/* btrc-runtime-helper:begin __btrc_process_watch_register */
#if defined(__APPLE__)
#include <sys/event.h>
#endif
static int __btrc_process_watch_register(int queue, int process) {
#if defined(__APPLE__)
    struct kevent event;
    EV_SET(&event, (uintptr_t)process, EVFILT_PROC, EV_ADD | EV_ONESHOT, NOTE_EXIT, 0, NULL);
    return kevent(queue, &event, 1, NULL, 0, NULL);
#else
    (void)queue; (void)process;
    return -1;
#endif
}
/* btrc-runtime-helper:end __btrc_process_watch_register */
/* btrc-runtime-helper:begin __btrc_process_watch_event */
#if defined(__APPLE__)
#include <sys/event.h>
#endif
static int __btrc_process_watch_event(int queue, int grace_ns) {
#if defined(__APPLE__)
    struct timespec grace = {0, grace_ns};
    struct kevent event;
    int status = kevent(queue, NULL, 0, &event, 1, grace_ns < 0 ? NULL : &grace);
    if (status < 0) return errno == EINTR ? -2 : -1;
    return status == 0 ? 0 : (int)event.ident;
#else
    (void)queue; (void)grace_ns;
    return -1;
#endif
}
/* btrc-runtime-helper:end __btrc_process_watch_event */
/* btrc-runtime-helper:begin __btrc_process_watch_signal */
static int __btrc_process_watch_signal(int process, int force) {
    return kill((pid_t)process, force ? SIGKILL : SIGTERM) != 0 && errno == ESRCH;
}
/* btrc-runtime-helper:end __btrc_process_watch_signal */
/* btrc-runtime-helper:begin __btrc_process_write_native */
static int __btrc_process_write_native(int descriptor, int value, int width) {
    unsigned char byte = (unsigned char)value;
    const void* buffer = width == 1 ? (const void*)&byte : (const void*)&value;
    ssize_t written = write(descriptor, buffer, width == 1 ? sizeof(byte) : sizeof(value));
    return written < 0 && errno == EINTR ? -2 : (int)written;
}
/* btrc-runtime-helper:end __btrc_process_write_native */
/* btrc-runtime-helper:begin __btrc_process_wait_native */
static int __btrc_process_wait_native(int child) {
    return waitpid((pid_t)child, NULL, 0) < (pid_t)0 && errno == EINTR;
}
/* btrc-runtime-helper:end __btrc_process_wait_native */
/* btrc-runtime-helper:begin __btrc_process_read_native */
static BtrcStatusRead __btrc_process_read_native(int descriptor, int width) {
    unsigned char byte = 0;
    int value = 0;
    ssize_t got = width == 1 ? read(descriptor, &byte, sizeof(byte)) : read(descriptor, &value, sizeof(value));
    BtrcStatusRead status = {got < 0 && errno == EINTR ? -2 : (int)got, width == 1 ? (int)byte : value};
    return status;
}
/* btrc-runtime-helper:end __btrc_process_read_native */
/* btrc-runtime-helper:begin __btrc_process_spawn_directory */
static int __btrc_process_spawn_directory(void* actions, const char* directory) {
#if defined(__APPLE__) && defined(POSIX_SPAWN_CLOEXEC_DEFAULT)
#if defined(__MAC_OS_X_VERSION_MIN_REQUIRED) && defined(__MAC_26_0) \
        && __MAC_OS_X_VERSION_MIN_REQUIRED >= __MAC_26_0
    return posix_spawn_file_actions_addchdir((posix_spawn_file_actions_t*)actions, directory);
#else
    return posix_spawn_file_actions_addchdir_np((posix_spawn_file_actions_t*)actions, directory);
#endif
#else
    (void)actions;
    return chdir(directory);
#endif
}
/* btrc-runtime-helper:end __btrc_process_spawn_directory */
/* btrc-runtime-helper:begin __btrc_process_actions_init */
#define __btrc_process_actions_init posix_spawn_file_actions_init
/* btrc-runtime-helper:end __btrc_process_actions_init */
/* btrc-runtime-helper:begin __btrc_process_attributes_init */
#define __btrc_process_attributes_init posix_spawnattr_init
/* btrc-runtime-helper:end __btrc_process_attributes_init */
/* btrc-runtime-helper:begin __btrc_process_actions_destroy */
#define __btrc_process_actions_destroy posix_spawn_file_actions_destroy
/* btrc-runtime-helper:end __btrc_process_actions_destroy */
/* btrc-runtime-helper:begin __btrc_process_attributes_destroy */
#define __btrc_process_attributes_destroy posix_spawnattr_destroy
/* btrc-runtime-helper:end __btrc_process_attributes_destroy */
/* btrc-runtime-helper:begin __btrc_process_apple_start */
static BtrcSpawnResult __btrc_process_apple_start(BtrcProcessLaunch launch,
        void* files, void* options) {
    BtrcSpawnResult result = {0, -1};
#if defined(POSIX_SPAWN_CLOEXEC_DEFAULT)
    posix_spawn_file_actions_t* actions = (posix_spawn_file_actions_t*)files;
    posix_spawnattr_t* attributes = (posix_spawnattr_t*)options;
    int error = posix_spawnattr_setpgroup(attributes, (pid_t)0);
    sigset_t defaults;
    if (error == 0 && sigfillset(&defaults) != 0) error = errno;
    if (error == 0) error = posix_spawnattr_setsigdefault(attributes, &defaults);
    if (error == 0) error = posix_spawnattr_setflags(attributes,
        (short)(POSIX_SPAWN_CLOEXEC_DEFAULT | POSIX_SPAWN_SETPGROUP | POSIX_SPAWN_SETSIGDEF));
    pid_t child = -1;
    if (error == 0) error = posix_spawn(&child, launch.executable, actions, attributes,
        (char* const*)launch.argv, (char* const*)launch.envp);
    result.error = error;
    result.child = (int)child;
    return result;
#else
    (void)launch; (void)files; (void)options;
    result.error = ENOTSUP;
    return result;
#endif
}
/* btrc-runtime-helper:end __btrc_process_apple_start */
/* btrc-runtime-helper:begin __btrc_process_current_pid */
#define __btrc_process_current_pid getpid
/* btrc-runtime-helper:end __btrc_process_current_pid */
/* btrc-runtime-helper:begin __btrc_process_fork */
#define __btrc_process_fork fork
/* btrc-runtime-helper:end __btrc_process_fork */
/* btrc-runtime-helper:begin __btrc_process_child_exit */
#define __btrc_process_child_exit _exit
/* btrc-runtime-helper:end __btrc_process_child_exit */
/* btrc-runtime-helper:begin __btrc_process_monitor_sink */
static int __btrc_process_monitor_sink(void) {
    (void)setsid();
    return open("/dev/null", O_RDWR);
}
/* btrc-runtime-helper:end __btrc_process_monitor_sink */
/* btrc-runtime-helper:begin __btrc_process_monitor_queue */
#define __btrc_process_monitor_queue kqueue
/* btrc-runtime-helper:end __btrc_process_monitor_queue */
/* btrc-runtime-helper:begin __btrc_process_pipe */
static BtrcDescriptorPair __btrc_process_pipe(void) {
    int ends[2] = {-1, -1};
    BtrcDescriptorPair pair = {pipe(ends), ends[0], ends[1]};
    return pair;
}
/* btrc-runtime-helper:end __btrc_process_pipe */
/* btrc-runtime-helper:begin __btrc_process_set_group */
static int __btrc_process_set_group(int process) {
    return setpgid((pid_t)process, (pid_t)process);
}
/* btrc-runtime-helper:end __btrc_process_set_group */
/* btrc-runtime-helper:begin __btrc_process_arm_parent_watch */
#include <sys/prctl.h>
static int __btrc_process_arm_parent_watch(void) {
    return prctl(PR_SET_PDEATHSIG, SIGTERM) == 0 ? (int)getppid() : -1;
}
/* btrc-runtime-helper:end __btrc_process_arm_parent_watch */
/* btrc-runtime-helper:begin __btrc_process_execve */
static int __btrc_process_execve(const char* executable, void* argv, void* envp) {
    return execve(executable, (char* const*)argv, (char* const*)envp);
}
/* btrc-runtime-helper:end __btrc_process_execve */
/* btrc-runtime-helper:begin __btrc_process_last_error */
static int __btrc_process_last_error(void) {
    return errno;
}
/* btrc-runtime-helper:end __btrc_process_last_error */
/* btrc-runtime-helper:begin __btrc_process_signal_limit */
static int __btrc_process_signal_limit(void) {
    return NSIG;
}
/* btrc-runtime-helper:end __btrc_process_signal_limit */
/* btrc-runtime-helper:begin __btrc_posix_spawn_cloexec */
#if defined(__APPLE__)
#include <spawn.h>
#endif
static pid_t __btrc_posix_spawn_cloexec(
        const char* executable, char** argv, char** envp,
        const char* cwd, int stdout_source, int stderr_source,
        int stdin_source, int combine_stderr, int inherit_stdin,
        int inherit_stdout, int inherit_stderr) {
    BtrcProcessLaunch launch = {executable, argv, envp, cwd, stdout_source,
        stderr_source, stdin_source, combine_stderr, inherit_stdin, inherit_stdout, inherit_stderr};
#if defined(__APPLE__) && defined(POSIX_SPAWN_CLOEXEC_DEFAULT)
    posix_spawn_file_actions_t actions;
    posix_spawnattr_t attributes;
    return (pid_t)__btrc_process_spawn_apple(launch, &actions, &attributes);
#elif defined(__linux__)
    return (pid_t)__btrc_process_spawn_linux(launch, EPERM, ENOEXEC);
#else
    (void)launch;
    return (pid_t)-2;
#endif
}
/* btrc-runtime-helper:end __btrc_posix_spawn_cloexec */
/* btrc-runtime-helper:begin __btrc_process_descriptors_supported */
static int __btrc_process_descriptors_supported(void) {
#if defined(__linux__)
    return 1;
#else
    return 0;
#endif
}
/* btrc-runtime-helper:end __btrc_process_descriptors_supported */
/* btrc-runtime-helper:begin __btrc_process_descriptor_observe */
/* stat layout, mode predicates and errno values belong to the target. */
static BtrcDescriptorObservation __btrc_process_descriptor_observe(int descriptor) {
#if defined(__linux__)
    struct stat status;
    if (fstat(descriptor, &status) != 0) return (BtrcDescriptorObservation){.error = errno};
    return (BtrcDescriptorObservation){
        .regular = S_ISREG(status.st_mode), .directory = S_ISDIR(status.st_mode),
        .denied = EACCES, .notDirectory = ENOTDIR
    };
#else
    (void)descriptor;
    return (BtrcDescriptorObservation){.error = ENOTSUP};
#endif
}
/* btrc-runtime-helper:end __btrc_process_descriptor_observe */
/* btrc-runtime-helper:begin __btrc_enter_working_directory_descriptor */
static int __btrc_enter_working_directory_descriptor(int descriptor) {
#if defined(__linux__)
    return fchdir(descriptor);
#else
    (void)descriptor;
    errno = ENOTSUP;
    return -1;
#endif
}
/* btrc-runtime-helper:end __btrc_enter_working_directory_descriptor */
/* btrc-runtime-helper:begin __btrc_exec_signal_guard_begin */
/* The saved mask travels by value in BtrcSignalGuard.mask. */
_Static_assert(sizeof(sigset_t) <= sizeof(((BtrcSignalGuard*)0)->mask), "sigset_t fits BtrcSignalGuard");
static BtrcSignalGuard __btrc_exec_signal_guard_begin(void) {
    BtrcSignalGuard guard;
    memset(&guard, 0, sizeof(guard));
    sigset_t blocked;
    sigset_t previous;
    if (sigfillset(&blocked) != 0) { guard.status = -1; return guard; }
    int error = pthread_sigmask(SIG_BLOCK, &blocked, &previous);
    if (error != 0) { errno = error; guard.status = -1; return guard; }
    memcpy(guard.mask, &previous, sizeof(previous));
    return guard;
}
/* btrc-runtime-helper:end __btrc_exec_signal_guard_begin */
/* btrc-runtime-helper:begin __btrc_exec_signal_guard_parent_end */
static int __btrc_exec_signal_guard_parent_end(BtrcSignalGuard guard) {
    if (guard.status != 0) { errno = EINVAL; return -1; }
    sigset_t previous;
    memcpy(&previous, guard.mask, sizeof(previous));
    int error = pthread_sigmask(SIG_SETMASK, &previous, NULL);
    if (error != 0) { errno = error; return -1; }
    return 0;
}
/* btrc-runtime-helper:end __btrc_exec_signal_guard_parent_end */
/* btrc-runtime-helper:begin __btrc_exec_signal_mask_restore */
/* Child side only: after fork the process has one thread. */
static int __btrc_exec_signal_mask_restore(BtrcSignalGuard guard) {
    if (guard.status != 0) { errno = EINVAL; return -1; }
    sigset_t previous;
    memcpy(&previous, guard.mask, sizeof(previous));
    return sigprocmask(SIG_SETMASK, &previous, NULL) != 0 ? -1 : 0;
}
/* btrc-runtime-helper:end __btrc_exec_signal_mask_restore */
/* btrc-runtime-helper:begin __btrc_exec_executable_descriptor */
static int __btrc_exec_executable_descriptor(
        int descriptor, char** argv, char** envp) {
#if defined(__linux__)
    return fexecve(descriptor, argv, envp);
#else
    (void)descriptor; (void)argv; (void)envp;
    errno = ENOTSUP;
    return -1;
#endif
}
/* btrc-runtime-helper:end __btrc_exec_executable_descriptor */
/* btrc-runtime-helper:begin __btrc_process_terminal_absent */
static int __btrc_process_terminal_absent(void) {
    errno = ENOTTY;
    return -1;
}
/* btrc-runtime-helper:end __btrc_process_terminal_absent */
/* btrc-runtime-helper:begin __btrc_terminal_foreground_group */
static pid_t __btrc_terminal_foreground_group(int descriptor) {
    if (descriptor < 0) { errno = EBADF; return (pid_t)-1; }
    return tcgetpgrp(descriptor);
}
/* btrc-runtime-helper:end __btrc_terminal_foreground_group */
/* btrc-runtime-helper:begin __btrc_terminal_adopt_foreground */
/* tcsetpgrp from a background process group raises SIGTTOU at the caller, so
 * the disposition is suppressed across the handoff and restored afterwards.
 * Only async-signal-safe calls are used: the child branch runs this after fork
 * and before execve. */
static int __btrc_terminal_adopt_foreground(int descriptor, pid_t group) {
    struct sigaction ignored;
    struct sigaction previous;
    int result;
    int saved;
    if (descriptor < 0 || group <= (pid_t)0) { errno = EINVAL; return -1; }
    memset(&ignored, 0, sizeof(ignored));
    ignored.sa_handler = SIG_IGN;
    if (sigemptyset(&ignored.sa_mask) != 0) return -1;
    if (sigaction(SIGTTOU, &ignored, &previous) != 0) return -1;
    result = tcsetpgrp(descriptor, group);
    saved = errno;
    if (sigaction(SIGTTOU, &previous, NULL) != 0) return -1;
    errno = saved;
    return result;
}
/* btrc-runtime-helper:end __btrc_terminal_adopt_foreground */
/* btrc-runtime-helper:begin __btrc_process_thread_entry */
static int __btrc_process_thread_entry(void* tasks) {
#if defined(__linux__) || defined(__ANDROID__)
    errno = 0;
    struct dirent* entry = readdir((DIR*)tasks);
    if (entry == NULL) return errno == 0 ? 0 : -1;
    return (unsigned char)entry->d_name[0];
#else
    (void)tasks;
    return -1;
#endif
}
/* btrc-runtime-helper:end __btrc_process_thread_entry */
/* btrc-runtime-helper:begin __btrc_linux_process_thread_count */
static int __btrc_linux_process_thread_count(void) {
#if defined(__linux__) || defined(__ANDROID__)
    DIR* tasks = opendir("/proc/self/task");
    if (tasks == NULL) return -1;
    int count = __btrc_process_count_threads(tasks);
    (void)closedir(tasks);
    return count;
#else
    return -1;
#endif
}
/* btrc-runtime-helper:end __btrc_linux_process_thread_count */
/* btrc-runtime-helper:begin __btrc_apple_process_thread_count */
#if defined(__APPLE__)
#include <libproc.h>
#include <sys/proc_info.h>
#endif
static int __btrc_apple_process_thread_count(void) {
#if defined(__APPLE__)
    struct proc_taskinfo info;
    int size = (int)sizeof(struct proc_taskinfo);
    if ((int)proc_pidinfo(getpid(), (int)PROC_PIDTASKINFO, 0ULL, &info, size) != size)
        return -1;
    return (int)info.pti_threadnum;
#else
    return -1;
#endif
}
/* btrc-runtime-helper:end __btrc_apple_process_thread_count */
/* btrc-runtime-helper:begin __btrc_posix_send_nosigpipe */
static ssize_t __btrc_posix_send_nosigpipe(int descriptor, const void* data, size_t count) {
#if defined(_WIN32)
    (void)descriptor; (void)data; (void)count;
    errno = ENOSYS;
    return (ssize_t)-1;
#elif defined(MSG_NOSIGNAL)
    return send(descriptor, data, count, MSG_NOSIGNAL);
#else
    return send(descriptor, data, count, 0);
#endif
}
/* btrc-runtime-helper:end __btrc_posix_send_nosigpipe */
/* btrc-runtime-helper:begin __btrc_posix_descriptor_limit_bound */
static int __btrc_posix_descriptor_limit_bound(void) {
#if defined(_WIN32)
    return -1;
#else
    struct rlimit limit;
    if (getrlimit(RLIMIT_NOFILE, &limit) != 0) return -1;
    return __btrc_process_scan_bound(limit.rlim_max, RLIM_INFINITY, 1048576);
#endif
}
/* btrc-runtime-helper:end __btrc_posix_descriptor_limit_bound */
/* btrc-runtime-helper:begin __btrc_posix_environ */
static char** __btrc_posix_environ(void) {
#if defined(_WIN32)
    return NULL;
#else
    extern char** environ;
    return environ;
#endif
}
/* btrc-runtime-helper:end __btrc_posix_environ */
/* btrc-runtime-helper:begin __btrc_posix_exit_code */
static int __btrc_posix_exit_code(int raw) {
#if defined(_WIN32)
    return raw;
#else
    return __btrc_process_exit_status(raw, WIFEXITED(raw), WEXITSTATUS(raw),
        WIFSIGNALED(raw) ? WTERMSIG(raw) : 0);
#endif
}
/* btrc-runtime-helper:end __btrc_posix_exit_code */
/* btrc-runtime-helper:begin __btrc_posix_terminating_signal */
static int __btrc_posix_terminating_signal(int raw) {
#if defined(_WIN32)
    (void)raw;
    return 0;
#else
    if (raw == -1 || !WIFSIGNALED(raw)) return 0;
    return WTERMSIG(raw);
#endif
}
/* btrc-runtime-helper:end __btrc_posix_terminating_signal */
/* btrc-runtime-helper:begin __btrc_posix_suppress_sigpipe */
static void __btrc_posix_suppress_sigpipe(int descriptor) {
#if defined(__APPLE__)
    if (descriptor >= 0) fcntl(descriptor, F_SETNOSIGPIPE, 1);
#else
    (void)descriptor;
#endif
}
/* btrc-runtime-helper:end __btrc_posix_suppress_sigpipe */
/* btrc-runtime-helper:begin __btrc_posix_write_no_sigpipe */
static ssize_t __btrc_posix_write_no_sigpipe(int descriptor, const char* data, size_t count) {
#if defined(_WIN32)
    (void)descriptor; (void)data; (void)count;
    errno = ENOSYS;
    return (ssize_t)-1;
#elif defined(__APPLE__)
    return write(descriptor, data, count);
#else
    int pipe_signal = (int)SIGPIPE;
    sigset_t pipe_mask;
    sigset_t previous_mask;
    sigset_t pending_before;
    sigemptyset(&pipe_mask);
    sigaddset(&pipe_mask, pipe_signal);
    int was_pending = 0;
    if (sigpending(&pending_before) == 0) {
        was_pending = sigismember(&pending_before, pipe_signal) == 1 ? 1 : 0;
    }
    int masked = pthread_sigmask(SIG_BLOCK, &pipe_mask, &previous_mask) == 0 ? 1 : 0;
    ssize_t written = write(descriptor, data, count);
    int saved_errno = errno;
    if (written < (ssize_t)0 && saved_errno == EPIPE && !was_pending) {
        sigset_t pending_after;
        if (sigpending(&pending_after) == 0 && sigismember(&pending_after, pipe_signal) == 1) {
            int consumed = 0;
            sigwait(&pipe_mask, &consumed);
        }
    }
    if (masked) {
        pthread_sigmask(SIG_SETMASK, &previous_mask, NULL);
    }
    errno = saved_errno;
    return written;
#endif
}
/* btrc-runtime-helper:end __btrc_posix_write_no_sigpipe */
/* btrc-runtime-helper:begin __btrc_posix_poll */
static int __btrc_posix_poll(struct pollfd* fds, nfds_t count, int timeout_ms) {
#if defined(_WIN32)
    (void)fds; (void)count; (void)timeout_ms;
    errno = ENOSYS;
    return -1;
#else
    return poll(fds, count, timeout_ms);
#endif
}
/* btrc-runtime-helper:end __btrc_posix_poll */
/* btrc-runtime-helper:begin __btrc_posix_wait4 */
static pid_t __btrc_posix_wait4(pid_t pid, int* status, int options, struct rusage* usage) {
#if defined(_WIN32)
    (void)pid; (void)status; (void)options; (void)usage;
    errno = ENOSYS;
    return (pid_t)-1;
#else
    return wait4(pid, status, options, usage);
#endif
}
/* btrc-runtime-helper:end __btrc_posix_wait4 */
/* btrc-runtime-helper:begin __btrc_posix_online_cpus */
static long __btrc_posix_online_cpus(void) {
#if defined(_WIN32)
    return 1L;
#else
    return sysconf(_SC_NPROCESSORS_ONLN);
#endif
}
/* btrc-runtime-helper:end __btrc_posix_online_cpus */
