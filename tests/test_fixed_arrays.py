"""Fixed arrays, `T[N]`: values of one type, one after the other, whose number is part of the type.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest test_fixed_arrays
"""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from test_bindings import main_source, make_package
from test_build import ROOT
from ptx_text import verify_ptx_files
from test_gpu import find_oracle, in_sandbox, verify_dxil_files, verify_metal_live, verify_spirv

sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc import jobs, templates  # noqa: E402
from btrc.build import build  # noqa: E402
from btrc.loader import load  # noqa: E402
from formatted import format_source  # noqa: E402

STRUCTS = """public struct Light { public f32x3 at; public f32 power = 1.0; }
public struct Scene {
	public f32[4] weights = [1, 2, 3, 4];
	public Light[2] lights;
	public f32x3[3] points;
	public f32[2][3] rows;
	public u32 count = 0;
}
@align(64) public struct Cell { public f32[3] w; public u32 tag; }
"""
KERNEL = STRUCTS + """public const i32[6] ZIGZAG = [0, 1, 8, 16, 9, 2];

public const Light[2] LIGHTS = [Light(f32x3(1, 2, 3), 4), Light(f32x3(5, 6, 7), 8)];
public const f32[4] HALVES = [0.5; 4];
public struct Tables { public static const f32[2][2] TURN = [[0, 1], [1, 0]]; public static const f32 GAIN = 2.0; }

f32 total(f32[4] weights) { f32 made = 0; for each in weights { made += each; } return made; }
f32 power(Light light) { return light.power; }

@gpu(compute)
public void step(ReadBuffer<Scene> src, ReadWriteBuffer<Scene> state, WriteBuffer<Cell> out, Scene uniform, f32 dt) {
	u32 i = GPU.globalId().x;
	Scene s = src[i];
	s.weights[1] = dt;
	s.weights[i & 3] += total(uniform.weights);
	s.lights[i & 1].power = f32(ZIGZAG[i & 3]);
	s.rows[1][2] = s.points[2].x;
	s.weights[2] += total(HALVES) + LIGHTS[i & 1].power + power(LIGHTS[1]) + Tables.TURN[i & 1][1] * Tables.GAIN;
	for each in ZIGZAG { s.count += u32(each); }
	f32[4] copy = HALVES;
	f32[2][3] grid = [[dt; 3]; 2];
	s.rows = grid;
	if (copy == HALVES) { copy[0] = 1; s.weights = copy; }
	if (s.weights == uniform.weights) { s.count += 1; }
	if (s.lights == uniform.lights && s.points == uniform.points && s.rows == uniform.rows) { s.count += 2; }
	state[i] = s;
	state[i].weights[2] = 4;
	i32[3] local = [1, 2, 3];
	local[i & 1] = 7;
	out[i] = Cell([s.weights[0], 2, f32(local[2])], s.count);
}
"""

STORED = ("E0118: this constant is stored in the program, so its value is written out: numbers and other constants, or "
          "structs and arrays of them")
LENGTH = "E0102: a length is a whole number, or a constant that is one"


class Programs(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="btrc-fixed-arrays-")
        self.addCleanup(folder.cleanup)
        self.folder, self.made = Path(folder.name), 0

    def package(self, files: dict[str, str] | str) -> Path:
        self.made += 1
        return make_package(self.folder, f"Arrays{self.made}", {"Main.btrc": files} if isinstance(files, str) else files)

    def prints(self, files: dict[str, str] | str, expected: list[str]) -> str:
        """Builds and runs a program, checks what it prints, and returns the C of its modules."""
        package = self.package(files)
        result = build(package, self.folder / "store")
        self.assertEqual(result.diagnostics, [])
        scribbled = {**os.environ, "MALLOC_PERTURB_": "165", "MallocScribble": "1"}  # what is freed gets other bytes
        done = subprocess.run([result.executable], capture_output=True, text=True, timeout=30, env=scribbled)
        self.assertEqual((done.stdout.splitlines(), done.stderr, done.returncode), (expected, "", 0))
        return package.name

    def code(self, name: str) -> str:
        """The C of the main module of a package that `prints` built."""
        return "".join(path.read_text() for path in (self.folder / name / "build").rglob(f"{name}.Main.c"))

    def reports(self, source: str, expected: list[str]) -> None:
        result = build(self.package(source), self.folder / "store", check_only=True)
        self.assertEqual([each.replace("error ", "") for each in result.diagnostics], expected)


class Arrays(Programs):
    def test_a_struct_with_arrays_has_the_same_layout_in_c_and_on_a_gpu(self):
        package = self.package(STRUCTS + """
void main() {
	Cell c = Cell([1, 2, 3], 4);
	Scene s = Scene([1, 2, 3, 4], [Light(f32x3(1, 2, 3)), Light(f32x3(1, 2, 3))],
		[f32x3(1, 2, 3), f32x3(1, 2, 3), f32x3(1, 2, 3)], [[1, 2, 3], [4, 5, 6]]);
	Console.print(f"{@sizeOf<Scene>()} {@alignOf<Scene>()} {@sizeOf<Cell>()} {@sizeOf<f32[2][3]>()} {c.tag} {s.count}");
}
""")
        result = build(package, self.folder / "store")
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(subprocess.check_output([result.executable], text=True, timeout=30), "160 16 64 24 4 0\n")
        source = main_source(package) + "\n#include <stddef.h>\n"
        for field, offset in (("weights", 0), ("lights", 16), ("points", 80), ("rows", 128), ("count", 152)):
            source += f'_Static_assert(offsetof({package.name}__Main__Scene, {field}) == {offset}, "{field}");\n'
        done = subprocess.run(["cc", "-std=c11", "-pedantic-errors", "-fsyntax-only", "-x", "c", "-"], input=source,
                              capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        kernels = make_package(self.folder, "Kernels", {"Main.btrc": KERNEL})  # Core compares its arrays
        made = {}
        for target in ("metal", "wgsl"):
            result = build(kernels, self.folder / "store", target=target)
            self.assertEqual(result.diagnostics, [], target)
            made[target] = result.outputs[0]
        for line in ("@align(16) @size(16) weights: array<f32, 4>,", "@align(16) @size(64) lights: array<",
                     "@align(16) @size(48) points: array<vec3<f32>, 3>,", "@size(24) rows: array<array<f32, 3>, 2>,"):
            self.assertIn(line, Path(made["wgsl"]).read_text())
        metal = Path(made["metal"]).read_text()  # a constant is stored once
        self.assertRegex(metal, r"\nconstant \w+ Kernels_qMain_qZIGZAG = \w+\{ \{ 0, 1, 8, 16, 9, 2 \} \};\n")
        self.assertRegex(metal, r"\nconstant \w+ Kernels_qMain_qTables_qTURN = ")
        verify_metal_live(made["metal"])
        if (naga := find_oracle("/nix/store/*naga*/bin/naga")) and not in_sandbox():
            done = subprocess.run([naga, made["wgsl"]], capture_output=True, text=True, timeout=30)
            self.assertEqual(done.returncode, 0, done.stderr)
        result = build(kernels, self.folder / "store", target="ptx")
        self.assertEqual(result.diagnostics, [], "ptx")
        [made] = verify_ptx_files(result.outputs).values()
        self.assertRegex(made["text"], r"\n\.global \.align 4 \.b32 %\w+\[6\] = \{0, 1, 8, 16, 9, 2\};\n")  # and here
        result = build(kernels, self.folder / "store", target="dxil")
        self.assertEqual(result.diagnostics, [], "dxil")
        [made] = verify_dxil_files(result.outputs).values()
        if made["ir"]:  # a constant is stored once here too
            self.assertIn(" constant [6 x i32] [i32 0, i32 1, i32 8, i32 16, i32 9, i32 2]", made["ir"])
        made = build(kernels, self.folder / "store", target="spirv")
        self.assertEqual(made.diagnostics, [])
        verify_spirv(Path(made.outputs[0]).read_bytes())
        if (tool := find_oracle("/nix/store/*spirv-tools*/bin/spirv-val")) and not in_sandbox():
            done = subprocess.run([tool, "--target-env", "vulkan1.2", made.outputs[0]], capture_output=True, text=True, timeout=30)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_a_table_keeps_its_lines(self):
        table = "const i32[5] CODES = [\n\t1, 2, 3,\n\t4, 5,\n];\n"
        grid = "void main() {\n\tf32[2][2] made = [\n\t\t[1, 0],\n\t\t[0, 1],\n\t];\n}\n"
        language = jobs.language({"language": str(ROOT / "spec"), "identity": ""})
        for source, expected in (
                (table, table), (grid, grid),
                (table.replace("5,", "5"), table), (grid.replace("[0, 1],", "[0, 1]"), grid),
                ("struct Grid { public f32[1][2][3] at; public Vector<i32[4][5]>[2] rows; }\n",
                 "struct Grid {\n\tpublic f32[1][2][3] at;\n\tpublic Vector<i32[4][5]>[2] rows;\n}\n"),
                ("const i32[5] CODES = [\n1,2, 3,\n    4,5];\n", table),
                ("const i32[3] CODES = [1,\n\t2, 3];\n", "const i32[3] CODES = [1, 2, 3];\n")):
            self.assertEqual(format_source(source, language), expected)


if __name__ == "__main__":
    unittest.main()
