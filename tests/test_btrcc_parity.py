"""Differential parity tests verifying the self-hosted `btrcc` compiler (`engine/btrc`)
against `btrcpy` (`engine/python/btrc`):
  - `.btrd` spec/target loading parity (`dump-spec`)
  - Spec-driven lexer and parser parity (`dump-lex`, `dump-parse`) on corpus, stdlib, and compiler sources
  - Byte-for-byte emitted C parity (`btrcc_bytes == btrcpy_bytes`) on corpus packages and a comprehensive
    pure-BTRC feature fixture
  - End-to-end `btrcc build` executable stdout/exit-code parity and `btrcc check` diagnostic behavior.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc import build, lexer, loader, parser, templates  # noqa: E402

HOST_TARGET = "macos" if sys.platform == "darwin" else ("windows" if sys.platform == "win32" else "linux")
SPEC_DIR = ROOT / "spec"
CORPUS_DIR = ROOT / "tests" / "corpus"

RICH_FEATURE_TOML = """\
[package]
name = "FeatureParity"
stdlib = ["Library.Core"]
"""

RICH_FEATURE_SOURCE = """\
//! Exercises primitives, structs, classes/ARC, inheritance, interfaces, plain & data enums,
//! generics, control flow, try/catch/finally, f-strings, Vector, Map, closures, defaults, operators, and @weak.

interface IScore {
	i64 score();
}

struct Vec2 implements IScore {
	public i64 x;
	public i64 y;

	public Vec2(i64 x, i64 y) {
		self.x = x;
		self.y = y;
	}

	@mut public void addInPlace(i64 dx, i64 dy) {
		self.x += dx;
		self.y += dy;
	}

	public Vec2 operator +(Vec2 other) {
		return Vec2(self.x + other.x, self.y + other.y);
	}

	public bool operator ==(Vec2 other) {
		return self.x == other.x && self.y == other.y;
	}

	public i64 score() {
		return self.x * 10 + self.y;
	}
}

enum Color {
	Red,
	Green,
	Blue,
}

enum Shape {
	Empty,
	Circle(i64 radius),
	Rect(i64 width, i64 height),
}

class Counter implements IScore {
	public i64 value;
	@weak public Counter? peer = null;

	public Counter(i64 start = 5) {
		self.value = start;
	}

	public i64 score() {
		return self.value;
	}

	public i64 bump(i64 by = 1) {
		self.value += by;
		return self.value;
	}
}

class BonusCounter extends Counter {
	public i64 bonus;

	public BonusCounter(i64 start, i64 bonus) {
		super(start);
		self.bonus = bonus;
	}

	public override i64 score() {
		return super.score() + self.bonus;
	}
}

class Box<T> {
	public T item;

	public Box(T item) {
		self.item = item;
	}

	public T get() {
		return self.item;
	}
}

@inline T pick<T>(bool left, T a, T b) {
	return left ? a : b;
}

i64 describeShape(Shape s) {
	switch (s) {
		case Shape.Empty:
			return 0;
		case Shape.Circle(r):
			return r * r;
		case Shape.Rect(w, h):
			return w * h;
	}
}

i64 colorWeight(Color c) {
	switch (c) {
		case Color.Red:
			return 1;
		case Color.Green:
			return 2;
		case Color.Blue:
			return 3;
	}
}

i64 risky(i64 x) {
	if (x < 0) {
		throw InvalidArgumentError("negative");
	}
	return x * 2;
}

i32 main() {
	// Primitives & structs
	Vec2 a = Vec2(2, 3);
	a.addInPlace(1, 2);
	Vec2 b = a + Vec2(4, 5);
	bool eq = b == Vec2(7, 10);
	Console.print(f"vec={b.x},{b.y} eq={eq} score={b.score()}");

	// Classes, inheritance, defaults, @weak, interfaces
	Counter base = Counter();
	base.bump();
	base.bump(4);
	BonusCounter sub = BonusCounter(10, 7);
	sub.peer = base;
	Counter? seenPeer = sub.peer;
	i64 peerVal = seenPeer != null ? seenPeer.value : -1;
	Vector<IScore> items = [a, base, sub];
	i64 total = 0;
	for it in items {
		total += it.score();
	}
	Console.print(f"peer={peerVal} total={total}");

	// Enums (plain & data) + generics
	i64 s1 = describeShape(Shape.Empty);
	i64 s2 = describeShape(Shape.Circle(4));
	i64 s3 = describeShape(Shape.Rect(3, 5));
	Box<i64> boxed = Box<i64>(pick(true, s2, s3));
	Console.print(f"shapes={s1},{s2},{s3} box={boxed.get()} col={colorWeight(Color.Blue)}");

	// Control flow, try/catch/finally
	i64 cleanup = 0;
	i64 caught = 0;
	try {
		caught = risky(-3);
	} catch (InvalidArgumentError err) {
		caught = err.message().length;
	} finally {
		cleanup = 99;
	}
	i64 okVal = risky(6);
	Console.print(f"try={caught},{cleanup},{okVal}");

	// Vector, Map, closures (non-capturing + mutable capture)
	Vector<i64> nums = [5, 1, 4, 2, 3];
	nums.sortBy((x, y) => x - y);
	i64 acc = 0;
	Function<void(i64)> addAcc = (i64 v) => {
		acc += v;
	};
	for n in nums {
		addAcc(n);
	}
	Map<string, i64> counts = {};
	counts["first"] = nums[0];
	counts["last"] = nums[nums.length - 1];
	Console.print(f"acc={acc} first={counts["first"] || 0} last={counts["last"] || 0}");
	return 0;
}
"""


def _collect_c_files(directory: Path) -> dict[str, bytes]:
    found: dict[str, bytes] = {}
    for root, _, files in os.walk(directory):
        for name in files:
            if name.endswith((".c", ".h")):
                full = Path(root) / name
                rel = full.relative_to(directory).as_posix()
                found[rel] = full.read_bytes()
    return dict(sorted(found.items()))


def _to_json_ast(node):
    if isinstance(node, tuple):
        return [_to_json_ast(item) for item in node]
    if isinstance(node, list):
        return [_to_json_ast(item) for item in node]
    return node


class BtrccParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory(prefix="btrcc-parity-")
        cls.tmp_root = Path(cls._tmp.name)
        cls.store_dir = cls.tmp_root / "store"
        cls.store_dir.mkdir()
        btrcc_copy = cls.tmp_root / "Btrcc"
        shutil.copytree(
            ROOT / "engine" / "btrc",
            btrcc_copy,
            ignore=shutil.ignore_patterns("build", ".DS_Store"),
        )
        res = build.build(str(btrcc_copy), str(cls.store_dir), jobs=4, target=HOST_TARGET)
        assert res is not None and not res.diagnostics, f"btrcpy failed to build engine/btrc: {res}"
        assert res.executable and Path(res.executable).exists(), "missing Btrcc executable"
        cls.btrcc_bin = Path(res.executable)
        cls.language = loader.load(SPEC_DIR)
        cls.language.grammar = parser.Grammar(cls.language)

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def _run_btrcc(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(self.btrcc_bin), *args, "--spec", str(SPEC_DIR)],
            capture_output=True,
            text=True,
            check=False,
        )

    def _assert_byte_identical_package(self, pkg_src: Path, run_exec: bool = False) -> None:
        work = Path(tempfile.mkdtemp(dir=self.tmp_root, prefix=f"pkg-{pkg_src.name}-"))
        py_pkg = work / "py_pkg"
        cc_emit = work / "cc_emit"
        shutil.copytree(pkg_src, py_pkg, ignore=shutil.ignore_patterns("build", ".DS_Store"))

        py_res = build.build(str(py_pkg), str(self.store_dir), jobs=4, target=HOST_TARGET)
        self.assertIsNotNone(py_res)
        self.assertEqual(py_res.diagnostics, [], f"btrcpy failed on {pkg_src.name}: {py_res.diagnostics}")

        cc_res = self._run_btrcc("emit", str(pkg_src), "--out", str(cc_emit), "--target", HOST_TARGET)
        self.assertEqual(cc_res.returncode, 0, f"btrcc emit failed on {pkg_src.name}:\n{cc_res.stderr}")

        py_c = _collect_c_files(py_pkg / "build" / HOST_TARGET)
        cc_c = _collect_c_files(cc_emit)
        self.assertEqual(sorted(cc_c.keys()), sorted(py_c.keys()), f"file set mismatch for {pkg_src.name}")
        self.assertGreater(len(py_c), 0, f"no C files emitted for {pkg_src.name}")
        for rel, expected_bytes in py_c.items():
            self.assertEqual(
                cc_c[rel],
                expected_bytes,
                f"byte mismatch in {pkg_src.name}/{rel} (py={len(expected_bytes)}B vs cc={len(cc_c[rel])}B)",
            )

        if run_exec:
            self.assertTrue(py_res.executable, f"expected executable from btrcpy for {pkg_src.name}")
            cc_build_dir = work / "cc_build"
            b_res = self._run_btrcc("build", str(pkg_src), "--out", str(cc_build_dir), "--target", HOST_TARGET)
            self.assertEqual(b_res.returncode, 0, f"btrcc build failed on {pkg_src.name}:\n{b_res.stderr}")
            cc_exe = Path(b_res.stdout.strip())
            self.assertTrue(cc_exe.exists(), f"missing btrcc executable at {cc_exe}")
            py_run = subprocess.run([py_res.executable], capture_output=True, text=True, check=False)
            cc_run = subprocess.run([str(cc_exe)], capture_output=True, text=True, check=False)
            self.assertEqual(cc_run.returncode, py_run.returncode, f"exit code mismatch for {pkg_src.name}")
            self.assertEqual(cc_run.stdout, py_run.stdout, f"stdout mismatch for {pkg_src.name}")

    def test_spec_reader_parity(self) -> None:
        for target_name in ("c", HOST_TARGET):
            with self.subTest(target=target_name):
                res = self._run_btrcc("dump-spec", "--target", target_name)
                self.assertEqual(res.returncode, 0, res.stderr)
                got = json.loads(res.stdout)
                target = templates.load(self.language, target_name)
                expected = {
                    "language": self.language.name,
                    "top": self.language.top,
                    "target": target.name,
                    "keywords": sorted(self.language.keywords),
                    "symbols": list(self.language.symbols),
                    "types": sorted(self.language.types),
                    "features": [feat.name for feat in self.language.features],
                    "targets": sorted(self.language.targets),
                    "patterns": len(self.language.grammar.patterns),
                    "identifiers": sorted(target.identifiers),
                }
                self.assertEqual(got, expected)

    def test_lexer_and_parser_parity(self) -> None:
        files = [
            CORPUS_DIR / "Hello" / "Program.btrc",
            CORPUS_DIR / "Hello" / "Geometry.btrc",
            CORPUS_DIR / "Objects" / "Counters.btrc",
            ROOT / "stdlib" / "Core" / "String.btrc",
            ROOT / "stdlib" / "Core" / "Vector.btrc",
            ROOT / "stdlib" / "Core" / "Map.btrc",
            ROOT / "engine" / "btrc" / "Lexer.btrc",
            ROOT / "engine" / "btrc" / "Parser.btrc",
        ]
        for path in files:
            rel = path.relative_to(ROOT).as_posix()
            with self.subTest(file=rel):
                src = path.read_text()
                toks = lexer.lex(src, self.language.symbols)
                py_lex = [[int(k), s, e, w] for k, s, e, w in zip(toks.kinds, toks.starts, toks.ends, toks.words)]
                lex_res = self._run_btrcc("dump-lex", str(path))
                self.assertEqual(lex_res.returncode, 0, lex_res.stderr)
                self.assertEqual(json.loads(lex_res.stdout), py_lex)

                py_decls = _to_json_ast(parser.Parser(toks, self.language.grammar).declarations(self.language.top))
                parse_res = self._run_btrcc("dump-parse", str(path))
                self.assertEqual(parse_res.returncode, 0, parse_res.stderr)
                self.assertEqual(json.loads(parse_res.stdout), py_decls)

    def test_corpus_byte_identical_c_and_exec(self) -> None:
        cases = [
            ("Hello", True),
            ("Objects", True),
            ("Shapes", False),
            ("Bases", False),
            ("Tracks", True),
            ("Containers", False),
        ]
        for name, run_exec in cases:
            with self.subTest(package=name):
                self._assert_byte_identical_package(CORPUS_DIR / name, run_exec=run_exec)

    def test_rich_feature_suite_byte_identical_and_exec(self) -> None:
        pkg = self.tmp_root / "FeatureParity"
        pkg.mkdir()
        (pkg / "btrc.toml").write_text(RICH_FEATURE_TOML)
        (pkg / "Program.btrc").write_text(RICH_FEATURE_SOURCE)
        self._assert_byte_identical_package(pkg, run_exec=True)

    def test_check_subcommand_ok_and_error(self) -> None:
        ok = self._run_btrcc("check", str(CORPUS_DIR / "Hello"), "--target", HOST_TARGET)
        self.assertEqual(ok.returncode, 0, ok.stderr)

        bad_pkg = self.tmp_root / "BadCheck"
        bad_pkg.mkdir()
        (bad_pkg / "btrc.toml").write_text('[package]\nname = "BadCheck"\n')
        (bad_pkg / "Program.btrc").write_text('i32 main() {\n\ti32 x = true;\n\treturn x;\n}\n')
        bad = self._run_btrcc("check", str(bad_pkg), "--target", HOST_TARGET)
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("E0103", bad.stderr)


if __name__ == "__main__":
    unittest.main()
