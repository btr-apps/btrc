"""`Library.GPU.ShaderTargets` has the shader targets of the compiler.

From the repository root:
    nix develop -c env PYTHONPATH=tests python3 -B -m unittest tests/test_gpu_shader_targets.py
"""

from __future__ import annotations

import re
import unittest

from test_stdlib_gpu import ROOT, _run_gpu_prog


class ShaderTargetTests(unittest.TestCase):
    def test_targets_and_their_files(self):
        printed = _run_gpu_prog("""import Library.GPU.ShaderTargets;

void main() {
	Vector<GpuTargetInfo> targets = gpuShaderTargets();
	GpuTargetInfo? m = findGpuTarget("metal");
	GpuTargetInfo? w = findGpuTarget("wgsl");
	GpuTargetInfo? cu = findGpuTarget("cuda");
	GpuTargetInfo? spv = findGpuTarget("spirv");
	GpuTargetInfo? dx = findGpuTarget("dxil");
	bool tgtOk = targets.length == 5
		&& m != null && m.extension == "metal" && m.format == "text" && !m.isBinary
		&& w != null && w.extension == "wgsl" && !w.isBinary
		&& cu != null && cu.extension == "cu" && !cu.isBinary
		&& spv != null && spv.extension == "spv" && spv.format == "words" && spv.isBinary
		&& dx != null && dx.extension == "dxil" && dx.format == "bitstream" && dx.isBinary
		&& findGpuTarget("nonexistent") == null;
	Console.print(tgtOk);
}
""")
        self.assertEqual(printed, ["true"])

    def test_the_shader_targets_are_the_ones_of_the_compiler(self):
        printed = _run_gpu_prog("import Library.GPU.ShaderTargets;\n\nvoid main() {\n\tfor target in gpuShaderTargets() {\n"
                                '\t\tConsole.print(f"{target.name} {target.extension} {target.format}");\n\t}\n}\n')
        for line in printed:
            name, extension, form = line.split()
            source = (ROOT / "spec" / "targets" / f"{name}.btrd").read_text()
            written = re.search(r"^@format\((\w+)\)", source, re.M)
            self.assertIn(f'extension = "{extension}")', source)
            self.assertEqual(form, written[1] if written else "text")
        self.assertEqual(len(printed), 5)


if __name__ == "__main__":
    unittest.main()
