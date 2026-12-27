"""What `Library.Hardware` reads from a device: gamepad layouts, HID usages, and systems without devices.

From the repository root:
    nix develop -c python3 -B -m unittest tests/test_hardware_layouts.py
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


def _run_prog(code: str) -> list[str]:
    with tempfile.TemporaryDirectory() as raw:
        td = Path(raw)
        pkg = td / "HardwareLayouts"
        pkg.mkdir()
        (pkg / "btrc.toml").write_text(manifest("HardwareLayouts", "Library.Core", "Library.Hardware"))
        (pkg / "Main.btrc").write_text(code)
        res = build(pkg, td / "store", jobs=2)
        if res.diagnostics:
            raise AssertionError("\n".join(res.diagnostics))
        proc = subprocess.run([res.executable], check=True, capture_output=True, text=True, timeout=30)
        return proc.stdout.splitlines()


class HardwareProviderTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform.startswith("linux"), "only Linux describes USB devices in files")
    def test_a_usb_device_with_a_broken_descriptor_does_not_hide_the_others(self):
        good = "12010002000000404c05e60c000101020301"
        with tempfile.TemporaryDirectory() as raw:
            for number, descriptors in enumerate((good, "00" + good[2:], good[:20], "", good), 1):
                device = Path(raw, f"1-{number}")
                device.mkdir()
                (device / "descriptors").write_bytes(bytes.fromhex(descriptors))
                for name, text in {"busnum": "1", "devnum": str(number), "speed": "480", "product": f"Pad {number}"}.items():
                    (device / name).write_text(text + "\n")
            lines = _run_prog("""import Library.Hardware.Backends.LinuxUSBProvider;

void main() {
	for device in LinuxUSBProvider("FOLDER").enumerateDevices() {
		Console.print(f"{device.product} {device.vendorId} {device.path}");
	}
}
""".replace("FOLDER", raw))
        self.assertEqual(sorted(lines), ["Pad 1 1356 /dev/bus/usb/001/001", "Pad 5 1356 /dev/bus/usb/001/005"])


if __name__ == "__main__":
    unittest.main()
