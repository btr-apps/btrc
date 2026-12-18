/* btrc-native-justification: abi - reads the window size through ioctl with a
 * struct winsize tail, which no variadic projection admits, and writes through
 * the C library's stderr stream, a macro over an SDK global no projection reaches. */
#ifndef BTRC_SYSTEM_TERMINAL_POSIX_H
#define BTRC_SYSTEM_TERMINAL_POSIX_H

/* The providers' hosted calls (fcntl, poll, sigaction, tcsetattr) may rely
 * on these declarations. */
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <termios.h>
#include <unistd.h>

static inline int btrcPosixTerminalSize(int *columns, int *rows) {
	struct winsize window;
	memset(&window, 0, sizeof(window));
	if (isatty(STDOUT_FILENO) != 1 || ioctl((int)STDOUT_FILENO, (unsigned long)TIOCGWINSZ, &window) != 0) {
		return 0;
	}
	if (window.ws_col == 0 || window.ws_row == 0) {
		return 0;
	}
	*columns = (int)window.ws_col;
	*rows = (int)window.ws_row;
	return 1;
}

static inline void btrcPosixTerminalWriteStderr(const char *text) {
	fputs(text ? text : "", stderr);
	fflush(stderr);
}

#endif
