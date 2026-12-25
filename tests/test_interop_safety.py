"""What a safe binding must never let C or btrc do: close a handle twice, call into freed memory,
read past the end of memory that C owns, or give a constant another value than the C compiler does.
"""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

import manifests  # noqa: E402
from header_text import HeaderReader  # noqa: E402
from test_bindings_tags import Bindings  # noqa: E402

from btrc import bind_pp, build, conventions, loader, templates  # noqa: E402

BINDING = (
    '[[native.bindings]]\nmodule = "App.Raw"\nconventions = "box"\nconventions-file = "box.btrd"\n'
    'header = ["box.h"]\n')
BOX_RULES = (
    "//! Box rules.\n\n@extends(c) @reader(c)\nconvention box;\n\n"
    '@map(pattern = "^Box\\\\s*\\\\*$", name = "BoxHandle", ownership = "unique", release = "box_close")\n'
    "handle box_handle;\n")
BOX = (
    "#include <stdio.h>\n#include <stdlib.h>\n#include <stdint.h>\n"
    "typedef struct Box Box;\nstruct Box { int32_t value; };\n"
    "static inline Box *box_open(int32_t value) {\n"
    "    Box *box = malloc(sizeof *box);\n    if (box) box->value = value;\n    return box;\n}\n"
    'static inline void box_close(Box *box) { printf("close %d\\n", (int)box->value); fflush(stdout); }\n')


ONE = "static inline int one(void) { return 1; }\n"
IN_ORDER = (
    'void main() {\n\tConsole.print(one());\n\tConsole.print("zwei é");\n\tConsole.print(one() + 2);\n'
    '\tConsole.printError("fehler ü");\n\tConsole.print(one() == 1);\n}\n')
PRINTED = "1\nzwei é\n3\nfehler ü\ntrue\n"


class Interop(unittest.TestCase):
    """Builds one package that binds one header, and runs it."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="btrc-interop-")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()

    def package(self, manifest: str, header: str, program: str, rules: str = BOX_RULES,
                target: str = "", check_only: bool = False, processor: str = "") -> build.Result:
        package = self.folder / "App"
        package.mkdir(exist_ok=True)
        own = "[package]" in manifest or "[dependencies]" in manifest  # it says itself what the package is
        named = "" if own else manifests.manifest("App", folders={"Library.Core": ROOT / "stdlib" / "Core"})
        files = {"btrc.toml": f"{BINDING}{manifest}\n{named}", "box.h": header, "box.btrd": rules,
                 "Program.btrc": "import App.Raw;\n\n" + program}
        for name, text in files.items():
            (package / name).write_text(text)
        return build.build(package, self.folder / "store", language=ROOT / "spec", target=target, check_only=check_only,
                           processor=processor)

    def prints(self, lines: list[str], manifest: str, header: str, program: str, rules: str = BOX_RULES,
               target: str = "", **environment: str) -> str:
        result = self.package(manifest, header, program, rules, target)
        self.assertEqual([], result.diagnostics)
        ran = subprocess.run([str(result.executable)], capture_output=True, text=True, timeout=60,
                             env={**os.environ, **environment})
        self.assertEqual((0, lines), (ran.returncode, ran.stdout.splitlines()), ran.stderr)
        return ran.stderr

    def refuses(self, message: str, manifest: str, header: str, program: str = "void main() {}\n") -> None:
        result = self.package(manifest, header, program)
        self.assertIn(message, "\n".join(result.diagnostics))


class ReleaseOnce(Interop):
    def test_release_by_hand_closes_once(self):
        self.prints(
            ["close 7", "closed by hand", "close 8"], 'symbols = ["box_open", "box_close"]\n', BOX,
            "void main() {\n\tBoxHandle? box = box_open(7);\n\tif (box != null) {\n\t\tbox_close(box);\n"
            '\t\tConsole.print("closed by hand");\n\t}\n\tBoxHandle? kept = box_open(8);\n}\n')

    def test_end_of_an_owned_record_is_not_bound(self):
        self.refuses(
            "cannot consume handle 'State'",
            'symbols = ["state_end"]\n[[native.bindings.records]]\nname = "State"\nc-type = "state_t"\n'
            'destroy = "state_end"\n',
            "typedef struct { int value; } state_t;\nstatic inline void state_end(state_t *state) { state->value = 0; }\n")


TICK = '[[native.bindings.callbacks]]\nname = "Tick"\nsig-type = "tick_fn"\nclosed-value = -7\n'
LATE = (
    "#include <stdint.h>\ntypedef int32_t (*tick_fn)(void *ctx, int32_t n);\n"
    "static tick_fn saved_fn;\nstatic void *saved_ctx;\n"
    "static inline void keep(tick_fn fn, void *ctx) { saved_fn = fn; saved_ctx = ctx; }\n"
    "static inline int32_t fire(int32_t n) { return saved_fn(saved_ctx, n); }\n")
RACE = (
    "#include <pthread.h>\n#include <stdatomic.h>\n#include <stdint.h>\n"
    "typedef int32_t (*tick_fn)(void *ctx, int32_t n);\n"
    "typedef struct { tick_fn fn; void *ctx; } entry_t;\n"
    "static entry_t entries[4096];\nstatic atomic_int made, wrong, stop;\nstatic pthread_t threads[3];\n"
    "static void *fire_all(void *arg) {\n"
    "    (void)arg;\n"
    "    for (unsigned turn = 0; !atomic_load(&stop); turn++) {\n"
    "        int last = atomic_load(&made) - 1 - (int)(turn % 8);\n"
    "        if (last < 0) continue;\n"
    "        int32_t got = entries[last].fn(entries[last].ctx, last);\n"
    "        if (got != last && got != -7) atomic_fetch_add(&wrong, 1);\n"
    "    }\n    return NULL;\n}\n"
    "static inline void begin(void) { for (int i = 0; i < 3; i++) pthread_create(&threads[i], NULL, fire_all, NULL); }\n"
    "static inline void keep(tick_fn fn, void *ctx) {\n"
    "    int at = atomic_load(&made);\n    entries[at] = (entry_t){ fn, ctx };\n    atomic_store(&made, at + 1);\n}\n"
    "static inline int32_t finish(void) {\n"
    "    atomic_store(&stop, 1);\n    for (int i = 0; i < 3; i++) pthread_join(threads[i], NULL);\n"
    "    return atomic_load(&wrong);\n}\n")

STRESS = (  # three threads make and drop callbacks, while three others call the last 64, most of them dropped
    "#include <pthread.h>\n#include <stdatomic.h>\n#include <stdint.h>\n"
    "typedef int32_t (*tick_fn)(void *ctx, int32_t n);\ntypedef void (*work_fn)(void *ctx);\n"
    "static _Atomic(tick_fn) tick;\nstatic _Atomic(void *) last[64];\n"
    "static atomic_int made, gone, wrong, stop;\n"
    "static work_fn work;\nstatic void *work_ctx;\n"
    "static void *make_all(void *arg) { (void)arg; for (int i = 0; i < 2000; i++) work(work_ctx); return NULL; }\n"
    "static void *fire_all(void *arg) {\n    (void)arg;\n"
    "    for (unsigned turn = 0; !atomic_load(&stop); turn++) {\n"
    "        void *ctx = atomic_load(&last[turn % 64]);\n        if (ctx == NULL) continue;\n"
    "        int32_t got = atomic_load(&tick)(ctx, 3);\n"
    "        if (got != 8 && got != -7) atomic_fetch_add(&wrong, 1);\n    }\n    return NULL;\n}\n"
    "static inline void keep(tick_fn fn, void *ctx) { (void)ctx; atomic_store(&tick, fn); }\n"
    "static inline void keep_one(void *ctx) { atomic_store(&last[atomic_fetch_add(&made, 1) % 64], ctx); }\n"
    "static inline void note(void) { atomic_fetch_add(&gone, 1); }\n"
    "static inline int32_t kept(void) { return atomic_load(&made) - atomic_load(&gone); }\n"
    "static inline int32_t wrong_calls(void) { return atomic_load(&wrong); }\n"
    "static inline void run_all(work_fn fn, void *ctx) {\n    pthread_t makers[3], callers[3];\n"
    "    work = fn;\n    work_ctx = ctx;\n"
    "    for (int i = 0; i < 3; i++) pthread_create(&callers[i], NULL, fire_all, NULL);\n"
    "    for (int i = 0; i < 3; i++) pthread_create(&makers[i], NULL, make_all, NULL);\n"
    "    for (int i = 0; i < 3; i++) pthread_join(makers[i], NULL);\n    atomic_store(&stop, 1);\n"
    "    for (int i = 0; i < 3; i++) pthread_join(callers[i], NULL);\n}\n")
COLLECT = (  # four threads call one callback until the program ends them
    "#include <pthread.h>\n#include <stdatomic.h>\n#include <stdint.h>\n#include <unistd.h>\n"
    "typedef int32_t (*tick_fn)(void *ctx, int32_t n);\nstatic tick_fn call_fn;\nstatic void *call_ctx;\nstatic atomic_int stop;\nstatic pthread_t callers[4];\n"
    "static void *call_all(void *arg) {\n    (void)arg;\n    while (!atomic_load(&stop)) { call_fn(call_ctx, 3); usleep(1); }\n"
    "    return NULL;\n}\n"
    "static inline void keep(tick_fn fn, void *ctx) {\n    call_fn = fn;\n    call_ctx = ctx;\n"
    "    for (int i = 0; i < 4; i++) pthread_create(&callers[i], NULL, call_all, NULL);\n}\n"
    "static inline void end_calls(void) {\n    atomic_store(&stop, 1);\n"
    "    for (int i = 0; i < 4; i++) pthread_join(callers[i], NULL);\n}\n")


class ArraysOfRecords(Interop):
    """`struct time times[2]` takes as many records as C declares, as a range of values."""

    MANIFEST = (
        'symbols = ["span", "swap"]\n[[native.bindings.records]]\nname = "Time"\nc-type = "struct time"\n'
        'by-value = true\nfields = [{ name = "nanoseconds", btrc = "ns", type = "i64", c-type = "int64_t" }, '
        '{ name = "seconds", type = "i32", c-type = "int32_t" }]\n')
    HEADER = (
        "#include <stdint.h>\nstruct time { int32_t seconds, unused; int64_t nanoseconds; };\n"
        "static inline int64_t span(const struct time times[2]) {\n"
        "    return (times[1].seconds - times[0].seconds) * 1000000000LL + times[1].nanoseconds - times[0].nanoseconds;\n}\n"
        "static inline void swap(struct time [2]);\nstatic inline void swap(struct time times[2]) {\n"
        "    struct time first = times[0];\n    times[0] = times[1];\n    times[1] = first;\n}\n")

    def test_a_range_of_records(self):
        self.prints(
            ["2000000005", "-2000000005 3 7", "wrong length"], self.MANIFEST, self.HEADER,
            "void main() {\n\tMemoryRange<Time> times = MemoryRange.allocate<Time>(2);\n"
            "\ttimes[0] = Time(2, 1);\n\ttimes[1] = Time(7, 3);\n"
            "\tConsole.print(span(times));\n\tswap(times);\n"
            '\tConsole.print(f"{span(times)} {times[0].seconds} {times[0].ns}");\n'
            "\ttry {\n\t\ti64 none = span(MemoryRange.allocate<Time>(1));\n\t} catch (PlatformError error) {\n"
            '\t\tConsole.print("wrong length");\n\t}\n}\n')


class LateCallbacks(Interop):
    CALL = 'calls = [{ symbol = "keep", fn = "fn", ctx = "ctx" }]\n'

    def test_call_after_the_drop_reaches_nothing(self):
        program = (
            "i32 fireOnce(i32 seed) {\n\tTick tick = Tick((i32 n) => n + seed);\n\ttry {\n\t\tkeep(tick);\n"
            "\t\treturn fire(1);\n\t} finally {\n\t\ttick.close();\n\t}\n}\n\n"
            "i32 fireBesideAnother() {\n\tTick other = Tick((i32 n) => n + 1000);\n\ttry {\n"
            "\t\treturn fire(2);\n\t} finally {\n\t\tother.close();\n\t}\n}\n\n"
            'void main() {\n\tConsole.print(f"{fireOnce(10)} {fire(2)}");\n\ti32 reached = 0;\n'
            "\tfor (i32 i = 0; i < 100; i += 1) {\n\t\treached += fireBesideAnother() == -7 ? 0 : 1;\n\t}\n"
            '\tConsole.print(f"reached {reached}");\n}\n')
        manifest = 'symbols = ["fire"]\n' + TICK + 'thread = "caller"\n' + self.CALL
        self.prints(["11 -7", "reached 0"], manifest, LATE, program)
        if sys.platform == "darwin":
            guarded = self.prints(["11 -7", "reached 0"], manifest, LATE, program,
                                  DYLD_INSERT_LIBRARIES="/usr/lib/libgmalloc.dylib")
            self.assertIn("GuardMalloc", guarded)

    def test_late_calls_from_other_threads(self):
        self.prints(
            ["0 wrong"], 'symbols = ["begin", "finish"]\n' + TICK + 'thread = "worker"\n' + self.CALL, RACE,
            "void one(i32 own) {\n\tTick tick = Tick((i32 n) => n == own ? n : -1);\n\ttry {\n\t\tkeep(tick);\n\t} finally {\n\t\ttick.close();\n\t}\n}\n\n"
            "void main() {\n\tbegin();\n\tfor (i32 i = 0; i < 4096; i += 1) {\n\t\tone(i);\n\t}\n"
            '\tConsole.print(f"{finish()} wrong");\n}\n')

    def test_threads_share_callbacks_without_a_race(self):
        checked = self.folder / "checked-cc"
        checked.write_text('#!/bin/sh\nexec cc -fsanitize=thread "$@"\n')
        checked.chmod(0o755)
        trial = subprocess.run([str(checked), "-x", "c", "-", "-o", str(self.folder / "trial")], text=True,
                               input="int main(void) { return 0; }\n", capture_output=True)
        if trial.returncode or subprocess.run([str(self.folder / "trial")], capture_output=True).returncode:
            self.skipTest("a program with ThreadSanitizer does not build or run here")
        manifest = (
            'symbols = ["keep_one", "kept", "note", "wrong_calls"]\n[native.bindings.overrides.keep_one]\n'
            'realtime = true\nparameters = { ctx = "callback_ctx:Tick" }\n' + TICK + "realtime = true\n" + self.CALL
            + '[[native.bindings.callbacks]]\nname = "Work"\nthread = "worker"\nsig-type = "work_fn"\n'
            + self.CALL.replace("keep", "run_all"))
        with mock.patch.dict(os.environ, BTRC_CC=str(checked)):
            self.prints(
                ["0 wrong, 0 kept"], manifest, STRESS,
                "class Noisy {\n\tpublic i32 own = 5;\n\n\t~Noisy() {\n\t\tnote();\n\t}\n}\n\n"
                "void one() {\n\tNoisy noisy = Noisy();\n\tTick tick = Tick((i32 n) => n + noisy.own);\n"
                "\tkeep_one(tick);\n\ttick.close();\n}\n\n"
                "void run() {\n\tWork work = Work(() => {\n\t\tone();\n\t});\n\ttry {\n\t\trun_all(work);\n"
                "\t} finally {\n\t\twork.close();\n\t}\n}\n\n"
                "void main() {\n\tTick first = Tick((i32 n) => n);\n\ttry {\n\t\tkeep(first);\n\t\trun();\n"
                "\t} finally {\n\t\tfirst.close();\n\t}\n"
                '\tConsole.print(f"{wrong_calls()} wrong, {kept()} kept");\n}\n')
            # Each call takes a second reference to `pair` and lets go of it, while main does the same. The pause lets calls
            # begin while it does.
            self.prints(
                ["true"], 'symbols = ["end_calls"]\n' + TICK + self.CALL, COLLECT,
                "class Pair {\n\tpublic Pair? other = null;\n}\n\n"
                "i32 take(Pair pair) {\n\tPair? second = null;\n\tsecond = pair;\n\treturn second == null ? 0 : 1;\n}\n\n"
                "void main() {\n\tPair pair = Pair();\n\tfor (i64 n = 0; n < 200; n += 1) {\n\t\tPair made = Pair();\n"
                "\t\tmade.other = pair.other;\n\t\tpair.other = made;\n\t}\n"
                "\tTick tick = Tick((i32 n) => take(pair));\n\ti64 taken = 0;\n"
                "\ttry {\n\t\tkeep(tick);\n\t\tfor (i64 n = 0; n < 1000; n += 1) {\n"
                "\t\t\tPair mine = Pair();\n\t\t\tmine.other = pair;\n\t\t\ttaken += take(pair);\n"
                "\t\t}\n\t\tend_calls();\n\t} finally {\n\t\ttick.close();\n"
                "\t}\n\tConsole.print(taken == 1000);\n}\n")

    def test_a_realtime_thread_leaves_the_closure_to_another(self):
        # The callback calls C, and C calls one that isn't realtime, which drops the first. So the realtime thread is
        # the last to leave a dropped callback, and no check of what btrc code calls can see that.
        header = LATE + (
            "#include <pthread.h>\ntypedef void (*poke_fn)(void *ctx);\nstatic poke_fn poke;\nstatic void *poke_ctx;\n"
            "static pthread_t audio;\nstatic int32_t got;\n"
            "static inline void keep_poke(poke_fn fn, void *ctx) { poke = fn; poke_ctx = ctx; }\n"
            "static inline void run_poke(void) { poke(poke_ctx); }\n"
            "static void *run(void *arg) { (void)arg; audio = pthread_self(); got = fire(1); return NULL; }\n"
            "static inline int32_t fire_there(void) {\n    pthread_t at;\n    pthread_create(&at, NULL, run, NULL);\n"
            "    pthread_join(at, NULL);\n    return got;\n}\n"
            "static int32_t at;\nstatic inline int32_t where(void) { return at; }\n"
            "static inline void note(void) { at = pthread_equal(audio, pthread_self()) ? 1 : 2; }\n")
        manifest = (
            'symbols = ["fire_there", "note", "run_poke", "where"]\n[native.bindings.overrides]\n'
            'run_poke = { realtime = true }\n' + TICK + "realtime = true\n" + self.CALL
            + '[[native.bindings.callbacks]]\nname = "Poke"\nthread = "caller"\nsig-type = "poke_fn"\n'
            + self.CALL.replace("keep", "keep_poke"))
        program = (
            "class Box {\n\tpublic Tick? tick = null;\n}\n\n"
            "class Noisy {\n\tpublic i32 own = 5;\n\n\t~Noisy() {\n\t\tnote();\n\t}\n}\n\n"
            "void register(Box box) {\n\tNoisy noisy = Noisy();\n\tTick tick = Tick((i32 n) => {\n\t\trun_poke();\n"
            "\t\treturn n + noisy.own;\n\t});\n\ttry {\n\t\tbox.tick = tick;\n\t\tkeep(tick);\n\t} catch (Error e) {\n"
            "\t\ttick.close();\n\t}\n}\n\n"
            "void main() {\n\tBox box = Box();\n\tPoke poke = Poke(() => {\n\t\tbox.tick = null;\n\t});\n\ttry {\n"
            "\t\tkeep_poke(poke);\n\t\tregister(box);\n"
            '\t\tConsole.print(f"{fire_there()} {where()}");\n\t} finally {\n\t\tpoke.close();\n\t}\n'
            '\tConsole.print(f"{where()}");\n}\n')
        self.prints(["6 0", "2"], manifest, header, program)

    HOLDER = "class Box {\n\tpublic Tick? tick = null;\n\tpublic BoxHandle? handle = null;\n}\n\n"

    def holds(self, program: str) -> build.Result:
        """Builds a program that keeps a callback for realtime code, and a handle, in a Box."""
        return self.package(
            'symbols = ["box_close", "box_open", "fire"]\n' + TICK + "realtime = true\n" + self.CALL,
            LATE + BOX.replace("#include <stdint.h>\n", ""), self.HOLDER + program)

    def let_go(self, field: str, effect: str) -> str:
        return "\n".join(self.holds(
            f"{effect} void drop(Box box) {{\n\tbox.{field} = null;\n}}\n\nvoid main() {{\n\tdrop(Box());\n}}\n").diagnostics)

    def test_realtime_code_lets_go_of_what_other_code_ends(self):
        for field in ("tick", "handle"):
            self.assertEqual("", self.let_go(field, "@realtime"))

    def test_code_that_never_blocks_cannot_let_go_of_a_callback(self):
        self.assertIn("'drop' forbids 'blocks', reached 'blocks' via drop > ", self.let_go("tick", "@ui"))

    @unittest.expectedFailure  # C's release function has no effect that a check could see, so this calls it there
    def test_code_that_never_blocks_cannot_let_go_of_a_handle(self):
        self.assertIn("'drop' forbids 'blocks', reached 'blocks' via drop > ", self.let_go("handle", "@ui"))

    def test_a_callback_for_realtime_code_changes_nothing_that_others_have(self):
        made = "\tTick tick = Tick((i32 n) => {{\n\t\t{}\n\t\treturn n;\n\t}});\n"
        own = ("void main() {{\n\tBox box = Box();\n\tbox.handle = box_open(7);\n" + made
               + "\ttry {{\n\t\tkeep(tick);\n\t\ti32 got = fire(1);\n\t}} finally {{\n\t\ttick.close();\n\t}}\n}}\n")
        given = ("void register(Box box) {{\n" + made
                 + "\ttry {{\n\t\tkeep(tick);\n\t}} finally {{\n\t\ttick.close();\n\t}}\n}}\n\nvoid main() {{\n\tregister(Box());\n}}\n")
        ended = "another thread still uses 'box' when this function has ended"
        shared = "another thread can use 'box' too, so leave that to an Atomic, or to @send code"
        read = "BoxHandle? kept = box.handle;"
        for change, program, text in (("box.tick = null;", own, shared), ("box.handle = null;", own, shared), (read, given, ended)):
            with self.subTest(change):
                self.assertIn(text, "\n".join(self.holds(program.format(change)).diagnostics))
        self.assertEqual([], self.holds(own.format(read)).diagnostics)


EACH = (
    "#include <stddef.h>\n#include <stdint.h>\n#include <string.h>\ntypedef void (*seen_fn)(void *ctx, int32_t byte);\n"
    "static inline int32_t each_byte(const char *label, const uint8_t *data, size_t length, seen_fn seen,\n"
    "                                void *user, int32_t *total, const char *hint) {\n"
    "    if (strcmp(label, \"ok\") != 0) return -1;\n    *total = hint ? (int32_t)strlen(hint) : 0;\n"
    "    for (size_t i = 0; i < length; i++) { seen(user, data[i]); *total += data[i]; }\n    return 0;\n}\n")


class CallsWithCallbacks(Interop):
    MANIFEST = (
        '[native.bindings.overrides.each_byte]\nstatus = "negative"\n'
        'parameters = { label = "text", data = "buffer:length", total = "out", hint = "nullable_text" }\n'
        '[[native.bindings.callbacks]]\nname = "Seen"\nthread = "caller"\nsig-type = "seen_fn"\n'
        'calls = [{ symbol = "each_byte", fn = "seen", ctx = "user" }]\n')

    def test_a_call_with_a_callback_takes_all_that_others_take(self):
        self.prints(
            ["6 6", "9 12", "refused"], self.MANIFEST, EACH,
            "class Sum {\n\tpublic i32 value = 0;\n}\n\nvoid main() {\n\tSum sum = Sum();\n\tSeen seen = Seen((i32 byte) => {\n"
            "\t\tsum.value += byte;\n\t});\n\ttry {\n\t\tMemoryRange<u8> data = MemoryRange.allocate<u8>(3);\n"
            "\t\tfor (i64 i = 0; i < 3; i += 1) {\n\t\t\tdata[i] = u8(i + 1);\n\t\t}\n"
            '\t\ti32 total = each_byte(seen, "ok", data, null);\n\t\tConsole.print(f"{total} {sum.value}");\n'
            '\t\ttotal = each_byte(seen, "ok", data, "abc");\n\t\tConsole.print(f"{total} {sum.value}");\n'
            '\t\ttotal = each_byte(seen, "wrong", data, null);\n\t} catch (PlatformError e) {\n'
            '\t\tConsole.print("refused");\n\t} finally {\n\t\tseen.close();\n\t}\n}\n')

    def test_the_context_of_a_callback_is_a_context_argument(self):
        self.refuses(
            "'name' of 'say'", '[[native.bindings.callbacks]]\nname = "Seen"\nthread = "caller"\nsig-type = "seen_fn"\n'
            'calls = [{ symbol = "say", fn = "seen", ctx = "name" }]\n',
            "#include <stdint.h>\n#include <stdio.h>\ntypedef void (*seen_fn)(void *ctx, int32_t byte);\n"
            "static inline void say(seen_fn seen, const char *name) { seen(NULL, puts(name)); }\n")

    def test_a_context_whose_type_has_a_name(self):
        """GLib names `void *` gpointer, and a convention can have a handle for that name."""
        self.prints(
            ["7"], '[[native.bindings.callbacks]]\nname = "Seen"\nthread = "caller"\nsig-type = "seen_fn"\n'
            'calls = [{ symbol = "say", fn = "seen", ctx = "data" }]\n',
            "#include <stdint.h>\n#include <stdio.h>\ntypedef void *pointer;\n"
            "typedef void (*seen_fn)(pointer data, int32_t byte);\n"
            "static inline void say(seen_fn seen, pointer data) { seen(data, 7); }\n",
            "void main() {\n\tSeen seen = Seen((i32 byte) => {\n\t\tConsole.print(byte);\n\t});\n\ttry {\n\t\tsay(seen);\n"
            "\t} finally {\n\t\tseen.close();\n\t}\n}\n",
            BOX_RULES + '\n@map(pattern = "^pointer$", name = "Object", ownership = "borrowed")\nhandle object_handle;\n')


LISTENED = (
    "#include <stddef.h>\n#include <stdint.h>\n#define OBJECT_VERSION 3\nstruct names { const char *first; };\n"
    "struct object_events {\n    uint32_t version;\n    void (*added)(void *data, uint32_t id, const struct names *names);\n"
    "    void (*removed)(void *data, uint32_t id);\n    int32_t (*count)(void *data), size;\n    const struct names *names;\n};\n"
    '#define OBJECT_NAME "object"\n#define OBJECT_LOWEST (-1)\nextern const int32_t object_size;\n'
    "struct other_events {\n    void (*tiny)(void *data, int8_t at);\n    void (*many)(void *data, ...);\n"
    "    void (*both[2])(void *data);\n    void (**far)(void *data);\n};\n"
    "static inline void other_watch(const struct other_events *events, void *data) { (void)events; (void)data; }\n"
    "typedef struct { const struct object_events *events; void *data; } hook;\nstatic hook hooks[2];\n"
    "static inline int32_t object_listen(int32_t at, const void *events, void *data) {\n"
    "    hooks[at] = (hook){ events, data };\n    return (int32_t)hooks[at].events->version;\n}\n"
    "static inline void object_watch(int32_t at, const struct object_events *events, void *data) {\n"
    "    object_listen(at, events, data);\n}\n"
    "static inline void object_change(struct object_events *events, void *data) { (void)events; (void)data; }\n"
    "static inline void object_send(uint32_t id) {\n    static const struct names names = { \"first\" };\n"
    "    for (int i = 0; i < 2; i++) {\n        const struct object_events *each = hooks[i].events;\n"
    "        if (each && each->added) each->added(hooks[i].data, id, &names);\n"
    "        if (each && each->removed) each->removed(hooks[i].data, id + 1);\n    }\n}\n")


class CallbacksInRecords(Interop):
    """A C function that takes a record of functions, and one context for them."""

    BOTH = (
        'symbols = ["object_send"]\n[[native.bindings.records]]\nname = "Names"\nc-type = "struct names"\n'
        "view = true\nalloc = false\n"
        '[[native.bindings.callbacks]]\nname = "Added"\nthread = "caller"\nc-result = "void"\nparams = [\n'
        '    { name = "data", c-type = "void *", role = "context" }, { name = "id", c-type = "unsigned int" },\n'
        '    { name = "names", c-type = "const struct names *", role = "view", view = "NamesView" }]\n'
        '[[native.bindings.callbacks.calls]]\nname = "listenForAdded"\nsymbol = "object_listen"\n'
        'fn = "events.added"\nfn-c-type = "struct object_events"\nctx = "data"\n'
        'values = { version = "OBJECT_VERSION", size = 8, removed = "null", count = "null" }\n'
        '[[native.bindings.callbacks]]\nname = "Removed"\nthread = "caller"\nc-result = "void"\nparams = [\n'
        '    { name = "data", c-type = "void *", role = "context" }, { name = "id", c-type = "uint32_t" }]\n'
        '[[native.bindings.callbacks.calls]]\nsymbol = "object_watch"\nctx = "data"\nfn = "events.removed"\n'
        'values = { added = "null", count = "null" }\n')

    def test_each_listener_gets_its_own_callback(self):
        program = (
            "class Seen {\n\tpublic i64 added = 0;\n\tpublic i64 removed = 0;\n}\n\n"
            "void listenOnce(Seen seen) {\n\tAdded added = Added((u32 id, NamesView names) => {\n"
            "\t\tseen.added += names.isNull() ? -1 : i64(id);\n\t});\n\ttry {\n"
            "\t\tConsole.print(listenForAdded(added, 0));\n"
            "\t\tRemoved removed = Removed((u32 id) => {\n\t\t\tseen.removed += i64(id);\n\t\t});\n"
            "\t\ttry {\n\t\t\tobject_watch(removed, 1);\n\t\t\tobject_send(1);\n"
            "\t\t} finally {\n\t\t\tremoved.close();\n\t\t}\n\t} finally {\n\t\tadded.close();\n\t}\n}\n\n"
            "void main() {\n\tSeen seen = Seen();\n\tlistenOnce(seen);\n\tobject_send(5);\n"
            '\tConsole.print(f"{seen.added} {seen.removed}");\n}\n')
        self.prints(["3", "1 2"], self.BOTH, LISTENED, program)

    def test_a_field_that_does_not_fit_is_refused(self):
        for old, new, message in (
                ("events.added", "events.moved", "'struct object_events' has no field 'moved'"),
                ("events.added", "events.version", "'version' of 'struct object_events' is no function"),
                ("events.added", "events.removed", "'removed' of 'struct object_events' takes (void *, unsigned), not "
                                                   "(void *, unsigned, const struct names *)"),
                ("events.removed", "events.count", "'count' of 'struct object_events' gives int, not void"),
                ("size = 8", "length = 8", "'struct object_events' has no field 'length'"),
                ("size = 8", 'size = "OBJECT_SIZE"', "'OBJECT_SIZE' is no whole number that"),
                ("size = 8", 'size = "OBJECT_NAME"', "'OBJECT_NAME' is no whole number that"),
                ("size = 8", 'size = "object_size"', "'object_size' is no whole number that"),
                ("size = 8", "size = 5000000000", "5000000000 doesn't fit in 'size' of 'struct object_events'"),
                ('"OBJECT_VERSION"', '"OBJECT_LOWEST"', "OBJECT_LOWEST doesn't fit in 'version'"),
                ("size = 8", "names = 8", "'names' of 'struct object_events' is no number"),
                ('removed = "null", count = "null"', 'removed = 8', "'values' has to say removed = \"null\", count = \"null\""),
                ('values = { added = "null", count = "null" }', "", "nothing sets the other functions of 'struct object_events'"),
                ('values = { added = "null", count = "null" }', "values = 8", "'values' are for the other fields"),
                ('fn = "events.removed"', 'fn = "events"', "'values' are for the other fields"),
                (', c-type = "unsigned int"', "", "takes (void *, unsigned, const struct names *), not (void *, "),
                ('"struct object_events"', '"struct object_event"', "in no record 'struct object_event'"),
                ("object_watch", "object_change", "C can write to 'events' of 'object_change'"),
                ('ctx = "data"\nfn = "events.removed"', 'fn = "events.removed"', "names no 'fn' or 'ctx'")):
            with self.subTest(new=new):
                self.assertIn(old, self.BOTH)
                self.refuses(message, self.BOTH.replace(old, new), LISTENED)

    def test_a_function_that_c_would_not_accept_is_refused(self):
        """Two types that btrc has one name for, such as `char` and `signed char`, are two types in C."""
        manifest = (
            '[[native.bindings.callbacks]]\nname = "Tiny"\nthread = "caller"\nc-result = "void"\nparams = [\n'
            '    { name = "data", c-type = "void *", role = "context" }, { name = "at", c-type = "signed char" }]\n'
            '[[native.bindings.callbacks.calls]]\nsymbol = "other_watch"\nctx = "data"\nfn = "events.tiny"\n'
            'values = { many = "null", both = "null" }\n')
        self.assertEqual([], self.package(manifest, LISTENED, "void main() {\n}\n").diagnostics)
        for old, new, message in (
                ("signed char", "char", "takes (void *, signed char), not (void *, char)"),
                ("events.tiny", "events.many", "'many' of 'struct other_events' takes any number of arguments"),
                ("events.tiny", "events.both", "'both' of 'struct other_events' is no function"),
                ("events.tiny", "events.far", "'far' of 'struct other_events' is no function")):
            with self.subTest(new=new):
                self.refuses(message, manifest.replace(old, new), LISTENED)

    def test_a_function_deeper_in_the_record_is_named_too(self):
        """C may call each function that it finds in the record, so the manifest says of every one that it's null."""
        for field, named in (("struct inner inside", "inside.moved"), ("union { int n; void (*moved)(int); }", "moved"),
                             ("union { void (*a)(int); void (*b)(void); } one", "one.a = \"null\", one.b"),
                             ("void (*(*moved)(void))(int)", "moved"), ("_Atomic(void (*)(int)) moved", "moved")):
            header = ("struct inner { void (*moved)(int); int n; };\n"
                      f"struct deep {{ {field}; void (*ready)(void *data); }};\n"
                      "static inline void deep_watch(const struct deep *events, void *data) { events->ready(data); }\n")
            manifest = (
                '[[native.bindings.callbacks]]\nname = "Ready"\nthread = "caller"\nc-result = "void"\n'
                'params = [{ name = "data", c-type = "void *", role = "context" }]\n'
                '[[native.bindings.callbacks.calls]]\nsymbol = "deep_watch"\nctx = "data"\nfn = "events.ready"\n')
            with self.subTest(field=field):
                self.refuses(f"'values' has to say {named} = \"null\"", manifest, header)
        program = "void main() {\n\tReady ready = Ready(() => Console.print(\"ready\"));\n\tdeep_watch(ready);\n}\n"
        self.prints(["ready"], manifest + 'values = { "inside.moved" = "null", "inside.n" = 3 }\n',
                    header.replace("_Atomic(void (*)(int)) moved", "struct inner inside"), program)

    def test_a_listener_of_pipewire(self):
        if (pipewire := next(iter(sorted(Path("/nix/store").glob("*-pipewire-*-dev/include"))), None)) is None:
            self.skipTest("no PipeWire headers in the Nix store")
        self.prints(
            ["7 3 true"], f'include-dirs = ["{pipewire}/pipewire-0.3", "{pipewire}/spa-0.2"]\n'
            '[[native.bindings.callbacks]]\nname = "Global"\nthread = "caller"\nc-result = "void"\nparams = [\n'
            '    { name = "data", c-type = "void *", role = "context" }, { name = "id", c-type = "uint32_t" },\n'
            '    { name = "permissions", c-type = "uint32_t" },\n'
            '    { name = "type", c-type = "const char *", role = "view", view = "ForeignReadView" },\n'
            '    { name = "version", c-type = "uint32_t" },\n'
            '    { name = "props", c-type = "const struct spa_dict *", role = "view", view = "ForeignReadView" }]\n'
            '[[native.bindings.callbacks.calls]]\nname = "listen"\nsymbol = "announce"\nctx = "data"\n'
            'fn = "events.global"\nfn-c-type = "struct pw_registry_events"\n'
            'values = { version = "PW_VERSION_REGISTRY_EVENTS", global_remove = "null" }\n',
            "#include <pipewire/pipewire.h>\nstatic inline void announce(const void *events, void *data) {\n"
            "    const struct pw_registry_events *each = events;\n"
            "    if (!each->global_remove) each->global(data, 7, 0, PW_TYPE_INTERFACE_Node, 3, NULL);\n}\n",
            "class Seen {\n\tpublic i64 id = 0;\n\tpublic i64 version = 0;\n\tpublic bool bare = false;\n}\n\n"
            "void main() {\n\tSeen seen = Seen();\n\tGlobal all = Global((u32 id, u32 permissions, ForeignReadView type, "
            "u32 version, ForeignReadView props) => {\n\t\tseen.id = i64(id);\n\t\tseen.version = i64(version);\n"
            "\t\tseen.bare = props.isNull();\n\t});\n\ttry {\n\t\tlisten(all);\n"
            '\t\tConsole.print(f"{seen.id} {seen.version} {seen.bare}");\n\t} finally {\n\t\tall.close();\n\t}\n}\n')


SAMPLES = (
    "#include <stddef.h>\n#include <stdint.h>\n#include <string.h>\n"
    "typedef struct Pool Pool;\nstruct Pool { uint8_t bytes[8]; int64_t length; };\n"
    "typedef struct { const void *data; int64_t length; const float *levels; uint32_t level_count; } Chunk;\n"
    "static const uint8_t samples[8] = { 1, 2, 3, 4, 5, 6, 7, 8 };\nstatic const float levels[2] = { 0.5f, 2.0f };\n"
    "static inline const void *samples_all(int64_t length) { return length == 1000 ? NULL : samples; }\n"
    "static inline int samples_map(uint64_t size, void **out) {\n"
    "    static uint8_t mapped[8];\n    memset(mapped, 7, 8);\n    *out = mapped;\n    return size == 3 ? -1 : 0;\n}\n"
    "static inline const uint8_t *row_bytes(int32_t row) { return row < 0 ? NULL : samples + row; }\n"
    "static inline int32_t row_length(int32_t row) { return row == 7 ? -5 : 4 - row; }\n"
    "static inline void chunk_fill(Chunk *chunk, int64_t length) {\n    chunk->data = samples;\n"
    "    chunk->length = length;\n    chunk->levels = levels;\n    chunk->level_count = 2;\n}\n"
    "typedef void (*chunk_fn)(void *context, const void *data, uint64_t size);\n"
    "static inline void samples_send(chunk_fn fn, void *context, uint64_t size) { fn(context, samples, size); }\n"
    "static inline const int32_t *numbers(uint64_t count) { static const int32_t all[4] = { 1, 2, 3, 4 };\n"
    "    (void)count; return all; }\n"
    "static inline const char *letters(size_t *count) { *count = 4; return \"abcdef\"; }\n"
    "static inline const Pool *pools(int32_t count) { static const Pool all[3] = { { { 0 }, 5 }, { { 0 }, 6 }, { { 0 }, 7 } };\n"
    "    (void)count; return all; }\n"
    "static inline Pool *pool_open(int64_t length) { static Pool pool; pool.length = length; return &pool; }\n"
    "static inline void pool_close(Pool *pool) { pool->length = 0; }\n")
VIEW_OF_PARAMETER = '[native.bindings.overrides.samples_all]\nresult = "view:ForeignReadView"\n'
VIEW_OF_FUNCTION = '[native.bindings.overrides.row_bytes]\nresult = "view:ForeignReadView"\n'
SHOW = (
    "string show(ForeignReadView view, i64 at) {\n\tMemoryRange<u8> two = MemoryRange.allocate<u8>(2);\n"
    "\tbool copied = view.copyBytesAt(at, two);\n"
    '\treturn f"{view.length()}: {view.readByteAt(at)} {view.readU16At(at)} {copied} {two[0]}";\n}\n\n')


class Lengths(Interop):
    """Memory that C hands out is read up to the length that the manifest names, and never past it."""

    def test_length_from_a_parameter(self):
        self.prints(
            ["8: 7 2055 true 7", "8: 8 0 false 0", "8: 0 0 false 0", "0: 0 0 false 0", "0: 0 0 false 0",
             "0: 0 0 false 0", "4: 0 0 7"],
            'symbols = ["samples_all", "samples_map"]\n' + VIEW_OF_PARAMETER + 'length = "length"\n'
            '[native.bindings.overrides.samples_map]\nstatus = "negative"\nlength = "arg0"\n'
            'parameters = { out = "out_view:ForeignWriteView" }\n', SAMPLES,
            SHOW + "void main() {\n\tfor (i64 at = 6; at < 9; at += 1) {\n\t\tConsole.print(show(samples_all(8), at));\n\t}\n"
            "\tConsole.print(show(samples_all(-1), 0));\n\tConsole.print(show(samples_all(1000), 0));\n"
            "\tConsole.print(show(samples_map(18446744073709551615).asReadOnly(), 0));\n"
            "\tForeignWriteView view = samples_map(4);\n\tview.writeU32At(2, 0);\n\tview.writeByteAt(-1, 9);\n"
            "\tview.writeByteAt(1, 0);\n"
            '\tConsole.print(f"{view.length()}: {view.readU32At(1)} {view.readByteAt(1)} {view.readByteAt(3)}");\n}\n')

    def test_length_from_a_function(self):
        self.prints(
            ["4: 3 1027 true 3", "4: 4 0 false 0", "0: 0 0 false 0", "0: 0 0 false 0"],
            'symbols = ["row_bytes", "row_length"]\n' + VIEW_OF_FUNCTION + 'length = "row_length"\n', SAMPLES,
            SHOW + "void main() {\n\tConsole.print(show(row_bytes(0), 2));\n\tConsole.print(show(row_bytes(0), 3));\n"
            "\tConsole.print(show(row_bytes(7), 0));\n\tConsole.print(show(row_bytes(-1), 0));\n}\n")

    def test_length_from_a_field(self):
        chunk = (
            '[[native.bindings.records]]\nname = "Chunk"\nc-type = "Chunk"\nfields = [\n'
            '    { name = "length", type = "i64", read-only = true },\n'
            '    { name = "level_count", type = "u32", read-only = true },\n'
            '    { name = "data", kind = "view", view = "ForeignReadView", length = "length" },\n'
            '    { name = "levels", kind = "view", view = "ForeignReadView", length = "level_count" },\n]\n')
        self.prints(
            ["8: 7 2055 true 7", "8: 8 0 false 0", "8: 2 0", "0: 0 0 false 0"],
            'symbols = ["chunk_fill"]\n' + chunk, SAMPLES,
            SHOW + "void main() {\n\tChunk chunk = Chunk();\n\tchunk_fill(chunk, 8);\n"
            "\tConsole.print(show(chunk.data(), 6));\n\tConsole.print(show(chunk.data(), 7));\n"
            "\tForeignReadView levels = chunk.levels();\n"
            '\tConsole.print(f"{levels.length()}: {levels.readF32At(4)} {levels.readF32At(8)}");\n'
            "\tchunk_fill(chunk, -8);\n\tConsole.print(show(chunk.data(), 0));\n}\n")

    def test_length_from_a_parameter_of_a_callback(self):
        self.prints(
            ["8 7 0", "0 0 0"],
            '[[native.bindings.callbacks]]\nname = "Send"\nthread = "caller"\nparams = [\n'
            '    { name = "context", c-type = "void *", role = "context" },\n    { name = "data", role = "view", '
            'view = "ForeignReadView", c-type = "const void *", length = "size" },\n'
            '    { name = "size", c-type = "uint64_t", type = "u64" },\n]\n'
            'calls = [{ symbol = "samples_send", fn = "fn", ctx = "context" }]\n', SAMPLES,
            "class Seen {\n\tpublic i64 length = 0;\n\tpublic u8 inside = 0;\n\tpublic u8 outside = 0;\n}\n\n"
            "void main() {\n\tSeen seen = Seen();\n\tSend send = Send((ForeignReadView data, u64 size) => {\n"
            "\t\tseen.length = data.length();\n\t\tseen.inside = data.readByteAt(6);\n"
            "\t\tseen.outside = data.readByteAt(8);\n\t});\n\ttry {\n\t\tsamples_send(send, 8);\n"
            '\t\tConsole.print(f"{seen.length} {seen.inside} {seen.outside}");\n'
            "\t\tsamples_send(send, 18446744073709551615);\n"
            '\t\tConsole.print(f"{seen.length} {seen.inside} {seen.outside}");\n'
            "\t} finally {\n\t\tsend.close();\n\t}\n}\n")

    def test_a_copy_is_as_long_as_the_length(self):
        self.prints(
            ["4 4", "0", "0", "samples_all"],
            'symbols = ["samples_all", "row_bytes", "row_length"]\n[native.bindings.overrides.samples_all]\n'
            'result = "copy"\nlength = "length"\n[native.bindings.overrides.row_bytes]\nresult = "copy"\n'
            'length = "row_length"\n', SAMPLES,
            "void main() {\n\tMemoryRange<u8> row = row_bytes(0);\n"
            '\tConsole.print(f"{row.length} {row[3]}");\n\tConsole.print(f"{row_bytes(7).length}");\n'
            '\tConsole.print(f"{samples_all(0).length}");\n\ttry {\n\t\tsamples_all(1000);\n'
            "\t} catch (PlatformError e) {\n\t\tConsole.print(e.operation);\n\t}\n}\n")

    def test_a_handle_to_memory_has_the_length_it_was_made_with(self):
        self.prints(
            ["16: 9 0", "0: 0"],
            'symbols = ["pool_open", "pool_close"]\n[native.bindings.overrides.pool_open]\nlength = "length"\n', SAMPLES,
            "void main() {\n\tPoolMemory? pool = pool_open(16);\n\tif (pool != null) {\n"
            "\t\tpool.writeByteAt(15, 9);\n\t\tpool.writeByteAt(16, 9);\n"
            '\t\tConsole.print(f"{pool.length()}: {pool.readByteAt(15)} {pool.asReadView().readByteAt(16)}");\n\t}\n'
            "\tPoolMemory? none = pool_open(-4);\n\tif (none != null) {\n"
            '\t\tConsole.print(f"{none.length()}: {none.readByteAt(0)}");\n\t}\n}\n',
            BOX_RULES.replace("^Box\\\\s*", "^Pool\\\\s*").replace('"BoxHandle"', '"PoolMemory"').replace(
                "box_close", "pool_close").replace("release =", 'memory = "readWrite", release ='))

    def test_a_length_counts_what_the_pointer_points_to(self):
        overrides = "".join(
            f'[native.bindings.overrides.{name}]\nrealtime = {fast}\nresult = "view:{view}"\nlength = "count"\n{more}'
            for name, fast, view, more in (("numbers", "true", "ForeignReadView", ""), ("pools", "true", "PoolView", ""),
                                           ("letters", "false", "ForeignReadView", 'parameters = { count = "out" }\n')))
        self.prints(
            ["12: 3 0", "0: 0 0", "abcd 0", "7 0 0", "0 0 0"],
            f'symbols = ["numbers", "letters", "pools"]\n{overrides}[[native.bindings.records]]\nname = "Pool"\n'
            'c-type = "Pool"\nview = true\nfields = [{ name = "length", type = "i64", read-only = true }]\n', SAMPLES,
            "@realtime @noThrow i32 at(u64 count, i64 offset) {\n\treturn numbers(count).readI32At(offset);\n}\n\n"
            'void show(u64 count) {\n\tConsole.print(f"{numbers(count).length()}: {at(count, 8)} {at(count, 12)}");\n}\n\n'
            "void main() {\n\tshow(3);\n\tshow(4611686018427387905);\n\tvar (text, count) = letters();\n"
            '\tConsole.print(f"{text.readCStringAt(0, 100)} {text.readCStringAt(5, 100).length}");\n'
            "\tfor (i32 given = 3; given > -4; given -= 6) {\n\t\tPoolView all = pools(given);\n"
            '\t\tConsole.print(f"{all.atOffset(2).length()} {all.atOffset(3).length()} {all.atOffset(-1).length()}");\n'
            "\t}\n}\n")

    def test_length_from_another_method_of_an_object(self):
        self.prints(
            ["4: 4 0", "close 4"],
            'symbols = ["box_open", "Box_memory", "Box_size"]\n[native.bindings.overrides]\n'
            'Box_memory = { result = "view:ForeignReadView", length = "Box_size", realtime = true }\n'
            'Box_size = { realtime = true }\n',
            "#include <stdint.h>\n#include <stdio.h>\ntypedef struct Box Box;\n"
            "typedef struct { const void *(*memory)(Box *box); uint64_t (*size)(Box *box); } Methods;\n"
            "struct Box { const Methods *methods; };\n"
            "static inline const void *box_memory(Box *box) { (void)box; return \"\\1\\2\\3\\4\\5\"; }\n"
            "static inline uint64_t box_size(Box *box) { (void)box; return 4; }\n"
            "static inline Box *box_open(void) {\n    static const Methods methods = { box_memory, box_size };\n"
            "    static Box box = { &methods };\n    return &box;\n}\n"
            'static inline void box_close(Box *box) { (void)box; puts("close 4"); fflush(stdout); }\n',
            "void main() {\n\tBoxHandle? box = box_open();\n\tif (box != null) {\n\t\tForeignReadView all = Box_memory(box);\n"
            '\t\tConsole.print(f"{all.length()}: {all.readByteAt(3)} {all.readByteAt(4)}");\n\t}\n}\n')

    def test_a_length_that_means_nothing_is_refused(self):
        for name, symbols, manifest in (
                ("missing", '"samples_all"', VIEW_OF_PARAMETER),
                ("row_length", '"row_bytes"', VIEW_OF_FUNCTION),
                ("chunk_fill", '"row_bytes", "chunk_fill"', VIEW_OF_FUNCTION),
                ("row", '"row_length"', "[native.bindings.overrides.row_length]\n")):
            with self.subTest(name):
                self.refuses(f"length '{name}' of '", f'symbols = [{symbols}]\n{manifest}length = "{name}"\n'
                             '[[native.bindings.records]]\nname = "Chunk"\nc-type = "Chunk"\nfields = []\n', SAMPLES)


QUEUE = (
    "#include <errno.h>\n#include <stdint.h>\n#include <stddef.h>\ntypedef struct Entry { int32_t value; } Entry;\n"
    "static inline Entry *queue_next(int32_t turn) {\n    static Entry entry = { 7 };\n"
    "    if (turn == 0) { errno = 9; return &entry; }\n    if (turn == 2) errno = 5;\n    return NULL;\n}\n"
    "static inline long queue_limit(int32_t turn) {\n    if (turn == 0) { errno = 9; return 4; }\n"
    "    if (turn == 2) errno = 22;\n    return -1;\n}\n"
    "static inline void *queue_map(uint64_t size) {\n    static uint8_t memory[4] = { 1, 2, 3, 4 };\n"
    "    if (size > 4) { errno = 12; return (void *)-1; }\n    return memory;\n}\n")


class ErrorNumbers(Interop):
    def test_the_end_is_no_error_unless_errno_says_so(self):
        self.prints(
            ["7 4", "end -1", "5 22"],
            'symbols = ["queue_next", "queue_limit"]\n[native.bindings.overrides.queue_next]\nstatus = "endErrno"\n'
            '[native.bindings.overrides.queue_limit]\nstatus = "endErrno"\n[[native.bindings.records]]\n'
            'name = "Entry"\nc-type = "Entry"\nalloc = false\nfields = [{ name = "value", type = "i32" }]\n', QUEUE,
            "void main() {\n\tfor (i32 turn = 0; turn < 2; turn += 1) {\n\t\tEntry? entry = queue_next(turn);\n"
            '\t\tstring value = entry == null ? "end" : f"{entry.value()}";\n'
            '\t\tConsole.print(f"{value} {queue_limit(turn)}");\n\t}\n\ti32 first = 0;\n'
            "\ttry {\n\t\tqueue_next(2);\n\t} catch (PlatformError e) {\n\t\tfirst = e.code;\n\t}\n"
            "\ttry {\n\t\tqueue_limit(2);\n\t} catch (PlatformError e) {\n"
            '\t\tConsole.print(f"{first} {e.code}");\n\t}\n}\n')

    def test_minus_one_is_an_error_for_the_types_of_posix_and_of_glibc(self):
        types = ("pid_t", "off_t", "ssize_t", "__pid_t", "__off_t", "__off64_t", "__ssize_t")
        header = "#include <errno.h>\n#include <sys/types.h>\n#ifndef __GLIBC__\n" + "".join(
            f"typedef {each} __{each};\n" for each in types[:3]) + "typedef off_t __off64_t;\n#endif\n" + "".join(
            f"static inline {each} get{i}(int no) {{\n    if (no) errno = no;\n    return no ? -1 : {i};\n}}\n"
            for i, each in enumerate(types))
        self.prints(
            ["21 21"], f"symbols = {[f'get{i}' for i in range(len(types))]}\n", header,
            "void main() {\n\ti64 good = 0;\n\ti64 bad = 0;\n" + "".join(
                f"\tgood += i64(get{i}(0));\n\ttry {{\n\t\tget{i}(3);\n\t}} catch (PlatformError e) {{\n"
                "\t\tbad += i64(e.code);\n\t}\n" for i in range(len(types)))
            + '\tConsole.print(f"{good} {bad}");\n}\n', BOX_RULES.replace("extends(c)", "extends(posix)"))

    def test_an_address_of_minus_one_is_an_error(self):
        self.prints(
            ["3 12"],
            'symbols = ["queue_map"]\n[native.bindings.overrides.queue_map]\nstatus = "invalidErrno"\n'
            'result = "view:ForeignReadView"\nlength = "size"\n', QUEUE,
            "void main() {\n\tu8 third = queue_map(4).readByteAt(2);\n\ttry {\n\t\tqueue_map(5);\n"
            '\t} catch (PlatformError e) {\n\t\tConsole.print(f"{third} {e.code}");\n\t}\n}\n')

    def test_a_list_of_text_that_ends_with_null(self):
        override = '[native.bindings.overrides.{}]\nresult = "str_array"\n'
        self.prints(
            ["3: one, zwölf, ", "0", "2: zwölf, "],
            'symbols = ["names", "names_of", "place"]\n' + "".join(map(override.format, ("names", "names_of", "place"))),
            "#include <stddef.h>\nstatic char *all[] = { \"one\", \"zwölf\", \"\", NULL };\nextern char **names;\n"
            "char **names = all;\nstatic inline char **names_of(int from) { return from < 0 ? NULL : all + from; }\n"
            "static char **after = all + 1;\nstatic inline char ***place(void) { return &after; }\n",
            'void main() {\n\tVector<string> all = names();\n\tConsole.print(f"{all.length}: {string.join(all, ", ")}");\n'
            '\tConsole.print(f"{names_of(3).length + names_of(-1).length}");\n\tVector<string> rest = place();\n'
            '\tConsole.print(f"{rest.length}: {string.join(rest, ", ")}");\n}\n')

    def test_the_functions_that_linux_declares_for_gnu_source(self):
        self.prints(
            ["7"], 'symbols = ["next_number"]\n',
            "#include <stdint.h>\n#define __USE_GNU 1\n#define __STDIO_INLINE static inline\n#ifdef __USE_GNU\n"
            "__STDIO_INLINE int32_t next_number(void) { return 7; }\n#endif\n",
            'void main() {\n\tConsole.print(f"{next_number()}");\n}\n', BOX_RULES.replace("extends(c)", "extends(posix)"))

    @unittest.skipUnless(sys.platform.startswith("linux"), "only the headers of Linux declare environ")
    def test_the_functions_of_linux_that_need_these(self):
        rules = {"opendir": "nullErrno", "readdir": "endErrno", "sysconf": "endErrno", "mmap": "invalidErrno"}
        (self.folder / "listed").mkdir()
        (self.folder / "listed" / "file").write_text("")
        self.prints(
            ["3 true true 4096 0 22"],
            'symbols = []\n[[native.bindings]]\nmodule = "App.System"\nconventions = "posix"\n'
            'sdk-header = ["dirent.h", "sys/mman.h", "unistd.h"]\nsymbols = ["opendir", "readdir", "sysconf", "environ", '
            '"mmap", "PROT_READ", "MAP_PRIVATE", "MAP_ANONYMOUS", "_SC_OPEN_MAX"]\n'
            + "".join(f'[native.bindings.overrides.{name}]\nstatus = "{status}"\n' for name, status in rules.items())
            + 'result = "view:ForeignReadView"\nlength = "arg1"\nparameters = { arg0 = "nullable_raw_buffer" }\n'
            '[native.bindings.overrides.environ]\nresult = "str_array"\n[[native.bindings.records]]\nname = "Entry"\n'
            'c-type = "struct dirent"\nalloc = false\nfields = [{ name = "d_name", btrc = "name", kind = "cstr" }]\n',
            "#include <stdint.h>\n",
            f'import App.System;\n\nvoid main() {{\n\tDirectoryStream folder = opendir("{self.folder}/listed");\n'
            "\ti32 count = 0;\n\ttry {\n\t\tEntry? entry = readdir(folder);\n\t\twhile (entry != null) {\n"
            "\t\t\tcount += 1;\n\t\t\tentry = readdir(folder);\n\t\t}\n\t} finally {\n\t\tfolder.close();\n\t}\n"
            "\tbool found = false;\n\tfor item in environ() {\n"
            '\t\tfound = found || item == "BTRC_PROBE=zwölf";\n\t}\n'
            "\ti32 how = i32(MAP_PRIVATE()) | i32(MAP_ANONYMOUS());\n"
            "\tForeignReadView page = mmap(null, 4096, i32(PROT_READ()), how, -1, 0);\n\ti32 code = 0;\n"
            "\ttry {\n\t\tmmap(null, 0, i32(PROT_READ()), how, -1, 0);\n\t} catch (PlatformError e) {\n"
            "\t\tcode = e.code;\n\t}\n\tbool many = sysconf(i32(SC_OPEN_MAX())) > 0;\n"
            '\tConsole.print(f"{count} {found} {many} {page.length()} {page.readByteAt(4095)} {code}");\n}\n',
            target="linux", BTRC_PROBE="zwölf")


class WhatTheCompilerSees(Interop):
    """A binding has the types and the macros that the C compiler has."""

    def test_an_enum_is_an_integer(self):
        self.prints(
            ["-1 -1 3 2147483648 -1"], 'symbols = ["who_value", "who_next", "blend", "mask_all", "who_swap"]\n'
            '[native.bindings.overrides.who_swap]\nparameters = { who = "inout" }\n',
            "#pragma GCC system_header\n#include <stdint.h>\n#include <stddef.h>\nenum who { SELF = 0, CHILDREN = -1 };\n"
            "typedef enum who who_t;\ntypedef enum { RED = 1, GREEN = 2, YELLOW = 3 } colour;\n"
            "enum mask { NOTHING = 0, ALL = 0x80000000u };\n"
            "static inline int32_t who_value(who_t who) { return who == CHILDREN ? -1 : 1; }\n"
            "static inline enum who who_next(enum who who) { return who == SELF ? CHILDREN : SELF; }\n"
            "static inline colour blend(const colour *colours, size_t count) {\n    unsigned all = 0;\n"
            "    for (size_t i = 0; i < count; i++) all |= (unsigned)colours[i];\n    return (colour)all;\n}\n"
            "static inline enum mask mask_all(enum mask mask) { return mask == ALL ? ALL : NOTHING; }\n"
            "static inline void who_swap(enum who *who) { *who = *who == SELF ? CHILDREN : SELF; }\n",
            "void main() {\n\tMemoryRange<i32> colours = MemoryRange.allocate<i32>(2);\n\tcolours[0] = 1;\n\tcolours[1] = 2;\n"
            "\tu32 all = mask_all(2147483648);\n"
            '\tConsole.print(f"{who_value(-1)} {who_next(0)} {blend(colours)} {all} {who_swap(0)}");\n}\n')
        self.refuses(
            "cannot classify parameter 'who' of 'find'", 'symbols = ["find"]\n',
            "enum who { SELF = 0, CHILDREN = -1 };\nstatic inline void find(enum who *who) { *who = SELF; }\n")

    def test_a_cast_wraps_a_value_that_the_type_cannot_hold(self):
        self.prints(
            ["1 -2147483648 -2005270527 true"], 'symbols = ["FIRST", "LAST", "FAILED", "same"]\n',
            "#pragma GCC system_header\n#include <stdint.h>\n#include <stdbool.h>\n"
            "typedef enum { FIRST = 0x1, LAST = (int)0x80000000 } kind;\n#define FAILED ((int)0x887A0001L)\n"
            "static inline bool same(int32_t first, int32_t last, int32_t failed) {\n"
            "    return first == FIRST && last == LAST && failed == FAILED;\n}\n",
            "void main() {\n\ti32 first = i32(FIRST());\n\ti32 last = i32(LAST());\n\ti32 failed = i32(FAILED());\n"
            '\tConsole.print(f"{first} {last} {failed} {same(first, last, failed)}");\n}\n')

    def test_the_branch_of_a_condition_is_the_one_the_compiler_takes(self):
        self.prints(
            ["300"], 'symbols = ["next"]\n',
            "#include <stdint.h>\n#if !defined(NARROW)\ntypedef int64_t count;\n#else\ntypedef int8_t count;\n#endif\n"
            "static inline count next(count from) { return from + 1; }\n",
            'void main() {\n\ti64 count = next(299);\n\tConsole.print(f"{count}");\n}\n')

    def test_a_vector_is_no_scalar(self):
        """A type with an attribute that makes it a vector says `float` and holds several."""
        for made in ("typedef float seen __attribute__((vector_size(16)));", "typedef __attribute__((__ext_vector_type__(3))) float seen;",
                     "typedef float four __attribute__((__vector_size__(16)));\ntypedef four seen;",
                     "typedef float __attribute__((ext_vector_type(2), aligned(4))) seen;"):
            for use, why in (("float take(seen it);", "cannot classify parameter 'it' of 'take': its type 'seen' is not bindable"),
                             ("seen take(void);", "cannot classify result of 'take' (type 'seen')"),
                             ("void take(const seen *it, int count);", "cannot classify parameter 'it' of 'take'")):
                with self.subTest(made=made, use=use):
                    self.refuses(why, 'symbols = ["take"]\n', f"{made}\n{use}\n")
        self.refuses("cannot classify parameter 'it' of 'take': its type 'vector_size float' is not bindable", 'symbols = ["take"]\n',
                     "float take(float it __attribute__((vector_size(16))));\n")

    def test_a_function_that_has_the_name_of_a_macro(self):
        """GLib writes the name of g_free in parentheses where it declares it, since a macro has it as well."""
        self.prints(
            ["300"], 'symbols = ["next"]\n',
            "#include <stdint.h>\nstatic inline int64_t (next)(int64_t from) { return from + 1; }\n"
            "#define next(from) (next)((from) + 0)\n",
            'void main() {\n\ti64 count = next(299);\n\tConsole.print(f"{count}");\n}\n')

    def test_an_enum_that_has_a_type_and_no_name(self):
        """Apple declares the error codes of its Security library and the codes of CoreAudio this way."""
        reader = HeaderReader(conventions.load_conventions(loader.load(ROOT / "spec"))["apple"])
        reader.read_text("typedef int OSStatus;\nCF_ENUM(OSStatus)\n{\n    errSecSuccess = 0,\n    errSecExpired = -67818,\n};\n"
                         "typedef CF_ENUM(OSStatus, Named) { errNamed = -5 };\n"
                         "typedef unsigned int UInt32;\nCF_ENUM(UInt32) { kOutput = 'auou', kNext };\nenum : UInt32 { kPlain = 'dflt' };\n")
        self.assertEqual({"errSecSuccess": "0", "errSecExpired": "-67818", "errNamed": "-5",
                          "kOutput": "1635086197", "kNext": "1635086198", "kPlain": "1684434036"},
                         {name: each.value for name, each in reader.unit.consts.items()})
        self.assertEqual("choice_set", reader.unit.types["Named"].kind)

    @unittest.skipUnless(sys.platform.startswith("linux"), "only the headers of Linux ask for _GNU_SOURCE")
    def test_a_build_without_a_target_has_what_linux_declares_for_gnu_source(self):
        self.prints(
            ["2097152"], 'symbols = []\n[[native.bindings]]\nmodule = "App.Files"\nconventions = "posix"\n'
            'sdk-header = ["fcntl.h"]\nsymbols = ["O_PATH"]\n', "#include <stdint.h>\n",
            'import App.Files;\n\nvoid main() {\n\tConsole.print(f"{O_PATH()}");\n}\n')

    def test_a_binding_is_for_the_processor_whose_headers_it_has(self):
        """The binder reads the headers as the compiler for one processor does, and a compiler for another says so."""
        folder, header = self.folder / "gnu", "#ifdef __aarch64__\n#define KIND 183\n#else\n#define KIND 62\n#endif\n"
        folder.mkdir()
        (folder / "stubs-32.h").write_text("")  # glibc asks for it then, and most PCs don't have it
        program = "void main() {\n\tConsole.print(KIND());\n}\n"
        for target in ("linux", "windows"):
            for processor, kind in (("x86_64", 62), ("aarch64", 183), ("", 62)):
                with self.subTest(target=target, processor=processor):
                    made = self.package('symbols = ["KIND"]\n', header, program, target=target, processor=processor)
                    self.assertEqual([], made.diagnostics)
                    if not processor and made.executable:
                        continue  # the compiler of this computer reads them for its own processor
                    [file] = [each for each in made.outputs if each.endswith("App.Raw.c")] or [None]
                    if file is None:
                        file = next((self.folder / "App" / "build" / f"{target}-{processor}").rglob("App.Raw.c"))
                    self.assertIn(f"return {kind};", next((self.folder / "App" / "build" / "bindings" / (
                        f"{target}-{processor}".strip("-"))).rglob("App.Raw.btrc")).read_text())
                    for instead, says in (("-Dother", "another processor"), ("-D__aarch64__", "__aarch64__"), ("-D__x86_64__", "__x86_64__")):
                        said = subprocess.run(["cc", "-U__x86_64__", "-U__aarch64__", instead, f"-I{self.folder}", "-fsyntax-only", str(file)],
                                              capture_output=True, text=True).stderr
                        read = re.search(r"the headers were read for (\w+), and this compiler makes code for ([\w ]+)", said)
                        self.assertEqual(None if says == f"__{processor or 'x86_64'}__" else (f"__{processor or 'x86_64'}__", says),
                                         read and read.groups())
            self.assertEqual([f"error E0004: target '{target}' has no processor 'arm'"],
                             self.package('symbols = ["KIND"]\n', header, program, target=target, processor="arm").diagnostics)

    def test_a_compiler_reads_the_headers_for_the_processor_that_it_makes_code_for(self):
        """Without `--processor` that is the only one, also if it isn't the first one that the target names."""
        other, own = self.folder / "other", "aarch64" if platform.machine() in ("arm64", "aarch64") else "x86_64"
        for instead in ("aarch64", "x86_64"):
            other.write_text(f'#!/bin/sh\nexec {shutil.which("cc")} -U__{own}__ -D__{instead}__ -I{self.folder} "$@"\n')
            other.chmod(0o755)
            with self.subTest(instead=instead), mock.patch.dict(os.environ, BTRC_CC=str(other)):
                said = "\n".join(self.package('symbols = ["one"]\n', ONE, "void main() {\n\tConsole.print(one());\n}\n").diagnostics)
                self.assertNotIn("the headers were read for", said)

    def test_the_headers_of_another_system(self):
        """Without the target's own SDK a program can be checked with the headers that are there, and isn't built."""
        sdk = self.folder / "sdk" / "include"
        sdk.mkdir(parents=True)
        (sdk / "features.h").write_text("#ifndef __linux__\n#error only for Linux\n#endif\n#define KIND 7\n")
        (sdk / "kind.h").write_text("#include <features.h>\nint kind_of(int);\n")
        entry = 'symbols = []\n[[native.bindings]]\nmodule = "App.Kinds"\nconventions = "posix"\nsdk-header = ["{}"]\nsymbols = ["{}"]\n'
        program = "import App.Kinds;\n\nvoid main() {\n\tConsole.print(kind_of(1));\n}\n"
        with mock.patch.dict(os.environ, SDKROOT=str(sdk.parent)):
            for target in ("macos", "ios", "ipados", "windows", "android", "web"):
                with self.subTest(target=target):
                    about = f"(SDKROOT needs the SDK of {target}, and {sdk.parent} has the headers of linux)"
                    made = self.package(entry.format("kind.h", "kind_of"), "", program, target=target)
                    if made.executable or made.diagnostics:
                        self.assertIn("only the headers of linux were there to read: SDKROOT needs the SDK of the target",
                                      "\n".join(made.diagnostics))
                    else:  # this computer has no compiler for the target, and another gets the C
                        self.assertTrue(any("#error \"only the headers of linux" in Path(each).read_text() for each in made.outputs))
                    self.assertEqual([], self.package(entry.format("kind.h", "kind_of"), "", program, target=target,
                                                      check_only=True).diagnostics)
                    for header, symbol, why in (("only_there.h", "one", "cannot locate sdk-header 'only_there.h'"),
                                                ("kind.h", "kinds", "symbol 'kinds' not found in declared headers/sources")):
                        said = self.package(entry.format(header, symbol), "", "import App.Kinds;\n\nvoid main() {}\n", target=target)
                        self.assertIn(f"App.Kinds: {why} {about}", "\n".join(said.diagnostics))

    def test_a_local_header_needs_no_sdk(self):
        """It's read with the macros of the target, also if the headers of another system are there."""
        sdk = self.folder / "sdk" / "include"
        sdk.mkdir(parents=True)
        (sdk / "features.h").write_text("#define KIND 7\n")
        header = "#include <stddef.h>\n#ifdef _WIN32\nstatic inline size_t two(void) { return 2; }\n#endif\n"
        program = "void main() {\n\ti64 count = two();\n\tConsole.print(count);\n}\n"
        with mock.patch.dict(os.environ, SDKROOT=str(sdk.parent)):
            made = self.package('symbols = ["two"]\n', header, program, target="windows")
        self.assertEqual([], made.diagnostics)
        self.assertFalse(any("only the headers of" in Path(each).read_text() for each in made.outputs))

    def test_the_sign_of_a_plain_char_is_the_target_s(self):
        """C leaves it open: a `char` of 200 is -56 on an x86-64 PC and a Mac, and 200 on Android. A buffer holds bytes."""
        header = (
            "#define LAST '\\xC8'\nenum { FIRST = '\\xC9' };\n#if LAST < 0\nenum { SIGNED = 1 };\n#else\n"
            "enum { SIGNED = 0 };\n#endif\n_Static_assert(((char)200 < 0) == SIGNED, \"the sign\");\n"
            "struct mark { char kind; signed char low; unsigned char high; };\n"
            "static inline char letter(void) { return (char)200; }\n#include <stddef.h>\n"
            "static inline void fill(char *to, size_t size) { while (size > 0) to[--size] = 'x'; }\n"
            "static inline struct mark mark(char kind) { struct mark made = {kind, -1, 255}; return made; }\n"
            'static inline const char *name(void) { return "\\xC3\\xA9"; }\n')
        manifest = (
            'symbols = ["LAST", "FIRST", "SIGNED", "fill", "letter", "mark", "name"]\n[[native.bindings.records]]\nname = "Mark"\n'
            'c-type = "struct mark"\nby-value = true\nfields = [{ name = "kind" }, { name = "low" }, { name = "high" }]\n')
        program = (
            "void main() {\n\tstring? text = name();\n\tif (text != null) {\n"
            '\t\tConsole.print(f"{LAST()} {FIRST()} {SIGNED()} {letter()} {mark(letter()).kind} {text}");\n\t}\n}\n')
        self.prints(["-56 -55 1 -56 -56 é"], manifest, header, program)
        for target, plain, last, first in (("macos", "i8", -56, -55), ("linux", "i8", -56, -55), ("windows", "i8", -56, -55),
                                           ("android", "u8", 200, 201)):
            with self.subTest(target=target):
                self.assertEqual([], self.package(manifest, header, program, target=target).diagnostics)
                module = next((self.folder / "App" / "build").rglob("App.Raw.btrc")).read_text()
                for line in (f"{plain} letter()", f"{plain} kind", "i8 low", "u8 high", f"return {last};",
                             f"return {first};", "string? name()", "fill(MemoryRange<u8> to)"):
                    self.assertIn(line, module)

    def test_typedefs_that_name_each_other(self):
        """C can't have such a circle, since a typedef only names what is known by then. A header with one is refused, by
        the binder or by the C compiler, which names the header."""
        self.prints(["5"], 'symbols = ["half"]\n', (
            "typedef int whole;\ntypedef whole number;\ntypedef number whole;\ntypedef whole whole;\n"
            "static inline whole half(number of) { return of / 2; }\n"), "void main() {\n\tConsole.print(half(10));\n}\n")
        for circle in ("typedef one two;\ntypedef two one;\n", "typedef one one;\n", "typedef one *two;\ntypedef two one;\n",
                       "typedef one two;\ntypedef two three;\ntypedef three four[2];\ntypedef four one;\ntypedef four one;\n",
                       "typedef int one;\ntypedef one *two;\ntypedef two one;\n"):
            for taken in ("one", "one *"):
                with self.subTest(circle=circle, taken=taken):
                    header = f"{circle}int take({taken}from);\n".replace("onefrom", "one from")
                    said = "\n".join(self.package('symbols = ["take"]\n', header, "void main() {}\n").diagnostics)
                    self.assertRegex(said, r"cannot classify parameter 'from' of 'take'|box\.h:\d+:\d+: error: ")

    def test_a_macro_that_a_flag_defines_is_defined_for_the_targets_with_the_flag(self):
        language = loader.load(ROOT / "spec")
        posix = conventions.load_conventions(language)["posix"]
        for name, flag in (("c", True), ("linux", True), ("android", True), ("windows", False), ("web", False)):
            flags = templates.load(language, name).flags_for("")
            self.assertEqual(flag, "-D_GNU_SOURCE" in flags, name)
            macros = bind_pp.Source(posix.compiled_for(language.targets, name, flags), "").macros
            self.assertEqual(flag, "_GNU_SOURCE" in macros, name)


class Constants(Interop):
    SHOW = 'void main() {\n\tConsole.print(f"{CALL()} {PLAIN()} {CALL() == expected()}");\n}\n'

    def test_constant_with_the_size_of_a_record(self):
        self.prints(
            [f"{0xC0005502 + (24 << 16)} 3 true"], 'symbols = ["CALL", "PLAIN", "expected"]\n', (
                "#include <stdint.h>\nstruct transfer { unsigned int end; unsigned int length; void *data; void *more; };\n"
                "#define CODE(dir, type, nr, size) (((dir) << 30) | ((type) << 8) | (nr) | ((size) << 16))\n"
                "#define BOTH(type, nr, record) CODE(3U, (type), (nr), (sizeof(record)))\n"
                "#define CALL BOTH('U', 2, struct transfer)\n#define PLAIN 3\n"
                "static inline uint64_t expected(void) { return CALL; }\n"), self.SHOW)

    @unittest.skipUnless(sys.platform == "linux", "Linux's own headers")
    def test_constants_of_the_linux_headers(self):
        self.prints(
            [f"{0xC0185502} {0x90044802}"],
            'sdk-header = ["linux/ioctl.h", "linux/usbdevice_fs.h", "linux/hidraw.h"]\nsymbols = ["USBDEVFS_BULK", "HIDIOCGRDESC"]\n',
            "", 'void main() {\n\tConsole.print(f"{USBDEVFS_BULK()} {HIDIOCGRDESC()}");\n}\n')

    def test_constants_that_compare_and_choose(self):
        worth = {
            "(1 ? 4 : 0)": 4, "0 ? 4 : 1 ? 5 : 6": 5, "1 != 0": 1, "1 == 2": 0, "3 > 2": 1, "2 >= 3": 0, "1 < 1": 0,
            "1 <= 1": 1, "1 && 2": 1, "1 && 0": 0, "0 || 3": 1, "!0": 1, "!7": 0, "-1 < 0U": 0, "-1 < 0": 1,
            "-7 / 2": -3, "-7 % 2": -1, "1 | 2 == 2": 1, "4 >> 1 > 1": 1, "0 && 1 || 1": 1, "(1 ? 0 : 1U) - 1 > 0": 1,
            "VALUE(22, 0, 1, 0)": 0x20016}
        header = "#include <stdint.h>\n#define VALUE(n, t, i, a) (((n) & 0xffff) | ((t != 0) ? 0x10000 : 0)\\\n"
        header += "    | ((i != 0) ? 0x20000 : 0) | ((a != 0) ? 0x40000 : 0))\n"
        header += "".join(f"#define V{i} {text}\n" for i, text in enumerate(worth))
        header += "enum choice { " + ", ".join(f"C{i} = {text}" for i, text in enumerate(worth)) + " };\n"
        header += "".join(f'_Static_assert((V{i}) == {n} && C{i} == {n}, "V{i}");\n' for i, n in enumerate(worth.values()))
        names = [f"{kind}{i}" for kind in "VC" for i in range(len(worth))]
        shown = " ".join(f"{{{name}()}}" for name in names)
        self.prints([" ".join(map(str, [*worth.values()] * 2))], f"symbols = {json.dumps(names)}\n", header,
                    f'void main() {{\n\tConsole.print(f"{shown}");\n}}\n')
        known = Bindings().read("c", header.replace("#include <stdint.h>\n", "")).consts
        self.assertEqual([*map(str, worth.values())] * 2, [known[name].value for name in names])

    def test_an_operand_that_c_skips_has_no_say(self):
        # C divides only in the last two, which have no value.
        for text, value in (("0 && (1 / 0)", "0"), ("1 || (1 / 0)", "1"), ("1 ? 4 : (1 / 0)", "4"), ("1 / 0", None), ("1 % 0", None)):
            known = Bindings().read("c", f"#define V ({text})\nenum choice {{ C = V }};\n").consts
            self.assertEqual({name: value for name in ("V", "C") if value}, {name: each.value for name, each in known.items()}, text)

    def test_a_choice_that_depends_on_the_size_of_a_record(self):
        # The record has 16 bytes. The reader doesn't know that, so it takes the type of both branches and no value.
        header = (
            "struct record { int64_t first; int64_t second; };\n"
            "#define LARGE (sizeof(struct record) > 8)\n#define MINUS (LARGE ? -5 : 6)\n"
            "#define WIDE (LARGE ? 5 : 6ULL)\n#define TOP (LARGE ? 0xFFFFFFFFFFFFFFFFULL : 6)\n"
            "#define SECOND (!LARGE ? 5 : 7)\n")
        self.prints(["1 -5 5 18446744073709551615 7"],
                    'symbols = ["LARGE", "MINUS", "WIDE", "TOP", "SECOND"]\n', "#include <stdint.h>\n" + header,
                    'void main() {\n\ti64 minus = MINUS();\n\tu64 wide = WIDE();\n\tu64 top = TOP();\n'
                    '\tConsole.print(f"{LARGE()} {minus} {wide} {top} {SECOND()}");\n}\n')
        unit = Bindings().read("c", header + (
            "enum choice { FIRST = MINUS, NEXT };\n#define AGAIN (MINUS + 1)\n"
            "struct holder { char bytes[SECOND]; };\nint take(char bytes[SECOND]);\n"))
        self.assertEqual([], [name for name, const in unit.consts.items() if const.header == "<memory>"])
        self.assertTrue(unit.tags["choice"].eval_failed)
        self.assertEqual({"LARGE", "MINUS", "WIDE", "TOP", "SECOND", "AGAIN"}, set(unit.sized))
        self.assertEqual("(MINUS + 1)", unit.sized["AGAIN"].value)
        self.assertNotIn(1, [f.type.array_len for f in unit.tags["holder"].fields])
        self.assertNotIn(5, [f.type.array_len for f in unit.tags["holder"].fields])


class Globals(Interop):
    """A variable that C can change is read each time, and `"out"` holds where a header says _Nullable."""

    HEADER = (
        "#include <stdint.h>\n#ifdef __clang__\n#pragma clang diagnostic ignored \"-Wnullability-extension\"\n#else\n"
        "#define _Nullable\n#endif\nstruct time { int32_t seconds; };\n"
        "typedef uint32_t port_t;\nextern port_t own_port;\nport_t own_port = 7;\n"
        "static inline void change(struct time *_Nullable left) { own_port += 1; if (left) left->seconds = 5; }\n")

    def test_a_variable_is_read_each_time(self):
        self.prints(["7", "8"], 'symbols = ["own_port", "change"]\n[native.bindings.overrides.change]\n'
                    'parameters = { left = "null" }\n', self.HEADER,
                    "void main() {\n\tConsole.print(own_port());\n\tchange();\n\tConsole.print(own_port());\n}\n")

    def test_out_gives_a_record_that_c_need_not_fill(self):
        self.prints(["5"], 'symbols = ["change"]\n[native.bindings.overrides.change]\nparameters = { left = "out" }\n'
                    '[[native.bindings.records]]\nname = "Time"\nc-type = "struct time"\nby-value = true\n'
                    'fields = [{ name = "seconds", type = "i32", c-type = "int32_t" }]\n', self.HEADER,
                    "void main() {\n\tConsole.print(change().seconds);\n}\n")


class Output(Interop):
    def test_an_error_text_comes_after_what_was_printed_before(self):
        result = self.package('symbols = ["one"]\n', ONE, IN_ORDER)
        self.assertEqual([], result.diagnostics)
        ran = subprocess.run([str(result.executable)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
        self.assertEqual(PRINTED, ran.stdout.decode())

    def test_a_failed_contract_comes_after_what_was_printed_before(self):
        wrong = {"halved(1)": "halved", "column(u32(9)).x": "matrix column index out of bounds"}
        for call, told in wrong.items():
            result = self.package('symbols = ["one"]\n', ONE, (
                "@requires(n % 2 == 0) i32 halved(i32 n) {\n\treturn n / 2;\n}\n"
                "f32x4 column(u32 at) {\n\tf32x4x4 m = f32x4x4(1.0);\n\treturn m[at];\n}\n"
                f'void main() {{\n\tConsole.print("before");\n\tConsole.print({call});\n}}\n'))
            self.assertEqual([], result.diagnostics)
            ran = subprocess.run([str(result.executable)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
            first, then = ran.stdout.decode().splitlines()
            self.assertEqual((1, "before"), (ran.returncode, first))
            self.assertIn(told, then)


@unittest.skipUnless(shutil.which("wine") and shutil.which("zig") and sys.platform == "linux",
                     "needs Wine and zig, as a C compiler for Windows")
class OnWindows(Interop):
    """What a program for Windows gets from the system, and what it writes to a console, under Wine."""

    def setUp(self):
        super().setUp()
        compiler = self.folder / "cc"
        compiler.write_text(  # zig waits for its input when it is asked for -###
            '#!/bin/sh\ncase " $* " in *" -### "*) exit 1;; esac\nexec zig cc -target x86_64-windows-gnu "$@"\n')
        compiler.chmod(0o755)
        self.wine = {**os.environ, "WINEPREFIX": str(self.folder / "wine"), "WINEDEBUG": "-all", "DISPLAY": "",
                     "WINEDLLOVERRIDES": "mscoree,mshtml=", "LC_ALL": "C.UTF-8", "TERM": "xterm"}
        self.addCleanup(subprocess.run, ["wineserver", "-k"], env=self.wine, timeout=60, check=False)
        with mock.patch.dict(os.environ, {"BTRC_CC": str(compiler)}):
            result = self.package('symbols = ["one"]\n', ONE, (
                "import Library.Core.Memory.Runtime;\n\n" + IN_ORDER[:-2] + "\tfor (i64 i = one(); i < Runtime.args().length; i++) {\n"
                "\t\tstring text = Runtime.arg(i);\n\t\tConsole.print(f\"{text.length} {text}\");\n\t}\n}\n"),
                target="windows")
        self.assertEqual([], result.diagnostics)
        self.program = str(result.executable)
        subprocess.run(["wine", "cmd", "/c", "exit"], capture_output=True, env=self.wine, timeout=300)  # sets Wine up

    def test_arguments_are_utf8(self):
        given = ["é", "日", "😀", "two words", "", "a\"b"]
        ran = subprocess.run(["wine", self.program, *given], capture_output=True, env=self.wine, timeout=300)
        self.assertEqual([f"{len(text.encode())} {text}" for text in given], ran.stdout.decode().splitlines()[4:])

    def test_a_pipe_and_a_file_get_the_bytes_in_order(self):
        program = Path(self.program)
        piped = subprocess.run(["wine", program], capture_output=True, env=self.wine, timeout=300)
        self.assertEqual(PRINTED.replace("fehler ü\n", ""), piped.stdout.decode())
        subprocess.run(["wine", "cmd", "/c", f"{program.name} > both.txt 2>&1"], capture_output=True, env=self.wine,
                       timeout=300, cwd=program.parent)
        self.assertEqual(PRINTED, (program.parent / "both.txt").read_bytes().decode())

    def test_the_last_error_of_a_function_from_any_header(self):
        """What the binder calls itself, GetLastError here, is declared if the package names a few headers only."""
        with mock.patch.dict(os.environ, {"BTRC_CC": str(self.folder / "cc")}):
            result = self.package(
                'symbols = ["fails"]\n', "#include <windef.h>\n#include <winuser.h>\n"
                "static inline BOOL fails(void) { SetLastErrorEx(5, 0); return FALSE; }\n",
                "void main() {\n\ttry {\n\t\tfails();\n\t} catch (PlatformError error) {\n\t\tConsole.print(error.code);\n\t}\n}\n",
                BOX_RULES.replace("@extends(c)", "@extends(windows)"), "windows")
        self.assertEqual([], result.diagnostics)
        ran = subprocess.run(["wine", str(result.executable)], capture_output=True, env=self.wine, timeout=300)
        self.assertEqual("5", ran.stdout.decode().strip())

    def test_a_console_shows_text_in_any_code_page(self):
        import pty

        shown, (reader, writer) = b"", pty.openpty()
        long = "日" * 1000
        with subprocess.Popen(["wine", "cmd", "/c", f"chcp 437 && {Path(self.program).name} é日 {long}"], stdin=writer,
                              stdout=writer, stderr=writer, env=self.wine, start_new_session=True,
                              cwd=Path(self.program).parent) as ran:
            os.close(writer)
            try:
                while part := os.read(reader, 65536):
                    shown += part
            except OSError:  # Linux ends a terminal that nobody has open any more with an error
                pass
            os.close(reader)
        self.assertEqual(0, ran.returncode)
        text = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", shown.decode().replace("\x1b[1C", " "))  # Wine skips over a space
        self.assertRegex(text, r"(?s)zwei é.*3.*fehler ü.*true.*5 é日")
        self.assertNotIn("\ufffd", text)
        self.assertGreaterEqual(text.count("日"), 1001)  # Wine draws a line again where it wraps


if __name__ == "__main__":
    unittest.main()
