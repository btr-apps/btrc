"""The heap of Core, which a program with musl has instead of the one in zig's C library: what C's functions give, what the memory
does over many rounds, and blocks that move between threads.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest tests.test_heap
"""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import native_sdks
from btrc.build import build
from manifests import manifest

# The program has the addresses of the blocks as numbers, so that nothing of btrc owns them.
HEADER = """#include <errno.h>
#include <malloc.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <sys/wait.h>
#include <unistd.h>
/* `how` is 0 for malloc, 1 for calloc, 2 for aligned_alloc and 3 for posix_memalign. */
static inline uint64_t take(int64_t how, uint64_t alignment, uint64_t bytes) {
	void *made = NULL;
	switch (how) {
	case 0: made = malloc(bytes); break;
	case 1: made = calloc(bytes / 8U + 1U, 8U); break;
	case 2: made = aligned_alloc(alignment, bytes); break;
	default: if (posix_memalign(&made, alignment, bytes) != 0) { made = NULL; } break;
	}
	return (uint64_t)(uintptr_t)made;
}
static inline uint64_t resize(uint64_t block, uint64_t bytes) { return (uint64_t)(uintptr_t)realloc((void *)(uintptr_t)block, bytes); }
static inline void give(uint64_t block) { free((void *)(uintptr_t)block); }
static inline uint64_t room(uint64_t block) { return malloc_usable_size((void *)(uintptr_t)block); }
/* The bytes of a block that have a mark: the first ones, then one in each 61 and the last. */
static inline uint64_t after(uint64_t index, uint64_t bytes) {
	uint64_t next = index < 100U ? index + 1U : index + 61U;
	return next < bytes || index + 1U >= bytes ? next : bytes - 1U;
}
static inline void mark(uint64_t block, uint64_t bytes, uint64_t seed) {
	unsigned char *at = (unsigned char *)(uintptr_t)block;
	for (uint64_t index = 0; index < bytes; index = after(index, bytes)) { at[index] = (unsigned char)(seed + index * 31U); }
}
/* Whether the marks of a block with `made` bytes are there in its first `bytes`. */
static inline int64_t is_marked(uint64_t block, uint64_t made, uint64_t bytes, uint64_t seed) {
	unsigned char *at = (unsigned char *)(uintptr_t)block;
	for (uint64_t index = 0; index < bytes; index = after(index, made)) {
		if (at[index] != (unsigned char)(seed + index * 31U)) { return 0; }
	}
	return 1;
}
static inline int64_t is_zero(uint64_t block, uint64_t bytes) {
	unsigned char *at = (unsigned char *)(uintptr_t)block;
	for (uint64_t index = 0; index < bytes; index++) { if (at[index] != 0) { return 0; } }
	return 1;
}
/* What errno is after a request that no memory is enough for, and after one with a wrong alignment. The calls go through
   variables, since clang takes it for granted that `malloc` itself leaves errno alone. */
static inline int64_t refusal(int64_t which) {
	void *(*volatile make)(size_t) = malloc;
	void *(*volatile make_zeros)(size_t, size_t) = calloc;
	void *(*volatile make_again)(void *, size_t) = realloc;
	void *(*volatile make_aligned)(size_t, size_t) = aligned_alloc;
	size_t much = SIZE_MAX - 4096U;
	void *made = NULL;
	errno = 0;
	switch (which) {
	case 0: made = make(much); break;
	case 1: made = make_zeros((size_t)1 << 33, (size_t)1 << 33); break;
	case 2: made = make_again(NULL, much); break;
	default: made = make_aligned(48U, 96U); break;
	}
	return made != NULL ? 0 : errno == ENOMEM ? 1 : errno == EINVAL ? 2 : 3;
}
static inline int64_t peak(void) {
	struct rusage used;
	(void)getrusage(RUSAGE_SELF, &used);
	return used.ru_maxrss;
}
/* Forks. The copy allocates, and ends with 0 if it could. It has 20 seconds. */
static inline int64_t forked(uint64_t block) {
	(void)fflush(stdout);
	pid_t child = fork();
	if (child == 0) {
		(void)alarm(20);
		give(block);
		for (uint64_t size = 0; size < 3000U; size++) {
			uint64_t made = take(0, 16U, size * 30U);
			mark(made, size * 30U, size);
			if (is_marked(resize(made, size * 50U), size * 30U, size * 30U, size) == 0) { _exit(1); }
		}
		_exit(0);
	}
	int state = 1;
	(void)waitpid(child, &state, 0);
	return state;
}
/* Frees one block a second time in a copy of the process. Returns the signal that ends it. */
static inline int64_t freed_twice(uint64_t bytes) {
	(void)fflush(stdout);
	pid_t child = fork();
	if (child == 0) {
		volatile uint64_t block = take(0, 16U, bytes);  /* or a compiler leaves all three out */
		give(block);
		give(block);
		_exit(0);
	}
	int state = 0;
	(void)waitpid(child, &state, 0);
	return WIFSIGNALED(state) ? WTERMSIG(state) : 0;
}
"""

SYMBOLS = ["take", "resize", "give", "room", "mark", "is_marked", "is_zero", "refusal", "peak", "forked", "freed_twice"]

PROGRAM = """import Library.Core.Concurrency.BlockingQueue;
import Library.Core.Concurrency.Task;
import Heaps.Raw;

/// A block, and what the program knows about it.
struct Block {
	public u64 place = 0;
	public u64 bytes = 0;
	public u64 seed = 0;
	public Block(u64 place, u64 bytes, u64 seed) {
		self.place = place;
		self.bytes = bytes;
		self.seed = seed;
	}
}

/// The same numbers in every run.
class Numbers {
	u64 state;
	public Numbers(u64 seed) { self.state = seed * 0x9E3779B97F4A7C15 | 1; }
	public u64 below(u64 limit) {
		self.state ^= self.state << 13;
		self.state ^= self.state >> 7;
		self.state ^= self.state << 17;
		return (self.state >> 11) % limit;
	}
	/// Mostly small, seldom several megabytes.
	public u64 size() {
		u64 kind = self.below(100);
		return self.below(kind < 60 ? 600 : kind < 85 ? 9000 : kind < 95 ? 70000 : kind < 99 ? 600000 : 9000000);
	}
}

void check(bool isRight, string what, Block block) {
	if (!isRight) { throw Error(f"{what}: {block.bytes} bytes at {block.place}"); }
}

Block make(Numbers numbers) {
	i64 how = i64(numbers.below(4));
	u64 alignment = how < 2 ? 16 : u64(16) << numbers.below(numbers.below(20) == 0 ? 20 : 9);
	Block block = Block(0, numbers.below(50) == 0 ? 0 : numbers.size(), numbers.below(256));
	block.place = take(how, alignment, block.bytes);
	check(block.place != 0, "no memory", block);
	check(block.place % alignment == 0, "a wrong alignment", block);
	check(room(block.place) >= block.bytes, "no room", block);
	check(how != 1 || is_zero(block.place, block.bytes) == 1, "calloc gave something else than zeros", block);
	mark(block.place, block.bytes, block.seed);
	return block;
}

void end(Block block) {
	check(is_marked(block.place, block.bytes, block.bytes, block.seed) == 1, "changed by somebody else", block);
	give(block.place);
}

/// Random calls, and afterwards a look at the blocks that are left: each has what was written, and no two overlap.
Vector<Block> play(u64 seed, i64 steps) {
	Numbers numbers = Numbers(seed);
	Vector<Block> blocks = [];
	for (i64 step = 0; step < steps; step += 1) {
		u64 what = numbers.below(10);
		if (blocks.length < 20 || what < 4 && blocks.length < 600) {
			blocks.push(make(numbers));
			continue;
		}
		i64 index = i64(numbers.below(u64(blocks.length)));
		Block block = blocks[index];
		if (what < 7) {
			u64 bytes = numbers.below(3) == 0 ? block.bytes + numbers.below(5000) : numbers.size();
			u64 kept = bytes < block.bytes ? bytes : block.bytes;
			u64 place = resize(block.place, bytes);
			check(place != 0 && place % 16 == 0, "realloc", block);
			check(is_marked(place, block.bytes, kept, block.seed) == 1, "realloc lost something", block);
			mark(place, bytes, block.seed);
			blocks[index] = Block(place, bytes, block.seed);
		} else {
			end(block);
			blocks[index] = blocks[blocks.length - 1];
			blocks.removeAt(blocks.length - 1);
		}
	}
	blocks.sortBy((Block one, Block other) => one.place < other.place ? -1 : one.place > other.place ? 1 : 0);
	for (i64 index = 1; index < blocks.length; index += 1) {
		check(blocks[index - 1].place + blocks[index - 1].bytes <= blocks[index].place, "two blocks overlap", blocks[index]);
	}
	return blocks;
}

/// Tasks that free blocks which others made, while those go on or after they have ended. The threads of a round end before the
/// next one begins, and others go on with their heaps.
void playTogether(i64 tasks, i64 rounds, i64 steps) {
	BlockingQueue<Block> made = BlockingQueue<Block>();
	for (i64 round = 0; round < rounds; round += 1) {
		Vector<VoidTask> running = [];
		for (i64 task = 0; task < tasks; task += 1) {
			u64 seed = u64(round * 100 + task + 1);
			running.push(spawn(() => {
				for (i64 part = 0; part < 4; part += 1) {
					for block in play(seed + u64(part) * 1000, steps / 4) { made.push(block); }
					for (i64 index = 0; index < 500; index += 1) {
						Block? block = made.tryPop();
						if (block != null) { end(block); }
					}
				}
			}));
		}
		for task in running { task.join(); }
	}
	Block? block = made.tryPop();
	while (block != null) {
		end(block);
		block = made.tryPop();
	}
}

/// Vectors in several tasks at once. Returns how many of them have a wrong value.
i64 wrongVectors(i64 tasks, i64 count) {
	Vector<Task<i64>> running = [];
	for (i64 task = 0; task < tasks; task += 1) {
		i64 first = task * count;
		running.push(spawn(() => {
			Vector<Vector<i64>> all = [];
			for (i64 index = 0; index < count; index += 1) { all.push([first + index, index]); }
			i64 wrong = 0;
			for (i64 index = 0; index < count; index += 1) {
				if (all[index][0] != first + index || all[index][1] != index || all[index].length != 2) { wrong += 1; }
			}
			return wrong;
		}));
	}
	i64 wrong = 0;
	for task in running { wrong += task.join(); }
	return wrong;
}

/// How many KB more the program holds after `rounds` than after 20: blocks of many sizes, and one that grows.
i64 growth(i64 rounds) {
	i64 early = 0;
	for (i64 round = 0; round < rounds; round += 1) {
		Vector<u64> blocks = [];
		for (i64 index = 0; index < 1000; index += 1) {
			u64 bytes = u64(16 + index % 100 * 16);
			blocks.push(take(0, 16, bytes));
			mark(blocks[index], bytes, 1);
		}
		u64 grown = 0;
		for (u64 bytes = 16; bytes <= 262144; bytes *= 2) {
			grown = resize(grown, bytes);
			mark(grown, bytes, 1);
		}
		give(grown);
		for block in blocks { give(block); }
		if (round == 20) { early = peak(); }
	}
	return peak() - early;
}

void main() {
	for block in play(7, 30000) { end(block); }
	Console.print("one thread");
	playTogether(8, 6, 4000);
	Console.print("several threads");
	Console.print(f"{refusal(0)} {refusal(1)} {refusal(2)} {refusal(3)}");
	Console.print(f"wrong vectors: {wrongVectors(16, 20000)}");
	i64 grown = growth(1500);
	Console.print(grown < 256 ? "no growth" : f"{grown} KB more");
	VoidTask busy = spawn(() => playTogether(4, 6, 4000));
	i64 failed = 0;
	for (i64 round = 0; round < 30; round += 1) {
		u64 block = take(0, 16, 100);
		if (forked(block) != 0) { failed += 1; }
		give(block);
	}
	busy.join();
	Console.print(f"failed after fork: {failed}");
	Console.print(f"{freed_twice(100)} {freed_twice(100000)}");
}
"""

# Threads that free what earlier ones have left, leave blocks of their own, start the next thread and end.
LEFT = """#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdlib.h>
static _Atomic(void *) left[64];
static void *pass(void *given) {
	uint32_t seed = (uint32_t)(uintptr_t)given * 2654435761U | 1U;
	for (uint32_t step = 0; step < 300U; step++) {
		seed = seed * 1103515245U + 12345U;
		unsigned char *made = malloc(16U + (seed >> 8) % (step % 50U == 0U ? 300000U : 3000U));
		if (made != NULL) { made[0] = 1U; }
		free(atomic_exchange(&left[(seed >> 4) % 64U], made));
	}
	pthread_t next;
	if (pthread_create(&next, NULL, pass, (unsigned char *)given + 1) == 0) { (void)pthread_detach(next); }
	return NULL;
}
static inline void leave(int64_t threads) {
	for (int64_t each = 0; each < threads; each++) { (void)pass((void *)(uintptr_t)(each * 1000000 + 1)); }
}
"""

# What stays in memory after a lot was freed. Each function returns how many KB, or whether something worked.
KEPT = """#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <sys/wait.h>
#include <unistd.h>
static void *(*volatile take)(size_t) = malloc;  /* or clang leaves pairs of malloc and free out */
static inline int64_t held(void) {
	long all = 0;
	long here = 0;
	FILE *file = fopen("/proc/self/statm", "r");
	if (file == NULL || fscanf(file, "%ld %ld", &all, &here) != 2) { return -1; }
	(void)fclose(file);
	return here * (sysconf(_SC_PAGESIZE) / 1024);
}
/* `megabytes` in blocks of `bytes`, each of which leads to the one before. */
static void *fill(size_t megabytes, size_t bytes) {
	void **last = NULL;
	for (size_t made = 0; made < megabytes << 20; made += bytes) {
		void **next = take(bytes);
		if (next == NULL) { break; }
		memset(next, 1, bytes);
		*next = last;
		last = next;
	}
	return last;
}
static void empty(void **last) {
	while (last != NULL) {
		void **next = *last;
		free(last);
		last = next;
	}
}
static inline int64_t after_own(void) {
	int64_t before = held();
	empty(fill(100, 64));
	return held() - before;
}
static pthread_barrier_t made_all;
static pthread_barrier_t may_end;
static void *make_and_wait(void *to) {
	*(void **)to = fill(30, 200);
	(void)pthread_barrier_wait(&made_all);
	(void)pthread_barrier_wait(&may_end);
	return NULL;
}
static void *make_free_and_wait(void *unused) {
	empty(fill(4, 100000));
	(void)pthread_barrier_wait(&made_all);
	(void)pthread_barrier_wait(&may_end);
	return unused;
}
/* After `count` threads that make something and wait. This one frees what they leave, and then `more` blocks of its own. */
static int64_t after(void *(*thread)(void *), unsigned count, int more) {
	pthread_t threads[64];
	(void)pthread_barrier_init(&made_all, NULL, 2);
	(void)pthread_barrier_init(&may_end, NULL, count + 1);
	int64_t before = held();
	for (unsigned each = 0; each < count; each++) {
		void *made = NULL;
		(void)pthread_create(&threads[each], NULL, thread, &made);
		(void)pthread_barrier_wait(&made_all);
		empty(made);
	}
	for (int each = 0; each < more; each++) { free(take(100000)); }
	int64_t left = held() - before;
	(void)pthread_barrier_wait(&may_end);
	for (unsigned each = 0; each < count; each++) { (void)pthread_join(threads[each], NULL); }
	return left;
}
static inline int64_t after_waiting(void) { return after(make_and_wait, 4, 0); }
static inline int64_t after_large(void) { return after(make_free_and_wait, 64, 20000); }
/* After 16 threads that allocate, free what the next one has allocated, allocate a little again and wait. */
static void *small_of[16];
static void *larger_of[16];
static pthread_barrier_t all_made;
static inline void begin_passing(void) { (void)pthread_barrier_init(&all_made, NULL, 16); }
static inline void pass_blocks(int64_t own) {
	small_of[own] = fill(4, 200);
	larger_of[own] = fill(4, 1000);
	(void)pthread_barrier_wait(&all_made);
	empty(small_of[(own + 1) % 16]);
	empty(larger_of[(own + 1) % 16]);
	for (int each = 0; each < 10; each++) { free(take(200)); }
}
static void *pass_and_wait(void *number) {
	pass_blocks((int64_t)(uintptr_t)number);
	(void)pthread_barrier_wait(&made_all);
	(void)pthread_barrier_wait(&may_end);
	return NULL;
}
static inline int64_t after_passing(void) {
	if (getenv("PASSING") == NULL) { return -1; }
	pthread_t threads[16];
	begin_passing();
	(void)pthread_barrier_init(&made_all, NULL, 17);
	(void)pthread_barrier_init(&may_end, NULL, 17);
	int64_t before = held();
	for (size_t each = 0; each < 16; each++) { (void)pthread_create(&threads[each], NULL, pass_and_wait, (void *)(uintptr_t)each); }
	(void)pthread_barrier_wait(&made_all);
	int64_t left = held() - before;
	(void)pthread_barrier_wait(&may_end);
	for (size_t each = 0; each < 16; each++) { (void)pthread_join(threads[each], NULL); }
	return left;
}
/* Whether a process that may have 300 MB gets blocks of each size after it has had all of its memory in those of the one before. */
static inline int64_t fills_again(void) {
	(void)fflush(stdout);
	pid_t child = fork();
	if (child == 0) {
		struct rlimit most = { 300U << 20, 300U << 20 };
		(void)setrlimit(RLIMIT_AS, &most);
		size_t sizes[] = { 1024, 5U << 20, 100000, 40000, 5U << 20, 48, 10U << 20 };
		for (size_t each = 0; each < sizeof sizes / sizeof sizes[0]; each++) {
			void *last = fill(150, sizes[each]);
			size_t made = 0;
			for (void **block = last; block != NULL; block = *block) { made += sizes[each]; }
			if (made < 150U << 20) { _exit(1); }
			void *rest = fill(400, sizes[each]);
			empty(rest);
			empty(last);
		}
		_exit(0);
	}
	int state = 1;
	(void)waitpid(child, &state, 0);
	return state == 0;
}
static pthread_key_t again;
static void in_each_round(void *round) {
	free(take(100));
	(void)pthread_setspecific(again, round);
}
static void *allocate_to_the_end(void *round) {
	free(take(100));
	(void)pthread_setspecific(again, round);
	return NULL;
}
static int64_t after_threads(void) {
	int64_t before = held();
	for (int each = 0; each < 2000; each++) {
		pthread_t thread;
		(void)pthread_create(&thread, NULL, allocate_to_the_end, &again);
		(void)pthread_join(thread, NULL);
	}
	return held() - before;
}
/* Threads that allocate in each round of what the C library does at their end. */
static inline int64_t after_ends(void) {
	free(take(1));
	(void)pthread_key_create(&again, in_each_round);
	return after_threads();
}
/* The same if the program had all keys before the heap could have one. */
__attribute__((constructor)) static void take_keys(void) {
	pthread_key_t key;
	if (getenv("NO_KEYS") != NULL) { while (pthread_key_create(&key, NULL) == 0) {} }
}
"""

KEEPING = """import Keeping.Raw;

/// Says whether less than 48 MB are held: what a thread made and freed can stay for the next one, but not what all of them did.
void say(string what, i64 held) {
	string much = held < 49152 ? "little" : f"{held} KB";
	Console.print(f"{what}: {much}");
}

void main() {
	// In a process of its own: a heap keeps more once its program needs memory again that it gave back.
	i64 passed = after_passing();
	if (passed >= 0) {
		say("blocks that others freed", passed);
		return;
	}
	i64 ends = after_ends();
	Console.print(ends < 1024 ? "threads leave nothing" : f"2,000 threads leave {ends} KB");
	say("own blocks", after_own());
	say("blocks of threads that wait", after_waiting());
	say("large blocks that they freed", after_large());
	Console.print(fills_again() == 1 ? "all memory again" : "no memory");
}
"""

# The same with tasks that wait in a function of Core. All that nobody needs goes back then, also the second time, when the heap
# has learned that the program needs it again.
RESTING = """import Library.Core.Concurrency.{Mutex, Task};
import Library.Core.Time.Clock;
import Resting.Raw;

void main() {
	i64 before = held();
	begin_passing();
	for (i64 round = 0; round < 2; round += 1) {
		Mutex<bool> isOver = Mutex<bool>(false);
		CondVar changed = CondVar();
		Vector<VoidTask> tasks = [];
		for (i64 number = 0; number < 16; number += 1) {
			i64 own = number;
			tasks.push(spawn(() => {
				pass_blocks(own);
				MutexGuard<bool> guard = isOver.lock();
				while (!guard.value) {
					changed.wait(guard);
				}
			}));
		}
		Clock.sleepMillis(6000);
		i64 left = held() - before;
		Console.print(left < 8192 ? "tasks at rest: little" : f"tasks at rest: {left} KB");
		isOver.lock().value = true;
		changed.wakeAll();
		for task in tasks {
			task.join();
		}
	}
}
"""

LEAVING = """import Library.Core.Concurrency.Task;
import Library.Core.Time.Clock;
import Library.Core.Memory.Runtime;
import Leaving.Raw;

void goOn(i64 seed) {
	i64 count = seed;
	while (true) {
		Vector<string> texts = [];
		for (i64 index = 0; index < 100; index += 1) { texts.push(f"{count} and {index}"); }
		count = texts.length + seed;
	}
}

i32 main() {
	leave(6);
	for (i64 task = 0; task < 6; task += 1) {
		i64 seed = task;
		spawn(() => goOn(seed));
	}
	Clock.sleepMillis(Runtime.args()[1].parseI64() || 0);
	return 3;
}
"""


class Heap(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="btrc-heap-")
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        self.enterContext(mock.patch.dict(os.environ, native_sdks.musl(self, self.folder)))

    def program(self, name: str, text: str, declared: str, profile: str = "") -> Path:
        package = self.folder / name
        package.mkdir(exist_ok=True)
        (package / "Program.btrc").write_text(text)
        (package / "btrc.toml").write_text(declared)
        result = build(package, self.folder / "store", jobs=4, profile=profile)
        self.assertEqual([], result.diagnostics)
        return result.executable

    def test_the_functions_of_c_that_allocate(self):
        """In a build with optimization too, where the C compiler could use what it knows about `malloc` and `free`."""
        (self.folder / "Heaps").mkdir()
        (self.folder / "Heaps" / "raw.h").write_text(HEADER)
        declared = manifest("Heaps", "Library.Core", native=True) + (
            f'\n[[native.bindings]]\nmodule = "Heaps.Raw"\nconventions = "posix"\nheader = ["raw.h"]\nsymbols = {SYMBOLS}\n'
        ).replace("'", '"')
        for profile, *flags in (("default",), ("release",), ("release", ""), ("release", "-static")):
            # With flags, the C library is the original musl, which says nothing of a fork to a heap that isn't its own.
            with self.subTest(profile, flags=flags), mock.patch.dict(os.environ, native_sdks.original_musl(self, self.folder, *filter(None, flags))
                                                                     if flags else {}):
                program = self.program("Heaps", PROGRAM, declared, profile)
                done = subprocess.run([program], capture_output=True, text=True, timeout=600)
                self.assertEqual(["one thread", "several threads", "1 1 1 2", "wrong vectors: 0", "no growth",
                                  "failed after fork: 0", "6 6"], done.stdout.splitlines(), done.stderr[-2000:])
                self.assertEqual(2, done.stderr.count("a block of memory was freed twice, or it never was one"))

    def test_what_is_freed_goes_back(self):
        (self.folder / "Keeping").mkdir()
        (self.folder / "Keeping" / "raw.h").write_text(KEPT)
        declared = manifest("Keeping", "Library.Core", native=True) + (
            '\n[[native.bindings]]\nmodule = "Keeping.Raw"\nconventions = "posix"\nheader = ["raw.h"]\n'
            'symbols = ["after_ends", "after_own", "after_waiting", "after_large", "after_passing", "fills_again"]\n')
        program = self.program("Keeping", KEEPING, declared, "release")
        for more in ({}, {"NO_KEYS": "1"}, {"PASSING": "1"}):
            with self.subTest(more):
                done = subprocess.run([program], capture_output=True, text=True, timeout=600, env={**os.environ, **more})
                self.assertEqual(["blocks that others freed: little"] if "PASSING" in more else [
                    "threads leave nothing", "own blocks: little", "blocks of threads that wait: little",
                    "large blocks that they freed: little", "all memory again"],
                                 done.stdout.splitlines(), done.stderr[-2000:])

    def test_a_program_at_rest_keeps_little(self):
        (self.folder / "Resting").mkdir()
        (self.folder / "Resting" / "raw.h").write_text(KEPT)
        declared = manifest("Resting", "Library.Core", native=True) + (
            '\n[[native.bindings]]\nmodule = "Resting.Raw"\nconventions = "posix"\nheader = ["raw.h"]\n'
            'symbols = ["held", "begin_passing", "pass_blocks"]\n')
        done = subprocess.run([self.program("Resting", RESTING, declared, "release")], capture_output=True, text=True, timeout=600)
        self.assertEqual(["tasks at rest: little"] * 2, done.stdout.splitlines(), done.stderr[-2000:])

    def test_main_returns_while_threads_allocate_and_end(self):
        """With the report of a debug build too, which looks at the objects while the threads go on."""
        (self.folder / "Leaving").mkdir()
        (self.folder / "Leaving" / "raw.h").write_text(LEFT)
        declared = manifest("Leaving", "Library.Core", native=True) + (
            '\n[[native.bindings]]\nmodule = "Leaving.Raw"\nconventions = "posix"\nheader = ["raw.h"]\nsymbols = ["leave"]\n')
        for profile in ("default", "release", "debug"):
            program = self.program("Leaving", LEAVING, declared, profile)
            for turn in range(40):
                with self.subTest(profile, turn=turn):
                    done = subprocess.run([program, str(turn % 8 * 3)], capture_output=True, text=True, timeout=300,
                                          env={**os.environ, "BTRC_REPORT": "fail"})
                    self.assertEqual(3, done.returncode, done.stderr[-2000:])

    def test_a_program_without_core_has_the_heap_of_its_c_library(self):
        program = self.program("Bare", "void main() {}\n", manifest("Bare"))
        self.assertEqual(0, subprocess.run([program], timeout=60).returncode)


if __name__ == "__main__":
    unittest.main()
