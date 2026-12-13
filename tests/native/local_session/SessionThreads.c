/* The session core under ThreadSanitizer: four threads send notices on one end
 * while a fifth calls; the other end's reader answers the calls and checks
 * that every notice arrives whole and in each sender's order. */

#include "../../../src/stdlib/Net/IPC/Session.h"
#include "../../../src/stdlib/Net/IPC/SessionPlatform.h"

#include <pthread.h>
#include <stdio.h>
#include <string.h>

#define SENDERS 4
#define NOTICES 20000
#define CALLS 2000

static BtrcIpcSession *client;
static BtrcIpcSession *service;

static int bodyLength(int sender, int sequence) { return 8 + (sequence * 13 + sender * 7) % 300; }

static void body(char *out, int sender, int sequence, int length) {
	memcpy(out, &sender, sizeof sender);
	memcpy(out + 4, &sequence, sizeof sequence);
	for (int i = 8; i < length; i++) { out[i] = (char)(sender * 31 + sequence + i); }
}

static void *sendNotices(void *argument) {
	int sender = *(int *)argument;
	char payload[512];
	for (int sequence = 0; sequence < NOTICES; sequence++) {
		int length = bodyLength(sender, sequence);
		body(payload, sender, sequence, length);
		if (btrcIpcSessionSend(client, BTRC_IPC_SESSION_NOTICE, 1u, 0u, payload, length, NULL, 0, -1) != BTRC_IPC_SESSION_OK) { return (void *)1; }
	}
	return NULL;
}

static void *serve(void *argument) {
	(void)argument;
	int next[SENDERS] = {0};
	int answered = 0;
	char expected[512];
	while (answered < CALLS || next[0] + next[1] + next[2] + next[3] < SENDERS * NOTICES) {
		if (btrcIpcSessionReceive(service, 10000) != BTRC_IPC_SESSION_OK) { return (void *)1; }
		int kind = btrcIpcSessionMessageKind(service);
		int length = btrcIpcSessionMessageLength(service);
		const char *payload = btrcIpcSessionMessagePayload(service);
		if (kind == BTRC_IPC_SESSION_REQUEST) {
			unsigned int id = btrcIpcSessionMessageId(service);
			char copy[64];
			memcpy(copy, payload, (size_t)length);
			btrcIpcSessionRelease(service);
			if (btrcIpcSessionSend(service, BTRC_IPC_SESSION_REPLY, 2u, id, copy, length, NULL, 0, -1) != BTRC_IPC_SESSION_OK) { return (void *)1; }
			answered++;
			continue;
		}
		int sender = 0;
		int sequence = 0;
		memcpy(&sender, payload, sizeof sender);
		memcpy(&sequence, payload + 4, sizeof sequence);
		if (sender < 0 || sender >= SENDERS || sequence != next[sender] || length != bodyLength(sender, sequence)) { return (void *)1; }
		body(expected, sender, sequence, length);
		if (memcmp(expected, payload, (size_t)length) != 0) { return (void *)1; }
		next[sender]++;
		btrcIpcSessionRelease(service);
	}
	return NULL;
}

/* Holding the reservation ourselves removes all timing races from the
 * contended poll and short-deadline checks. */
static int testReservation(void) {
	BtrcIpcLock *gate = btrcIpcPlatformLockOpen();
	if (!gate || !btrcIpcPlatformLock(gate, -1)) { return 0; }
	if (btrcIpcPlatformLock(gate, 0) || btrcIpcPlatformLock(gate, 5)) { return 0; }
	btrcIpcPlatformUnlock(gate);
	if (!btrcIpcPlatformLock(gate, 0)) { return 0; }
	btrcIpcPlatformUnlock(gate);
	btrcIpcPlatformLockClose(gate);
	return 1;
}

int main(void) {
	if (!testReservation()) { return 1; }
	int first = -1;
	int second = -1;
	int error = 0;
	if (btrcIpcSessionPairDescriptors(&first, &second, &error) != 0) { return 1; }
	client = btrcIpcSessionOpen(first, 4096, 0);
	service = btrcIpcSessionOpen(second, 4096, 0);
	if (client == NULL || service == NULL) { return 1; }
	pthread_t senders[SENDERS];
	int indexes[SENDERS];
	pthread_t server;
	pthread_create(&server, NULL, serve, NULL);
	for (int i = 0; i < SENDERS; i++) {
		indexes[i] = i;
		pthread_create(&senders[i], NULL, sendNotices, &indexes[i]);
	}
	/* Calls from this thread: the only reader of `client`. */
	int failed = 0;
	for (int call = 0; call < CALLS && !failed; call++) {
		unsigned int id = btrcIpcSessionNextId(client);
		if (btrcIpcSessionSend(client, BTRC_IPC_SESSION_REQUEST, 3u, id, (const char *)&call, (int)sizeof call, NULL, 0, -1) != BTRC_IPC_SESSION_OK) { failed = 1; }
		if (!failed && btrcIpcSessionAwaitReply(client, id, 10000) != BTRC_IPC_SESSION_OK) { failed = 1; }
		int echoed = -1;
		if (!failed) { memcpy(&echoed, btrcIpcSessionMessagePayload(client), sizeof echoed); }
		if (!failed && echoed != call) { failed = 1; }
	}
	void *result = NULL;
	for (int i = 0; i < SENDERS; i++) {
		pthread_join(senders[i], &result);
		failed |= result != NULL;
	}
	pthread_join(server, &result);
	failed |= result != NULL;
	btrcIpcSessionClose(client);
	btrcIpcSessionClose(service);
	if (failed) {
		fprintf(stderr, "FAIL\n");
		return 1;
	}
	printf("PASS: %d notices from %d threads in order and %d calls answered\n", SENDERS * NOTICES, SENDERS, CALLS);
	return 0;
}
