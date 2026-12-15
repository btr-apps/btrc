#pragma once

#include <winsock2.h>
#include <windows.h>
#include <stdlib.h>

#ifndef SIO_AF_UNIX_GETPEERPID
#define SIO_AF_UNIX_GETPEERPID _WSAIOR(IOC_VENDOR, 256)
#endif

/* The user SID of a process's token, allocated; NULL when it cannot be read. */
static inline TOKEN_USER *btrcIpcProcessUser(HANDLE process) {
	HANDLE token = NULL;
	if (!OpenProcessToken(process, TOKEN_QUERY, &token)) { return NULL; }
	DWORD needed = 0;
	GetTokenInformation(token, TokenUser, NULL, 0, &needed);
	TOKEN_USER *user = needed > 0 ? (TOKEN_USER *)malloc(needed) : NULL;
	if (user != NULL && !GetTokenInformation(token, TokenUser, user, needed, &needed)) {
		free(user);
		user = NULL;
	}
	CloseHandle(token);
	return user;
}

/* The peer's process, opened to check its account. Only sessions also
 * request access to duplicate handles into the process. */
static inline HANDLE btrcIpcPeerProcess(SOCKET socketHandle, DWORD access, int *foreign) {
	*foreign = 0;
	DWORD pid = 0;
	DWORD returned = 0;
	if (WSAIoctl(socketHandle, SIO_AF_UNIX_GETPEERPID, NULL, 0, &pid, sizeof pid, &returned, NULL, NULL) != 0 || pid == 0) { return NULL; }
	HANDLE process = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | access, FALSE, pid);
	if (process == NULL && access != 0) { process = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, pid); }
	if (process == NULL) { return NULL; }
	TOKEN_USER *mine = btrcIpcProcessUser(GetCurrentProcess());
	TOKEN_USER *theirs = btrcIpcProcessUser(process);
	int same = mine != NULL && theirs != NULL && EqualSid(mine->User.Sid, theirs->User.Sid);
	free(mine);
	free(theirs);
	if (!same) {
		*foreign = 1;
		CloseHandle(process);
		return NULL;
	}
	return process;
}
