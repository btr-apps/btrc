"""A new buffer has zeros on every device, also in memory where a closed one left something.

The program fills buffers with a pattern, closes them, makes new ones and counts those with another byte than zero. It does so for each kind of
memory that a buffer can have, once the device is done and while it still works, and also lets commands read the new ones first.
Then it writes over one buffer many times, and a command and the CPU have to find what the writes before them left.
Direct3D 12 is Wine's here, or that of Windows 11 with BTRC_WINDOWS_LIVE and the `wine` of a Windows guest first on PATH.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_gpu_new_buffers
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from gpu_expected import needs_gpu, no_gpu
from test_gpu_math import GpuCase
from test_stdlib_gpu_faults import vulkan_drivers
from test_stdlib_gpu_vk_d3d12 import build_d3d12_program, find_cuda_driver, find_wine, find_zig_bin, run_windows_program
from test_stdlib_gpu_xplat import LANGUAGE, cross_target_sdkroot, find_vulkan_loader, make_gpu_app
from test_stdlib_gpu_xplat import build as program_builder

PROGRAM = """
import Library.Core.Bytes.Bytes;
import Library.Core.MemoryRange;
import Library.GPU.{CommandEncoder, Device, NativeDevice, Queue, Settings};

const i64 LONGEST = 20971520;
/// Below and above the pieces that the backends take from their blocks, and one that a small block has no room for.
const i64[7] SIZES = [1, 100, 4096, 65536, 70000, 3145733, LONGEST];
const i64[7] OTHERS = [333, 5000, 131072, 40000, 9437184, 2097152, 12582912];

class Held {
	GPUBuffer buffer;

	Held(GPUDevice device, i64 size, u32 usage) {
		self.buffer = device.createBuffer(size, usage);
	}
}

class Buffers {
	GPUDevice device;
	u32 usage;
	Vector<Held> open = [];
	MemoryRange<u8> pattern;
	MemoryRange<u8> found = MemoryRange.allocate<u8>(LONGEST);
	MemoryRange<u8> before = MemoryRange.allocate<u8>(3145732);

	Buffers(GPUDevice device, u32 usage) {
		MemoryRange<u8> pattern = MemoryRange.allocate<u8>(LONGEST);
		pattern.fill(0xA5);
		self.device = device;
		self.usage = usage;
		self.pattern = pattern;
	}

	/// Makes buffers of `sizes` bytes, and returns how many of them have something else than zeros.
	i64 make(i64[7] sizes) {
		i64 wrong = 0;
		for size in sizes {
			Held made = Held(self.device, size, self.usage);
			MemoryRange<u8> bytes = self.found.sliceTo(size);
			bytes.fill(0xFF);
			made.buffer.readInto(0, bytes);
			wrong += isZero(bytes) ? 0 : 1;
			self.open.push(made);
		}
		return wrong;
	}

	/// Fills every buffer with the pattern and closes it.
	void close() {
		for held in self.open {
			held.buffer.writeBytes(0, self.pattern.sliceTo(held.buffer.byteLength));
		}
		// Direct3D copies what was written before the next commands, so there have to be some.
		self.device.queue.submit(self.device.createCommandEncoder().finish());
		for held in self.open {
			held.buffer.close();
		}
		self.open.clear();
	}

	/// How many new buffers of `sizes` bytes give something else than zeros to a command that comes right after them.
	i64 copied(i64[7] sizes) {
		i64 wrong = 0;
		GPUBuffer to = self.device.createBuffer(LONGEST, self.usage); try {
			for size in sizes {
				i64 length = size - size % 4;
				if (length > 0) {
					MemoryRange<u8> bytes = self.found.sliceTo(length);
					to.writeBytes(0, self.pattern.sliceTo(length));
					Held made = Held(self.device, size, self.usage);
					GPUCommandEncoder encoder = self.device.createCommandEncoder();
					encoder.copyBufferToBuffer(made.buffer.id, 0, to.id, 0, length);
					self.device.queue.submit(encoder.finish());
					self.open.push(made);
					to.readInto(0, bytes);
					wrong += isZero(bytes) ? 0 : 1;
				}
			}
		} finally { to.close(); }
		return wrong;
	}

	/// How many new buffers lose something that is written after the first bytes, or have more than that. A command reads
	/// the first bytes, before the write or after it.
	i64 written(i64[7] sizes) {
		i64 wrong = 0;
		GPUBuffer to = self.device.createBuffer(4096, self.usage); try {
			for size in sizes {
				for commandFirst in [true, false] {
					if (size < 4096 + 1000) {
						continue;
					}
					Held made = Held(self.device, size, self.usage);
					GPUCommandEncoder encoder = self.device.createCommandEncoder();
					encoder.copyBufferToBuffer(made.buffer.id, 0, to.id, 0, 4096);
					if (commandFirst) {
						self.device.queue.submit(encoder.finish());
						made.buffer.writeBytes(4096, self.pattern.sliceTo(1000));
					} else {
						made.buffer.writeBytes(4096, self.pattern.sliceTo(1000));
						self.device.queue.submit(encoder.finish());
					}
					self.open.push(made);
					MemoryRange<u8> bytes = self.found.sliceTo(size);
					made.buffer.readInto(0, bytes);
					bool kept = bytes.subrange(4096, 1000) == self.pattern.sliceTo(1000);
					bytes.subrange(4096, 1000).fill(0);
					wrong += kept && isZero(bytes) ? 0 : 1;
				}
			}
		} finally { to.close(); }
		return wrong;
	}

	/// Writes over parts of a buffer again and again, more than any backend keeps waiting, with one command in between.
	/// Returns whether that command and the CPU find what the writes before them left.
	bool inOrder() {
		const i64 length = 3145732;
		MemoryRange<u8> wanted = MemoryRange.allocate<u8>(length);
		MemoryRange<u8> found = self.found.sliceTo(length);
		bool right = true;
		i64 random = 7;
		GPUBuffer to = self.device.createBuffer(length, self.usage); try {
		GPUBuffer from = self.device.createBuffer(length, self.usage); try {
			for (i64 write = 0; write < 400; write += 1) {
				random = (random * 48271) % 2147483647;
				i64 size = 1 + random % (write % 4 == 0 ? 1500000 : 3000);
				random = (random * 48271) % 2147483647;
				MemoryRange<u8> part = wanted.subrange(random % (length - size), size);
				part.fill(u8(1 + write % 255));
				from.writeBytes(random % (length - size), part);
				if (write == 250) {
					GPUCommandEncoder encoder = self.device.createCommandEncoder();
					encoder.copyBufferToBuffer(from.id, 0, to.id, 0, length);
					self.device.queue.submit(encoder.finish());
					from.readInto(0, found);
					right = right && found == wanted;
					self.before.copyFrom(wanted);
				}
			}
			from.readInto(0, found);
			right = right && found == wanted;
			to.readInto(0, found);
			right = right && found == self.before;
		} finally { from.close(); } } finally { to.close(); }
		return right;
	}
}

bool isZero(MemoryRange<u8> bytes) {
	i64 at = 0;
	while (at + 8 <= bytes.length) {
		if (Bytes.readU64LE(bytes, at) != 0) {
			return false;
		}
		at += 8;
	}
	while (at < bytes.length) {
		if (bytes[at] != 0) {
			return false;
		}
		at += 1;
	}
	return true;
}

void check(GPUDevice device, string name, u32 usage) {
	Buffers buffers = Buffers(device, usage);
	Console.print(f"{name}, first: {buffers.make(SIZES)}");
	buffers.close();
	device.queue.waitIdle();
	Console.print(f"{name}, the same sizes: {buffers.make(SIZES)}");
	buffers.close();
	device.queue.waitIdle();
	Console.print(f"{name}, other sizes: {buffers.make(OTHERS)}");
	buffers.close();
	Console.print(f"{name}, while the device works: {buffers.make(SIZES)}");
	buffers.close();
	if ((usage & BUFFER_USAGE_COPY_SRC) != 0 && (usage & BUFFER_USAGE_COPY_DST) != 0) {
		device.queue.waitIdle();
		Console.print(f"{name}, read by a command: {buffers.copied(SIZES)}");
		buffers.close();
		device.queue.waitIdle();
		Console.print(f"{name}, written in the middle: {buffers.written(OTHERS)}");
		buffers.close();
		Console.print(f"{name}, writes in order: {buffers.inOrder()}");
	}
	device.queue.waitIdle();
}

void main() {
	GPUDevice device = OPENED; try {
		Console.print(f"on {device.adapterInfo.name}");
		check(device, "storage", BUFFER_USAGE_STORAGE | BUFFER_USAGE_COPY_SRC | BUFFER_USAGE_COPY_DST);
		check(device, "upload", BUFFER_USAGE_COPY_SRC | BUFFER_USAGE_MAP_WRITE);
		check(device, "readback", BUFFER_USAGE_COPY_DST | BUFFER_USAGE_MAP_READ);
		check(device, "vertices", BUFFER_USAGE_VERTEX | BUFFER_USAGE_INDEX);
	} finally { device.close(); }
}
"""

WHEN = ("first", "the same sizes", "other sizes", "while the device works")
EXPECTED = [f"{name}, {when}: 0" for name in ("storage", "upload", "readback", "vertices")
            for when in (WHEN + ("read by a command", "written in the middle") if name == "storage" else WHEN)]
EXPECTED.insert(6, "storage, writes in order: true")


class NewBuffers(GpuCase):
    maxDiff = None

    def main(self, kind: str) -> str:
        if kind == "CUDA":  # no system's own kind of device
            return "import Library.GPU.CUDABackend;" + PROGRAM.replace("OPENED", "GPUDevice.create(CUDABackend.open())")
        return PROGRAM.replace("OPENED", f"createForBackend(GPUBackendKind.{kind})")

    def built_here(self, tmp: Path, kind: str) -> str:
        made = program_builder.build(make_gpu_app(tmp, "NewBuffers", self.main(kind)), Path(self.store), jobs=4, language=LANGUAGE)
        self.assertEqual(made.diagnostics, [])
        return str(made.executable)

    def check(self, ran: subprocess.CompletedProcess) -> str:
        needs_gpu(ran)
        self.assertEqual((ran.returncode, ran.stderr), (0, ""), ran.stdout)
        device, *lines = ran.stdout.splitlines()
        print(device, file=sys.stderr)
        self.assertEqual(lines, EXPECTED, device)
        return device

    def run_here(self, executable: str, **more: str) -> subprocess.CompletedProcess:
        return subprocess.run([executable], capture_output=True, text=True, timeout=300, env={**os.environ, "BTRC_GUI_BACKGROUND": "1", **more})

    def test_software(self):
        with tempfile.TemporaryDirectory() as folder:
            self.check(self.run_here(self.built_here(Path(folder), "Software")))

    @unittest.skipUnless(sys.platform == "darwin", "needs macOS")
    def test_metal(self):
        with tempfile.TemporaryDirectory() as folder:
            self.check(self.run_here(self.built_here(Path(folder), "Metal")))

    @unittest.skipUnless(sys.platform.startswith("linux"), "needs Linux with a Vulkan driver")
    def test_vulkan(self):
        loader = find_vulkan_loader()
        if loader is None:
            no_gpu("vulkan", "found no Vulkan loader")
        with tempfile.TemporaryDirectory() as folder:
            tmp = Path(folder)
            with cross_target_sdkroot("linux", tmp):
                executable = self.built_here(tmp, "Vulkan")
            for driver in vulkan_drivers():
                with self.subTest(driver=driver or "this computer's"):
                    device = self.check(self.run_here(executable, LD_LIBRARY_PATH=str(loader), **({"VK_DRIVER_FILES": driver} if driver else {})))
                    self.assertEqual("llvmpipe" in device, driver is not None, "another driver ran than the one asked for")

    @unittest.skipUnless(sys.platform.startswith("linux"), "needs Linux with an NVIDIA GPU")
    def test_cuda(self):
        driver = find_cuda_driver()
        if driver is None:
            no_gpu("cuda", "found no NVIDIA driver with CUDA")
        with tempfile.TemporaryDirectory() as folder:
            tmp = Path(folder)
            with cross_target_sdkroot("linux", tmp):
                executable = self.built_here(tmp, "CUDA")
            self.check(self.run_here(executable, LD_LIBRARY_PATH=str(driver)))

    @unittest.skipUnless(sys.platform == "win32" or sys.platform.startswith("linux"), "needs Windows, or Linux with Wine")
    def test_direct3d_12(self):
        if find_zig_bin() is None or (find_wine() is None and sys.platform != "win32"):
            no_gpu("d3d12", "found no zig to link a Windows program with, or no Wine to run it")
        with tempfile.TemporaryDirectory() as folder:
            tmp = Path(folder)
            self.check(run_windows_program(build_d3d12_program(tmp, "NewBuffers", self.main("D3D12")), tmp))


if __name__ == "__main__":
    unittest.main()
