"""End-to-end build, E0141 @closes, transport polymorphism, and security tests
for `Library.Hardware`.

From the repository root:
    nix develop -c python3 -B -m unittest tests/test_stdlib_hardware.py
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402
from manifests import manifest  # noqa: E402


def _run_prog(code: str, deps: tuple[str, ...] = ("Library.Core", "Library.Hardware")) -> list[str]:
    with tempfile.TemporaryDirectory() as raw:
        td = Path(raw)
        pkg = td / "HwSysTest"
        pkg.mkdir()
        (pkg / "btrc.toml").write_text(manifest("HwSysTest", *deps))
        (pkg / "Main.btrc").write_text(code)
        res = build(pkg, td / "store", jobs=2)
        if res.diagnostics:
            raise AssertionError("\n".join(res.diagnostics))
        proc = subprocess.run([res.executable], check=True, capture_output=True, text=True, timeout=30)
        return proc.stdout.splitlines()


def _build_diags(code: str, deps: tuple[str, ...] = ("Library.Core", "Library.Hardware")) -> list[str]:
    with tempfile.TemporaryDirectory() as raw:
        td = Path(raw)
        pkg = td / "NegCheck"
        pkg.mkdir()
        (pkg / "btrc.toml").write_text(manifest("NegCheck", *deps))
        (pkg / "Main.btrc").write_text(code)
        res = build(pkg, td / "store", jobs=2)
        return list(res.diagnostics)


class TestLibraryHardware(unittest.TestCase):
    def test_closes_obligations_enforced_e0141_hardware_resources(self):
        leak_programs = [
            (
                "HIDDevice",
                'import Library.Hardware.HID;\nimport Library.Hardware.Virtual.VirtualHIDTransport;\nvoid main() {\n'
                '\tHIDDevice d = HIDDevice(HIDDeviceInfo("/dev/hid0", 1, 2, 1, 5), VirtualHIDTransport(MemoryRange.allocate<u8>(0)));\n'
                '\tConsole.print(d.isClosed);\n}\n',
            ),
            (
                "USBDevice",
                'import Library.Hardware.USB;\nimport Library.Hardware.Virtual.VirtualUSBTransport;\nvoid main() {\n'
                '\tUSBDeviceInfo info = USBDeviceInfo(1, 1, 1, 2, 0x0200, 0x0100, 0, 0, 0, 64, 1);\n'
                '\tUSBDevice u = USBDevice(info, Vector<USBConfigurationInfo>(), VirtualUSBTransport());\n'
                '\tConsole.print(u.isClosed);\n}\n',
            ),
            (
                "BLEDevice",
                'import Library.Hardware.Bluetooth;\nimport Library.Hardware.Virtual.VirtualBLETransport;\nvoid main() {\n'
                '\tBLEDevice b = BLEDevice(BLEAddress.parse("AA:BB:CC:DD:EE:FF"), "Pad", VirtualBLETransport());\n'
                '\tConsole.print(b.isClosed);\n}\n',
            ),
        ]
        for label, src in leak_programs:
            with self.subTest(resource=label):
                diags = _build_diags(src)
                self.assertTrue(any("E0141" in d for d in diags), f"{label}: {diags}")


if __name__ == "__main__":
    unittest.main()
