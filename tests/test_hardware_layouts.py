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


def _run_prog(code: str) -> list[str]:
    with tempfile.TemporaryDirectory() as raw:
        td = Path(raw)
        pkg = td / "HardwareLayouts"
        pkg.mkdir()
        (pkg / "package.btrd").write_text("package HardwareLayouts;\ndependency Library.Core;\ndependency Library.Hardware;\n")
        (pkg / "Main.btrc").write_text(code)
        res = build(pkg, td / "store", jobs=2)
        if res.diagnostics:
            raise AssertionError("\n".join(res.diagnostics))
        proc = subprocess.run([res.executable], check=True, capture_output=True, text=True, timeout=30)
        return proc.stdout.splitlines()


class GamepadLayoutTests(unittest.TestCase):
    # Today both PlayStation buttons come out swapped: the table has the codes of the xpad driver only.
    @unittest.expectedFailure
    def test_linux_playstation_and_switch_pads_send_face_buttons_by_position(self):
        lines = _run_prog("""import Library.Hardware.Gamepad;
import Library.Hardware.GamepadTables;

string pressed(u16 vendor, u16 product, i32 code) {
	VirtualGamepadProvider provider = VirtualGamepadProvider();
	i32 pad = provider.connectDevice("Pad", vendor, product, GamepadBackend.Evdev);
	provider.injectBackendButton(pad, GamepadBackendKey.Code(code), true);
	GamepadState? state = provider.state(pad, 0.0, DeadzoneMode.Radial);
	return state == null ? "none" : state.isPressed(GamepadButton.X) ? "left" : state.isPressed(GamepadButton.Y) ? "top" : "none";
}

void main() {
	// BTN_NORTH is 0x133 and BTN_WEST is 0x134. hid-playstation and hid-nintendo send them for the top and left buttons;
	// xpad sends the same codes, by their other names BTN_X and BTN_Y, for the left and top ones.
	Console.print(f"{pressed(0x054C, 0x0CE6, 0x133)} {pressed(0x054C, 0x0CE6, 0x134)}");
	Console.print(f"{pressed(0x057E, 0x2009, 0x133)} {pressed(0x057E, 0x2009, 0x134)}");
	Console.print(f"{pressed(0x045E, 0x0B12, 0x133)} {pressed(0x045E, 0x0B12, 0x134)}");
}
""")
        self.assertEqual(lines, ["top left", "top left", "left top"])

    # Today a hat axis maps to nothing, so the d-pad of most pads is dead.
    @unittest.expectedFailure
    def test_linux_hat_axis_is_the_d_pad(self):
        lines = _run_prog("""import Library.Hardware.Gamepad;
import Library.Hardware.GamepadTables;

void main() {
	VirtualGamepadProvider provider = VirtualGamepadProvider();
	i32 pad = provider.connectDevice("Pad", 0x054C, 0x0CE6, GamepadBackend.Evdev);
	Console.print(provider.injectBackendAxis(pad, GamepadBackendKey.Code(0x10), -1.0));
	provider.injectBackendAxis(pad, GamepadBackendKey.Code(0x11), 1.0);
	GamepadState? state = provider.state(pad, 0.0, DeadzoneMode.Radial);
	Console.print(state != null && state.buttons == (gamepadButtonBit(GamepadButton.DpadLeft) | gamepadButtonBit(GamepadButton.DpadDown)));
	provider.injectBackendAxis(pad, GamepadBackendKey.Code(0x10), 0.0);
	provider.injectBackendAxis(pad, GamepadBackendKey.Code(0x11), 0.0);
	state = provider.state(pad, 0.0, DeadzoneMode.Radial);
	Console.print(state != null && state.buttons == 0);
}
""")
        self.assertEqual(lines, ["true"] * 3)

    # Today nothing carries the range of an axis: the raw 128 of a resting DualSense stick clamps to 1.0.
    @unittest.expectedFailure
    def test_linux_events_read_with_the_ranges_of_the_device(self):
        lines = _run_prog("""import Library.Hardware.Gamepad;
import Library.Hardware.GamepadEvdev;
import Library.Hardware.GamepadTables;

const u16 EV_KEY = 1;
const u16 EV_ABS = 3;

void show(EvdevGamepad pad) {
	GamepadState s = pad.state;
	Console.print(f"{s.buttons} {s.leftX:.2f} {s.leftY:.2f} {s.rightX:.2f} {s.rightY:.2f} {s.leftTrigger:.2f} {s.rightTrigger:.2f}");
}

void main() {
	// A DualSense as hid-playstation v6.12 describes it: sticks and triggers are 0 to 255, the hat is -1 to 1.
	Vector<EvdevAxis> axes = [EvdevAxis(0, 0, 255, 0, 128), EvdevAxis(1, 0, 255, 0, 128), EvdevAxis(2, 0, 255, 0, 0), EvdevAxis(3, 0, 255, 0, 128), EvdevAxis(4, 0, 255, 0, 128), EvdevAxis(5, 0, 255, 0, 0), EvdevAxis(0x10, -1, 1, 0, 0), EvdevAxis(0x11, -1, 1, 0, 0)];
	EvdevGamepad sony = EvdevGamepad(0x054C, 0x0CE6, "playstation", axes);
	show(sony);
	sony.feed(EV_ABS, 1, 0);
	sony.feed(EV_ABS, 4, 255);
	sony.feed(EV_ABS, 5, 255);
	sony.feed(EV_ABS, 0x10, 1);
	sony.feed(EV_KEY, 0x134, 1);
	show(sony);

	// A Switch Pro pad as hid-nintendo describes it: triggers are keys, and values within `flat` of the centre are rest.
	Vector<EvdevAxis> switchAxes = [EvdevAxis(0, -32767, 32767, 500, 0), EvdevAxis(1, -32767, 32767, 500, 0), EvdevAxis(3, -32767, 32767, 500, 0), EvdevAxis(4, -32767, 32767, 500, 0), EvdevAxis(0x10, -1, 1, 0, 0), EvdevAxis(0x11, -1, 1, 0, 0)];
	EvdevGamepad nintendo = EvdevGamepad(0x057E, 0x2009, "nintendo", switchAxes);
	nintendo.feed(EV_ABS, 0, 500);
	nintendo.feed(EV_ABS, 3, -32767);
	nintendo.feed(EV_KEY, 0x138, 1);
	show(nintendo);

	// An 8BitDo pad in D-input mode: its first key is the right button, and the right stick is on ABS_Z and ABS_RZ.
	Vector<EvdevAxis> dinput = [EvdevAxis(0, 0, 255, 15, 128), EvdevAxis(1, 0, 255, 15, 128), EvdevAxis(2, 0, 255, 15, 128), EvdevAxis(5, 0, 255, 15, 128), EvdevAxis(9, 0, 255, 15, 0), EvdevAxis(0x0A, 0, 255, 15, 0)];
	EvdevGamepad eightBitDo = EvdevGamepad(0x2DC8, 0x6001, "hid-generic", dinput);
	eightBitDo.feed(EV_KEY, 0x130, 1);
	eightBitDo.feed(EV_ABS, 2, 255);
	eightBitDo.feed(EV_ABS, 0x0A, 255);
	show(eightBitDo);
}
""")
        # Bits: B is 2, X is 4, d-pad right is 16384.
        self.assertEqual(lines, [
            "0 0.00 0.00 0.00 0.00 0.00 0.00",
            "16388 0.00 1.00 0.00 -1.00 0.00 1.00",
            "0 0.00 0.00 -1.00 0.00 1.00 0.00",
            "2 0.00 0.00 1.00 0.00 1.00 0.00",
        ])


if __name__ == "__main__":
    unittest.main()
