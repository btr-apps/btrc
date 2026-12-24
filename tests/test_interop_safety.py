"""What a safe binding must never let C or btrc do: close a handle twice, call into freed memory,
read past the end of memory that C owns, or give a constant another value than the C compiler does.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from test_bindings_tags import Bindings  # noqa: E402

from btrc import build  # noqa: E402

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


class Interop(unittest.TestCase):
    """Builds one package that binds one header, and runs it."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="btrc-interop-")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()

    def package(self, manifest: str, header: str, program: str, rules: str = BOX_RULES) -> build.Result:
        package = self.folder / "App"
        package.mkdir(exist_ok=True)
        (package / "package.btrd").write_text(
            f'package App;\n@path("{ROOT / "stdlib" / "Core"}") dependency Library.Core;\n')
        files = {"btrc.toml": BINDING + manifest, "box.h": header, "box.btrd": rules,
                 "Program.btrc": "import App.Raw;\n\n" + program}
        for name, text in files.items():
            (package / name).write_text(text)
        return build.build(package, self.folder / "store", language=ROOT / "spec")

    def prints(self, lines: list[str], manifest: str, header: str, program: str, rules: str = BOX_RULES,
               **environment: str) -> str:
        result = self.package(manifest, header, program, rules)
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
        manifest = 'symbols = ["fire"]\n' + TICK + self.CALL
        self.prints(["11 -7", "reached 0"], manifest, LATE, program)
        if sys.platform == "darwin":
            guarded = self.prints(["11 -7", "reached 0"], manifest, LATE, program,
                                  DYLD_INSERT_LIBRARIES="/usr/lib/libgmalloc.dylib")
            self.assertIn("GuardMalloc", guarded)

    def test_late_calls_from_other_threads(self):
        self.prints(
            ["0 wrong"], 'symbols = ["begin", "finish"]\n' + TICK + self.CALL, RACE,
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
            + '[[native.bindings.callbacks]]\nname = "Work"\nsig-type = "work_fn"\n'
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
            + '[[native.bindings.callbacks]]\nname = "Poke"\nsig-type = "poke_fn"\n'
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

    def let_go(self, field: str) -> None:
        self.refuses(
            "E0136", 'symbols = ["box_close", "box_open", "fire"]\n' + TICK + "realtime = true\n" + self.CALL,
            LATE + BOX.replace("#include <stdint.h>\n", ""),
            "class Box {\n\tpublic Tick? tick = null;\n\tpublic BoxHandle? handle = null;\n}\n\n"
            f"void register(Box box) {{\n\tTick tick = Tick((i32 n) => {{\n\t\tbox.{field} = null;\n\t\treturn n;\n\t}});\n"
            "\ttry {\n\t\tbox.tick = tick;\n\t\tkeep(tick);\n\t} catch (Error e) {\n\t\ttick.close();\n\t}\n}\n\n"
            "void main() {\n\tBox box = Box();\n\tbox.handle = box_open(7);\n\tregister(box);\n\ti32 got = fire(1);\n}\n")

    def test_realtime_code_cannot_let_go_of_a_callback(self):
        self.let_go("tick")

    @unittest.expectedFailure  # C's release function has no effect that a check could see, so this calls it there
    def test_realtime_code_cannot_let_go_of_a_handle(self):
        self.let_go("handle")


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
        '[[native.bindings.callbacks]]\nname = "Seen"\nsig-type = "seen_fn"\n'
        'calls = [{ symbol = "each_byte", fn = "seen", ctx = "user" }]\n')

    @unittest.expectedFailure  # an override can't name 'each_byte', and without one "param 'label' not bindable"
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

    @unittest.expectedFailure  # this builds, and C reads the callback's context as text
    def test_the_context_of_a_callback_is_a_context_argument(self):
        self.refuses(
            "'name' of 'say'", '[[native.bindings.callbacks]]\nname = "Seen"\nsig-type = "seen_fn"\n'
            'calls = [{ symbol = "say", fn = "seen", ctx = "name" }]\n',
            "#include <stdint.h>\n#include <stdio.h>\ntypedef void (*seen_fn)(void *ctx, int32_t byte);\n"
            "static inline void say(seen_fn seen, const char *name) { seen(NULL, puts(name)); }\n")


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
        known = Bindings().read("c", header).consts
        self.assertEqual([*map(str, worth.values())] * 2, [known[name].value for name in names])

    def test_an_operand_that_c_skips_gives_no_wrong_value(self):
        # C never divides here. The reader does, so it gives no value and the symbol isn't found.
        for text in ("0 && (1 / 0)", "1 || (1 / 0)", "1 ? 4 : (1 / 0)", "1 / 0", "1 % 0"):
            self.assertEqual({}, Bindings().read("c", f"#define V ({text})\nenum choice {{ C = V }};\n").consts, text)

    def test_a_choice_that_depends_on_the_size_of_a_record(self):
        # The record has 16 bytes. The reader doesn't know that, so it takes the type of both branches and no value.
        header = (
            "#include <stdint.h>\nstruct record { int64_t first; int64_t second; };\n"
            "#define LARGE (sizeof(struct record) > 8)\n#define MINUS (LARGE ? -5 : 6)\n"
            "#define WIDE (LARGE ? 5 : 6ULL)\n#define TOP (LARGE ? 0xFFFFFFFFFFFFFFFFULL : 6)\n"
            "#define SECOND (!LARGE ? 5 : 7)\n")
        self.prints(["1 -5 5 18446744073709551615 7"],
                    'symbols = ["LARGE", "MINUS", "WIDE", "TOP", "SECOND"]\n', header,
                    'void main() {\n\ti64 minus = MINUS();\n\tu64 wide = WIDE();\n\tu64 top = TOP();\n'
                    '\tConsole.print(f"{LARGE()} {minus} {wide} {top} {SECOND()}");\n}\n')
        unit = Bindings().read("c", header + (
            "enum choice { FIRST = MINUS, NEXT };\n#define AGAIN (MINUS + 1)\n"
            "struct holder { char bytes[SECOND]; };\nint take(char bytes[SECOND]);\n"))
        self.assertEqual({}, unit.consts)
        self.assertTrue(unit.tags["choice"].eval_failed)
        self.assertEqual({"LARGE", "MINUS", "WIDE", "TOP", "SECOND", "AGAIN"}, set(unit.sized))
        self.assertEqual("(MINUS + 1)", unit.sized["AGAIN"].value)
        self.assertNotIn(1, [f.type.array_len for f in unit.tags["holder"].fields])
        self.assertNotIn(5, [f.type.array_len for f in unit.tags["holder"].fields])


if __name__ == "__main__":
    unittest.main()
