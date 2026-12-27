"""The allocator that places GPU resources in blocks of device memory, without a device and with more of them than 65,536 on real ones.

From the repository root:
    nix develop -c env PYTHONPATH=tests python3 -B -m unittest tests/test_stdlib_gpu_allocator.py
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from gpu_expected import needs_gpu, no_gpu
from test_stdlib_gpu_vk_d3d12 import build_d3d12_program, find_wine, find_zig_bin, run_windows_program

MANY_SRC = """import Library.Core.MemoryRange;
import Library.GPU.{CommandEncoder, Device, Format, NativeDevice, Settings};

const i64 COUNT = 70000;

class Small {
	GPUBuffer buffer;
	GPUTexture texture;

	Small(GPUDevice dev) {
		self.buffer = dev.createBuffer(16, BUFFER_USAGE_COPY_SRC | BUFFER_USAGE_COPY_DST);
		self.texture = dev.createTexture(2, 2, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_COPY_SRC | TEXTURE_USAGE_COPY_DST | TEXTURE_USAGE_SAMPLED);
	}
}

/// Many small buffers and textures at once. The last ones have to work like the first.
void main() {
	GPUDevice dev = openNativeDevice(); try {
		Console.print(f"on {dev.adapterInfo.name}");
		Vector<Small> all = Vector<Small>(COUNT);
		try {
			Vector<u8> four = [1, 2, 3, 4];
			MemoryRange<u8> some = four.memoryRange();
			for (i64 i = 0; i < COUNT; i += 1) {
				all.push(Small(dev));
			}
			i64 wrong = 0;
			for i in [i64(0), 65535, 65536, COUNT - 1] {
				Small one = all[i];
				one.buffer.writeBytes(4, some);
				GPUCommandEncoder encoder = dev.createCommandEncoder();
				encoder.copyBufferToTexture(BufferRows(one.buffer.id, 4, 256), TextureRegion(one.texture.id, 1, 1, 1, 1));
				dev.queue.submit(encoder.finish());
				MemoryRange<u8> read = one.texture.readMipBytes();
				i64 at = one.texture.mipRowPitch(0) + 4;
				wrong += read[at] == 1 && read[at + 3] == 4 && read[0] == 0 ? 0 : 1;
			}
			Console.print(f"{all.length} buffers and textures, {wrong} wrong");
		} finally {
			for each in all {
				each.buffer.close();
				each.texture.close();
			}
		}
	} finally { dev.close(); }
}
"""


class ManyResources(unittest.TestCase):
    """70,000 buffers and as many textures at a time on a real device."""

    def check(self, ran: subprocess.CompletedProcess) -> None:
        needs_gpu(ran)
        self.assertEqual((ran.returncode, ran.stderr), (0, ""), ran.stdout)
        device, *lines = ran.stdout.splitlines()
        print(device, file=sys.stderr)
        self.assertEqual(lines, ["70000 buffers and textures, 0 wrong"], device)

    @unittest.skipUnless(sys.platform == "win32" or sys.platform.startswith("linux"), "needs Windows, or Linux with Wine")
    def test_direct3d_12(self):
        if find_zig_bin() is None or (find_wine() is None and sys.platform != "win32"):
            no_gpu("d3d12", "found no zig to link a Windows program with, or no Wine to run it")
        with tempfile.TemporaryDirectory() as folder:
            tmp = Path(folder)
            self.check(run_windows_program(build_d3d12_program(tmp, "Many", MANY_SRC), tmp))


if __name__ == "__main__":
    unittest.main()
