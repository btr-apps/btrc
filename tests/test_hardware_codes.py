"""The numbers that `Library.Hardware` has for buttons, axes, usage pages and USB classes are the ones in the headers.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_hardware_codes
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from tests import native_sdks  # noqa: E402
from tests.test_stdlib_hardware import _run_prog  # noqa: E402

BUTTONS = ("A", "B", "X", "Y", "L1", "R1", "L3", "R3", "Select", "Start", "Guide", "DpadUp", "DpadDown", "DpadLeft", "DpadRight")
AXES = ("LeftX", "LeftY", "RightX", "RightY", "LeftTrigger", "RightTrigger")


def _numbers(backend: str, buttons: str, axes: str) -> list[tuple[str, int]]:
    """Each name in `buttons` and `axes`, in the order of `BUTTONS` and `AXES`, with the number that btrc has for it."""
    asked = [("Button", value) for value in BUTTONS[:len(buttons.split())]] + [("Axis", value) for value in AXES[:len(axes.split())]]
    lines = "".join(f"\tConsole.print(number(gamepad{kind}KeyForBackend(GamepadBackend.{backend}, Gamepad{kind}.{value})));\n"
                    for kind, value in asked)
    out = _run_prog("""import Library.Hardware.GamepadTables;

i32 number(GamepadBackendKey key) {
	switch (key) {
		case GamepadBackendKey.Code(code): return code;
		default: return -1;
	}
}

void main() {
""" + lines + "}\n")
    return list(zip(buttons.split() + axes.split(), map(int, out), strict=True))


class HardwareCodeTests(unittest.TestCase):
    def test_evdev(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            self.assertEqual(native_sdks.wrong_numbers(
                native_sdks.linux(self, "musl", tmp / "sdk"), ["linux/input-event-codes.h"], _numbers(
                    "Evdev", "BTN_SOUTH BTN_EAST BTN_X BTN_Y BTN_TL BTN_TR BTN_THUMBL BTN_THUMBR BTN_SELECT BTN_START BTN_MODE "
                    "BTN_DPAD_UP BTN_DPAD_DOWN BTN_DPAD_LEFT BTN_DPAD_RIGHT", "ABS_X ABS_Y ABS_RX ABS_RY ABS_Z ABS_RZ"), tmp), "")

    def test_android(self):
        key, axis = "AKEYCODE_BUTTON_", "AMOTION_EVENT_AXIS_"
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(native_sdks.wrong_numbers(
                native_sdks.android(self), ["android/keycodes.h", "android/input.h"], _numbers(
                    "Android", " ".join(key + name for name in "A B X Y L1 R1 THUMBL THUMBR SELECT START MODE".split())
                    + " AKEYCODE_DPAD_UP AKEYCODE_DPAD_DOWN AKEYCODE_DPAD_LEFT AKEYCODE_DPAD_RIGHT",
                    " ".join(axis + name for name in "X Y Z RZ LTRIGGER RTRIGGER".split())), Path(td)), "")

    def test_xinput(self):
        pad = "XINPUT_GAMEPAD_"
        names = "A B X Y LEFT_SHOULDER RIGHT_SHOULDER LEFT_THUMB RIGHT_THUMB BACK START GUIDE DPAD_UP DPAD_DOWN DPAD_LEFT DPAD_RIGHT"
        # Microsoft's header leaves out the bit of the Guide button, which only `XInputGetStateEx` reports.
        numbers = [each for each in _numbers("XInput", " ".join(pad + name for name in names.split()), "") if each[0] != pad + "GUIDE"]
        self.assertEqual(len(numbers), 14)
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(native_sdks.wrong_numbers(native_sdks.windows(self), ["windows.h", "xinput.h"], numbers, Path(td)), "")

    def test_hid_usages(self):
        generic, page = "HID_USAGE_GENERIC_", "HID_USAGE_PAGE_"
        axes = _numbers("RawInput", "1 2 3 4 5 6", " ".join(generic + name for name in "X Y RX RY Z RZ".split()))
        pages = {"GENERIC": "GenericDesktop", "SIMULATION": "Simulation", "KEYBOARD": "Keyboard", "LED": "Led", "BUTTON": "Button",
                 "CONSUMER": "Consumer", "DIGITIZER": "Digitizer"}
        out = _run_prog("import Library.Hardware.HIDTables;\nimport Library.Hardware.HID;\nvoid main() {\n" + "".join(
            f"\tConsole.print(u16(HIDUsagePage.{name}));\n" for name in pages.values()) + "}\n")
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(native_sdks.wrong_numbers(
                native_sdks.windows(self), ["windows.h", "hidusage.h"],
                axes + list(zip((page + name for name in pages), map(int, out), strict=True)), Path(td)), "")

    def test_usb_classes(self):
        classes = {"AUDIO": "Audio", "COMM": "CDC", "HID": "HID", "MASS_STORAGE": "MassStorage", "VIDEO": "Video", "VENDOR_SPEC": "VendorSpecific"}
        out = _run_prog("import Library.Hardware.USB;\nvoid main() {\n" + "".join(
            f"\tConsole.print(u8(USBClassCode.{name}));\n" for name in classes.values()) + "}\n")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            self.assertEqual(native_sdks.wrong_numbers(
                native_sdks.linux(self, "musl", tmp / "sdk"), ["linux/usb/ch9.h"],
                list(zip(("USB_CLASS_" + name for name in classes), map(int, out), strict=True)), tmp), "")


if __name__ == "__main__":
    unittest.main()
