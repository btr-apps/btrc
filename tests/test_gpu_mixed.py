"""A package with host code and kernels, built for a GPU: only what the kernels use is for that target.

From the repository root:
    nix develop -c env PYTHONPATH=tests python3 -B -m unittest tests/test_gpu_mixed.py
"""

import unittest
from pathlib import Path

from test_gpu import build
from test_gpu_math import GpuCase

TARGETS = ("metal", "wgsl", "spirv", "ptx", "dxil")

HOST = """
import Library.Core.Collections.Handle;
import Library.Core.GPU.GPUArguments;
import Mixed.Shared;

public class Stored { public Stored() {} }

class Host {
	string name;
	Vector<i32> all = [];
	Host(string name) { self.name = name; }
	string shown() { return f"{self.name} {self.all.length}"; }
	i32 count() { return i32(self.all.length); }
}

@gpu(compute) public void fill(ReadWriteBuffer<f32> output) { output[GPU.globalId().x] = twice(3.0); }

void main() {
	ReadWriteBuffer<f32> output = GPUArguments.buffer(Handle<Stored>());
	Console.print(f"{Host("host").shown()} {GPUArguments.isCompute(GPU.call(fill, output))} {twice(2.0)}");
}
"""

# A module that the host and the kernel share, with a function that only the host uses.
SHARED = """
public f32 twice(f32 x) { return x * 2.0; }
public string words(f32 x) { return f"{x}"; }
public f32 letters(f32 x) { return f32(words(x).length); }
"""


class Mixed(GpuCase):

    def test_a_target_gets_what_its_kernels_use(self):
        package = self.package("Mixed", {"Main.btrc": HOST, "Shared.btrc": SHARED})
        for target in TARGETS:
            with self.subTest(target):
                outputs = self.built(package, target).outputs  # DXIL packs a name in 7 bits, and has it in the file's name
                texts = [Path(each).read_bytes() + Path(each).name.encode() for each in outputs]
                self.assertTrue(any(b"fill" in text for text in texts))
                for name in (b"Host", b"words", b"Stored"):
                    self.assertFalse(any(name in text for text in texts), name)
                self.assertEqual(build(package, self.store, target=target, check_only=True).diagnostics, [])

    def test_the_host_program_runs(self):
        package = self.package("Mixed", {"Main.btrc": HOST, "Shared.btrc": SHARED})
        self.assertEqual(self.printed(package), ["host 0 true 4"])

    def test_what_a_kernel_uses_and_a_target_cant_have_is_an_error_there(self):
        """Not in the host code that no kernel uses, which has errors for this target too."""
        text = HOST.replace("twice(3.0)", "letters(3.0)")
        package = self.package("Mixed", {"Main.btrc": text, "Shared.btrc": SHARED})
        for target in TARGETS:
            with self.subTest(target):
                found = build(package, self.store, target=target, check_only=True).diagnostics
                self.assertTrue(found)
                self.assertEqual({each.partition(": error E0143")[0].rpartition(":")[0] for each in found}, {"Shared.btrc:4"}, found)

    def test_a_package_without_a_kernel_is_compiled_whole(self):
        package = self.package("Shapes", {"Shared.btrc": SHARED})
        found = build(package, self.store, target="metal").diagnostics
        self.assertEqual([each.partition(" error ")[0] for each in found], ["Shared.btrc:3:8:", "Shared.btrc:4:48:"], found)


if __name__ == "__main__":
    unittest.main()
