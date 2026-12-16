/* Private protocol ordering and authorization state. Native lifecycle owners
 * mark preparation and record verification only after checking their resources;
 * these flags never substitute for image, path, ACL or record verification. */
#ifndef BTRC_WINDOWS_DAEMON_HANDSHAKE_H
#define BTRC_WINDOWS_DAEMON_HANDSHAKE_H

#include "windows_daemon_protocol.h"

typedef DaemonHandshake btrc_daemon_handshake;

#define btrc_daemon_handshake_clear daemonHandshakeClear
#define btrc_daemon_handshake_fail daemonHandshakeFail
#define btrc_daemon_handshake_start daemonHandshakeStart
#define btrc_daemon_token_matches daemonTokenMatches
#define btrc_daemon_handshake_message daemonHandshakeMessage
#define btrc_daemon_handshake_prepared daemonHandshakePrepared
#define btrc_daemon_handshake_record_verified daemonHandshakeRecordVerified
#define btrc_daemon_handshake_bootstrap_closed daemonHandshakeBootstrapClosed
#define btrc_daemon_handshake_can_run daemonHandshakeCanRun
#define btrc_daemon_handshake_result daemonHandshakeResult

#endif
