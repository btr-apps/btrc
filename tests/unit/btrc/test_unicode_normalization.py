"""Run the Unicode 17.0 NFC and NFD conformance suite on the two compilers' common C output."""

from __future__ import annotations

import lzma
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.harness.toolchains import HOST_C_COMPILERS

REPO = Path(__file__).resolve().parents[3]
FIXTURE = REPO / "tests/native/gui/text/NormalizationTest.txt.xz"

PROGRAM = r"""
import Library.Core.Text.Unicode;
import Library.System.FileSystem;

int main(Vector<string> args) {
	if (Unicode.nfc("") != "" || Unicode.nfd("file.txt") != "file.txt") { return 1; }
	if (Unicode.nfc("caf\x65\xcc\x81.txt") != "café.txt") { return 2; }
	if (Unicode.nfd("A\xc0\xafZ") != "A��Z" || Unicode.nfc("\xed\xa0\x80") != "���") { return 3; }
	Bytes input = FileSystem.readBytes(args.get(0));
	int at = 0;
	int row = 0;
	while (at < input.length) {
		Vector<string> fields = [];
		for (int i = 0; i < 5; i++) {
			int count = (input.get(at) << 8) | input.get(at + 1);
			at += 2;
			fields.push(input.slice(at, at + count).toString());
			at += count;
		}
		for (int i = 0; i < 5; i++) {
			string text = fields.get(i);
			string composed = fields.get(i < 3 ? 1 : 3);
			string decomposed = fields.get(i < 3 ? 2 : 4);
			if (Unicode.nfc(text) != composed || Unicode.nfd(text) != decomposed) {
				print(f"Normalization mismatch in row {row}, column {i}");
				return 4;
			}
		}
		row++;
	}
	print(f"Verified {row} rows");
	return 0;
}
"""


def _cases():
    listed = set()
    with lzma.open(FIXTURE, "rt", encoding="utf-8") as official:
        for line in official:
            data = line.partition("#")[0].strip()
            if not data or data.startswith("@"):
                continue
            fields = ["".join(chr(int(cp, 16)) for cp in word.split()) for word in data.split(";")[:5]]
            if len(fields[0]) == 1:
                listed.add(ord(fields[0]))
            yield fields

    # Every other scalar normalizes to itself. Separate scalars with an inert
    # starter so no two adjacent values can compose or reorder across a boundary.
    for start in range(0, 0x110000, 1024):
        text = "\n".join(
            chr(cp) for cp in range(start, start + 1024) if cp and not 0xD800 <= cp <= 0xDFFF and cp not in listed
        )
        if text:
            yield [text] * 5


@pytest.mark.skipif(not HOST_C_COMPILERS, reason="requires a strict C11 compiler")
def test_canonical_normalization(semantic_btrcc: Path, tmp_path: Path) -> None:
    vectors = tmp_path / "vectors"
    rows = 0
    with vectors.open("wb") as output:
        for fields in _cases():
            for field in fields:
                data = field.encode()
                output.write(len(data).to_bytes(2, "big") + data)
            rows += 1
    source = tmp_path / "Normalization.btrc"
    source.write_text(PROGRAM)
    generated = []
    for name, command in (
        ("reference", [sys.executable, "-m", "src.compiler.python.main"]),
        ("self", [semantic_btrcc]),
    ):
        path = tmp_path / f"{name}.c"
        built = subprocess.run(
            [*command, source, "--strict-imports", "--no-cache", "-o", path],
            cwd=REPO,
            env={**os.environ, "BTRC_CACHE_DIR": str(tmp_path / name), "BTRC_HOME": str(REPO / "src")},
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert built.returncode == 0, built.stderr
        generated.append(path)
    assert generated[0].read_bytes() == generated[1].read_bytes()
    for compiler in HOST_C_COMPILERS:
        binary = tmp_path / f"normalize-{Path(compiler).name}"
        built = subprocess.run(
            [
                compiler,
                "-std=c11",
                "-pedantic-errors",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-O2",
                generated[0],
                "-pthread",
                "-lm",
                "-o",
                binary,
            ],
            cwd=REPO,
            capture_output=True,
            text=True,
            timeout=90,
        )
        assert built.returncode == 0, built.stderr
        ran = subprocess.run([binary, vectors], capture_output=True, text=True, timeout=90)
        assert ran.returncode == 0, ran.stdout + ran.stderr
        assert ran.stdout == f"Verified {rows} rows\n"
