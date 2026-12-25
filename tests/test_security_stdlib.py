"""Security regression tests for Zip, TOML, Path, Directory, PNG, TIFF, FLAC, and Scripting.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest -v tests/test_security_stdlib.py
"""

from __future__ import annotations

import io
import struct
import subprocess
import tempfile
import unittest
import warnings
import zipfile
import zlib
from pathlib import Path

from btrc.build import build
from manifests import manifest


def _make_symlink_zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        zi = zipfile.ZipInfo("link")
        zi.create_system = 3  # Unix
        zi.external_attr = (0o120777 << 16)
        zf.writestr(zi, "/etc/passwd")
    return buf.getvalue()


def _make_duplicate_zip() -> bytes:
    buf = io.BytesIO()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
            zf.writestr("same.txt", b"first")
            zf.writestr("same.txt", b"second")
    return buf.getvalue()


def _make_deflate_zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("big.bin", b"A" * 16384)
    return buf.getvalue()


def _png_chunk(tag: bytes, payload: bytes) -> bytes:
    crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
    return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)


def _make_png(extra_chunks: list[tuple[bytes, bytes]], color_type: int = 2) -> bytes:
    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, color_type, 0, 0, 0)
    idat = zlib.compress(b"\x00\x01\x02\x03")
    parts = [b"\x89PNG\r\n\x1a\n", _png_chunk(b"IHDR", ihdr)]
    for tag, payload in extra_chunks:
        parts.append(_png_chunk(tag, payload))
    parts.append(_png_chunk(b"IDAT", idat))
    parts.append(_png_chunk(b"IEND", b""))
    return b"".join(parts)


PROGRAM = """import Library.Audio.FLACCodec;
import Library.Core.Compression.{CompressionError, Zip};
import Library.Core.Data.{ParseError, TOML};
import Library.Core.Memory.Runtime;
import Library.Image.{Image, PNGCodec};
import Library.Scripting.{Bytecode, Engine, Error, Opcode, Permissions, Value};
import Library.System.{Directory, File, Path};

void main() {
	string dir = Runtime.arg(1);

	// 1. Zip symlink, duplicate entry, and output size cap
	try {
		ZipReader.open(File.readBytes(Path.join(dir, "symlink.zip")));
		Console.print("zip_symlink_allowed");
	} catch (CompressionError ignored) {
		Console.print("zip_symlink_blocked");
	}
	try {
		ZipReader.open(File.readBytes(Path.join(dir, "dup.zip")));
		Console.print("zip_dup_allowed");
	} catch (CompressionError ignored) {
		Console.print("zip_dup_blocked");
	}
	try {
		ZipReader big = ZipReader.open(File.readBytes(Path.join(dir, "big.zip")));
		big.readEntry("big.bin", 1024);
		Console.print("zip_bomb_allowed");
	} catch (CompressionError ignored) {
		Console.print("zip_bomb_blocked");
	}

	// 2. TOML dotted-key depth enforcement
	try {
		TOML.parse("a.b.c.d.e.f = 1", maxDepth = 3);
		Console.print("toml_deep_allowed");
	} catch (ParseError ignored) {
		Console.print("toml_deep_blocked");
	}
	try {
		TOML.parse("[a.b]\\nc.d.e = 1", maxDepth = 3);
		Console.print("toml_combined_allowed");
	} catch (ParseError ignored) {
		Console.print("toml_combined_blocked");
	}

	// 3. Path.isSafeRelative control & Windows-illegal chars
	bool pathBad = !Path.isSafeRelative("a\\nb") && !Path.isSafeRelative("a<b") && !Path.isSafeRelative("a|b") && !Path.isSafeRelative("a?b") && !Path.isSafeRelative("a*b") && Path.isSafeRelative("good/sub/file.txt");
	Console.print(pathBad ? "path_ok" : "path_bad");

	// 4. Directory.makeTempDir traversal prefix rejection
	bool tempBlocked = true;
	for bad in ["../escape", "sub/dir", "a\\\\b", "c:bad", "."] {
		try {
			string made = Directory.makeTempDir(bad);
			Directory.removeAll(made);
			tempBlocked = false;
		} catch (PlatformError ignored) {}
	}
	Console.print(tempBlocked ? "temp_prefix_blocked" : "temp_prefix_allowed");

	// 5. PNG oversized tRNS rejected; duplicate iCCP and alpha+tRNS ignored with problem note
	try {
		PNGCodec.decode(File.readBytes(Path.join(dir, "big_trns.png")));
		Console.print("png_trns_allowed");
	} catch (FormatError ignored) {
		Console.print("png_trns_blocked");
	}
	Image dupIccp = PNGCodec.decode(File.readBytes(Path.join(dir, "dup_iccp.png")));
	string? iccpProb = dupIccp.problem;
	Console.print(iccpProb != null && iccpProb.contains("duplicate iCCP") ? "png_iccp_noted" : "png_iccp_missed");
	Image alphaTrns = PNGCodec.decode(File.readBytes(Path.join(dir, "alpha_trns.png")));
	string? alphaProb = alphaTrns.problem;
	Console.print(alphaProb != null && alphaProb.contains("has alpha") ? "png_alpha_trns_noted" : "png_alpha_trns_missed");

	// 6. FLAC decode maxOutputBytes enforcement
	MemoryRange<i32> ch = MemoryRange.allocate<i32>(1024);
	MemoryRange<u8> flac = FLACCodec.encode(FLACAudio(48000, 16, [ch]));
	try {
		FLACCodec.decode(flac, 512);
		Console.print("flac_cap_allowed");
	} catch (FormatError ignored) {
		Console.print("flac_cap_blocked");
	}
	FLACAudio okFlac = FLACCodec.decode(flac, 16384);
	Console.print(okFlac.frameCount == 1024 ? "flac_ok" : "flac_bad");

	// 7. Scripting cross-engine string transfer enforces memory budget & Bytecode.verify caps Call operand
	ScriptPermissions tiny = ScriptPermissions();
	tiny.maxMemoryItems = 16;
	ScriptEngine bigEng = ScriptEngine();
	ScriptEngine smallEng = ScriptEngine(tiny);
	ScriptValue hugeBox = bigEng.eval("let s = \\"0123456789abcdef\\"; for (let i = 0; i < 8; i += 1) { s = s + s; } [s]");
	try {
		smallEng.setGlobal("box", hugeBox);
		smallEng.eval("box[0]");
		Console.print("script_mem_allowed");
	} catch (ScriptBudgetError ignored) {
		Console.print("script_mem_blocked");
	}
	CompiledFunction fn = CompiledFunction("bad");
	fn.chunk.emit(ScriptOpcode.Call, i64(I32_MAX) + 1);
	CompiledScript cs = CompiledScript([fn]);
	try {
		cs.verify();
		Console.print("bytecode_call_allowed");
	} catch (ScriptRuntimeError ignored) {
		Console.print("bytecode_call_blocked");
	}
}
"""


class TestStdlibSecurityHardening(unittest.TestCase):
    def test_zip_toml_path_dir_png_flac_and_scripting_guards(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            data_dir = root / "data"
            data_dir.mkdir()
            (data_dir / "symlink.zip").write_bytes(_make_symlink_zip())
            (data_dir / "dup.zip").write_bytes(_make_duplicate_zip())
            (data_dir / "big.zip").write_bytes(_make_deflate_zip())
            (data_dir / "big_trns.png").write_bytes(_make_png([(b"tRNS", b"\x00" * 512)], color_type=2))
            iccp = b"p\x00\x00" + zlib.compress(b"\x00" * 64)
            (data_dir / "dup_iccp.png").write_bytes(_make_png([(b"iCCP", iccp), (b"iCCP", iccp)], color_type=2))
            rgba_idat = zlib.compress(b"\x00\x01\x02\x03\xff")
            rgba_png = b"".join([
                b"\x89PNG\r\n\x1a\n",
                _png_chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 6, 0, 0, 0)),
                _png_chunk(b"tRNS", b"\x00" * 512),
                _png_chunk(b"IDAT", rgba_idat),
                _png_chunk(b"IEND", b""),
            ])
            (data_dir / "alpha_trns.png").write_bytes(rgba_png)

            pkg = root / "App"
            pkg.mkdir()
            (pkg / "btrc.toml").write_text(
                manifest("App", "Library.Core", "Library.System", "Library.Image", "Library.Audio", "Library.Scripting")
            )
            (pkg / "Main.btrc").write_text(PROGRAM)
            made = build(pkg, root / "store", jobs=4)
            self.assertEqual(made.diagnostics, [])
            ran = subprocess.run([str(made.executable), str(data_dir)], capture_output=True, text=True, timeout=60)
            self.assertEqual((ran.returncode, ran.stderr), (0, ""))
            self.assertEqual(ran.stdout.splitlines(), [
                "zip_symlink_blocked",
                "zip_dup_blocked",
                "zip_bomb_blocked",
                "toml_deep_blocked",
                "toml_combined_blocked",
                "path_ok",
                "temp_prefix_blocked",
                "png_trns_blocked",
                "png_iccp_noted",
                "png_alpha_trns_noted",
                "flac_cap_blocked",
                "flac_ok",
                "script_mem_blocked",
                "bytecode_call_blocked",
            ])


if __name__ == "__main__":
    unittest.main()
