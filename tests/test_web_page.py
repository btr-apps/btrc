"""What a page does for a program, in Chrome without a window."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "engine" / "python"), str(ROOT / "tests")]

from btrc import build  # noqa: E402
from tests import real_headers, web_chrome  # noqa: E402
from manifests import manifest  # noqa: E402


def section(number: int, *items: bytes) -> bytes:
    """A section of a small WebAssembly file."""
    inside = bytes([len(items)]) + b"".join(items)
    return bytes([number, len(inside)]) + inside


def name(text: str) -> bytes:
    return bytes([len(text)]) + text.encode()


class WebPageTest(unittest.TestCase):
    """Builds programs for the web and opens them in Chrome."""

    def setUp(self):
        if web_chrome.find_chrome() is None:
            real_headers.not_tested(f"{self.id()}: it needs Chrome")
            self.skipTest("Chrome isn't here")
        holder = tempfile.TemporaryDirectory(prefix="btrc-web-")
        self.addCleanup(holder.cleanup)
        self.folder = Path(holder.name)

    def program(self, title: str, source: str, *libraries: str) -> Path:
        package = self.folder / title
        package.mkdir()
        (package / "btrc.toml").write_text(manifest(title, "Library.Core", *libraries))
        (package / "Main.btrc").write_text(source)
        with real_headers.system("web", self) as web:
            made = build.build(package, self.folder / f"{title}-store", target="web", jobs=2)
            self.assertEqual(made.diagnostics, [])
            return web.link(["-Wl,--export-table", *made.outputs], package, "program.wasm")

    def open(self, program: Path, lines: int) -> web_chrome.Chrome:
        folder = program.parent / "page"
        web_chrome.write_page(program, folder)
        server = web_chrome.Server(folder)
        self.addCleanup(server.close)
        chrome = web_chrome.Chrome(seconds=240)
        self.addCleanup(chrome.close)
        chrome.open(server.url)
        chrome.wait_lines(lines)
        return chrome

    def test_random_bytes_come_from_the_browser_and_an_error_there_reaches_the_program(self):
        program = self.program("Random", """import Library.Crypto.{KeyPair, NISTCurve, SystemRandom};

void main() {
	MemoryRange<u8> first = SystemRandom.bytes(32);
	MemoryRange<u8> second = SystemRandom.bytes(32);
	MemoryRange<u8> none = MemoryRange.allocate<u8>(32);
	Console.print(first != second && first != none && second != none);
	MemoryRange<u8> many = SystemRandom.bytes(100000);
	// Each part of 65,536 bytes is another call of the browser, so the end is looked at by itself.
	Console.print(many.sliceFrom(99968) != none && many.subrange(65536, 32) != none && many.subrange(65504, 32) != none);
	Map<string, i64> seeded = { "a": 1 };
	Console.print(seeded["a"] || 0);
	KeyPair key = NISTCurve.p256().generateKeyPair();
	Console.print(key.publicKey.length);
}
""", "Library.Crypto")
        chrome = self.open(program, lines=4)
        self.assertEqual((chrome.lines, chrome.errors), (["true", "true", "1", "65"], []), chrome.told())

        # The same program in a page whose browser refuses.
        page = program.parent / "page/index.html"
        page.write_text(page.read_text().replace(
            "'use strict';", "'use strict'; Crypto.prototype.getRandomValues = () => { throw new Error('refused'); };", 1))
        chrome.lines.clear()
        chrome.open(chrome.ask("location.href"))
        chrome.wait_lines(1)
        self.assertEqual(chrome.lines, [])
        self.assertIn("refused", " ".join(chrome.errors))

    def test_a_program_ends_before_main_with_the_name_of_a_function_that_nobody_has(self):
        page = web_chrome.page_of(self.program("Page", 'void main() { Console.print("ran"); }\n').read_bytes())
        nothing = b"\x60\x00\x00"  # a function type without parameters and results
        module = b"\0asm\1\0\0\0" + section(1, nothing) + section(2, name("nobody") + name("missingFunction") + b"\0\0") \
            + section(3, b"\0") + section(5, b"\0\1") \
            + section(7, name("memory") + b"\2\0", name("_start") + b"\0\1") + section(10, b"\4\0\x10\0\x0b")
        folder = self.folder / "Lonely"
        folder.mkdir()
        (folder / "program.wasm").write_bytes(module)
        (folder / "index.html").write_bytes(page)
        server = web_chrome.Server(folder)
        self.addCleanup(server.close)
        with web_chrome.Chrome(seconds=240) as chrome:
            chrome.open(server.url)
            chrome.wait_lines(1)
            told = " ".join(chrome.errors)
            self.assertIn("missingFunction", told)
            self.assertIn("nobody", told)


if __name__ == "__main__":
    unittest.main()
