"""Tests for build profiles (default, debug, release, live) and target-driven `#line` debug info."""

import os
import re
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402
from manifests import here, manifest  # noqa: E402
from test_build import HELLO, Workspace  # noqa: E402


def compressed_sections(obj: bytes) -> bytes:
    """The sections that the compiler compressed in a 64-bit ELF object file, as gcc can do with debug info."""
    if not obj.startswith(b"\x7fELF"):
        return b""
    (table,), (size, count) = struct.unpack_from("<Q", obj, 40), struct.unpack_from("<HH", obj, 58)
    out = b""
    for at in range(table, table + size * count, size):
        flags, _, start, length = struct.unpack_from("<4Q", obj, at + 8)
        if flags & 0x800:  # SHF_COMPRESSED: a header of 24 bytes, then a zlib stream
            out += zlib.decompress(obj[start + 24:start + length])
    return out


class ProfilesAndLines(unittest.TestCase):
    def test_debug_release_live_profiles_coexist_and_run(self):
        ws = Workspace(self)
        r_def = build(ws.package, ws.store, language=ws.language)
        r_dbg = build(ws.package, ws.store, language=ws.language, profile="debug")
        r_rel = build(ws.package, ws.store, language=ws.language, profile="release")
        r_live = build(ws.package, ws.store, language=ws.language, profile="live")
        for res in (r_def, r_dbg, r_rel, r_live):
            self.assertEqual(res.diagnostics, [])
            self.assertEqual(ws.output(res), HELLO)
        # Each profile writes to its own build output path and no-ops cleanly afterward.
        self.assertNotEqual(r_def.executable, r_dbg.executable)
        self.assertNotEqual(r_dbg.executable, r_rel.executable)
        self.assertEqual(build(ws.package, ws.store, language=ws.language, profile="debug").ran(), [])
        self.assertEqual(build(ws.package, ws.store, language=ws.language, profile="release").ran(), [])
        # Default and release emit no `#line` directives; debug and live emit relative `#line` directives.
        def_c = (ws.package / "build" / here() / "Hello.Program.c").read_text()
        rel_c = (ws.package / "build" / f"{here()}-release" / "Hello.Program.c").read_text()
        dbg_c = (ws.package / "build" / f"{here()}-debug" / "Hello.Program.c").read_text()
        live_c = (ws.package / "build" / f"{here()}-live" / "Hello.Program.c").read_text()
        self.assertNotIn("#line ", def_c)
        self.assertNotIn("#line ", rel_c)
        self.assertIn('#line 6 "Program.btrc"', dbg_c)
        self.assertIn('#line 6 "Program.btrc"', live_c)
        # Debug object embeds the btrc source filename in debug info.
        obj = (ws.package / "build" / "objects" / f"{here()}-debug" / "Hello.Program.o").read_bytes()
        self.assertIn(b"Program.btrc", obj + compressed_sections(obj))

    def test_a_release_build_leaves_out_what_nothing_uses(self):
        ws = Workspace(self)
        target = "macos" if sys.platform == "darwin" else "linux"
        ws.write("Extra.btrc", "//! Has a function that nothing calls.\n\n"
                 "public i32 nothingCallsThis(i32 x) {\n\treturn x * 7;\n}\n\npublic i32 one() {\n\treturn 1;\n}\n")
        ws.main("Console.print(one());", before="import Hello.Extra;\n\n")
        for profile, kept in (("", True), ("release", False)):
            result = build(ws.package, ws.store, language=ws.language, target=target, profile=profile)
            self.assertEqual(result.diagnostics, [])
            self.assertEqual(ws.output(result), ["1"])
            self.assertEqual(b"nothingCallsThis" in Path(result.executable).read_bytes(), kept, profile)

    def test_moving_function_in_debug_profile_reuses_check_cache(self):
        ws = Workspace(self)
        r1 = build(ws.package, ws.store, language=ws.language, profile="debug")
        self.assertEqual(r1.diagnostics, [])
        dbg_file = ws.package / "build" / f"{here()}-debug" / "Hello.Geometry.c"
        before_lines = [int(m) for m in re.findall(r'#line (\d+) "Geometry\.btrc"', dbg_file.read_text())]
        self.assertTrue(before_lines)
        # Insert 10 blank lines above `square`: line numbers shift by +10, but check stays cached!
        geom = ws.package / "Geometry.btrc"
        geom.write_text("\n" * 10 + geom.read_text())
        r2 = build(ws.package, ws.store, language=ws.language, profile="debug")
        self.assertEqual(r2.diagnostics, [])
        self.assertNotIn("check Hello.Geometry.square", r2.ran())
        self.assertIn("compile Hello.Geometry", r2.ran())
        after_lines = [int(m) for m in re.findall(r'#line (\d+) "Geometry\.btrc"', dbg_file.read_text())]
        self.assertEqual(after_lines, [n + 10 for n in before_lines])
        self.assertEqual(ws.output(r2), HELLO)

    def test_debug_profile_generic_instances_have_line_directives(self):
        ws = Workspace(self)
        ws.write("Box.btrc", "public T bump<T : integer>(T x) {\n\tT y = x + 1;\n\treturn y;\n}\n")
        ws.main("Console.print(bump(i64(41)));", before="import Hello.Box;\n\n")
        r = build(ws.package, ws.store, language=ws.language, profile="debug")
        self.assertEqual(r.diagnostics, [])
        self.assertEqual(ws.output(r), ["42"])
        inst_c = (ws.package / "build" / f"{here()}-debug" / "instances" / "Hello.Box.c").read_text()
        self.assertIn('#line 2 "Box.btrc"', inst_c)
        self.assertIn('#line 3 "Box.btrc"', inst_c)

    def test_every_line_of_code_has_the_line_of_its_statement(self):
        ws = Workspace(self, "Gallery")
        ws.write("Track.btrc", """public class Track {
	private string name;
	public Track(string name) {
		self.name = name;
	}
	public string title(i64 count) {
		string whole = f"{self.name} {count}";
		Function<string(i64)> twice = (i64 more) => {
			string longer = whole + whole;
			return f"{longer} {more}";
		};
		return twice(count);
	}
}
""")
        ws.main('Console.print(Track("a").title(3));', before="import Gallery.Track;\n\n")
        result = build(ws.package, ws.store, language=ws.language, profile="debug")
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(ws.output(result), ["a 3a 3 3"])
        code = (ws.package / "build" / f"{here()}-debug" / "Gallery.Track.c").read_text().splitlines()
        first = next(at for at, text in enumerate(code) if text.startswith("#line "))
        places, line = {}, None  # which lines of the program each piece of its code is on; 0 is for what isn't the program's
        for text in code[first:]:
            if found := re.fullmatch(r'#line (\d+) "(Track.btrc|runtime)"', text):
                line = int(found[1]) if found[2] != "runtime" else 0
            elif text.strip():
                self.assertIsNotNone(line, f"no line for {text!r}")
                places.setdefault(line, []).append(text)
                line = None
        self.assertLessEqual(max(places), 14)
        self.assertTrue({4, 7, 8, 9, 10, 12} <= places.keys(), sorted(places))
        self.assertGreater(len(places[7]), 5)  # one statement of the program is many of the target's
        # A debugger that enters a function stops at its first statement, so its head is on no line of the program.
        self.assertTrue([text for text in places[0] if "Track__title" in text and text.endswith("{")], places[0])

    def test_unknown_profile_reports_e0004(self):
        ws = Workspace(self)
        r = build(ws.package, ws.store, language=ws.language, profile="bogus")
        self.assertEqual(r.diagnostics, [f"error E0004: target '{here()}' has no profile 'bogus'"])

    def test_cli_profile_flag_runs_program(self):
        ws = Workspace(self)
        proc = subprocess.run(
            [sys.executable, "-B", "-m", "btrc", "run", str(ws.package), "--store", str(ws.store),
             "--profile", "debug"],
            capture_output=True, text=True, env={"PYTHONPATH": str(ROOT / "engine" / "python"),
                                                 "PATH": subprocess.os.environ["PATH"]},
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.splitlines(), HELLO)

    def test_run_gives_the_program_its_arguments(self):
        with tempfile.TemporaryDirectory() as home:
            package = Path(home, "Words")
            package.mkdir()
            (package / "btrc.toml").write_text(manifest("Words", "Library.Core"))
            (package / "Main.btrc").write_text(
                'i32 main(Vector<string> args) {\n\tConsole.print(string.join(args.sliceFrom(1), "|"));\n\treturn 3;\n}\n')
            ran = subprocess.run(
                [sys.executable, "-B", "-m", "btrc.cli", "run", package, f"--store={home}/store", "--", "a b", "--store", "--", "=c"],
                capture_output=True, text=True, env={**os.environ, "PYTHONPATH": str(ROOT / "engine" / "python")})
        self.assertEqual((ran.returncode, ran.stdout, ran.stderr), (3, "a b|--store|--|=c\n", ""))

    def test_declarative_custom_profile_lines_template_and_bundled_lines(self):
        ws = Workspace(self)
        lang = ws.own_language()
        c_file = lang / "targets" / "c.btrd"
        c_file.write_text(c_file.read_text().replace(
            '@flags("-O2", profile = release)',
            '@flags("-O2", profile = release)\n@flags("-O0", profile = trace, lines)',
        ).replace(
            '@emit("return {value};",',
            '@emit("return {value};", profile_trace = "/* trace */ return {value};",',
        ))
        r = build(ws.package, ws.store, language=lang, profile="trace")
        self.assertEqual(r.diagnostics, [])
        self.assertEqual(ws.output(r), HELLO)
        geom_c = (ws.package / "build" / f"{here()}-trace" / "Hello.Geometry.c").read_text()
        self.assertIn('#line ', geom_c)
        self.assertIn("/* trace */ return", geom_c)
        # Non-compiling bundled target resolves `#line` markers on bundled external declarations too.
        metal_file = lang / "targets" / "metal.btrd"
        metal_file.write_text(metal_file.read_text().replace(
            'extension = "metal")',
            'extension = "metal", line = "// line {line} {file}")',
        ).replace(
            "target metal;",
            '@flags(profile = default, lines)\ntarget metal;',
        ))
        ws_m = Workspace(self)
        (ws_m.package / "Program.btrc").unlink()
        ws_m.write("Extra.btrc", "public i32 helper(i32 x) {\n\ti32 y = x + 1;\n\treturn y;\n}\n")
        ws_m.write("Kernel.btrc", "import Hello.Extra;\n\n@gpu(compute)\npublic void k(i32 n) {\n\ti32 a = helper(n);\n}\n")
        rm = build(ws_m.package, ws_m.store, language=lang, target="metal")
        self.assertEqual(rm.diagnostics, [])
        m_out = (ws_m.package / "build" / "metal" / "Hello.Kernel.metal").read_text()
        self.assertNotIn("\x00L", m_out)
        self.assertIn("// line ", m_out)

    def test_select_btrd_files_handles_reducible_body_and_comment_split_target(self):
        import tempfile
        from btrc import meta
        with tempfile.TemporaryDirectory(prefix="btrc-meta-") as tmp:
            d = Path(tmp)
            (d / "lang.btrd").write_text('@reducible("foo") void f() { target fake; }\n')
            (d / "a.btrd").write_text('@default @flags("-O0")target c;\n')
            (d / "b.btrd").write_text('target // split\nother;\n')
            sel = meta.select_btrd_files(d, "c")
            self.assertIsNotNone(sel)
            name, files = sel
            self.assertEqual(name, "c")
            self.assertIn(d / "lang.btrd", files)
            self.assertIn(d / "a.btrd", files)
            self.assertNotIn(d / "b.btrd", files)
            # Duplicate target split across a comment falls back to full load (None) so loader reports it.
            (d / "dup.btrd").write_text('target // dup\nc;\n')
            self.assertIsNone(meta.select_btrd_files(d, "c"))

    def test_release_and_live_profiles_on_gallery_with_classes_and_core(self):
        ws = Workspace(self, "Gallery")
        r_def = build(ws.package, ws.store, language=ws.language)
        r_rel = build(ws.package, ws.store, language=ws.language, profile="release")
        r_live = build(ws.package, ws.store, language=ws.language, profile="live")
        for res in (r_def, r_rel, r_live):
            self.assertEqual(res.diagnostics, [])
        self.assertEqual(ws.output(r_rel), ws.output(r_def))
        self.assertEqual(ws.output(r_live), ws.output(r_def))


if __name__ == "__main__":
    unittest.main()
