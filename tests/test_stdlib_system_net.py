"""End-to-end build and live execution tests for `Library.System` and `Library.Net`.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_stdlib_system_net.py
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
from manifests import manifest  # noqa: E402


def _run_prog(code: str, deps: tuple[str, ...] = ("Library.Core", "Library.System"), args: list[str] = (), run_in_tempdir: bool = False, extra_env: dict[str, str] | None = None) -> list[str]:
    with tempfile.TemporaryDirectory() as raw:
        td = Path(raw)
        pkg = td / "SysNetTest"
        pkg.mkdir()
        (pkg / "btrc.toml").write_text(manifest("SysNetTest", *deps))
        (pkg / "Main.btrc").write_text(code)
        res = build(pkg, td / "store", jobs=2)
        if res.diagnostics:
            raise AssertionError("\n".join(res.diagnostics))
        run_env = {**os.environ, **extra_env} if extra_env else None
        proc = subprocess.run([res.executable, *args], check=True, capture_output=True, text=True, timeout=30, cwd=td if run_in_tempdir else None, env=run_env)
        return proc.stdout.splitlines()


def _make_synthetic_elf64() -> bytes:
    """Builds a minimal valid little-endian ELF64 image with .symtab and .strtab."""
    strtab = b"\x00exported_fn\x00internal_fn\x00"
    off_exp = 1
    off_int = 1 + len("exported_fn") + 1
    sym0 = b"\x00" * 24
    sym1 = struct.pack("<IBBHQQ", off_exp, (1 << 4) | 2, 0, 1, 0x401000, 64)
    sym2 = struct.pack("<IBBHQQ", off_int, (0 << 4) | 2, 0, 1, 0x401040, 32)
    symtab = sym0 + sym1 + sym2
    shoff = 64
    sym_off = 256
    str_off = sym_off + len(symtab)
    ehdr = bytearray(64)
    ehdr[0:4] = b"\x7fELF"
    ehdr[4] = 2  # ELFCLASS64
    ehdr[5] = 1  # ELFDATA2LSB
    ehdr[6] = 1
    struct.pack_into("<HHIQQQIHHHHHH", ehdr, 16, 2, 0x3E, 1, 0, 0, shoff, 0, 64, 0, 0, 64, 3, 0)
    sh_null = b"\x00" * 64
    sh_sym = struct.pack("<IIQQQQIIQQ", 0, 2, 0, 0, sym_off, len(symtab), 2, 0, 8, 24)
    sh_str = struct.pack("<IIQQQQIIQQ", 0, 3, 0, 0, str_off, len(strtab), 0, 0, 1, 0)
    return bytes(ehdr) + sh_null + sh_sym + sh_str + symtab + strtab


def _make_synthetic_macho64() -> bytes:
    """Builds a minimal valid little-endian Mach-O 64 image with LC_SYMTAB and nlist_64 entries."""
    strtab = b"\x00_public_api\x00_priv_helper\x00_debug_stab\x00"
    o_pub = 1
    o_priv = o_pub + len("_public_api") + 1
    o_dbg = o_priv + len("_priv_helper") + 1
    hdr = struct.pack("<IIIIIIII", 0xFEEDFACF, 0x0100000C, 0, 2, 1, 24, 0, 0)
    symoff = 64
    stroff = symoff + 48
    cmd = struct.pack("<IIIIII", 0x02, 24, symoff, 3, stroff, len(strtab))
    pad = b"\x00" * (symoff - len(hdr) - len(cmd))
    n1 = struct.pack("<IBBHQ", o_pub, 0x0F, 1, 0, 0x100003F00)
    n2 = struct.pack("<IBBHQ", o_priv, 0x0E, 1, 0, 0x100003F80)
    n3 = struct.pack("<IBBHQ", o_dbg, 0x20, 0, 0, 0x0)
    return hdr + cmd + pad + n1 + n2 + n3 + strtab


def _make_synthetic_pecoff() -> bytes:
    """Builds a minimal valid PE32+ image with BOTH an Export Directory and a COFF Symbol Table."""
    img = bytearray(0x600)
    img[0:2] = b"MZ"
    pe_off = 0x80
    struct.pack_into("<I", img, 0x3C, pe_off)
    img[pe_off:pe_off + 4] = b"PE\x00\x00"
    coff_off = pe_off + 4
    opt_off = coff_off + 20
    opt_size = 240
    sec_off = opt_off + opt_size
    sym_off = 0x400
    struct.pack_into("<HHIIIHH", img, coff_off, 0x8664, 1, 0, sym_off, 2, opt_size, 0x2002)
    struct.pack_into("<H", img, opt_off, 0x020B)
    struct.pack_into("<II", img, opt_off + 112, 0x2000, 0x100)
    img[sec_off:sec_off + 6] = b".edata"
    struct.pack_into("<IIII", img, sec_off + 8, 0x100, 0x2000, 0x100, 0x200)
    struct.pack_into("<IIIII", img, 0x200 + 20, 1, 1, 0x2040, 0x2044, 0x2048)
    struct.pack_into("<I", img, 0x240, 0x1234)
    struct.pack_into("<I", img, 0x244, 0x2050)
    struct.pack_into("<H", img, 0x248, 0)
    img[0x250:0x250 + 11] = b"DllExportA\x00"
    img[sym_off:sym_off + 7] = b"coff_fn"
    struct.pack_into("<IhhBB", img, sym_off + 8, 0x500, 1, 0, 2, 0)
    struct.pack_into("<IIIhhBB", img, sym_off + 18, 0, 4, 0x600, 1, 0, 3, 0)
    long_name = b"very_long_coff_symbol\x00"
    str_off = sym_off + 36
    struct.pack_into("<I", img, str_off, 4 + len(long_name))
    img[str_off + 4:str_off + 4 + len(long_name)] = long_name
    return bytes(img)


class TestLibrarySystem(unittest.TestCase):
    def test_process_terminal_and_power(self):
        lines = _run_prog("""import Library.System.Env;
import Library.System.PowerState;
import Library.System.Process;
import Library.System.ShellWords;
import Library.System.Signal;
import Library.System.Terminal;

void main() {
	// ShellWords quoting & splitting round-trip
	Vector<string> words = ["echo", "hello world", "it's", "a\\"b", ""];
	string cmd = ShellWords.join(words);
	Vector<string> parsedWords = ShellWords.split(cmd);
	Console.print(parsedWords.length == 5 && parsedWords[1] == "hello world" && parsedWords[2] == "it's" && parsedWords[4] == "");
	bool badQuote = false;
	try {
		ShellWords.split("echo 'unterminated");
	} catch (FormatError e) {
		badQuote = true;
	}
	Console.print(badQuote);

	// Live Process.run capturing parent-inherited env AND runtime Env.set/Env.unset propagation
	ProcessOutput parentEnvOut = Process.run("/bin/sh", ["-c", "printf '%s' \\"$BTRC_PARENT_ENV_INHERIT\\""]);
	Env.set("BTRC_FULL_ENV_INHERIT", "preserved_42");
	ProcessOutput envOut = Process.run("/bin/sh", ["-c", "printf '%s' \\"$BTRC_FULL_ENV_INHERIT\\""]);
	Env.unset("BTRC_FULL_ENV_INHERIT");
	ProcessOutput unsetOut = Process.run("/bin/sh", ["-c", "printf '%s' \\"$BTRC_FULL_ENV_INHERIT\\""]);
	Console.print(parentEnvOut.isSuccess && parentEnvOut.stdout == "from_parent_99" && envOut.isSuccess && envOut.stdout == "preserved_42" && unsetOut.isSuccess && unsetOut.stdout.isEmpty);

	ProcessOutput noArgs = Process.run("true");
	Console.print(noArgs.isSuccess && noArgs.exitCode == 0);
	ProcessOutput out = Process.run("/bin/sh", ["-c", "printf 'out-ok'; printf 'err-ok' >&2; exit 7"]);
	Console.print(out.exitCode == 7 && !out.isSuccess && out.stdout == "out-ok" && out.stderr == "err-ok" && Process.runStatus("/bin/sh", ["-c", "exit 3"]) == 3);

	// Simultaneous large stdout + stderr (verifies concurrent blocking dual pipe drain without deadlock)
	ProcessOutput big = Process.run("/bin/sh", ["-c", "i=0; while [ $i -lt 500 ]; do printf 'OOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOO\\n'; printf 'EEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEE\\n' >&2; i=$((i+1)); done"]);
	// Large stderr-first (>128KB before any stdout) + idle child sleep (zero-polling blocking reads)
	ProcessOutput errFirst = Process.run("/bin/sh", ["-c", "i=0; while [ $i -lt 2048 ]; do printf 'EEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEE\\n' >&2; i=$((i+1)); done; sleep 0.05; printf 'tail-out'"]);
	Console.print(big.isSuccess && big.stdout.length == 32500 && big.stderr.length == 32500 && errFirst.isSuccess && errFirst.stderr.length == 133120 && errFirst.stdout == "tail-out");

	// Spawn + tryWait + typed kill(Signal.SIGTERM) + wait + isClosed
	ChildProcess child = Process.spawn("sleep", ["10"]);
	try {
		Console.print(!child.isClosed && child.pid > 0 && child.tryWait() == null);
		child.kill(Signal.SIGTERM);
		i32 st = child.wait();
		Console.print(st > 128 && child.terminationSignal == Process.signalNumber(Signal.SIGTERM));
	} finally {
		child.close();
	}

	// Typed Terminal VT100/ANSI output & honest PowerState
	string styled = Terminal.style("hi", SGRStyle.Bold);
	string colored = Terminal.color("ok", ANSIColor.Green, ANSIColor.Black);
	Console.print(styled.startsWith(Terminal.csiPrefix() + "1m") && styled.endsWith(Terminal.ansiReset()));
	Console.print(colored.startsWith(Terminal.csiPrefix() + "32;40m") && Terminal.moveCursor(3, 7) == Terminal.csiPrefix() + "3;7H");
	Console.print(Terminal.clearScreen() == Terminal.csiPrefix() + "2J" + Terminal.csiPrefix() + "H");
	PowerState ps = PowerState.current();
	u8? pct = ps.percent;
	Console.print((!ps.isSupported && pct == null) || (ps.isSupported && (pct == null || pct <= 100)));
}
""", extra_env={"BTRC_PARENT_ENV_INHERIT": "from_parent_99"})
        self.assertEqual(lines, ["true"] * 12)

    def test_binary_symbols_elf64_macho64_pecoff_and_self_exe(self):
        with tempfile.TemporaryDirectory() as raw:
            td = Path(raw)
            elf_p = td / "sample.elf"
            macho_p = td / "sample.macho"
            pe_p = td / "sample.pe"
            elf_p.write_bytes(_make_synthetic_elf64())
            macho_p.write_bytes(_make_synthetic_macho64())
            pe_p.write_bytes(_make_synthetic_pecoff())
            bad_elf = bytearray(64)
            bad_elf[0:4] = b"\x7fELF"
            bad_elf[4] = 2
            bad_elf[5] = 1
            struct.pack_into("<HHIQQQIHHHHHH", bad_elf, 16, 2, 0x3E, 1, 0, 0, 0x7FFFFFFFFFFFFFE0, 0, 64, 0, 0, 64, 1, 0)
            bad_elf_p = td / "bad.elf"
            bad_elf_p.write_bytes(bytes(bad_elf))
            bad_pe = bytearray(_make_synthetic_pecoff())
            struct.pack_into("<II", bad_pe, 0x80 + 4 + 20 + 112, 0x2150, 0x40)
            struct.pack_into("<I", bad_pe, 0x80 + 4 + 20 + 240 + 8, 0x400)
            struct.pack_into("<I", bad_pe, 0x80 + 4 + 8, 0)
            struct.pack_into("<I", bad_pe, 0x80 + 4 + 12, 0)
            bad_pe_p = td / "bad_bss.pe"
            bad_pe_p.write_bytes(bytes(bad_pe))

            lines = _run_prog("""import Library.Core.Memory.Runtime;
import Library.System.File;
import Library.System.Symbols;

bool hasSym(Vector<SymbolEntry> syms, string name, u64 addr, bool exported) {
	for (i64 i = 0; i < syms.length; i += 1) {
		SymbolEntry s = syms[i];
		if (s.name == name && s.address == addr && s.isExported == exported) {
			return true;
		}
	}
	return false;
}

void main() {
	// 1. ELF64 + SymbolResolver
	MemoryRange<u8> elf = File.readBytes(Runtime.arg(1));
	Console.print(BinarySymbols.detectFormat(elf) == BinaryFormat.ELF64);
	Vector<SymbolEntry> elfSyms = BinarySymbols.parse(elf);
	Console.print(elfSyms.length == 2 && hasSym(elfSyms, "exported_fn", 0x401000, true) && hasSym(elfSyms, "internal_fn", 0x401040, false));
	SymbolResolver resolver = SymbolResolver.fromBinaryBytes(elf);
	SymbolEntry? hit = resolver.findEntry(0x401010);
	Vector<SymbolEntry> mixed = [
		SymbolEntry("unsized_early", 0x1000, 0, true),
		SymbolEntry("sized_mid", 0x1100, 0x40, true),
		SymbolEntry("outer_fn", 0x2000, 0x200, true),
		SymbolEntry("inner_fn", 0x2100, 0x20, true),
		SymbolEntry("unsized_tail", 0x3000, 0, true)
	];
	SymbolResolver mixRes = SymbolResolver.fromSymbols(mixed);
	bool mixOk = mixRes.resolve(0x1150) == null && mixRes.resolve(0x2150) == "outer_fn+0x150" && mixRes.resolve(0x2110) == "inner_fn+0x10" && mixRes.resolve(0x3020) == "unsized_tail+0x20";
	Console.print(resolver.length == 2 && hit != null && hit.name == "exported_fn" && resolver.resolve(0x401000) == "exported_fn" && resolver.resolve(0x401010) == "exported_fn+0x10" && resolver.resolve(0x401050) == "internal_fn+0x10" && resolver.resolve(0x999999) == null && mixOk);

	// 2. Mach-O 64
	MemoryRange<u8> macho = File.readBytes(Runtime.arg(2));
	Console.print(BinarySymbols.detectFormat(macho) == BinaryFormat.MachO64);
	Vector<SymbolEntry> machoSyms = BinarySymbols.parse(macho);
	Console.print(machoSyms.length == 2 && hasSym(machoSyms, "_public_api", 0x100003F00, true) && hasSym(machoSyms, "_priv_helper", 0x100003F80, false));

	// 3. PE/COFF (Export Directory + COFF Symbol Table)
	MemoryRange<u8> pe = File.readBytes(Runtime.arg(3));
	Console.print(BinarySymbols.detectFormat(pe) == BinaryFormat.PeCoff);
	Vector<SymbolEntry> peSyms = BinarySymbols.parse(pe);
	Console.print(peSyms.length == 3 && hasSym(peSyms, "DllExportA", 0x1234, true) && hasSym(peSyms, "coff_fn", 0x500, true) && hasSym(peSyms, "very_long_coff_symbol", 0x600, false));

	// 4. Malformed ELF64 overflow & PE/COFF BSS virtual tail must fail safely without IndexError
	MemoryRange<u8> badELF = File.readBytes(Runtime.arg(4));
	MemoryRange<u8> badPe = File.readBytes(Runtime.arg(5));
	Console.print(BinarySymbols.parse(badELF).length == 0 && BinarySymbols.parse(badPe).length == 0);

	// 5. Live compiled btrc binary itself (argv[0])
	MemoryRange<u8> selfBin = File.readBytes(Runtime.arg(0));
	BinaryFormat selfFmt = BinarySymbols.detectFormat(selfBin);
	Vector<SymbolEntry> selfSyms = BinarySymbols.parse(selfBin);
	bool foundMain = false;
	for (i64 i = 0; i < selfSyms.length; i += 1) {
		string nm = selfSyms[i].name;
		if (nm == "_main" || nm == "main") {
			foundMain = true;
			break;
		}
	}
	Console.print((selfFmt == BinaryFormat.MachO64 || selfFmt == BinaryFormat.ELF64 || selfFmt == BinaryFormat.PeCoff) && selfSyms.length > 0 && foundMain);
}
""", args=[str(elf_p), str(macho_p), str(pe_p), str(bad_elf_p), str(bad_pe_p)])
            self.assertEqual(lines, ["true"] * 9)


if __name__ == "__main__":
    unittest.main()
