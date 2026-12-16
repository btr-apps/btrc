/* Private wire codec shared by the launcher and supervisor runtime owners.
 * Views borrow the complete frame buffer. No frame or view owns a HANDLE.
 * Transport ordering, deadlines, authentication and path policy are separate
 * from byte validation; a decoded COMMIT alone never authorizes execution. */
#ifndef BTRC_WINDOWS_DAEMON_PROTOCOL_H
#define BTRC_WINDOWS_DAEMON_PROTOCOL_H

#include <limits.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#include "windows_utf.h"

/* One provider owns the borrowed views, frame constants and ordering rules.
 * The native runtime and its standalone consumers keep their existing names. */
#define windows_utf8_next btrc_windows_utf8_next
#include "WindowsDaemonProtocol.generated.h"
#undef windows_utf8_next

typedef DaemonText btrc_daemon_text;
typedef DaemonVector btrc_daemon_vector;
typedef DaemonReader btrc_daemon_reader;
typedef DaemonFrame btrc_daemon_frame;
typedef DaemonInit btrc_daemon_init;
typedef DaemonWriter btrc_daemon_writer;

#define btrc_daemon_text_valid daemonTextValid
#define btrc_daemon_read daemonRead
#define btrc_daemon_read_integer daemonReadInteger
#define btrc_daemon_read_text daemonReadText
#define btrc_daemon_read_vector daemonReadVector
#define btrc_daemon_header daemonHeader
#define btrc_daemon_decode daemonDecode
#define btrc_daemon_write daemonWrite
#define btrc_daemon_write_integer daemonWriteInteger
#define btrc_daemon_write_text daemonWriteText
#define btrc_daemon_write_vector daemonWriteVector
#define btrc_daemon_begin daemonBegin
#define btrc_daemon_finish daemonFinish
#define btrc_daemon_encode_init daemonEncodeInit
#define btrc_daemon_encode_signal daemonEncodeSignal

#endif
