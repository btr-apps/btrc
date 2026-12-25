"""What a binding makes of a pointer to a C struct that is a value (`const T *` and `T *`), and of a kernel's error number."""

import tempfile
import unittest
from pathlib import Path

from tests.test_structs import _build_and_run, _check_error


class StructPointerTests(unittest.TestCase):
    def test_array_pair_and_nullable_rejections(self):
        with tempfile.TemporaryDirectory(prefix="btrc-struct-ptr-") as td:
            tmp = Path(td)
            ok_hdr = (
                "#include <stddef.h>\n"
                "typedef struct { double x; double y; } Pt;\n"
                "static inline double pt_with_flag(const Pt *p, int flags) { return p->x + p->y + (double)flags; }\n"
            )
            bad_hdr = (
                ok_hdr
                + "static inline double pt_sum_named(const Pt *pts, size_t count) { (void)pts; return (double)count; }\n"
                + "static inline double pt_sum_unnamed(const Pt *, size_t);\n"
                + "static inline void pt_fill_out(Pt *out, size_t count) { (void)out; (void)count; }\n"
                + "static inline double pt_nullable_in(const Pt * _Nullable p) { return p ? p->x : 0.0; }\n"
                + "static inline void pt_nullable_out(Pt * _Nullable out) { (void)out; }\n"
            )
            # Valid: `const Pt *` followed by non-length `int flags` binds and runs cleanly.
            ok_toml = (
                '[[native.bindings]]\nmodule = "ValOk.Geo"\nconventions = "c"\nheader = ["pt.h"]\n'
                'symbols = ["pt_with_flag"]\n'
            )
            res, out = _build_and_run(tmp, "ValOk", {
                "pt.h": ok_hdr,
                "btrc.toml": ok_toml,
                "Main.btrc": "import ValOk.Geo;\nvoid main() { Console.print(f\"{pt_with_flag(Pt(2.0, 3.0), 4)}\"); }\n",
            })
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            self.assertEqual(out, "9")

            # Soundness #7: array-pair `(const T*, count)`, unnamed `(const T*, size_t)`, out array-pair,
            # and `_Nullable` on `const T *` or `T *` must ALL fail cleanly with `E0144`.
            for sym in ("pt_sum_named", "pt_sum_unnamed", "pt_fill_out", "pt_nullable_in", "pt_nullable_out"):
                with self.subTest(pointer=sym):
                    bad_toml = (
                        f'[[native.bindings]]\nmodule = "Bad_{sym}.Geo"\nconventions = "c"\nheader = ["pt.h"]\n'
                        f'symbols = ["{sym}"]\n'
                    )
                    _check_error(tmp, f"Bad_{sym}", {
                        "pt.h": bad_hdr,
                        "btrc.toml": bad_toml,
                        "Main.btrc": "void main() {}\n",
                    }, "E0144")


class KernelNumbers(unittest.TestCase):
    def test_an_error_number_of_apples_kernel_is_not_read_as_an_errno(self):
        # As an errno, 4 is EINTR, after which a program calls again.
        with tempfile.TemporaryDirectory(prefix="btrc-kernel-number-") as td:
            res, out = _build_and_run(Path(td), "Kernel", {
                "kernel.h": "typedef int kern_return_t;\nstatic inline kern_return_t ask(int answer) { return answer; }\n",
                "btrc.toml": '[[native.bindings]]\nmodule = "Kernel.Calls"\nconventions = "apple"\nheader = ["kernel.h"]\nsymbols = ["ask"]\n',
                "Main.btrc": "import Kernel.Calls;\nvoid main() {\n\task(0);\n\ttry {\n\t\task(4);\n\t} catch (PlatformError e) {\n"
                             "\t\tConsole.print(f\"{e.kind}: {e.message()}\");\n\t}\n}\n",
            })
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            self.assertEqual(out, "ErrorKind.Other: ask: an error of the library (code 4)")


if __name__ == "__main__":
    unittest.main()
