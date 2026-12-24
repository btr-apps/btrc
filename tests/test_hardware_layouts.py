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


class GamepadLayoutTests(unittest.TestCase):
    def test_linux_playstation_and_switch_pads_send_face_buttons_by_position(self):
        lines = _run_prog("""import Library.Core.Collections.Handle;
import Library.Hardware.Gamepad;
import Library.Hardware.GamepadTables;
import Library.Hardware.Virtual.VirtualGamepadProvider;

string pressed(u16 vendor, u16 product, i32 code) {
	VirtualGamepadProvider provider = VirtualGamepadProvider();
	Handle<GamepadDevice> pad = provider.connectDevice("Pad", vendor, product, GamepadBackend.Evdev);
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

    def test_linux_hat_axis_is_the_d_pad(self):
        lines = _run_prog("""import Library.Core.Collections.Handle;
import Library.Hardware.Gamepad;
import Library.Hardware.GamepadTables;
import Library.Hardware.Virtual.VirtualGamepadProvider;

void main() {
	VirtualGamepadProvider provider = VirtualGamepadProvider();
	Handle<GamepadDevice> pad = provider.connectDevice("Pad", 0x054C, 0x0CE6, GamepadBackend.Evdev);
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

    def test_linux_events_read_with_the_ranges_of_the_device(self):
        lines = _run_prog("""import Library.Hardware.Gamepad;
import Library.Hardware.GamepadEvdev;
import Library.Hardware.GamepadTables;

const u16 EV_KEY = 1;
const u16 EV_ABS = 3;

i64 percent(f32 value) {
	return i64(Math.round(f64(value) * 100.0));
}

void show(EvdevGamepad pad) {
	GamepadState s = pad.state;
	Console.print(f"{s.buttons} | {percent(s.leftX)} {percent(s.leftY)} | {percent(s.rightX)} {percent(s.rightY)} | {percent(s.leftTrigger)} {percent(s.rightTrigger)}");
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
            "0 | 0 0 | 0 0 | 0 0",
            "16388 | 0 100 | 0 -100 | 0 100",
            "0 | 0 0 | -100 0 | 100 0",
            "2 | 0 0 | 100 0 | 100 0",
        ])

    def test_linux_events_after_a_drop_wait_for_a_resync(self):
        lines = _run_prog("""import Library.Hardware.Gamepad;
import Library.Hardware.GamepadEvdev;
import Library.Hardware.GamepadTables;

void main() {
	// An xpad device without a hat sends its d-pad as BTN_TRIGGER_HAPPY1 to 4.
	EvdevGamepad pad = EvdevGamepad(0x045E, 0x028E, "xpad", [EvdevAxis(0, -32768, 32767, 128, 0)]);
	pad.feed(1, 0x2C2, 1);
	Console.print(pad.state.isPressed(GamepadButton.DpadUp) && !pad.needsResync);
	pad.feed(0, 3, 0);
	pad.feed(1, 0x2C2, 0);
	Console.print(pad.state.isPressed(GamepadButton.DpadUp) && pad.needsResync);
	pad.feed(0, 0, 0);
	pad.beginResync();
	pad.feed(1, 0x2C2, 0);
	Console.print(pad.state.buttons == 0 && !pad.needsResync);
}
""")
        self.assertEqual(lines, ["true"] * 3)


class HardwareProviderTests(unittest.TestCase):
    def test_a_bluetooth_name_that_is_not_utf8_reads_with_replacement_characters(self):
        lines = _run_prog("""import Library.Core.Bytes.Hex;
import Library.Hardware.Bluetooth;

void main() {
	// A complete and a shortened local name, each "Pad" with a byte that no UTF-8 text has.
	string complete = BleAdvPacket.parseAdPayload(Hex.decode("0509506164FF")).localName;
	string shortened = BleAdvPacket.parseAdPayload(Hex.decode("0508506164C3")).localName;
	Console.print(Hex.encode(complete.toBytes()));
	Console.print(Hex.encode(shortened.toBytes()));
}
""")
        self.assertEqual(lines, ["506164efbfbd"] * 2)

    def test_top_level_usage_says_what_a_hid_device_is(self):
        lines = _run_prog("""import Library.Core.Bytes.Hex;
import Library.Hardware.Hid;

void show(string descriptor) {
	var (page, usage) = HidReportDescriptorParser.topLevelUsage(Hex.decode(descriptor));
	Console.print(f"{page} {usage}");
}

void main() {
	// A mouse, a usage of four bytes that carries its own page, and a descriptor without a collection.
	show("05010902A1010901A100050919012903150025019503750181029501750581010501093009311581257F750895028106C0C0");
	show("0B010000FFA101C0");
	show("05010902");
}
""")
        self.assertEqual(lines, ["1 2", "65280 1", "0 0"])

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
            lines = _run_prog("""import Library.Hardware.Backends.LinuxUsbProvider;

void main() {
	for device in LinuxUsbProvider("FOLDER").enumerateDevices() {
		Console.print(f"{device.product} {device.vendorId} {device.path}");
	}
}
""".replace("FOLDER", raw))
        self.assertEqual(sorted(lines), ["Pad 1 1356 /dev/bus/usb/001/001", "Pad 5 1356 /dev/bus/usb/001/005"])

    def test_a_system_without_devices_throws_instead_of_listing_none(self):
        lines = _run_prog("""import Library.Hardware.Backends.HardwareHost;
import Library.Hardware.Backends.HardwareTypes;

void main() {
	HardwareHost host = HardwareHost(UnsupportedHidProvider(HardwareBackendKind.AppleMobile, "no HID here"), UnsupportedUsbProvider(HardwareBackendKind.AppleMobile, "no USB here"));
	try {
		Console.print(host.hidProvider.enumerateDevices().length);
	} catch (HardwareUnsupportedError e) {
		Console.print(e.message());
	}
	try {
		Console.print(host.usbProvider.enumerateDevices().length);
	} catch (HardwareUnsupportedError e) {
		Console.print(e.message());
	}
}
""")
        self.assertEqual(lines, ["no HID here", "no USB here"])


if __name__ == "__main__":
    unittest.main()
