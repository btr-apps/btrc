"""Comprehensive tests for `Library.Image.JPEGCodec` (Baseline DCT SOF0 encoder & decoder)
and of images in other formats that become RGBA8.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_stdlib_jpeg.py
"""

from __future__ import annotations

import os
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402
from test_build import run_program  # noqa: E402
from manifests import manifest  # noqa: E402


class TestStdlibJpeg(unittest.TestCase):
    _tmp: tempfile.TemporaryDirectory[str]
    _store: Path
    _counter: int = 0

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix="btrc-jpeg-")
        cls._store = Path(cls._tmp.name) / "store"
        cls._counter = 0

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def _run(self, code: str, extra_deps: tuple[str, ...] = ()) -> list[str]:
        type(self)._counter += 1
        pkg = Path(self._tmp.name) / f"JpegTest_{type(self)._counter}"
        pkg.mkdir(parents=True, exist_ok=True)
        deps = ("Library.Core", "Library.Image", *extra_deps)
        (pkg / "btrc.toml").write_text(manifest(pkg.name, *deps))
        (pkg / "Main.btrc").write_text(code)
        res = build(pkg, self._store, jobs=4)
        if res.diagnostics:
            raise AssertionError("\n".join(res.diagnostics))
        proc = run_program(res.executable, seconds=60, check=True)
        return proc.stdout.splitlines()

    def test_jpeg_dri_restart_422_16bit_dqt_and_external_oracle(self):
        """Tests DRI restart intervals, 4:2:2 subsampling, 16-bit DQT, and macOS sips oracle compatibility."""
        # Build a minimal valid 16x8 4:2:2 baseline JPEG with 16-bit DQT and DRI=1 (2 MCUs, 1 RST0 marker)
        # Every block has DC=0, AC=EOB (code '00' for DC=0, '1010' for AC=EOB with standard single-symbol DHT).
        # With minimal custom DHT: DC sym 0 -> code '0' (1 bit), AC sym 0x00 (EOB) -> code '0' (1 bit).
        # One 4:2:2 MCU = 2 Y blocks + 1 Cb block + 1 Cr block = 4 blocks * 2 bits = 8 bits = 0x00!
        # Two MCUs with DRI = 1 -> byte 0x00, RST0 (0xFF 0xD0), byte 0x00, EOI (0xFF 0xD9)!
        # All-zero DCT -> Y=128, Cb=128, Cr=128 -> R=128, G=128, B=128!
        dqt16 = b"\xFF\xDB" + struct.pack(">HB", 2 + 1 + 128, 0x10) + struct.pack(">64H", *([16] * 64))
        sof_422 = b"\xFF\xC0" + struct.pack(">HBHHB", 8 + 9, 8, 8, 16, 3) + bytes([
            1, 0x21, 0,  # Y: H=2, V=1 (4:2:2), Q=0
            2, 0x11, 0,  # Cb: H=1, V=1, Q=0
            3, 0x11, 0,  # Cr: H=1, V=1, Q=0
        ])
        dht_dc0 = b"\xFF\xC4" + struct.pack(">HB", 2 + 1 + 16 + 1, 0x00) + bytes([1] + [0] * 15) + bytes([0x00])
        dht_ac0 = b"\xFF\xC4" + struct.pack(">HB", 2 + 1 + 16 + 1, 0x10) + bytes([1] + [0] * 15) + bytes([0x00])
        dri = b"\xFF\xDD" + struct.pack(">HH", 4, 1)
        sos = b"\xFF\xDA" + struct.pack(">HB", 6 + 6, 3) + bytes([1, 0x00, 2, 0x00, 3, 0x00, 0, 63, 0])
        # Test COM marker skip + 0xFF fill byte tolerance too!
        com = b"\xFF\xFE" + struct.pack(">H", 6) + b"btrc"
        jpeg_422_dri = b"\xFF\xD8" + com + b"\xFF" + dqt16 + sof_422 + dht_dc0 + dht_ac0 + dri + sos + b"\x00\xFF\xD0\x00\xFF\xD9"
        arr_lit = ", ".join(str(b) for b in jpeg_422_dri)

        with tempfile.TemporaryDirectory(prefix="btrc-jpeg-oracle-") as td:
            out_jpg = str((Path(td) / "btrc_out.jpg").resolve())
            lines = self._run(f"""
import Library.Image.{{Color, ColorSpace, Image, JPEGCodec, PixelFormat}};
import Library.System.File;

void main() {{
	Vector<u8> rawVec = [{arr_lit}];
	MemoryRange<u8> raw = MemoryRange.allocate<u8>(rawVec.length);
	for (i64 i = 0; i < rawVec.length; i += 1) {{
		raw[i] = rawVec[i];
	}}
	Image img = JPEGCodec.decode(raw);
	Color atR = img.colorAt(15, 7); u8 r = atR.r; u8 g = atR.g; u8 b = atR.b; u8 a = atR.a;
	Console.print(img.width == 16 && img.height == 8 && r == 128 && g == 128 && b == 128 && a == 255);

	// Emit a 4:2:0 JPEG to disk for macOS sips oracle verification
	Image out = Image.allocate(24, 16);
	for (i64 y = 0; y < 16; y += 1) {{
		for (i64 x = 0; x < 24; x += 1) {{
			out.setColorAt(x, y, Color(u8(x * 10), u8(y * 15), 140));
		}}
	}}
	File.writeBytes("{out_jpg}", JPEGCodec.encode(out, 90, true));
	Console.print("written");
}}
""", extra_deps=("Library.System",))
            self.assertEqual(lines, ["true", "written"])
            # If macOS sips is available outside sandbox, verify Apple ImageIO parses our emitted JPEG cleanly!
            if os.path.isfile("/usr/bin/sips") and not (os.environ.get("NIX_BUILD_TOP") and not os.environ.get("IN_NIX_SHELL")):
                proc = subprocess.run(
                    ["/usr/bin/sips", "-g", "pixelWidth", "-g", "pixelHeight", "-g", "format", out_jpg],
                    capture_output=True, text=True, timeout=15,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertIn("pixelWidth: 24", proc.stdout)
                self.assertIn("pixelHeight: 16", proc.stdout)
                self.assertIn("format: jpeg", proc.stdout)


if __name__ == "__main__":
    unittest.main()
