#pragma once
/* One-shot SHA-256 through the CPU's own instructions: the SHA extensions on
 * x86_64 and the ARMv8 SHA2 instructions on 64-bit Arm. Whether the CPU has
 * them is checked when the program runs. btrcSHA256InstructionsDigest returns
 * 0 without writing when they are missing or this compiler cannot emit them,
 * and the caller then hashes with the portable code; both give the same
 * digest. */
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#if (defined(__x86_64__) || defined(_M_X64)) && (defined(__GNUC__) || defined(__clang__) || defined(_MSC_VER))
#define BTRC_SHA256_INSTRUCTIONS_X86 1
#include <immintrin.h>
#if defined(_MSC_VER) && !defined(__clang__)
#include <intrin.h>
#define BTRC_SHA256_X86_TARGET
#else
#include <cpuid.h>
#define BTRC_SHA256_X86_TARGET __attribute__((target("sha,sse4.1")))
#endif
#elif defined(__aarch64__) && (defined(__linux__) || defined(__ANDROID__) || defined(__APPLE__)) && (defined(__GNUC__) || defined(__clang__))
#define BTRC_SHA256_INSTRUCTIONS_ARM 1
#include <arm_neon.h>
#if defined(__linux__) || defined(__ANDROID__)
#include <sys/auxv.h>
#ifndef HWCAP_SHA2
#define HWCAP_SHA2 (1UL << 6)
#endif
#endif
#if defined(__clang__)
#define BTRC_SHA256_ARM_TARGET __attribute__((target("sha2")))
#else
#define BTRC_SHA256_ARM_TARGET __attribute__((target("+sha2")))
#endif
#endif

static const uint32_t btrcSHA256InstructionsK[64] = {
	0x428a2f98u, 0x71374491u, 0xb5c0fbcfu, 0xe9b5dba5u, 0x3956c25bu, 0x59f111f1u, 0x923f82a4u, 0xab1c5ed5u,
	0xd807aa98u, 0x12835b01u, 0x243185beu, 0x550c7dc3u, 0x72be5d74u, 0x80deb1feu, 0x9bdc06a7u, 0xc19bf174u,
	0xe49b69c1u, 0xefbe4786u, 0x0fc19dc6u, 0x240ca1ccu, 0x2de92c6fu, 0x4a7484aau, 0x5cb0a9dcu, 0x76f988dau,
	0x983e5152u, 0xa831c66du, 0xb00327c8u, 0xbf597fc7u, 0xc6e00bf3u, 0xd5a79147u, 0x06ca6351u, 0x14292967u,
	0x27b70a85u, 0x2e1b2138u, 0x4d2c6dfcu, 0x53380d13u, 0x650a7354u, 0x766a0abbu, 0x81c2c92eu, 0x92722c85u,
	0xa2bfe8a1u, 0xa81a664bu, 0xc24b8b70u, 0xc76c51a3u, 0xd192e819u, 0xd6990624u, 0xf40e3585u, 0x106aa070u,
	0x19a4c116u, 0x1e376c08u, 0x2748774cu, 0x34b0bcb5u, 0x391c0cb3u, 0x4ed8aa4au, 0x5b9cca4fu, 0x682e6ff3u,
	0x748f82eeu, 0x78a5636fu, 0x84c87814u, 0x8cc70208u, 0x90befffau, 0xa4506cebu, 0xbef9a3f7u, 0xc67178f2u
};

#if defined(BTRC_SHA256_INSTRUCTIONS_X86)

/* CPUID leaf 1 ECX bit 19 is SSE4.1 (which brings SSSE3, bit 9); leaf 7 EBX
 * bit 29 is the SHA extensions. */
static inline int btrcSHA256InstructionsDetect(void) {
	unsigned int ecx1 = 0, ebx7 = 0;
#if defined(_MSC_VER) && !defined(__clang__)
	int registers[4];
	__cpuid(registers, 0);
	if (registers[0] < 7) { return 0; }
	__cpuidex(registers, 1, 0);
	ecx1 = (unsigned int)registers[2];
	__cpuidex(registers, 7, 0);
	ebx7 = (unsigned int)registers[1];
#else
	unsigned int eax = 0, ebx = 0, ecx = 0, edx = 0;
	if (__get_cpuid_max(0, NULL) < 7) { return 0; }
	if (!__get_cpuid(1, &eax, &ebx, &ecx, &edx)) { return 0; }
	ecx1 = ecx;
	__cpuid_count(7, 0, eax, ebx, ecx, edx);
	ebx7 = ebx;
#endif
	return (ecx1 & (1u << 9)) != 0 && (ecx1 & (1u << 19)) != 0 && (ebx7 & (1u << 29)) != 0;
}

/* `state` is A..H. The instructions keep it as ABEF and CDGH. */
BTRC_SHA256_X86_TARGET
static inline void btrcSHA256InstructionsBlocks(uint32_t state[8], const unsigned char* data, size_t blocks) {
	const __m128i order = _mm_set_epi64x(0x0c0d0e0f08090a0bLL, 0x0405060700010203LL);
	__m128i low = _mm_loadu_si128((const __m128i*)(const void*)&state[0]);
	__m128i high = _mm_loadu_si128((const __m128i*)(const void*)&state[4]);
	low = _mm_shuffle_epi32(low, 0xB1);
	high = _mm_shuffle_epi32(high, 0x1B);
	__m128i abef = _mm_alignr_epi8(low, high, 8);
	__m128i cdgh = _mm_blend_epi16(high, low, 0xF0);
	while (blocks > 0) {
		__m128i savedAbef = abef;
		__m128i savedCdgh = cdgh;
		__m128i words[4];
		for (int group = 0; group < 16; group++) {
			int slot = group & 3;
			if (group < 4) {
				words[slot] = _mm_shuffle_epi8(_mm_loadu_si128((const __m128i*)(const void*)(data + 16 * group)), order);
			} else {
				__m128i next = _mm_sha256msg1_epu32(words[slot], words[(group + 1) & 3]);
				next = _mm_add_epi32(next, _mm_alignr_epi8(words[(group + 3) & 3], words[(group + 2) & 3], 4));
				words[slot] = _mm_sha256msg2_epu32(next, words[(group + 3) & 3]);
			}
			__m128i message = _mm_add_epi32(words[slot], _mm_loadu_si128((const __m128i*)(const void*)&btrcSHA256InstructionsK[4 * group]));
			cdgh = _mm_sha256rnds2_epu32(cdgh, abef, message);
			abef = _mm_sha256rnds2_epu32(abef, cdgh, _mm_shuffle_epi32(message, 0x0E));
		}
		abef = _mm_add_epi32(abef, savedAbef);
		cdgh = _mm_add_epi32(cdgh, savedCdgh);
		data += 64;
		blocks--;
	}
	low = _mm_shuffle_epi32(abef, 0x1B);
	high = _mm_shuffle_epi32(cdgh, 0xB1);
	_mm_storeu_si128((__m128i*)(void*)&state[0], _mm_blend_epi16(low, high, 0xF0));
	_mm_storeu_si128((__m128i*)(void*)&state[4], _mm_alignr_epi8(high, low, 8));
}

#elif defined(BTRC_SHA256_INSTRUCTIONS_ARM)

static inline int btrcSHA256InstructionsDetect(void) {
#if defined(__APPLE__)
	return 1; /* Every 64-bit Apple CPU has the SHA2 instructions. */
#else
	return (getauxval(AT_HWCAP) & HWCAP_SHA2) != 0;
#endif
}

BTRC_SHA256_ARM_TARGET
static inline void btrcSHA256InstructionsBlocks(uint32_t state[8], const unsigned char* data, size_t blocks) {
	uint32x4_t abcd = vld1q_u32(&state[0]);
	uint32x4_t efgh = vld1q_u32(&state[4]);
	while (blocks > 0) {
		uint32x4_t savedAbcd = abcd;
		uint32x4_t savedEfgh = efgh;
		uint32x4_t words[4];
		for (int group = 0; group < 16; group++) {
			int slot = group & 3;
			if (group < 4) {
				words[slot] = vreinterpretq_u32_u8(vrev32q_u8(vld1q_u8(data + 16 * group)));
			} else {
				words[slot] = vsha256su1q_u32(vsha256su0q_u32(words[slot], words[(group + 1) & 3]), words[(group + 2) & 3], words[(group + 3) & 3]);
			}
			uint32x4_t message = vaddq_u32(words[slot], vld1q_u32(&btrcSHA256InstructionsK[4 * group]));
			uint32x4_t previous = abcd;
			abcd = vsha256hq_u32(abcd, efgh, message);
			efgh = vsha256h2q_u32(efgh, previous, message);
		}
		abcd = vaddq_u32(abcd, savedAbcd);
		efgh = vaddq_u32(efgh, savedEfgh);
		data += 64;
		blocks--;
	}
	vst1q_u32(&state[0], abcd);
	vst1q_u32(&state[4], efgh);
}

#endif

/* 1 when this build and this CPU hash with the instructions, else 0. The
 * answer is computed once; racing first callers compute the same value. */
static inline int btrcSHA256InstructionsAvailable(void) {
#if defined(BTRC_SHA256_INSTRUCTIONS_X86) || defined(BTRC_SHA256_INSTRUCTIONS_ARM)
#if defined(_MSC_VER) && !defined(__clang__)
	static volatile long known = -1;
	long answer = known;
	if (answer < 0) { answer = btrcSHA256InstructionsDetect(); known = answer; }
	return (int)answer;
#else
	static int known = -1;
	int answer = __atomic_load_n(&known, __ATOMIC_RELAXED);
	if (answer < 0) {
		answer = btrcSHA256InstructionsDetect();
		__atomic_store_n(&known, answer, __ATOMIC_RELAXED);
	}
	return answer;
#endif
#else
	return 0;
#endif
}

/* Writes the 32-byte SHA-256 of `length` bytes at `data` to `output` and
 * returns 1, or returns 0 and writes nothing when the instructions are
 * unavailable or `length` is negative. `data` may be null when `length` is 0. */
static inline int btrcSHA256InstructionsDigest(const void* data, long long length, unsigned char* output) {
#if defined(BTRC_SHA256_INSTRUCTIONS_X86) || defined(BTRC_SHA256_INSTRUCTIONS_ARM)
	if (length < 0 || output == NULL || (data == NULL && length > 0) || !btrcSHA256InstructionsAvailable()) { return 0; }
	uint32_t state[8] = {0x6a09e667u, 0xbb67ae85u, 0x3c6ef372u, 0xa54ff53au, 0x510e527fu, 0x9b05688cu, 0x1f83d9abu, 0x5be0cd19u};
	const unsigned char* bytes = (const unsigned char*)data;
	size_t total = (size_t)length;
	size_t whole = total / 64;
	if (whole > 0) { btrcSHA256InstructionsBlocks(state, bytes, whole); }
	unsigned char tail[128];
	size_t rest = total - whole * 64;
	memset(tail, 0, sizeof(tail));
	if (rest > 0) { memcpy(tail, bytes + whole * 64, rest); }
	tail[rest] = 0x80;
	size_t tailBlocks = rest < 56 ? 1 : 2;
	uint64_t bits = (uint64_t)total * 8u;
	for (int index = 0; index < 8; index++) { tail[tailBlocks * 64 - 1 - (size_t)index] = (unsigned char)(bits >> (8 * index)); }
	btrcSHA256InstructionsBlocks(state, tail, tailBlocks);
	for (int index = 0; index < 32; index++) { output[index] = (unsigned char)(state[index / 4] >> (24 - 8 * (index % 4))); }
	return 1;
#else
	(void)data;
	(void)length;
	(void)output;
	return 0;
#endif
}
