"""What goes from a buffer to a vertex function and from there to a pixel function, on every target that draws.

From the repository root:
    nix develop -c env PYTHONPATH=tests python3 -B -m unittest tests/test_gpu_stages.py
"""

import re
import unittest
from pathlib import Path

from test_gpu import build, verify_dxil, verify_metal_live, verify_spirv
from test_gpu_math import GpuCase

SHADERS = """
public struct Point { public f32x2 place; public f32x2 uv; }
public struct Sprite { public f32x4 tint; public f32 size; public u32 layer; }
public struct Vertex {
	@position public f32x4 position;
	public f32x2 uv;
	public u32 layer;
	@flat public f32x4 tint;
}

@gpu(vertex) public Vertex spread(@vertexInput Point point, @vertexInput(instance) Sprite sprite, f32 scale) {
	f32x2 at = point.place * (sprite.size * scale);
	return Vertex(f32x4(at.x, at.y, 0.0, 1.0), point.uv, sprite.layer, sprite.tint);
}

@gpu(pixel) public f32x4 paint(Vertex at, Texture2DArray<f32> pages, Sampler smooth) {
	return sample(pages, smooth, at.uv, at.layer) * at.tint * (at.position.x + GPU.pixelPosition().y);
}

@gpu(vertex) public f32x4 plain(@vertexInput f32x4 point) { return point; }
"""

STRUCTS = """struct Vertex { @position f32x4 position; f32x2 uv; u32 layer; }
struct Other { @position f32x4 position; f32x2 uv; }
"""

# A function for each kind of parameter. Each stands alone in its module, so nothing else there brings along what it needs.
POINT = "public struct Point { public f32x4 place; public f32 size; }\n"
DRAWS = {
    "Corner": f"{POINT}@gpu(vertex) public f32x4 moved(@vertexInput Point point) {{ return point.place * point.size; }}",
    "Plain": "@gpu(vertex) public f32x4 moved(@vertexInput f32x4 point) { return point; }",
    "Instance": f"{POINT}@gpu(vertex) public f32x4 moved(@vertexInput(instance) Point point) {{ return point.place * point.size; }}",
    "Value": "@gpu(vertex) public f32x4 moved(f32 scale) { return f32x4(scale); }",
    "Varying": "public struct Vertex { @position public f32x4 position; public f32x4 tint; }\n@gpu(pixel) public f32x4 paint(Vertex at) { return at.tint; }",
    "Texture": "@gpu(pixel) public f32x4 paint(Texture2D<f32> page, Sampler smooth) { return sample(page, smooth, f32x2(0.5)); }",
    "Read": "@gpu(pixel) public f32x4 paint(ReadBuffer<f32x4> colors) { return colors[0]; }",
}
COMPUTES = {
    "Write": "@gpu(compute) public void fill(WriteBuffer<f32> output) { output[GPU.globalId().x] = 1.0; }",
    "Change": "@gpu(compute) public void raise(ReadWriteBuffer<f32> numbers) { numbers[GPU.globalId().x] += 1.0; }",
}

# What a declaration or a function can't be, and what the build says of it.
WRONG = {
    "struct Wide { @position f32x4 position; i8 depth; }":
        "E0103: '@position' is for numbers of 32 bits and vectors of them, and 'depth' is i8",
    f"struct Many {{ @position f32x4 position; {' '.join(f'f32 n{n};' for n in range(16))} }}":
        "E0103: '@position' is for at most 16 fields, not 17",
    "struct Flat { @flat i8 depth; }": "E0103: expected a gpuvarying, found i8",
    "struct Loose { f32x2 uv; }\n@gpu(vertex) Loose loose() { return Loose(f32x2(0.0)); }":
        "E0103: expected a gpuvertexoutput, found Loose",
    "@gpu(pixel) f32x4 input(@vertexInput f32x4 point) { return point; }":
        "E0136: effect 'gpuVertexOnly' conflicts with restriction 'gpuVertexOnly' on 'input'",
    "@gpu(pixel) f32x4 both(Vertex a, Other b) { return a.position; }":
        "E0103: 'both' has more than one parameter that a call leaves out",
    "@gpu(vertex) f32x4 takes(Vertex at) { return at.position; }":
        "E0136: 'gpuVertexOutputParam' has effect 'gpuPixelOnly', forbidden here (gpuPixelOnly)",
}

# What a call can't be. The function takes the vertex function's output, so the call has nothing for it.
WRONG_CALLS = {
    "GPU.call(paint)": "E0103: 'paint' takes 1 argument, not 0",
    "GPU.call(paint, f32x4(1.0), 2)": "E0103: 'paint' takes 1 argument, not 2",
}


class Stages(GpuCase):

    def output(self, target: str) -> Path:
        path, = self.built(self.package("Shaders", {"Stages.btrc": SHADERS}), target).outputs
        self.validate(target, str(path))
        return Path(path)

    def test_metal(self):
        path = self.output("metal")
        text = path.read_text()
        struct = text[text.index("qVertex {"):]
        self.assertEqual([line.strip() for line in struct[:struct.index("}")].splitlines()[1:]], [
            "float4 position [[position]];", "float2 uv [[user(f1)]];", "uint layer [[user(f2), flat]];",
            "float4 tint [[user(f3), flat]];"])
        verify_metal_live(str(path), tuple(f"Shaders_qStages_q{name}" for name in ("spread", "paint", "plain")))

    def test_webgpu(self):
        text = self.output("wgsl").read_text()
        struct = text[text.index("struct Shaders_qStages_qVertex {"):]
        self.assertEqual(re.findall(r"@builtin\(\w+\)|@location\(\d\)(?: @interpolate\(flat\))?", struct[:struct.index("}")]), [
            "@builtin(position)", "@location(1)", "@location(2) @interpolate(flat)", "@location(3) @interpolate(flat)"])

    def test_vulkan(self):
        data = self.output("spirv").read_bytes()
        verify_spirv(data)
        words = [int.from_bytes(data[at:at + 4], "little") for at in range(0, len(data), 4)]
        at, locations, flat = 5, {}, set()
        while at < len(words):
            if words[at] & 0xFFFF == 71 and words[at + 2] in (14, 30):  # OpDecorate with Flat or Location
                if words[at + 2] == 14:
                    flat.add(words[at + 1])
                else:
                    locations[words[at + 1]] = words[at + 3]
            at += words[at] >> 16
        # Fields 1 to 3 leave the vertex function and enter the pixel function, and that has its color at 0.
        self.assertEqual(sorted(locations.values()), [0, 1, 1, 2, 2, 3, 3])
        self.assertEqual(sorted(locations[each] for each in flat), [2, 2, 3, 3])

    def test_direct3d(self):
        """What a vertex shader gives is what the pixel shader takes: the position first, and a register for each field."""
        found = {}
        for path in self.built(self.package("Shaders", {"Stages.btrc": SHADERS}), "dxil").outputs:
            self.validate("dxil", str(path))
            found[Path(path).stem.rpartition(".")[2]] = verify_dxil(Path(path).read_bytes())
        given = found["spread"]["outputs"]
        self.assertEqual([(each.name, each.kind, each.lanes) for each in given],
                         [("SV_Position", 3, 15), ("VARYING", 3, 3), ("VARYING", 1, 1), ("VARYING", 3, 15)])
        self.assertEqual((found["paint"]["inputs"], found["plain"]["outputs"]), (given, given[:1]))
        divided = [operands for block, code, operands in found["paint"]["records"] if (block, code) == (12, 2) and operands[2] == 4]
        self.assertEqual(len(divided), 1, "the position's w is one divided by the one that Direct3D gives")

    def test_direct3d_has_a_register_for_each_of_sixteen_fields(self):
        fields = " ".join(f"public f32x{2 + n % 3} n{n};" for n in range(15))
        shaders = f"""public struct Wide {{ {fields} @position public f32x4 position; }}
@gpu(vertex) public Wide wide(@vertexInput Wide given) {{ return given; }}
@gpu(pixel) public f32x4 last(Wide at) {{ return at.n14 + at.position * at.n0.x; }}
"""
        vertex, pixel = [Path(each).read_bytes() for each in sorted(
            self.built(self.package("Wide", {"Stages.btrc": shaders}), "dxil").outputs, key=lambda each: "last" in str(each))]
        self.assertEqual(verify_dxil(vertex)["outputs"], verify_dxil(pixel)["inputs"])
        self.assertEqual(len(verify_dxil(pixel)["inputs"]), 16)

    def test_a_parameter_alone_brings_along_what_it_needs(self):
        package = self.package("Alone", {f"{name}.btrc": f"{text}\n" for name, text in {**DRAWS, **COMPUTES}.items()})
        for target in ("metal", "wgsl", "spirv", "dxil"):
            outputs = self.built(package, target).outputs
            self.assertEqual(len(outputs), len(DRAWS) + len(COMPUTES), outputs)
            for path in outputs:
                with self.subTest(target=target, module=Path(path).name):
                    self.validate(target, path)
                    if target == "metal":
                        text = Path(path).read_text()
                        for name in {*re.findall(r"\bbtrc_q\w+", text)}:
                            # A type or a star stands before a name where it's declared.
                            self.assertRegex(text, rf"(?<!return)[\w>*&] +{name}\b|[*&]{name}\b", f"nothing declares {name}")
                        verify_metal_live(path)
                    elif target == "dxil":
                        verify_dxil(Path(path).read_bytes())

    def test_a_parameter_alone_on_a_target_that_only_computes(self):
        package = self.package("Alone", {f"{name}.btrc": f"{text}\n" for name, text in COMPUTES.items()})
        for path in self.built(package, "ptx").outputs:
            self.validate("ptx", path)
        for name, text in DRAWS.items():
            with self.subTest(name):
                found = build(self.package("Draws", {f"{name}.btrc": f"{text}\n"}), self.store, target="ptx").diagnostics
                self.assertTrue(found)
                self.assertEqual([each for each in found if "E0143" not in each], [])

    def test_targets_that_draw_nothing_say_so(self):
        found = build(self.package("Shaders", {"Stages.btrc": SHADERS}), self.store, target="ptx")
        self.assertTrue(found.diagnostics)
        self.assertEqual([each for each in found.diagnostics if "E0143" not in each], [])

    def test_errors(self):
        for text, error in WRONG.items():
            with self.subTest(text[:40]):
                found = build(self.package("Shaders", {"Stages.btrc": f"{STRUCTS}{text}\n"}), self.store, target="metal")
                self.assertEqual([each.partition(" error ")[2] for each in found.diagnostics if "E0143" not in each], [error])

    def test_a_call_leaves_out_the_output_of_the_vertex_function(self):
        shaders = f"{STRUCTS}\n@gpu(pixel) f32x4 paint(Vertex at, f32x4 tint) {{ return tint; }}\n"
        for call, error in {**WRONG_CALLS, "GPU.call(paint, f32x4(1.0))": None}.items():
            with self.subTest(call):
                main = f"{shaders}\nvoid main() {{\n\tGPUCall made = {call};\n\tConsole.print(\"made\");\n}}\n"
                found = build(self.package("Host", {"Main.btrc": main}), self.store)
                self.assertEqual([each.partition(" error ")[2] for each in found.diagnostics], [error] if error else [],
                                 found.diagnostics)


if __name__ == "__main__":
    unittest.main()
