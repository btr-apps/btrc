"""Soundness tests for `by-value = true` foreign record pointer parameters (`const T *` and `T *`)."""

import tempfile
import unittest
from pathlib import Path

from tests.test_structs import _build_and_run, _check_error


class ValRecPointerTests(unittest.TestCase):
    def test_valrec_array_pair_and_nullable_rejections(self):
        with tempfile.TemporaryDirectory(prefix="btrc-valrec-ptr-") as td:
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
            rec_block = (
                '[[native.bindings.records]]\nname = "Pt"\nc-type = "Pt"\nby-value = true\n'
                'fields = [{ name = "x", type = "f64", c-type = "double" }, '
                '{ name = "y", type = "f64", c-type = "double" }]\n'
            )

            # Valid: `const Pt *` followed by non-length `int flags` binds and runs cleanly.
            ok_toml = (
                '[[native.bindings]]\nmodule = "ValOk.Geo"\nconventions = "c"\nheader = ["pt.h"]\n'
                'symbols = ["pt_with_flag"]\n' + rec_block
            )
            res, out = _build_and_run(tmp, "ValOk", {
                "pt.h": ok_hdr,
                "btrc.toml": ok_toml,
                "Main.btrc": "import ValOk.Geo;\nvoid main() { string.printLine(f\"{pt_with_flag(Pt(2.0, 3.0), 4)}\"); }\n",
            })
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            self.assertEqual(out, "9")

            # Soundness #7: array-pair `(const T*, count)`, unnamed `(const T*, size_t)`, out array-pair,
            # and `_Nullable` on `const T *` or `T *` must ALL fail cleanly with `E0144`.
            for sym in ("pt_sum_named", "pt_sum_unnamed", "pt_fill_out", "pt_nullable_in", "pt_nullable_out"):
                with self.subTest(bad_valrec_ptr=sym):
                    bad_toml = (
                        f'[[native.bindings]]\nmodule = "Bad_{sym}.Geo"\nconventions = "c"\nheader = ["pt.h"]\n'
                        f'symbols = ["{sym}"]\n' + rec_block
                    )
                    _check_error(tmp, f"Bad_{sym}", {
                        "pt.h": bad_hdr,
                        "btrc.toml": bad_toml,
                        "Main.btrc": "void main() {}\n",
                    }, "E0144")


if __name__ == "__main__":
    unittest.main()
