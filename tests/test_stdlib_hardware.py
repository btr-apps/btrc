"""End-to-end build, E0146 parity, E0141 @closes, transport polymorphism, and security tests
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


def _run_prog(code: str, deps: tuple[str, ...] = ("Library.Core", "Library.Hardware")) -> list[str]:
    with tempfile.TemporaryDirectory() as raw:
        td = Path(raw)
        pkg = td / "HwSysTest"
        pkg.mkdir()
        dep_lines = "\n".join(f"dependency {d};" for d in deps)
        (pkg / "package.btrd").write_text(f"package HwSysTest;\n{dep_lines}\n")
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
        dep_lines = "\n".join(f"dependency {d};" for d in deps)
        (pkg / "package.btrd").write_text(f"package NegCheck;\n{dep_lines}\n")
        (pkg / "Main.btrc").write_text(code)
        res = build(pkg, td / "store", jobs=2)
        return list(res.diagnostics)


def _build_temp_table_pkg(schema_src: str, emit_src: str, module: str, main_src: str) -> list[str]:
    with tempfile.TemporaryDirectory() as raw:
        td = Path(raw)
        pkg = td / "NegTable"
        (pkg / "tables").mkdir(parents=True)
        (pkg / "package.btrd").write_text("package NegTable;\ndependency Library.Core;\n")
        (pkg / "btrc.toml").write_text(
            f'[[generate]]\nmodule = "{module}"\nschema = ["tables/s.btrd"]\ntemplate = "tables/e.btrd"\n'
        )
        (pkg / "tables" / "s.btrd").write_text(schema_src)
        (pkg / "tables" / "e.btrd").write_text(emit_src)
        (pkg / "Main.btrc").write_text(main_src)
        res = build(pkg, td / "store", jobs=2)
        return list(res.diagnostics)


class TestLibraryHardware(unittest.TestCase):
    def test_gamepad_tables_complete_negative_e0146(self):
        schema_text = (ROOT / "stdlib/Hardware/tables/gamepad_layouts.btrd").read_text()
        emit_text = (ROOT / "stdlib/Hardware/tables/gamepad_layouts_emit.btrd").read_text()
        main_src = "import NegTable.GamepadTables;\nvoid main() { Console.print(gamepadButtonCount()); }\n"

        missing = schema_text.replace('@row("web_gamepad_button", code = 16, symbol = "WEB_BTN_16") row Guide;\n', "")
        diags = _build_temp_table_pkg(missing, emit_text, "NegTable.GamepadTables", main_src)
        self.assertTrue(any("E0146" in d and "missing row" in d for d in diags), diags)

        extra = schema_text + '@row("android_axis", code = 99, symbol = "EXTRA") row GhostAxis;\n'
        diags2 = _build_temp_table_pkg(extra, emit_text, "NegTable.GamepadTables", main_src)
        self.assertTrue(any("E0146" in d and "extra row" in d for d in diags2), diags2)

    def test_gamepad_tables_unified_backend_keys_deadzone_rumble_and_provider(self):
        lines = _run_prog("""import Library.Hardware.BluetoothTables;
import Library.Hardware.Gamepad;
import Library.Hardware.GamepadTables;
import Library.Hardware.HidTables;
import Library.Hardware.UsbTables;

bool isCode(GamepadBackendKey k, i32 expected) {
	switch (k) {
		case GamepadBackendKey.Code(c): return c == expected;
		default: return false;
	}
}

bool isName(GamepadBackendKey k, string expected) {
	switch (k) {
		case GamepadBackendKey.Name(n): return n == expected;
		default: return false;
	}
}

void main() {
	// 6-backend uniform GamepadBackendKey table parity (AppleGC uses Name, numeric backends use Code)
	Console.print(gamepadButtonCount() == 15 && gamepadAxisCount() == 6 && gamepadBackendCount() == 6);
	Console.print(isCode(gamepadButtonKeyForBackend(GamepadBackend.Evdev, GamepadButton.A), 0x130));
	Console.print(isName(gamepadButtonKeyForBackend(GamepadBackend.AppleGC, GamepadButton.Y), "buttonY"));
	Console.print(isCode(gamepadButtonKeyForBackend(GamepadBackend.XInput, GamepadButton.Start), 0x0010));
	Console.print(isCode(gamepadButtonKeyForBackend(GamepadBackend.RawInput, GamepadButton.L1), 5));
	Console.print(isCode(gamepadButtonKeyForBackend(GamepadBackend.Android, GamepadButton.DpadUp), 19));
	Console.print(isCode(gamepadButtonKeyForBackend(GamepadBackend.WebGamepad, GamepadButton.Guide), 16));
	Console.print(gamepadButtonFromBackendKey(GamepadBackend.Evdev, GamepadBackendKey.Code(0x223)) == GamepadButton.DpadRight);
	Console.print(gamepadButtonFromBackendKey(GamepadBackend.AppleGC, GamepadBackendKey.Name("leftShoulder")) == GamepadButton.L1);
	Console.print(gamepadButtonFromBackendKey(GamepadBackend.AppleGC, GamepadBackendKey.Code(0x130)) == null);
	Console.print(isCode(gamepadAxisKeyForBackend(GamepadBackend.Evdev, GamepadAxis.RightTrigger), 0x05));
	Console.print(isName(gamepadAxisKeyForBackend(GamepadBackend.AppleGC, GamepadAxis.LeftX), "leftThumbstick.xAxis"));
	Console.print(gamepadAxisFromBackendKey(GamepadBackend.Android, GamepadBackendKey.Code(17)) == GamepadAxis.LeftTrigger);
	Console.print(gamepadAxisFromBackendKey(GamepadBackend.AppleGC, GamepadBackendKey.Name("leftTrigger")) == GamepadAxis.LeftTrigger);
	Console.print(gamepadAxisIsTrigger(GamepadAxis.LeftTrigger) && !gamepadAxisIsTrigger(GamepadAxis.LeftX));

	// Split declarative tables: UsbTables, HidTables, BluetoothTables, GamepadTables
	Console.print(usbClassFromCode(0x03) == UsbClassCode.Hid && usbClassFromCode(0x0E) == UsbClassCode.Video);
	Console.print(hidUsagePageFromCode(0x01) == HidUsagePage.GenericDesktop && hidUsagePageFromCode(0x07) == HidUsagePage.Keyboard);
	Console.print(bleGattServiceFromUuid16(0x1812) == BleGattService.HidService);
	Console.print(bleGattUuid128(BleGattService.MidiOverBle) == "03b80e5a-ede8-4b33-a751-6ce34ec4c700");
	Console.print(identifyController(0x054C, 0x0CE6) == KnownControllerKind.DualSense && controllerLayoutFamily(KnownControllerKind.XboxSeries) == "xbox");

	// GamepadState bitmask, operator[] indexing, and NaN sanitization
	GamepadState st = GamepadState();
	st.setButton(GamepadButton.A, true);
	st.setButton(GamepadButton.R1, true);
	Console.print(st.isPressed(GamepadButton.A) && st.isPressed(GamepadButton.R1) && !st.isPressed(GamepadButton.B));
	st.setButton(GamepadButton.A, false);
	Console.print(!st.isPressed(GamepadButton.A) && st.buttons == gamepadButtonBit(GamepadButton.R1));
	f32 nanF = f32(Math.nan());
	st[GamepadAxis.LeftX] = f32(1.5);
	st[GamepadAxis.LeftY] = nanF;
	st[GamepadAxis.LeftTrigger] = nanF;
	st.timestampNanos = 123456;
	Console.print(st[GamepadAxis.LeftX] == f32(1.0) && st[GamepadAxis.LeftY] == f32(0.0) && st[GamepadAxis.LeftTrigger] == f32(0.0) && st.timestampNanos == 123456);

	// Radial, axial, trigger deadzones + NaN & +/-Inf guards
	var (rx0, ry0) = applyDeadzone(f32(0.1), f32(0.1), f32(0.2), DeadzoneMode.Radial);
	var (rnanx, rnany) = applyDeadzone(nanF, f32(0.5), f32(0.2), DeadzoneMode.Radial);
	var (rinfx, rinfy) = applyRadialDeadzone(f32(Math.inf()), f32(0.0), f32(0.2));
	var (rninfx, rninfy) = applyRadialDeadzone(f32(0.0), f32(-Math.inf()), f32(0.2));
	Console.print(rx0 == f32(0.0) && ry0 == f32(0.0) && rnanx == f32(0.0) && rnany == f32(0.0) && rinfx == f32(0.0) && rinfy == f32(0.0) && rninfx == f32(0.0) && rninfy == f32(0.0));
	var (rx1, ry1) = applyDeadzone(f32(0.6), f32(0.0), f32(0.2), DeadzoneMode.Radial);
	var (ax1, ay1) = applyDeadzone(f32(0.15), f32(0.6), f32(0.2), DeadzoneMode.Axial);
	Console.print(Math.absFloat(f64(rx1) - 0.5) < 1e-5 && ry1 == f32(0.0) && ax1 == f32(0.0) && Math.absFloat(f64(ay1) - 0.5) < 1e-5);
	Console.print(applyAxialDeadzone(nanF, f32(0.2)) == f32(0.0) && applyTriggerDeadzone(nanF, f32(0.1)) == f32(0.0));

	// RumbleCommand envelope + NaN sanitization
	RumbleCommand r = RumbleCommand(f32(0.8), nanF, 1000, 200, 200);
	var (loMid, hiMid) = r.intensitiesAt(500);
	var (loAtk, _) = r.intensitiesAt(100);
	var (loEnd, _) = r.intensitiesAt(1000);
	Console.print(Math.absFloat(f64(loMid) - 0.8) < 1e-5 && hiMid == f32(0.0) && Math.absFloat(f64(loAtk) - 0.4) < 1e-5 && loEnd == f32(0.0));

	// GamepadManager backed by VirtualGamepadProvider with uniform GamepadBackendKey injection
	VirtualGamepadProvider provider = VirtualGamepadProvider();
	GamepadManager mgr = GamepadManager(provider);
	i32 p1 = provider.connectDevice("DualSense Virtual", 0x054C, 0x0CE6, GamepadBackend.Evdev);
	i32 p2 = provider.connectDevice("Apple Controller", 0x045E, 0x0B12, GamepadBackend.AppleGC);
	GamepadDevice? d1 = mgr.device(p1);
	Console.print(mgr.deviceCount == 2 && d1 != null && d1.isConnected && d1.controllerKind == KnownControllerKind.DualSense);
	Console.print(provider.injectBackendButton(p1, GamepadBackendKey.Code(0x130), true) && provider.injectBackendAxis(p1, GamepadBackendKey.Code(0x00), f32(0.6)));
	Console.print(provider.injectBackendButton(p2, GamepadBackendKey.Name("buttonX"), true) && provider.injectBackendAxis(p2, GamepadBackendKey.Name("leftTrigger"), f32(0.75)));
	GamepadState? s1 = mgr.state(p1, f32(0.2), DeadzoneMode.Radial);
	GamepadState? s2 = mgr.state(p2);
	bool copyStateOk = false;
	if (d1 != null) {
		GamepadState snap = d1.copyState();
		bool snapMatches = snap.isPressed(GamepadButton.A) && Math.absFloat(f64(snap.leftX) - 0.6) < 1e-5;
		snap.setButton(GamepadButton.A, false);
		snap[GamepadAxis.LeftX] = f32(0.0);
		GamepadState snap2 = d1.copyState();
		copyStateOk = snapMatches && snap2.isPressed(GamepadButton.A) && Math.absFloat(f64(snap2.leftX) - 0.6) < 1e-5;
	}
	Console.print(copyStateOk && s1 != null && s1.isPressed(GamepadButton.A) && Math.absFloat(f64(s1.leftX) - 0.5) < 1e-5);
	Console.print(s2 != null && s2.isPressed(GamepadButton.X) && Math.absFloat(f64(s2[GamepadAxis.LeftTrigger]) - 0.75) < 1e-5 && mgr.disconnect(p2) && mgr.deviceCount == 1);
}
""")
        self.assertEqual(lines, ["true"] * 32)

    def test_hid_report_descriptor_parser_and_transport_device(self):
        lines = _run_prog("""import Library.Core.Bytes.Bytes;
import Library.Hardware.Hid;
import Library.Hardware.HidTables;
import Library.Hardware.PacketHeaders;

void main() {
	// Real USB HID 1.11 mouse report descriptor (50B)
	string mouseHex = "05010902A1010901A100050919012903150025019503750181029501750581010501093009311581257F750895028106C0C0";
	MemoryRange<u8> mouseDesc = Bytes.hexDecode(mouseHex);
	HidParsedDescriptor mp = HidReportDescriptorParser.parse(mouseDesc);
	Console.print(mp.fieldCount == 3 && mp.maxCollectionDepth == 2 && mp.totalInputBits == u64(24));
	Console.print(mp.fieldAt(0).usagePage == 0x09 && mp.fieldAt(0).isVariable && !mp.fieldAt(0).isConstant);
	Console.print(mp.fieldAt(1).isConstant && mp.fieldAt(1).totalBits == u64(5));
	Console.print(mp.fieldAt(2).logicalMin == -127 && mp.fieldAt(2).logicalMax == 127 && mp.fieldAt(2).isRelative);

	// Gamepad descriptor with Report ID, Push/Pop, 16 buttons + 2 axes + Output rumble
	string padHex = "05010905A1018501A405091901291015002501750195108102B409300931150026FF00750895028102750895029102C0";
	HidParsedDescriptor gp = HidReportDescriptorParser.parse(Bytes.hexDecode(padHex));
	Console.print(gp.fieldCount == 3 && gp.totalInputBits == u64(32) && gp.totalOutputBits == u64(16));

	// Overflow-free u64 totalBits on max u32 field
	HidReportField huge = HidReportField(HidReportKind.Input, 0, 1, 0, 0, 0, 1, 4000000000, 3, 0, 0);
	Console.print(huge.totalBits == u64(12000000000));

	// Rejections: truncated, unclosed, unmatched, reserved, depth, empty, and unpaired UsageMax/UsageMin
	bool errTrunc = false; try { HidReportDescriptorParser.parse(Bytes.hexDecode("050109")); } catch (FormatError e) { errTrunc = true; }
	bool errUnclosed = false; try { HidReportDescriptorParser.parse(Bytes.hexDecode("05010902A101")); } catch (FormatError e) { errUnclosed = true; }
	bool errUnmatched = false; try { HidReportDescriptorParser.parse(Bytes.hexDecode("C0")); } catch (FormatError e) { errUnmatched = true; }
	bool errReserved = false; try { HidReportDescriptorParser.parse(Bytes.hexDecode("0C")); } catch (FormatError e) { errReserved = true; }
	bool errDepth = false; try { HidReportDescriptorParser.parse(Bytes.hexDecode("A101A100A100C0C0C0"), 2); } catch (FormatError e) { errDepth = true; }
	bool errEmpty = false; try { HidReportDescriptorParser.parse(MemoryRange.allocate<u8>(0)); } catch (FormatError e) { errEmpty = true; }
	bool errUnpairedMax = false; try { HidReportDescriptorParser.parse(Bytes.hexDecode("05092903750195038102")); } catch (FormatError e) { errUnpairedMax = true; }
	bool errUnpairedMin = false; try { HidReportDescriptorParser.parse(Bytes.hexDecode("05091901750195038102")); } catch (FormatError e) { errUnpairedMin = true; }
	Console.print(errTrunc && errUnclosed && errUnmatched && errReserved && errDepth && errEmpty && errUnpairedMax && errUnpairedMin);

	// HidDevice @closes lifecycle over VirtualHidTransport (test injection & capture live on VirtualHidTransport only)
	HidDeviceInfo info = HidDeviceInfo("/dev/hidraw0", 0x054C, 0x0CE6, 0x01, 0x05, "Sony", "DualSense");
	Console.print(info.usagePageKind == HidUsagePage.GenericDesktop && info.vendorId == 0x054C);
	VirtualHidTransport tr = VirtualHidTransport(mouseDesc);
	HidDevice dev = HidDevice.open(info, tr);
	try {
		Console.print(!dev.isClosed);
		tr.injectInputReport(Bytes.hexDecode("0105FB"));
		tr.injectInputReport(Bytes.hexDecode("0206FC"));
		MemoryRange<u8>? r1 = dev.readReport();
		MemoryRange<u8>? r2 = dev.readReport();
		Console.print(r1 != null && r1[0] == 1 && r2 != null && r2[0] == 2 && dev.readReport() == null);
		Console.print(dev.writeReport(Bytes.hexDecode("02FF")) == 2 && dev.writtenReportCount == 1 && tr.sentReportCount == 1 && Bytes.hexEncode(tr.sentReportAt(0), true) == "02FF");
		dev.sendFeatureReport(5, Bytes.hexDecode("CAFE"));
		MemoryRange<u8>? feat1 = dev.getFeatureReport(5);
		if (feat1 != null) {
			feat1[0] = 0x00;
		}
		MemoryRange<u8>? feat2 = dev.getFeatureReport(5);
		Console.print(feat2 != null && Bytes.hexEncode(feat2, true) == "CAFE");
		MemoryRange<u8> frame = HidDevice.encodeReportFrame(1, HidReportKind.Input, Bytes.hexDecode("AABBCC"));
		HidReportHeader hdr = HidReportHeader.decode(frame, 0);
		Console.print(hdr.reportId == 1 && hdr.reportType == 1 && hdr.payloadLength == 3 && frame.length == 7);
	} finally {
		dev.close();
	}

	// Closed VirtualHidTransport rejects every transport operation with StateError
	bool hidClosedOk = true;
	try { tr.readDescriptor(); hidClosedOk = false; } catch (StateError e) {}
	try { tr.readReport(); hidClosedOk = false; } catch (StateError e) {}
	try { tr.writeReport(Bytes.hexDecode("01")); hidClosedOk = false; } catch (StateError e) {}
	try { tr.sendFeatureReport(1, Bytes.hexDecode("01")); hidClosedOk = false; } catch (StateError e) {}
	try { tr.getFeatureReport(1); hidClosedOk = false; } catch (StateError e) {}
	try { tr.injectInputReport(Bytes.hexDecode("01")); hidClosedOk = false; } catch (StateError e) {}

	// Throwing path still closes cleanly via try/finally
	bool caughtEmptyWrite = false;
	HidDevice dev2 = HidDevice.open(info, VirtualHidTransport(mouseDesc));
	try {
		try {
			dev2.writeReport(MemoryRange.allocate<u8>(0));
		} finally {
			dev2.close();
		}
	} catch (InvalidArgumentError e) {
		caughtEmptyWrite = true;
	}
	Console.print(hidClosedOk && caughtEmptyWrite);
}
""")
        self.assertEqual(lines, ["true"] * 14)

    def test_usb_descriptors_and_ble_adv_tlv_over_transports(self):
        lines = _run_prog("""import Library.Core.Bytes.Bytes;
import Library.Hardware.Bluetooth;
import Library.Hardware.BluetoothTables;
import Library.Hardware.PacketHeaders;
import Library.Hardware.Usb;
import Library.Hardware.UsbTables;

void main() {
	// USB Device Descriptor + full config tree parsed via UsbDescriptorHeader
	UsbDeviceDescriptor rawDev = UsbDeviceDescriptor(18, 1, 0x0200, 0x00, 0, 0, 64, 0x054C, 0x0CE6, 0x0100, 1, 2, 3, 1);
	MemoryRange<u8> devBytes = rawDev.encode();
	UsbDeviceInfo devInfo = UsbDeviceInfo.fromDescriptor(UsbDescriptorParser.parseDeviceDescriptor(devBytes), 1, 4, UsbSpeed.High, "Sony", "DualSense");
	Console.print(devBytes.length == 18 && devInfo.vendorId == 0x054C && devInfo.speed == UsbSpeed.High);

	ByteBuffer cfgBuf = ByteBuffer(41);
	cfgBuf.writeBytes(UsbConfigDescriptor(9, 2, 41, 1, 1, 0, 0xA0, 250).encode());
	cfgBuf.writeBytes(UsbInterfaceDescriptor(9, 4, 0, 0, 2, 0x03, 0, 0, 0).encode());
	cfgBuf.writeBytes(Bytes.hexDecode("092111010001223200"));
	cfgBuf.writeBytes(UsbEndpointDescriptor(7, 5, 0x81, 0x03, 64, 4).encode());
	cfgBuf.writeBytes(UsbEndpointDescriptor(7, 5, 0x02, 0x02, 512, 0).encode());
	UsbConfigurationInfo tree = UsbDescriptorParser.parseConfigurationTree(cfgBuf.toMemoryRange());
	Console.print(tree.maxPowerMa == 500 && tree.supportsRemoteWakeup && !tree.isSelfPowered && tree.interfaceCount == 1);
	UsbInterfaceInfo iface0 = tree.interfaceAt(0);
	Console.print(iface0.classKind == UsbClassCode.Hid && iface0.endpointCount == 2);
	Console.print(iface0.endpointAt(0).direction == UsbDirection.In && iface0.endpointAt(0).transferType == UsbTransferType.Interrupt);
	Console.print(iface0.endpointAt(1).direction == UsbDirection.Out && iface0.endpointAt(1).transferType == UsbTransferType.Bulk && iface0.endpointAt(1).maxPacketSize == 512);

	// UsbDevice over VirtualUsbTransport: configurationCount/copyConfigurations, null on empty IN, babble error
	Vector<UsbConfigurationInfo> cfgs = [tree];
	VirtualUsbTransport usbTr = VirtualUsbTransport();
	UsbDevice udev = UsbDevice.open(devInfo, cfgs, usbTr);
	try {
		Console.print(!udev.isClosed && udev.configuration == 1 && udev.configurationCount == 1 && udev.copyConfigurations().length == 1);
		bool badCfg = false;
		try { udev.setConfiguration(99); } catch (InvalidArgumentError e) { badCfg = true; }
		udev.setConfiguration(0);
		udev.setConfiguration(1);
		Console.print(badCfg && udev.configuration == 1 && udev.bulkTransferIn(0x81, 16) == null);

		udev.claimInterface(0);
		bool badEnqueueOut = false;
		try { usbTr.enqueueBulkIn(0x02, Bytes.fromString("BAD")); } catch (InvalidArgumentError e) { badEnqueueOut = true; }
		usbTr.enqueueBulkIn(0x81, Bytes.fromString("TOOLONG"));
		bool babbleCaught = false;
		try { udev.bulkTransferIn(0x81, 4); } catch (StateError e) { babbleCaught = true; }
		MemoryRange<u8>? fullPkt = udev.bulkTransferIn(0x81, 16);
		Console.print(badEnqueueOut && babbleCaught && fullPkt != null && Bytes.toString(fullPkt) == "TOOLONG" && udev.bulkTransferOut(0x02, Bytes.fromString("OK")) == 2 && udev.writtenTransferCount == 1 && usbTr.sentOutCount == 1);
	} finally {
		udev.close();
	}
	bool usbClosedOk = true;
	try { usbTr.setConfiguration(1); usbClosedOk = false; } catch (StateError e) {}
	try { usbTr.claimInterface(0); usbClosedOk = false; } catch (StateError e) {}
	try { usbTr.releaseInterface(0); usbClosedOk = false; } catch (StateError e) {}
	try { usbTr.bulkTransferIn(0x81, 16); usbClosedOk = false; } catch (StateError e) {}
	try { usbTr.bulkTransferOut(0x02, Bytes.fromString("NO")); usbClosedOk = false; } catch (StateError e) {}
	try { usbTr.enqueueBulkIn(0x81, Bytes.fromString("NO")); usbClosedOk = false; } catch (StateError e) {}

	// BLE Address & UUID encapsulation, InvalidArgumentError on wrong byte length, operator== + IHashable
	bool badAddrLen = false;
	try { BleAddress.fromBytes(Bytes.hexDecode("AABB")); } catch (InvalidArgumentError e) { badAddrLen = true; }
	BleAddress mac1 = BleAddress.parse("aa:bb:cc:dd:ee:ff", BleAddressType.Random);
	BleAddress mac2 = BleAddress.parse("AA:BB:CC:DD:EE:FF", BleAddressType.Random);
	BleAddress mac3 = BleAddress.parse("11:22:33:44:55:66", BleAddressType.Random);
	Map<BleAddress, i64> addrMap = Map<BleAddress, i64>();
	addrMap[mac1] = 10;
	addrMap[mac3] = 20;
	Console.print(badAddrLen && f"{mac1}" == "AA:BB:CC:DD:EE:FF" && mac1 == mac2 && mac1 != mac3 && mac1.byteAt(0) == 0xAA && (addrMap[mac2] || 0) == 10 && (addrMap[mac3] || 0) == 20);
	BleUuid hidUuid = BleUuid.parse("1812");
	BleUuid hidUuid2 = BleUuid.fromService(BleGattService.HidService);
	BleUuid midiUuid = BleUuid.fromService(BleGattService.MidiOverBle);
	HidReportHeader tryHdr = HidReportHeader(1, 2, 16);
	HidReportHeader? tryDec = HidReportHeader.tryDecode(tryHdr.encode(), 0);
	Console.print(hidUuid == hidUuid2 && hidUuid.hashCode() == hidUuid2.hashCode() && hidUuid.shortId == 0x1812 && hidUuid.knownServiceName == "Human Interface Device" && midiUuid.shortId == 0 && midiUuid.knownServiceName == "MIDI over BLE" && tryDec != null && tryDec == tryHdr);

	// BLE AD TLV decode, full PDU decode, and negative length rejection
	Vector<BleAdStructure> ads = [
		BleAdStructure(u8(BleAdType.Flags), Bytes.hexDecode("06")),
		BleAdStructure(u8(BleAdType.CompleteUuids16), Bytes.hexDecode("12180F18")),
		BleAdStructure(u8(BleAdType.CompleteLocalName), Bytes.fromString("BtrPad")),
		BleAdStructure(u8(BleAdType.TxPowerLevel), Bytes.hexDecode("FC")),
		BleAdStructure(u8(BleAdType.ManufacturerData), Bytes.hexDecode("4C00BEEF"))
	];
	MemoryRange<u8> adBytes = BleAdvPacket.encodeAdStructures(ads);
	BleAdvPacket adv = BleAdvPacket.parseAdPayload(adBytes);
	Console.print(adv.flags == 0x06 && adv.localName == "BtrPad" && adv.hasTxPower && adv.txPowerLevel == -4);
	Console.print(adv.serviceUuidCount == 2 && adv.manufacturerId == 0x004C && Bytes.hexEncode(adv.copyManufacturerData(), true) == "BEEF");

	bool bleNegLen = false; try { BleAdvPacket.parseAdPayload(adBytes, 0, -5); } catch (FormatError e) { bleNegLen = true; }
	bool bleTruncTlv = false; try { BleAdvPacket.parseAdPayload(Bytes.hexDecode("05094142")); } catch (FormatError e) { bleTruncTlv = true; }
	bool bleOddUuid = false; try { BleAdvPacket.parseAdPayload(Bytes.hexDecode("04031218FF")); } catch (FormatError e) { bleOddUuid = true; }
	bool bleTruncPdu = false; try { BleAdvPacket.parsePdu(Bytes.hexDecode("0008AABB")); } catch (FormatError e) { bleTruncPdu = true; }
	Console.print(bleNegLen && bleTruncTlv && bleOddUuid && bleTruncPdu);

	ByteBuffer pduBuf = ByteBuffer(2 + 6 + adBytes.length);
	pduBuf.writeBytes(BleAdvHeader(0x40, u8(6 + adBytes.length)).encode());
	pduBuf.writeBytes(Bytes.hexDecode("FFEEDDCCBBAA"));
	pduBuf.writeBytes(adBytes);
	BleAdvPacket pduPkt = BleAdvPacket.parsePdu(pduBuf.toMemoryRange());
	BleAddress? pduAddr = pduPkt.advertiserAddress;
	Console.print(pduAddr != null && pduAddr == mac1 && pduPkt.localName == "BtrPad");

	// BleDevice @closes over VirtualBleTransport + GATT properties + throwing path cleanup
	VirtualBleTransport bleTr = VirtualBleTransport();
	BleUuid battUuid = BleUuid.fromShort16(0x2A19);
	BleCharacteristic ch = BleCharacteristic(battUuid, u8(BleCharProperty.Read) | u8(BleCharProperty.Write), 12, Bytes.hexDecode("64"));
	bool notifyRej = false;
	try { ch.notifying = true; } catch (StateError e) { notifyRej = true; }
	BleCharacteristic notifyCh = BleCharacteristic(battUuid, u8(BleCharProperty.Read) | u8(BleCharProperty.Notify), 13);
	notifyCh.notifying = true;
	bool notifyPropOk = notifyRej && !ch.notifying && notifyCh.notifying;
	bleTr.registerCharacteristic(ch);
	BleDevice bdev = BleDevice.connect(mac1, "BtrPad", bleTr, -48);
	try {
		Console.print(notifyPropOk && bdev.isConnected && !bdev.isClosed && ch.canRead && ch.canWrite && !ch.canNotify);
		bdev.writeCharacteristic(battUuid, Bytes.hexDecode("50"));
		Console.print(Bytes.hexEncode(bdev.readCharacteristic(battUuid), true) == "50");
	} finally {
		bdev.close();
	}
	bool bleClosedOk = true;
	try { bleTr.characteristic(battUuid); bleClosedOk = false; } catch (StateError e) {}
	try { bleTr.readCharacteristic(battUuid); bleClosedOk = false; } catch (StateError e) {}
	try { bleTr.writeCharacteristic(battUuid, Bytes.hexDecode("01")); bleClosedOk = false; } catch (StateError e) {}
	try { bleTr.registerCharacteristic(ch); bleClosedOk = false; } catch (StateError e) {}

	// Throwing-path cleanup on UsbDevice and BleDevice
	bool caughtUsbThrow = false;
	UsbDevice udev2 = UsbDevice.open(devInfo, cfgs, VirtualUsbTransport());
	try {
		try {
			udev2.setConfiguration(77);
		} finally {
			udev2.close();
		}
	} catch (InvalidArgumentError e) {
		caughtUsbThrow = true;
	}
	bool caughtBleThrow = false;
	BleDevice bdev2 = BleDevice.connect(mac1, "BtrPad", VirtualBleTransport(), -50);
	try {
		try {
			bdev2.readCharacteristic(BleUuid.fromShort16(0x2A99));
		} finally {
			bdev2.close();
		}
	} catch (StateError e) {
		caughtBleThrow = true;
	}
	Console.print(usbClosedOk && bleClosedOk && caughtUsbThrow && caughtBleThrow);
}
""")
        self.assertEqual(lines, ["true"] * 17)

    def test_closes_obligations_enforced_e0141_hardware_resources(self):
        leak_programs = [
            (
                "HidDevice",
                'import Library.Hardware.Hid;\nvoid main() {\n'
                '\tHidDevice d = HidDevice.open(HidDeviceInfo("/dev/hid0", 1, 2, 1, 5), VirtualHidTransport(MemoryRange.allocate<u8>(0)));\n'
                '\tConsole.print(d.isClosed);\n}\n',
            ),
            (
                "UsbDevice",
                'import Library.Hardware.Usb;\nvoid main() {\n'
                '\tUsbDeviceInfo info = UsbDeviceInfo(1, 1, 1, 2, 0x0200, 0x0100, 0, 0, 0, 64, 1);\n'
                '\tUsbDevice u = UsbDevice.open(info, Vector<UsbConfigurationInfo>(), VirtualUsbTransport());\n'
                '\tConsole.print(u.isClosed);\n}\n',
            ),
            (
                "BleDevice",
                'import Library.Hardware.Bluetooth;\nvoid main() {\n'
                '\tBleDevice b = BleDevice.connect(BleAddress.parse("AA:BB:CC:DD:EE:FF"), "Pad", VirtualBleTransport());\n'
                '\tConsole.print(b.isClosed);\n}\n',
            ),
        ]
        for label, src in leak_programs:
            with self.subTest(resource=label):
                diags = _build_diags(src)
                self.assertTrue(any("E0141" in d for d in diags), f"{label}: {diags}")

        double_close_programs = [
            (
                "HidDevice",
                'import Library.Hardware.Hid;\nvoid main() {\n'
                '\tHidDevice d = HidDevice.open(HidDeviceInfo("/dev/hid0", 1, 2, 1, 5), VirtualHidTransport(MemoryRange.allocate<u8>(0)));\n'
                '\td.close();\n\td.close();\n}\n',
            ),
            (
                "UsbDevice",
                'import Library.Hardware.Usb;\nvoid main() {\n'
                '\tUsbDeviceInfo info = UsbDeviceInfo(1, 1, 1, 2, 0x0200, 0x0100, 0, 0, 0, 64, 1);\n'
                '\tUsbDevice u = UsbDevice.open(info, Vector<UsbConfigurationInfo>(), VirtualUsbTransport());\n'
                '\tu.close();\n\tu.close();\n}\n',
            ),
            (
                "BleDevice",
                'import Library.Hardware.Bluetooth;\nvoid main() {\n'
                '\tBleDevice b = BleDevice.connect(BleAddress.parse("AA:BB:CC:DD:EE:FF"), "Pad", VirtualBleTransport());\n'
                '\tb.close();\n\tb.close();\n}\n',
            ),
        ]
        for label, src in double_close_programs:
            with self.subTest(double_close=label):
                diags = _build_diags(src)
                self.assertTrue(any("E0141" in d for d in diags), f"{label} double-close: {diags}")


if __name__ == "__main__":
    unittest.main()
