"""A package with host code and kernels, built for a GPU: only what the kernels use is for that target.

From the repository root:
    nix develop -c env PYTHONPATH=tests python3 -B -m unittest tests/test_gpu_mixed.py
"""

import unittest
from pathlib import Path

from manifests import manifest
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

UNPROVEN = """u32 host(u32 a, u32 b) { return a / b; }
u32 part(u32 a, u32 b) { return a / b; }
T rest<T : unsigned>(T a, T b) { return a % b; }
u32 pick(u32[4] all, u32 i) { return all[i]; }
@gpu(compute) public void helped(ReadBuffer<u32> given, ReadWriteBuffer<u32> output) {
	output[0] = part(given[0], given[1]) + rest(given[0], given[1]) + pick([1, 2, 3, 4], given[2]);
}
@gpu(compute) public void divided(ReadBuffer<u32> given, ReadWriteBuffer<u32> output) {
	i32 least = i32(given[0]);
	least = least / i32(given[1]);
}
@gpu(compute) public void again(ReadBuffer<u32> given, ReadWriteBuffer<u32> output) {
	output[0] = given[0];
	output[0] %= given[1];
}
@gpu(compute) public void picked(ReadBuffer<u32> given, ReadWriteBuffer<u32> output) {
	u32[4] all = [1, 2, 3, 4];
	output[0] = all[given[0]];
}
@gpu(compute) public void proven(ReadBuffer<u32> given, ReadWriteBuffer<u32> output) {
	u32 by = given[0];
	i32 least = i32(given[1]);
	if (by == 0 || least == 0) { return; }
	u32[4] all = [1, 2, 3, 4];
	output[0] = all[given[2] % 4] / by + u32(i32(by) / least + i32(by) % 3);
}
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

    def test_what_a_kernel_uses_and_a_target_cant_have_is_an_error_there(self):
        """Not in the host code that no kernel uses, which has errors for this target too."""
        text = HOST.replace("twice(3.0)", "letters(3.0)")
        package = self.package("Mixed", {"Main.btrc": text, "Shared.btrc": SHARED})
        for target in TARGETS:
            with self.subTest(target):
                found = build(package, self.store, target=target, check_only=True).diagnostics
                self.assertTrue(found)
                self.assertEqual({each.partition(": error E0143")[0].rpartition(":")[0] for each in found}, {"Shared.btrc:4"}, found)

    def test_an_unproven_index_or_divisor_is_an_error_where_it_is_written(self):
        """Nothing can throw there, so none of them has a check. In a function that a kernel calls it's the same."""
        divisor, index = "this divisor isn't proven not to be zero: compare it with 0", (
            "this index isn't proven to be in range: compare it with the length")
        package = self.package("Unproven", {"Main.btrc": UNPROVEN})
        for target in TARGETS:
            with self.subTest(target):
                self.assertEqual(build(package, self.store, target=target, check_only=True).diagnostics, [
                    f"Main.btrc:{line}:{column}: error E0136: {text}" for line, column, text in (
                        (2, 37, divisor), (3, 45, divisor), (4, 42, index), (10, 18, divisor), (14, 20, divisor), (18, 23, index))])

    def test_the_same_in_a_library_is_an_error_at_the_call(self):
        """It has the place in the library too, where the app's author can read what the value has to be."""
        library = self.package("Shares", {"Parts.btrc": "public u32 part(u32 all, u32 by) {\n\treturn whole(all) / by;\n}\n"
                                                        "public u32 whole(u32 all) { return all + 1; }\npublic u32 host(u32 a, u32 b) { return a / b; }\n"
                                                        "public T rest<T : unsigned>(T all, T by) { return all % by; }\n"})
        package = self.package("Reader", {
            "btrc.toml": manifest("Reader", "Library.Core", folders={"Shares": library}),
            "Main.btrc": "import Shares.Parts;\n\n@gpu(compute) public void run(ReadBuffer<u32> given, ReadWriteBuffer<u32> output) {\n"
                         "\toutput[0] = 1 + part(given[0], given[1]);\n\toutput[1] = rest(given[0], given[1]);\n}\n"})
        for target in TARGETS:
            with self.subTest(target):
                found = build(package, self.store, target=target, check_only=True).diagnostics
                self.assertEqual(len(found), 2, found)
                for each, place, line in zip(found, ("4:18", "5:14"), (2, 6)):
                    self.assertRegex(each, rf"^Main.btrc:{place}: error E0136: this divisor isn't proven not to be zero: "
                                           rf"compare it with 0 \(\S*Parts.btrc:{line}\)$")

    def test_a_package_without_a_kernel_is_compiled_whole(self):
        package = self.package("Shapes", {"Shared.btrc": SHARED})
        found = build(package, self.store, target="metal").diagnostics
        self.assertEqual([each.partition(" error ")[0] for each in found], ["Shared.btrc:3:8:", "Shared.btrc:4:48:"], found)


if __name__ == "__main__":
    unittest.main()
