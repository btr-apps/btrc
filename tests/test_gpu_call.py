"""`GPU.call(brighten, input, output, 1.5)`: a `@gpu` function and its arguments, checked when the program is built.

A program makes the call and prints what `GPUArguments` reads from it. The test then runs the kernel on this machine's
GPU with exactly those buffers and bytes, so the values are laid out as the shader reads them.
"""

import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import gpu_devices
from btrc.ide import IdeWorkspace
from gpu_expected import no_gpu
from test_gpu import ROOT, build
from test_gpu_math import GpuCase

KERNELS = """
public struct Look {
	public f32x3 tint;
	public f32 gain;
	public f32x2 at;
	public u32 mode;

	public Look(f32x3 tint, f32 gain, f32x2 at, u32 mode) {
		self.tint = tint;
		self.gain = gain;
		self.at = at;
		self.mode = mode;
	}
}

@gpu(compute)
public void brighten(ReadBuffer<f32x4> input, WriteBuffer<f32x4> output, f32 amount, Look look, f32x4x4 turn, f32x3 lift, u32x2 size) {
	u32 i = GPU.globalId().x;
	f32x4 c = turn * input[i];
	f32x4 made = f32x4(c.x * look.tint.x + lift.x, c.y * look.tint.y + lift.y, c.z * look.tint.z + lift.z, f32(look.mode));
	if (i < size.x * size.y) {
		output[i] = made * (amount * look.gain) + f32x4(look.at.x, look.at.y, 0.0, 0.0);
	}
}

@gpu(pixel)
public f32x4 shade(Texture2D<f32> picture, Sampler smooth, f32 amount) {
	return sample(picture, smooth, f32x2(0.5, 0.5)) * amount;
}

@gpu(compute)
public void clear(ReadWriteBuffer<f32x4> output) { output[GPU.globalId().x] = f32x4(0.0); }
"""

HOST = """
import Host.Kernels;
import Library.Core.Collections.Handle;
import Library.Core.GPU.GPUArguments;
import Library.Core.MemoryRange;

public class Stored { public Stored() {} }
public class Picture { public Picture() {} }

i32 same(i32 x) { return x; }

void show(GPUCall call) {
	string name = GPUArguments.name(call);
	u32 count = GPUArguments.count(call);
	bool compute = GPUArguments.isCompute(call);
	Console.print(f"{name} {count} {compute}");
	MemoryRange<u8> bytes = MemoryRange.allocate<u8>(1024);
	for (u32 n = 0; n < count; n += 1) {
		switch (GPUArguments.at(call, n)) {
			case GPUArgument.Buffer(id, offset, read, written, elementBytes): Console.print(f"buffer {id} {offset} {read} {written} {elementBytes}");
			case GPUArgument.Texture(id): Console.print(f"texture {id}");
			case GPUArgument.WriteTexture(id, format): Console.print(f"written {id}");
			case GPUArgument.Sampler(id): Console.print(f"sampler {id}");
			case GPUArgument.Value(size): {
				bool copied = GPUArguments.copyValue(call, n, bytes) && !GPUArguments.copyValue(call, n, bytes, 1021)
					&& !GPUArguments.copyValue(call, n, bytes, -1) && !GPUArguments.copyValue(call, n, bytes, 9223372036854775807);
				Console.print(f"value {size} {copied}");
				for (i64 at = 0; at < i64(size); at += 1) { Console.print(bytes[at]); }
			}
			case GPUArgument.None: Console.print("none");
		}
	}
}

void main() {
	ReadWriteBuffer<f32x4> input = GPUArguments.buffer(Handle<Stored>());
	Handle<Stored> stored = Handle<Stored>(1);
	ReadWriteBuffer<f32x4> output = GPUArguments.buffer(stored, 256);
	Texture2D<f32> picture = GPUArguments.texture(Handle<Picture>(5));
	Sampler smooth = GPUArguments.sampler(Handle<Picture>(6));
	WHAT
}
"""

LOOK = "Look(f32x3(1.0, 2.0, 3.0), 2.0, f32x2(0.5, 0.25), 3)"
TURN = "f32x4x4(f32x4(0.0, 1.0, 0.0, 0.0), f32x4(1.0, 0.0, 0.0, 0.0), f32x4(0.0, 0.0, 2.0, 0.0), f32x4(0.0, 0.0, 0.0, 1.0))"
CALL = f"GPU.call(brighten, input, output, 1.5, {LOOK}, {TURN}, f32x3(4.0, 5.0, 6.0), u32x2(8, 4))"


class GpuCalls(GpuCase):
    def host(self, what: str) -> Path:
        return self.package("Host", {"Kernels.btrc": KERNELS, "Main.btrc": HOST.replace("WHAT", what)})

    def test_a_shader_can_call_a_struct_constructor(self):
        source = """public struct Point {
	public f32 x;
	public Point(f32 x) { self.x = x; }
}
@gpu(compute) public void write(WriteBuffer<f32> out, f32 x) { out[0] = Point(x).x; }
"""
        path, = self.built(self.package("Shaders", {"Kernels.btrc": source}), "metal").outputs
        self.assertIn("Shaders_qKernels_qwrite", Path(path).read_text())

    def test_a_vertex_call_can_read_large_vertex_and_instance_inputs(self):
        source = """public struct Point { public f32x4 place; public f32 size; }
public struct Sprite { public f32x4 move; public f32 scale; }
@gpu(vertex) public f32x4 moved(@vertexInput Point point, @vertexInput(instance) Sprite sprite) {
	return point.place * (point.size * sprite.scale) + sprite.move;
}
void main() {}
"""
        self.built(self.package("Shaders", {"Main.btrc": source}))

    def test_a_call_carries_what_the_shader_reads(self):
        lines = iter(self.printed(self.host(f"show({CALL});")))
        self.assertEqual(next(lines), "Host_qKernels_qbrighten 7 true")
        self.assertEqual([next(lines), next(lines)], ["buffer 0 0 true false 16", "buffer 1 256 false true 16"])
        numbers = [float(n) for n in range(32 * 4)]
        given = [struct.pack("<128f", *numbers), bytes(32 * 16)]
        for each in (gpu_devices.Value, gpu_devices.StructValue, *[gpu_devices.Value] * 3):
            word, size, copied = next(lines).split()
            self.assertEqual((word, copied), ("value", "true"))
            given.append(each(int(next(lines)) for _ in range(int(size))))
        self.assertEqual(list(lines), [])
        self.assertEqual([len(each) for each in given[2:]], [4, 48, 64, 16, 8])
        wanted = [value for x, y, z, _ in zip(*[iter(numbers)] * 4)
                  for value in ((y + 4) * 3 + 0.5, (x * 2 + 5) * 3 + 0.25, (z * 6 + 6) * 3, 9.0)]
        for target in ("metal", "ptx", "spirv"):
            with self.subTest(target=target):
                text = KERNELS if target != "ptx" else KERNELS[:KERNELS.index("@gpu(pixel)")]
                path = self.built(self.package("Host", {"Kernels.btrc": text}), target).outputs[0]
                self.validate(target, path)
                made = gpu_devices.run(target, path, "Host_qKernels_qbrighten", given, 32)
                if made is None:
                    no_gpu(gpu_devices.KINDS[target], f"no device for {target} here")
                self.assertEqual(list(struct.unpack("<128f", made[1])), wanted)

    def test_textures_and_samplers_are_named_too(self):
        lines = self.printed(self.host("show(GPU.call(shade, picture, smooth, 1.0));\n\t"
                                       "show(GPU.call(clear, GPUArguments.buffer(stored, 256)));"))
        self.assertEqual(lines, ["Host_qKernels_qshade 3 false", "texture 5", "sampler 6", "value 4 true", "0", "0", "128",
                                 "63", "Host_qKernels_qclear 1 true", "buffer 1 256 true true 16"])

    def test_a_wrong_argument_is_an_error_of_the_build(self):
        wrong = {
            "GPU.call(clear, picture)": "E0103: expected ReadWriteBuffer<f32x4>, found Texture2D<f32>",
            "GPU.call(clear, GPUArguments.buffer<ReadWriteBuffer<f32>, Stored>(Handle<Stored>()))":
                "E0103: expected ReadWriteBuffer<f32x4>, found ReadWriteBuffer<f32>",
            "GPU.call(clear)": "E0103: 'clear' takes 1 argument, not 0",
            "GPU.call(shade, picture, smooth, true)": "E0103: expected f32, found bool",
            "GPU.call(shade, picture, smooth, 1.0, 2.0)": "E0103: 'shade' takes 3 arguments, not 4",
            "GPU.call(show, output)": "E0103: expected GPUCall, found ReadWriteBuffer<f32x4>",
            "GPU.call(same, 1)": "E0136: 'GPU.call' takes a function with effect 'gpuEntry', which 'same' doesn't have",
            "clear(output)": "E0103: expected GPUCall, found void",
        }
        package = self.host("")
        with (package / "Main.btrc").open("a") as file:
            for n, what in enumerate(wrong):
                file.write(f"\nvoid wrong{n}(ReadWriteBuffer<f32x4> output, Texture2D<f32> picture, Sampler smooth) {{ show({what}); }}\n")
        found = build(package, self.store).diagnostics
        self.assertEqual([each.partition(" error ")[2] for each in found], list(wrong.values()))

    def test_a_shader_makes_no_call(self):
        package = self.package("Host", {"Kernels.btrc": KERNELS + "\n@gpu(compute)\npublic void both(ReadWriteBuffer<f32x4> output) { "
                                        "GPUCall call = GPU.call(clear, output); }\n"})
        self.assertEqual(build(package, self.store, target="metal").diagnostics,
                         ["Kernels.btrc:35:66: error E0136: 'GPU.call' has effect 'gpuEntry', forbidden here (gpuEntry)"])

    TELL = """
void tell(GPUCall call, string target) {
	MemoryRange<u8> shader = GPUArguments.shader(call, target);
	Console.print(f"{target} {shader.length}");
	for (i64 at = 0; at < shader.length; at += 1) { Console.print(shader[at]); }
}
"""

    def shaders(self, call: str, system: str, language: Path | None = None) -> tuple[dict, Path]:
        """The shaders that a program finds in one call, by their target, and the program's package."""
        package = self.host("\n\t".join(f'tell({call}, "{target}");' for target in ("metal", "spirv", "ptx")))
        with (package / "Main.btrc").open("a") as file:
            file.write(self.TELL)
        result = build(package, self.store, target=system, **({"language": language} if language else {}))
        self.assertEqual(result.diagnostics, [])
        lines = subprocess.run([result.executable], capture_output=True, text=True, timeout=60).stdout.splitlines()
        found = {}
        for at, line in enumerate(lines):
            if line.startswith(("metal ", "spirv ", "ptx ")):
                target, size = line.split()
                found[target] = bytes(map(int, lines[at + 1:at + 1 + int(size)]))
        return found, package

    def spots(self, package: Path) -> str:
        """The program's file of the module with the shaders."""
        return next((package / "build").rglob("*Kernels.c")).read_text()

    def test_the_program_has_the_shader_of_the_function_it_calls(self):
        """And of no other function: `brighten` and `shade` aren't called, so nothing compiles them. On Linux the program
        has PTX too, for the CUDA device."""
        mine = "metal" if sys.platform == "darwin" else "spirv"
        others = [] if sys.platform == "darwin" else ["ptx"]
        for system in ("", "macos" if sys.platform == "darwin" else "linux"):
            with self.subTest(system=system):
                found, package = self.shaders("GPU.call(clear, output)", system)
                self.assertEqual([target for target, data in found.items() if data], [mine, *others])
                self.assertNotIn(b"brighten", found[mine])
                self.assertEqual(self.spots(package).count(f"{mine}__[] = {{ 0 }};"), 2)
                path = package / f"clear.{mine}"
                path.write_bytes(found[mine])
                self.validate(mine, str(path))
                made = gpu_devices.run(mine, str(path), "Host_qKernels_qclear", [b"x" * 64], 4)
                if made is None:
                    no_gpu(gpu_devices.KINDS[mine], f"no device for {mine} here")
                self.assertEqual(made[0], bytes(64))

    def test_windows_and_the_web_have_the_shader_of_their_own_target(self):
        for system, target, start in (("windows", "dxil", b"DXBC"), ("web", "wgsl", b"// Host.Kernels")):
            package = self.host("show(GPU.call(clear, output));")
            self.assertEqual(build(package, self.store, target=system).diagnostics, [])
            self.assertIn(f"{target}__[] = {{ {', '.join(map(str, start))}, ", self.spots(package))

    def language(self, *lines: str) -> Path:
        """The language, whose C target and this system's name these GPU targets for the shaders."""
        folder = tempfile.TemporaryDirectory(prefix="btrc-gpu-language-")
        self.addCleanup(folder.cleanup)
        copy = Path(folder.name) / "spec"
        shutil.copytree(ROOT / "spec", copy)
        arrays = "".join(f"static const unsigned char {name}__[] = {{{{ {{compiled.{name}:, {more}}} }}}};\\n" for name, more in lines)
        table = ", ".join(f'{{{{ \\"{name}\\", {name}__, sizeof {name}__ }}}}' for name, _ in lines)
        for file in ("c/shaders.btrd", "macos.btrd" if sys.platform == "darwin" else "linux.btrd"):
            path = copy / "targets" / file
            text = path.read_text()
            end = text.index("helper gpuShaders;")
            start = text.rindex("@emit(", 0, end)
            path.write_text(text[:start] + f'@emit("{arrays}static const btrc__gpu_shader__ shaders__[] = {{{{ {table}, '
                            "{{ NULL, NULL, 0U }} }};\")\n" + text[end:])
        return copy

    def test_a_program_can_have_the_shaders_of_two_targets(self):
        """As on Linux, where a program can use CUDA beside Vulkan. PTX has no pixel shader, so `shade` has none for it."""
        both = self.language(("spirv", ""), ("ptx", "|0"))
        found, _ = self.shaders("GPU.call(clear, output)", "", both)
        self.assertEqual({target: bool(data) for target, data in found.items()}, {"metal": False, "spirv": True, "ptx": True})
        self.assertIn(b"Host_qKernels_qclear", found["ptx"])
        found, _ = self.shaders("GPU.call(shade, picture, smooth, 1.0)", "", both)
        self.assertEqual({target: bool(data) for target, data in found.items()}, {"metal": False, "spirv": True, "ptx": False})

    def test_what_the_other_target_cant_have_is_an_error_where_it_is(self):
        package = self.host("show(GPU.call(shade, picture, smooth, 1.0));")
        only = self.language(("ptx", ""))
        for check_only in (True, False):
            found = build(package, self.store, language=only, check_only=check_only).diagnostics
            self.assertEqual([each.partition(" error ")[2] for each in found],
                             ["E0143: target 'ptx' doesn't support '@gpu'"], found)
            self.assertTrue(found[0].startswith("Kernels.btrc:26:1:"), found)
        editor = IdeWorkspace(package, self.store, only)
        try:
            self.assertEqual([(each["line"], each["code"]) for each in editor.diagnostics("Kernels.btrc")], [(26, "E0143")])
            self.assertEqual(editor.diagnostics("Main.btrc"), [])
        finally:
            editor.shutdown()


if __name__ == "__main__":
    unittest.main()
