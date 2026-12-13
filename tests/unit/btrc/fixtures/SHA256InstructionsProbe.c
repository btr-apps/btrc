/* Checks Crypto/Hash/Hardware/SHA256Instructions.h against a plain C SHA-256.
 *
 *   probe available     prints 1 when this CPU and build hash with the instructions
 *   probe compare       every length 0..1100 at every alignment 0..15, and 100
 *                       random lengths up to 1 MiB at alignments 0..2, all with
 *                       pseudo-random contents
 *   probe file PATH     prints the instructions' digest of PATH's bytes
 */
#include "../../../../src/stdlib/Crypto/Hash/Hardware/SHA256Instructions.h"

#include <stdio.h>
#include <stdlib.h>

static uint32_t rotate(uint32_t value, int count) { return (value >> count) | (value << (32 - count)); }

static void referenceBlock(uint32_t state[8], const unsigned char* block) {
	uint32_t words[64];
	for (int index = 0; index < 16; index++) {
		words[index] = ((uint32_t)block[4 * index] << 24) | ((uint32_t)block[4 * index + 1] << 16) | ((uint32_t)block[4 * index + 2] << 8) | (uint32_t)block[4 * index + 3];
	}
	for (int index = 16; index < 64; index++) {
		uint32_t sigma0 = rotate(words[index - 15], 7) ^ rotate(words[index - 15], 18) ^ (words[index - 15] >> 3);
		uint32_t sigma1 = rotate(words[index - 2], 17) ^ rotate(words[index - 2], 19) ^ (words[index - 2] >> 10);
		words[index] = words[index - 16] + sigma0 + words[index - 7] + sigma1;
	}
	uint32_t a = state[0], b = state[1], c = state[2], d = state[3], e = state[4], f = state[5], g = state[6], h = state[7];
	for (int index = 0; index < 64; index++) {
		uint32_t t1 = h + (rotate(e, 6) ^ rotate(e, 11) ^ rotate(e, 25)) + ((e & f) ^ (~e & g)) + btrcSHA256InstructionsK[index] + words[index];
		uint32_t t2 = (rotate(a, 2) ^ rotate(a, 13) ^ rotate(a, 22)) + ((a & b) ^ (a & c) ^ (b & c));
		h = g; g = f; f = e; e = d + t1; d = c; c = b; b = a; a = t1 + t2;
	}
	state[0] += a; state[1] += b; state[2] += c; state[3] += d; state[4] += e; state[5] += f; state[6] += g; state[7] += h;
}

static void referenceDigest(const unsigned char* data, size_t length, unsigned char* output) {
	uint32_t state[8] = {0x6a09e667u, 0xbb67ae85u, 0x3c6ef372u, 0xa54ff53au, 0x510e527fu, 0x9b05688cu, 0x1f83d9abu, 0x5be0cd19u};
	size_t whole = length / 64;
	for (size_t index = 0; index < whole; index++) { referenceBlock(state, data + 64 * index); }
	unsigned char tail[128] = {0};
	size_t rest = length - 64 * whole;
	if (rest > 0) { memcpy(tail, data + 64 * whole, rest); }
	tail[rest] = 0x80;
	size_t blocks = rest < 56 ? 1 : 2;
	uint64_t bits = (uint64_t)length * 8u;
	for (int index = 0; index < 8; index++) { tail[64 * blocks - 1 - (size_t)index] = (unsigned char)(bits >> (8 * index)); }
	for (size_t index = 0; index < blocks; index++) { referenceBlock(state, tail + 64 * index); }
	for (int index = 0; index < 32; index++) { output[index] = (unsigned char)(state[index / 4] >> (24 - 8 * (index % 4))); }
}

static uint64_t seed = 0x9e3779b97f4a7c15u;

static uint64_t next(void) {
	seed ^= seed << 13;
	seed ^= seed >> 7;
	seed ^= seed << 17;
	return seed;
}

static int compareAt(unsigned char* buffer, size_t length, size_t offsets) {
	unsigned char expected[32];
	unsigned char actual[32];
	for (size_t offset = 0; offset < offsets; offset++) {
		for (size_t index = 0; index < length; index++) { buffer[offset + index] = (unsigned char)next(); }
		referenceDigest(buffer + offset, length, expected);
		memset(actual, 0, sizeof(actual));
		if (btrcSHA256InstructionsDigest(buffer + offset, (long long)length, actual) != 1 || memcmp(expected, actual, 32) != 0) {
			fprintf(stderr, "mismatch at length %lu offset %lu\n", (unsigned long)length, (unsigned long)offset);
			return 0;
		}
	}
	return 1;
}

int main(int argc, char** argv) {
	if (argc == 2 && strcmp(argv[1], "available") == 0) {
		printf("%d\n", btrcSHA256InstructionsAvailable());
		return 0;
	}
	if (argc == 2 && strcmp(argv[1], "compare") == 0) {
		if (!btrcSHA256InstructionsAvailable()) {
			unsigned char output[32];
			return btrcSHA256InstructionsDigest("abc", 3, output) == 0 ? 0 : 1;
		}
		size_t largest = (size_t)1 << 20;
		unsigned char* buffer = malloc(largest + 16);
		if (buffer == NULL) { return 1; }
		int ok = 1;
		for (size_t length = 0; ok && length <= 1100; length++) { ok = compareAt(buffer, length, 16); }
		for (int round = 0; ok && round < 100; round++) { ok = compareAt(buffer, (size_t)(next() % (largest + 1)), 3); }
		unsigned char output[32];
		if (ok && btrcSHA256InstructionsDigest(NULL, 0, output) != 1) { ok = 0; }
		if (ok && (btrcSHA256InstructionsDigest(NULL, 1, output) != 0 || btrcSHA256InstructionsDigest(buffer, -1, output) != 0)) { ok = 0; }
		free(buffer);
		return ok ? 0 : 1;
	}
	if (argc == 3 && strcmp(argv[1], "file") == 0) {
		FILE* input = fopen(argv[2], "rb");
		if (input == NULL) { return 1; }
		size_t capacity = 1024, length = 0;
		unsigned char* data = malloc(capacity);
		int byte;
		while (data != NULL && (byte = fgetc(input)) != EOF) {
			if (length == capacity) {
				unsigned char* grown = realloc(data, capacity * 2);
				if (grown == NULL) { free(data); data = NULL; break; }
				data = grown;
				capacity *= 2;
			}
			data[length++] = (unsigned char)byte;
		}
		fclose(input);
		if (data == NULL) { return 1; }
		unsigned char output[32];
		int done = btrcSHA256InstructionsDigest(data, (long long)length, output);
		free(data);
		if (!done) { puts("unavailable"); return 0; }
		for (int index = 0; index < 32; index++) { printf("%02x", output[index]); }
		putchar('\n');
		return 0;
	}
	return 2;
}
