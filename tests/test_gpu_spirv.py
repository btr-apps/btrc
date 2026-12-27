"""What the device reads from SPIR-V, and the errors that come of it: which textures meet which samplers, memory that a
workgroup shares, whole numbers that no one can interpolate, and ways of computing that exclude each other.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_gpu_spirv
"""

from __future__ import annotations

import os
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import test_stdlib_gpu_xplat as gpu_apps
from test_stdlib_gpu_faults import copy_gpu
from test_stdlib_gpu_rules import find_glslang
from test_stdlib_gpu_xplat import LANGUAGE, build, cross_target_sdkroot, gpu_app_store, make_gpu_app

SHADERS = {
    # `deep` gets its texture through two functions, and `heights` is read without a sampler.
    "shade.frag": """#version 450
#extension GL_EXT_samplerless_texture_functions : require
layout(binding = 16) uniform texture2D near;
layout(binding = 17) uniform texture2D heights;
layout(binding = 18) uniform texture2D shadows;
layout(binding = 19) uniform texture2D deep;
layout(binding = 32) uniform sampler smoothly;
layout(binding = 33) uniform samplerShadow compared;
layout(binding = 34) uniform sampler sharp;
layout(location = 0) flat in uint kind;
layout(location = 1) in vec2 at;
layout(location = 0) out vec4 color;
vec4 look(texture2D from, sampler how, vec2 where) { return texture(sampler2D(from, how), where); }
vec4 twice(texture2D from, sampler how) { return look(from, how, at) + look(from, how, at * 2.0); }
void main() {
    color = look(near, smoothly, at) + twice(deep, sharp) + twice(deep, smoothly);
    color += texelFetch(heights, ivec2(at), 0) * texture(sampler2DShadow(shadows, compared), vec3(at, 0.5));
    color.x += float(kind);
}
""",
    "share.comp": """#version 450
layout(local_size_x = 4) in;
layout(binding = 0) buffer Sums { uint sums[]; };
struct Pair { float a; vec2 b; };
shared uint words[100];
shared vec3 places[3];
shared bool ready;
shared Pair pairs[2];
void main() {
    uint me = gl_LocalInvocationID.x;
    words[me] = me; places[me % 3] = vec3(me); ready = true; pairs[me & 1].b = vec2(me);
    barrier();
    sums[me] = words[me] + uint(places[me % 3].x) + uint(ready) + uint(pairs[me & 1].b.y);
}
""",
    "look.comp": """#version 450
layout(local_size_x = 1) in;
layout(binding = 0) buffer Out { vec4 found; };
layout(binding = 16) uniform texture2D from;
layout(binding = 32) uniform sampler how;
void main() { found = textureLod(sampler2D(from, how), vec2(0.5), 0.0); }
""",
    "count.comp": """#version 450
layout(local_size_x = 1) in;
layout(binding = 0) buffer Out { uvec4 found; };
layout(binding = 16) uniform utexture2D from;
layout(binding = 32) uniform sampler how;
void main() { found = textureLod(usampler2D(from, how), vec2(0.5), 0.0); }
""",
    "compare.comp": """#version 450
layout(local_size_x = 1) in;
layout(binding = 0) buffer Out { vec4 found; };
layout(binding = 16) uniform texture2D from;
layout(binding = 32) uniform samplerShadow how;
void main() { found = vec4(textureLod(sampler2DShadow(from, how), vec3(0.5), 0.0)); }
""",
}

# A module of the package itself, which reads what it finds aloud.
FACTS_SRC = """//! SpirvFacts: what the package finds in SPIR-V, for tests.

import Library.GPU.ShaderModule;
import Library.GPU.SPIRVReflect;

public void printFacts(const MemoryRange<u8> code) {
\tSPIRVInterface found = reflectSPIRV(code, "main", "main");
\tfor each in found.bindings {
\t\tif (each.samplers != 0) {
\t\t\tConsole.print(f"binding {each.slot} is read with samplers {each.samplers}");
\t\t}
\t\tbool? compares = each.compares;
\t\tif (compares != null) {
\t\t\tConsole.print(f"binding {each.slot} compares: {compares}");
\t\t}
\t}
\tVector<ShaderVariable>? inputs = found.inputs;
\tif (inputs == null) {
\t\tthrow StateError("the inputs aren't known");
\t}
\tfor each in inputs {
\t\tConsole.print(f"input {each.location} is flat: {each.isFlat}");
\t}
\tConsole.print(f"shares {found.workgroupBytes} bytes");
}

/// Whether a device takes a shader that keeps small numbers for floats of `kept` bits and makes them zero for those of `flushed` bits.
public bool takes(u32 kept, u32 flushed, i32 apart) {
\ttry {
\t\trequireOneWay(floatModeBit(SPV_MODE_DENORM_PRESERVE, kept) | floatModeBit(SPV_MODE_DENORM_FLUSH_TO_ZERO, flushed), SPV_MODE_DENORM_PRESERVE, SPV_MODE_DENORM_FLUSH_TO_ZERO, apart, "main");
\t\treturn true;
\t} catch (InvalidArgumentError e) {
\t\treturn false;
\t}
}
"""
FACTS_MAIN = """import Library.GPU.SpirvFacts;
import Library.System.Env;
import Library.System.File;

void main() {
	string folder = Env.get("SPIRV") || ".";
	printFacts(File.readBytes(f"{folder}/shade.frag.spv"));
	printFacts(File.readBytes(f"{folder}/share.comp.spv"));
	for (i32 apart = 0; apart < 3; apart += 1) {
		Console.print(f"{takes(32, 16, apart)}, {takes(16, 64, apart)}, {takes(16, 16, apart)}");
	}
}
"""
FACTS = [
    "binding 16 is read with samplers 1", "binding 18 is read with samplers 2", "binding 19 is read with samplers 5",
    "binding 32 compares: false", "binding 33 compares: true", "binding 34 compares: false",
    "input 0 is flat: true", "input 1 is flat: false", "shares 0 bytes",
    "shares 488 bytes",
    "true, false, false", "true, true, false", "false, false, false",
]

CORNER = """#version 450
layout(location = 0) out uint kind;
layout(location = 1) out vec2 at;
void main() { kind = 1; at = vec2(gl_VertexIndex); gl_Position = vec4(at, 0.0, 1.0); }
"""


def without_flat(code: bytes) -> bytes:
    """The module without its `Flat` decorations, which no compiler leaves out."""
    words, at = struct.unpack(f"<{len(code) // 4}I", code), 5
    kept = list(words[:5])
    while at < len(words):
        size, op = words[at] >> 16, words[at] & 0xFFFF
        if (op, words[at + 2] if size > 2 else 0) != (71, 14):
            kept += words[at:at + size]
        at += size
    return struct.pack(f"<{len(kept)}I", *kept)


@unittest.skipUnless(sys.platform.startswith("linux") and find_glslang(), "needs Linux with glslang")
class SpirvFacts(unittest.TestCase):
    maxDiff = None

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(prefix="btrc-spirv-")
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name)
        for name, text in {**SHADERS, "corner.vert": CORNER}.items():
            (self.tmp / name).write_text(text)
            subprocess.run([find_glslang(), "-V", "-o", f"{name}.spv", name], cwd=self.tmp, check=True, capture_output=True)
        (self.tmp / "bent.frag.spv").write_bytes(without_flat((self.tmp / "shade.frag.spv").read_bytes()))

    def program(self, name: str, source: str) -> Path:
        with cross_target_sdkroot("linux", self.tmp):
            made = build.build(make_gpu_app(self.tmp, name, source), gpu_app_store(), jobs=4, language=LANGUAGE)
        self.assertEqual(made.diagnostics, [])
        return made.executable

    def lines(self, program: Path, **more: str) -> list[str]:
        ran = subprocess.run([str(program)], capture_output=True, text=True, timeout=120,
                             env={**os.environ, "SPIRV": str(self.tmp), **more})
        if "Vulkan found no GPU" in ran.stderr:
            self.skipTest(ran.stderr.strip())
        self.assertEqual((ran.returncode, ran.stderr), (0, ""), ran.stdout)
        return ran.stdout.splitlines()

    def test_what_is_read_from_a_module(self) -> None:
        gpu = copy_gpu(self.tmp)
        (gpu / "SpirvFacts.btrc").write_text(FACTS_SRC)
        with mock.patch.object(gpu_apps, "STDLIB_GPU", gpu):
            found = self.lines(self.program("Facts", FACTS_MAIN))
        self.assertEqual(sorted(found[:8]) + found[8:], FACTS, "each glslang numbers the bindings and inputs in its own order")


if __name__ == "__main__":
    unittest.main()
