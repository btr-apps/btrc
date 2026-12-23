"""End-to-end build, E0146 parity, E0141 @closes, security, and live execution tests
for `Library.Hardware` and `Library.System/{FUSE, CloudFiles, Daemon}` (Step 17 Branch D).

From the repository root:
    nix develop -c python3 -B -m unittest tests/test_stdlib_hw_sys.py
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


def _run_prog(code: str, deps: tuple[str, ...] = ("Library.Core", "Library.System", "Library.Hardware")) -> list[str]:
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


def _build_diags(code: str, deps: tuple[str, ...] = ("Library.Core", "Library.System", "Library.Hardware")) -> list[str]:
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

    def test_gamepad_tables_state_deadzone_rumble_and_manager(self):
        lines = _run_prog("""import Library.Hardware.Gamepad;
import Library.Hardware.GamepadTables;
import Library.Hardware.HidTables;

void main() {
	// 6-backend enum-typed table parity & Optional i32? returns
	Console.print(gamepadButtonCount() == 15 && gamepadAxisCount() == 6 && gamepadBackendCount() == 6);
	Console.print(gamepadButtonCodeForBackend(GamepadBackend.Evdev, GamepadButton.A) == 0x130);
	Console.print(gamepadButtonCodeForBackend(GamepadBackend.AppleGC, GamepadButton.A) == null);
	Console.print(gamepadButtonCodeForBackend(GamepadBackend.XInput, GamepadButton.Start) == 0x0010);
	Console.print(gamepadButtonCodeForBackend(GamepadBackend.RawInput, GamepadButton.L1) == 5);
	Console.print(gamepadButtonCodeForBackend(GamepadBackend.Android, GamepadButton.DpadUp) == 19);
	Console.print(gamepadButtonCodeForBackend(GamepadBackend.WebGamepad, GamepadButton.Guide) == 16);
	Console.print(gamepadButtonKeyForAppleGC(GamepadButton.Y) == "buttonY");
	Console.print(gamepadButtonFromBackendCode(GamepadBackend.Evdev, 0x223) == GamepadButton.DpadRight);
	Console.print(gamepadButtonFromAppleGCKey("leftShoulder") == GamepadButton.L1);
	Console.print(gamepadAxisCodeForBackend(GamepadBackend.Evdev, GamepadAxis.RightTrigger) == 0x05);
	Console.print(gamepadAxisCodeForBackend(GamepadBackend.AppleGC, GamepadAxis.LeftX) == null);
	Console.print(gamepadAxisFromBackendCode(GamepadBackend.Android, 17) == GamepadAxis.LeftTrigger);
	Console.print(gamepadAxisIsTrigger(GamepadAxis.LeftTrigger) && !gamepadAxisIsTrigger(GamepadAxis.LeftX));

	// HidTables catalog
	Console.print(usbClassFromCode(0x03) == UsbClassCode.Hid && usbClassFromCode(0x0E) == UsbClassCode.Video);
	Console.print(hidUsagePageFromCode(0x01) == HidUsagePage.GenericDesktop && hidUsagePageFromCode(0x07) == HidUsagePage.Keyboard);
	Console.print(bleGattServiceFromUuid16(0x1812) == BleGattService.HidService);
	Console.print(bleGattUuid128(BleGattService.MidiOverBle) == "03b80e5a-ede8-4b33-a751-6ce34ec4c700");
	Console.print(identifyController(0x054C, 0x0CE6) == KnownControllerKind.DualSense && controllerLayoutFamily(KnownControllerKind.XboxSeries) == "xbox");

	// GamepadState bitmask, operator[] indexing, and NaN sanitization (Major #13)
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
	Console.print(st[GamepadAxis.LeftX] == f32(1.0) && st[GamepadAxis.LeftY] == f32(0.0) && st[GamepadAxis.LeftTrigger] == f32(0.0));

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

	// GamepadManager enum backend + AppleGC axis injection
	GamepadManager mgr = GamepadManager();
	i32 p1 = mgr.connectVirtual("DualSense Virtual", 0x054C, 0x0CE6, GamepadBackend.Evdev);
	i32 p2 = mgr.connectVirtual("Apple Controller", 0x045E, 0x0B12, GamepadBackend.AppleGC);
	GamepadDevice? d1 = mgr.device(p1);
	Console.print(mgr.count == 2 && d1 != null && d1.knownKind == KnownControllerKind.DualSense);
	Console.print(mgr.injectBackendButton(p1, 0x130, true) && mgr.injectBackendAxis(p1, 0x00, f32(0.6)));
	Console.print(mgr.injectAppleGCButton(p2, "buttonX", true) && mgr.injectAppleGCAxis(p2, "leftTrigger", f32(0.75)));
	GamepadState? s1 = mgr.state(p1, f32(0.2), DeadzoneMode.Radial);
	GamepadState? s2 = mgr.state(p2);
	Console.print(s1 != null && s1.isPressed(GamepadButton.A) && Math.absFloat(f64(s1.leftX) - 0.5) < 1e-5);
	Console.print(s2 != null && s2.isPressed(GamepadButton.X) && Math.absFloat(f64(s2[GamepadAxis.LeftTrigger]) - 0.75) < 1e-5 && mgr.disconnect(p2) && mgr.count == 1);
}
""")
        self.assertEqual(lines, ["true"] * 31)

    def test_hid_report_descriptor_parser_and_device(self):
        lines = _run_prog("""import Library.Core.Bytes.Bytes;
import Library.Hardware.Hid;
import Library.Hardware.HidTables;
import Library.Hardware.PacketHeaders;

void main() {
	// Real USB HID 1.11 mouse report descriptor (50B)
	string mouseHex = "05010902A1010901A100050919012903150025019503750181029501750581010501093009311581257F750895028106C0C0";
	MemoryRange<u8> mouseDesc = Bytes.hexDecode(mouseHex);
	HidParsedDescriptor mp = HidReportDescriptorParser.parse(mouseDesc);
	Console.print(mp.fields.length == 3 && mp.maxCollectionDepth == 2 && mp.totalInputBits == u64(24));
	Console.print(mp.fields[0].usagePage == 0x09 && mp.fields[0].isVariable && !mp.fields[0].isConstant);
	Console.print(mp.fields[1].isConstant && mp.fields[1].totalBits == u64(5));
	Console.print(mp.fields[2].logicalMin == -127 && mp.fields[2].logicalMax == 127 && mp.fields[2].isRelative);

	// Gamepad descriptor with Report ID, Push/Pop, 16 buttons + 2 axes + Output rumble
	string padHex = "05010905A1018501A405091901291015002501750195108102B409300931150026FF00750895028102750895029102C0";
	HidParsedDescriptor gp = HidReportDescriptorParser.parse(Bytes.hexDecode(padHex));
	Console.print(gp.fields.length == 3 && gp.totalInputBits == u64(32) && gp.totalOutputBits == u64(16));

	// Overflow-free u64 totalBits on max u32 field (Major #12)
	HidReportField huge = HidReportField(HidReportKind.Input, 0, 1, 0, 0, 0, 1, 4000000000, 3, 0, 0);
	Console.print(huge.totalBits == u64(12000000000));

	// Rejections: truncated, unclosed, unmatched, reserved, depth, empty, and unpaired UsageMax/UsageMin (Major #12)
	bool errTrunc = false;
	try { HidReportDescriptorParser.parse(Bytes.hexDecode("050109")); } catch (FormatError e) { errTrunc = true; }
	bool errUnclosed = false;
	try { HidReportDescriptorParser.parse(Bytes.hexDecode("05010902A101")); } catch (FormatError e) { errUnclosed = true; }
	bool errUnmatched = false;
	try { HidReportDescriptorParser.parse(Bytes.hexDecode("C0")); } catch (FormatError e) { errUnmatched = true; }
	bool errReserved = false;
	try { HidReportDescriptorParser.parse(Bytes.hexDecode("0C")); } catch (FormatError e) { errReserved = true; }
	bool errDepth = false;
	try { HidReportDescriptorParser.parse(Bytes.hexDecode("A101A100A100C0C0C0"), 2); } catch (FormatError e) { errDepth = true; }
	bool errEmpty = false;
	try { HidReportDescriptorParser.parse(MemoryRange.allocate<u8>(0)); } catch (FormatError e) { errEmpty = true; }
	bool errUnpairedMax = false;
	try { HidReportDescriptorParser.parse(Bytes.hexDecode("05092903750195038102")); } catch (FormatError e) { errUnpairedMax = true; }
	bool errUnpairedMin = false;
	try { HidReportDescriptorParser.parse(Bytes.hexDecode("05091901750195038102")); } catch (FormatError e) { errUnpairedMin = true; }
	Console.print(errTrunc && errUnclosed && errUnmatched && errReserved && errDepth && errEmpty && errUnpairedMax && errUnpairedMin);

	// HidDevice @closes lifecycle, Deque FIFO, defensive feature copy (Major #12), and throwing-path cleanup
	HidDeviceInfo info = HidDeviceInfo("/dev/hidraw0", 0x054C, 0x0CE6, 0x01, 0x05, "Sony", "DualSense");
	Console.print(info.usagePageKind == HidUsagePage.GenericDesktop && info.knownController == KnownControllerKind.DualSense);
	HidDevice dev = HidDevice.openVirtual(info, mouseDesc);
	try {
		Console.print(!dev.isClosed);
		dev.injectInputReport(Bytes.hexDecode("0105FB"));
		dev.injectInputReport(Bytes.hexDecode("0206FC"));
		MemoryRange<u8>? r1 = dev.readReport();
		MemoryRange<u8>? r2 = dev.readReport();
		Console.print(r1 != null && r1[0] == 1 && r2 != null && r2[0] == 2 && dev.readReport() == null);
		Console.print(dev.writeReport(Bytes.hexDecode("02FF")) == 2 && dev.writtenReportCount == 1);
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

	// Throwing path still closes cleanly via try/finally
	bool caughtEmptyWrite = false;
	HidDevice dev2 = HidDevice.openVirtual(info, mouseDesc);
	try {
		try {
			dev2.writeReport(MemoryRange.allocate<u8>(0));
		} finally {
			dev2.close();
		}
	} catch (InvalidArgumentError e) {
		caughtEmptyWrite = true;
	}
	Console.print(caughtEmptyWrite);
}
""")
        self.assertEqual(lines, ["true"] * 14)

    def test_usb_descriptors_and_ble_adv_tlv(self):
        lines = _run_prog("""import Library.Core.Bytes.Bytes;
import Library.Hardware.Bluetooth;
import Library.Hardware.HidTables;
import Library.Hardware.PacketHeaders;
import Library.Hardware.Usb;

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
	Console.print(tree.maxPowerMa == 500 && tree.supportsRemoteWakeup && !tree.isSelfPowered && tree.interfaces.length == 1);
	UsbInterfaceInfo iface0 = tree.interfaces[0];
	Console.print(iface0.classKind == UsbClassCode.Hid && iface0.endpoints.length == 2);
	Console.print(iface0.endpoints[0].direction == UsbDirection.In && iface0.endpoints[0].transferType == UsbTransferType.Interrupt);
	Console.print(iface0.endpoints[1].direction == UsbDirection.Out && iface0.endpoints[1].transferType == UsbTransferType.Bulk && iface0.endpoints[1].maxPacketSize == 512);

	// UsbDevice configurations validation & babble error (Major #14)
	Vector<UsbConfigurationInfo> cfgs = Vector<UsbConfigurationInfo>();
	cfgs.push(tree);
	UsbDevice udev = UsbDevice.openVirtual(devInfo, cfgs);
	try {
		Console.print(!udev.isClosed && udev.configuration == 1 && udev.configurations.length == 1);
		bool badCfg = false;
		try { udev.setConfiguration(99); } catch (InvalidArgumentError e) { badCfg = true; }
		udev.setConfiguration(0);
		udev.setConfiguration(1);
		Console.print(badCfg && udev.configuration == 1);

		udev.claimInterface(0);
		bool badEnqueueOut = false;
		try { udev.enqueueBulkIn(0x02, Bytes.fromString("BAD")); } catch (InvalidArgumentError e) { badEnqueueOut = true; }
		udev.enqueueBulkIn(0x81, Bytes.fromString("TOOLONG"));
		bool babbleCaught = false;
		try { udev.bulkTransferIn(0x81, 4); } catch (StateError e) { babbleCaught = true; }
		MemoryRange<u8> fullPkt = udev.bulkTransferIn(0x81, 16);
		Console.print(badEnqueueOut && babbleCaught && Bytes.toString(fullPkt) == "TOOLONG" && udev.bulkTransferOut(0x02, Bytes.fromString("OK")) == 2);
	} finally {
		udev.close();
	}

	// BLE Address & UUID IFormattable + operator== + IHashable
	BleAddress mac1 = BleAddress.parse("aa:bb:cc:dd:ee:ff", BleAddressType.Random);
	BleAddress mac2 = BleAddress.parse("AA:BB:CC:DD:EE:FF", BleAddressType.Random);
	Console.print(f"{mac1}" == "AA:BB:CC:DD:EE:FF" && mac1 == mac2);
	BleUuid hidUuid = BleUuid.parse("1812");
	BleUuid hidUuid2 = BleUuid.fromService(BleGattService.HidService);
	Console.print(hidUuid == hidUuid2 && hidUuid.hashCode() == hidUuid2.hashCode() && hidUuid.knownServiceName == "Human Interface Device");

	// BLE AD TLV decode, full PDU decode, and negative length rejection (Blocker #7)
	Vector<BleAdStructure> ads = Vector<BleAdStructure>();
	ads.push(BleAdStructure(u8(BleAdType.Flags), Bytes.hexDecode("06")));
	ads.push(BleAdStructure(u8(BleAdType.CompleteUuids16), Bytes.hexDecode("12180F18")));
	ads.push(BleAdStructure(u8(BleAdType.CompleteLocalName), Bytes.fromString("BtrPad")));
	ads.push(BleAdStructure(u8(BleAdType.TxPowerLevel), Bytes.hexDecode("FC")));
	ads.push(BleAdStructure(u8(BleAdType.ManufacturerData), Bytes.hexDecode("4C00BEEF")));
	MemoryRange<u8> adBytes = BleAdvPacket.encodeAdStructures(ads);
	BleAdvPacket adv = BleAdvPacket.parseAdPayload(adBytes);
	Console.print(adv.flags == 0x06 && adv.localName == "BtrPad" && adv.hasTxPower && adv.txPowerLevel == -4);
	Console.print(adv.serviceUuids.length == 2 && adv.manufacturerId == 0x004C && Bytes.hexEncode(adv.manufacturerData, true) == "BEEF");

	bool bleNegLen = false;
	try { BleAdvPacket.parseAdPayload(adBytes, 0, -5); } catch (FormatError e) { bleNegLen = true; }
	bool bleTruncTlv = false;
	try { BleAdvPacket.parseAdPayload(Bytes.hexDecode("05094142")); } catch (FormatError e) { bleTruncTlv = true; }
	bool bleOddUuid = false;
	try { BleAdvPacket.parseAdPayload(Bytes.hexDecode("04031218FF")); } catch (FormatError e) { bleOddUuid = true; }
	bool bleTruncPdu = false;
	try { BleAdvPacket.parsePdu(Bytes.hexDecode("0008AABB")); } catch (FormatError e) { bleTruncPdu = true; }
	Console.print(bleNegLen && bleTruncTlv && bleOddUuid && bleTruncPdu);

	ByteBuffer pduBuf = ByteBuffer(2 + 6 + adBytes.length);
	pduBuf.writeBytes(BleAdvHeader(0x40, u8(6 + adBytes.length)).encode());
	pduBuf.writeBytes(Bytes.hexDecode("FFEEDDCCBBAA"));
	pduBuf.writeBytes(adBytes);
	BleAdvPacket pduPkt = BleAdvPacket.parsePdu(pduBuf.toMemoryRange());
	BleAddress? pduAddr = pduPkt.advertiserAddress;
	Console.print(pduAddr != null && pduAddr == mac1 && pduPkt.localName == "BtrPad");

	// BleDevice @closes + GATT properties + throwing path cleanup
	BleDevice bdev = BleDevice.connectVirtual(mac1, "BtrPad", -48);
	try {
		BleUuid battUuid = BleUuid.fromShort16(0x2A19);
		BleCharacteristic ch = BleCharacteristic(battUuid, u8(BleCharProperty.Read) | u8(BleCharProperty.Write), 12, Bytes.hexDecode("64"));
		Console.print(bdev.isConnected && !bdev.isClosed && ch.canRead && ch.canWrite && !ch.canNotify);
		bdev.registerCharacteristic(ch);
		bdev.writeCharacteristic(battUuid, Bytes.hexDecode("50"));
		Console.print(Bytes.hexEncode(bdev.readCharacteristic(battUuid), true) == "50");
	} finally {
		bdev.close();
	}

	// Throwing-path cleanup on UsbDevice and BleDevice
	bool caughtUsbThrow = false;
	UsbDevice udev2 = UsbDevice.openVirtual(devInfo, cfgs);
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
	BleDevice bdev2 = BleDevice.connectVirtual(mac1, "BtrPad", -50);
	try {
		try {
			bdev2.readCharacteristic(BleUuid.fromShort16(0x2A99));
		} finally {
			bdev2.close();
		}
	} catch (StateError e) {
		caughtBleThrow = true;
	}
	Console.print(caughtUsbThrow && caughtBleThrow);
}
""")
        self.assertEqual(lines, ["true"] * 17)


class TestLibrarySystemAdvanced(unittest.TestCase):
    def test_fuse_fs_op_tables_complete_negative_e0146(self):
        schema_text = (ROOT / "stdlib/System/tables/fs_ops.btrd").read_text()
        emit_text = (ROOT / "stdlib/System/tables/fs_ops_emit.btrd").read_text()
        main_src = "import NegTable.FsOpTables;\nvoid main() { Console.print(fsOpCount()); }\n"

        missing = schema_text.replace('@row("macos_fskit", selector = "volumeStatistics", protocol = "FSVolumeOperations") row StatFs;\n', "")
        diags = _build_temp_table_pkg(missing, emit_text, "NegTable.FsOpTables", main_src)
        self.assertTrue(any("E0146" in d and "missing row" in d for d in diags), diags)

        extra = schema_text + '@row("windows_projfs", callback = "Extra", supported = "true") row BogusOp;\n'
        diags2 = _build_temp_table_pkg(extra, emit_text, "NegTable.FsOpTables", main_src)
        self.assertTrue(any("E0146" in d and "extra row" in d for d in diags2), diags2)

    def test_fuse_v7_wire_protocol_and_memory_fs(self):
        lines = _run_prog("""import Library.Core.Bytes.Ascii;
import Library.Core.Bytes.Bytes;
import Library.System.FUSE.FsOpTables;
import Library.System.FUSE.Fuse;
import Library.System.FUSE.FusePackets;

MemoryRange<u8> makeReq(u32 opcode, u64 unique, u64 nodeid, MemoryRange<u8>? payload = null) {
	i64 pLen = payload != null ? payload.length : 0;
	i64 total = FuseInHeader.byteSize() + pLen;
	ByteBuffer buf = ByteBuffer(total);
	buf.writeBytes(FuseInHeader(u32(total), opcode, unique, nodeid, 1000, 1000, 42, 0).encode());
	if (payload != null && pLen > 0) {
		buf.writeBytes(payload);
	}
	return buf.toMemoryRange();
}

MemoryRange<u8> cstr(string s) {
	ByteBuffer b = ByteBuffer(s.length + 1);
	b.writeString(s);
	b.pushU8(0);
	return b.toMemoryRange();
}

void main() {
	// Tables & ABI sizes + overflow-free FuseAttr.toWire() (Major #8)
	Console.print(fsOpCount() == 19 && fsOpLinuxFuseOpcode(FsOpKind.Create) == 35 && fsOpFromLinuxFuseOpcode(28) == FsOpKind.ReadDir);
	Console.print(FuseInHeader.byteSize() == 40 && FuseOutHeader.byteSize() == 16 && FuseInitOut.byteSize() == 64 && FuseDirentHeader.byteSize() == 24);
	FuseAttr maxAttr = FuseAttr(2, U64_MAX, u32(FuseFileMode.RegularFile) | 0o644);
	Console.print(maxAttr.isFile && !maxAttr.isDir && maxAttr.toWire().blocks == ((U64_MAX - u64(1)) / u64(512)) + u64(1));

	MemoryFuseFS fs = MemoryFuseFS();
	FuseDispatcher disp = FuseDispatcher(fs);

	// Reject incompatible FUSE major != 7 (Major #9), then accept major == 7
	MemoryRange<u8> badInit = disp.dispatch(makeReq(u32(FuseLifecycleOpcode.Init), 1, 0, FuseInitIn(6, 0, 65536, 0).encode()));
	Console.print(FuseOutHeader.decode(badInit, 0).error == -i32(FuseErrno.EInval) && !disp.initialized);

	MemoryRange<u8> initReply = disp.dispatch(makeReq(u32(FuseLifecycleOpcode.Init), 2, 0, FuseInitIn(7, 38, 65536, 0).encode()));
	FuseInitOut initOut = FuseInitOut.decode(initReply, 16);
	Console.print(disp.initialized && FuseOutHeader.decode(initReply, 0).error == 0 && initOut.major == 7 && initOut.minor == 31);

	// Reject "." and ".." in extractCString (Major #9)
	MemoryRange<u8> dotLookup = disp.dispatch(makeReq(fsOpLinuxFuseOpcode(FsOpKind.Lookup), 3, 1, cstr(".")));
	MemoryRange<u8> dotdotLookup = disp.dispatch(makeReq(fsOpLinuxFuseOpcode(FsOpKind.Lookup), 4, 1, cstr("..")));
	Console.print(FuseOutHeader.decode(dotLookup, 0).error == -i32(FuseErrno.EInval) && FuseOutHeader.decode(dotdotLookup, 0).error == -i32(FuseErrno.EInval));

	// Create, Write, Read (via copyRange), Lookup, ReadDir
	ByteBuffer crPay = ByteBuffer();
	crPay.writeBytes(FuseCreateIn(0, 0o644, 0, 0).encode());
	crPay.writeBytes(cstr("hello.txt"));
	MemoryRange<u8> crReply = disp.dispatch(makeReq(fsOpLinuxFuseOpcode(FsOpKind.Create), 5, 1, crPay.toMemoryRange()));
	FuseEntryOutHeader crEnt = FuseEntryOutHeader.decode(crReply, 16);
	FuseOpenOut crOpen = FuseOpenOut.decode(crReply, 16 + FuseEntryOutHeader.byteSize() + FuseAttrWire.byteSize());
	MemoryRange<u8> body = Bytes.fromString("hello fuse!");
	ByteBuffer wPay = ByteBuffer(40 + body.length);
	wPay.writeBytes(FuseWriteIn(crOpen.fh, 0, u32(body.length), 0, 0, 0, 0).encode());
	wPay.writeBytes(body);
	MemoryRange<u8> wReply = disp.dispatch(makeReq(fsOpLinuxFuseOpcode(FsOpKind.Write), 6, crEnt.nodeid, wPay.toMemoryRange()));
	MemoryRange<u8> rReply = disp.dispatch(makeReq(fsOpLinuxFuseOpcode(FsOpKind.Read), 7, crEnt.nodeid, FuseReadIn(crOpen.fh, 6, 32, 0, 0, 0, 0).encode()));
	FuseOutHeader rHdr = FuseOutHeader.decode(rReply, 0);
	Console.print(FuseWriteOut.decode(wReply, 16).size == 11 && Bytes.toString(rReply.slice(16, i64(rHdr.len) - 16)) == "fuse!");

	MemoryRange<u8> rdReply = disp.dispatch(makeReq(fsOpLinuxFuseOpcode(FsOpKind.ReadDir), 8, 1, FuseReadIn(1, 0, 4096, 0, 0, 0, 0).encode()));
	FuseDirentHeader dent = FuseDirentHeader.decode(rdReply, 16);
	Console.print(dent.ino == crEnt.nodeid && Bytes.toString(rdReply.slice(40, i64(dent.namelen))) == "hello.txt" && dent.entryType == u32(FuseEntryType.RegularFile));

	// Blocker #6: Reject directory cycle (move parent into child) AND cross-type rename overwrite (dir <-> file)
	ByteBuffer mkA = ByteBuffer();
	mkA.writeBytes(FuseMkdirIn(0o755, 0).encode());
	mkA.writeBytes(cstr("dirA"));
	u64 dirAIno = FuseEntryOutHeader.decode(disp.dispatch(makeReq(fsOpLinuxFuseOpcode(FsOpKind.MkDir), 9, 1, mkA.toMemoryRange())), 16).nodeid;
	ByteBuffer mkB = ByteBuffer();
	mkB.writeBytes(FuseMkdirIn(0o755, 0).encode());
	mkB.writeBytes(cstr("dirB"));
	u64 dirBIno = FuseEntryOutHeader.decode(disp.dispatch(makeReq(fsOpLinuxFuseOpcode(FsOpKind.MkDir), 10, dirAIno, mkB.toMemoryRange())), 16).nodeid;

	// Cycle: rename dirA (under 1) into dirB (descendant of dirA) -> -EINVAL
	ByteBuffer cycPay = ByteBuffer();
	cycPay.writeBytes(FuseRenameIn(dirBIno).encode());
	cycPay.writeBytes(cstr("dirA"));
	cycPay.writeBytes(cstr("loop"));
	MemoryRange<u8> cycReply = disp.dispatch(makeReq(fsOpLinuxFuseOpcode(FsOpKind.Rename), 11, 1, cycPay.toMemoryRange()));
	Console.print(FuseOutHeader.decode(cycReply, 0).error == -i32(FuseErrno.EInval));

	// Cross-type: dir over file -> -ENOTDIR, file over dir -> -EISDIR
	ByteBuffer dOverF = ByteBuffer();
	dOverF.writeBytes(FuseRenameIn(1).encode());
	dOverF.writeBytes(cstr("dirA"));
	dOverF.writeBytes(cstr("hello.txt"));
	MemoryRange<u8> dOverFReply = disp.dispatch(makeReq(fsOpLinuxFuseOpcode(FsOpKind.Rename), 12, 1, dOverF.toMemoryRange()));
	ByteBuffer fOverD = ByteBuffer();
	fOverD.writeBytes(FuseRenameIn(1).encode());
	fOverD.writeBytes(cstr("hello.txt"));
	fOverD.writeBytes(cstr("dirA"));
	MemoryRange<u8> fOverDReply = disp.dispatch(makeReq(fsOpLinuxFuseOpcode(FsOpKind.Rename), 13, 1, fOverD.toMemoryRange()));
	Console.print(FuseOutHeader.decode(dOverFReply, 0).error == -i32(FuseErrno.ENotDir) && FuseOutHeader.decode(fOverDReply, 0).error == -i32(FuseErrno.EIsDir));

	// Valid unlink + rmdir + StatFs + malformed frame rejection
	MemoryRange<u8> ulOk = disp.dispatch(makeReq(fsOpLinuxFuseOpcode(FsOpKind.Unlink), 14, 1, cstr("hello.txt")));
	MemoryRange<u8> rmdChild = disp.dispatch(makeReq(fsOpLinuxFuseOpcode(FsOpKind.RmDir), 15, dirAIno, cstr("dirB")));
	MemoryRange<u8> rmdParent = disp.dispatch(makeReq(fsOpLinuxFuseOpcode(FsOpKind.RmDir), 16, 1, cstr("dirA")));
	Console.print(FuseOutHeader.decode(ulOk, 0).error == 0 && FuseOutHeader.decode(rmdChild, 0).error == 0 && FuseOutHeader.decode(rmdParent, 0).error == 0);

	bool badTrunc = false;
	try { disp.dispatch(MemoryRange.allocate<u8>(20)); } catch (FormatError e) { badTrunc = true; }
	bool badWritePay = false;
	try { disp.dispatch(makeReq(fsOpLinuxFuseOpcode(FsOpKind.Write), 17, 1, FuseWriteIn(1, 0, 100, 0, 0, 0, 0).encode())); } catch (FormatError e) { badWritePay = true; }
	Console.print(badTrunc && badWritePay);
}
""")
        self.assertEqual(lines, ["true"] * 12)

    def test_cloud_files_sync_engine_and_state_machine(self):
        lines = _run_prog("""import Library.System.CloudFiles.CloudFiles;
import Library.System.CloudFiles.CloudTables;

void main() {
	// Blocker #5: Error -> Evicted removed from transition matrix
	Console.print(!canTransition(SyncState.Error, SyncState.Evicted));
	Console.print(!canTransition(SyncState.Modified, SyncState.Evicted));
	Console.print(canTransition(SyncState.Hydrated, SyncState.Evicted));

	CloudSyncEngine eng = CloudSyncEngine(ConflictPolicy.KeepBoth);
	// Major #10 & Round-3: invalid & non-canonical paths must fail before polluting journal
	bool badReg = false;
	try { eng.registerPlaceholder("../escape.txt", 1, 10, 100, "h"); } catch (InvalidArgumentError e) { badReg = true; }
	bool badTrail = false;
	try { CloudItem("docs/v1.2/", "h", 1, 10, 100); } catch (InvalidArgumentError e) { badTrail = true; }
	bool badDot = false;
	try { CloudItem(".", "h", 1, 10, 100); } catch (InvalidArgumentError e) { badDot = true; }
	bool badNonCanon = false;
	try { CloudItem("a//b", "h", 1, 10, 100); } catch (InvalidArgumentError e) { badNonCanon = true; }
	Console.print(badReg && badTrail && badDot && badNonCanon && eng.trackedCount == 0 && eng.journalEntries().length == 0);

	eng.registerPlaceholder("docs/report.md", 1, 128, 1000, "h1");
	eng.beginHydration("docs/report.md");

	// Blocker #3: cannot call completeUpload while Hydrating!
	bool badCrossUpload = false;
	try { eng.completeUpload("docs/report.md", 2); } catch (StateError e) { badCrossUpload = true; }
	Console.print(badCrossUpload);

	eng.completeHydration("docs/report.md", "h1", 128);
	eng.markLocalModified("docs/report.md", "h2", 140, 1010);
	eng.beginUpload("docs/report.md");

	// Blocker #3: cannot call completeHydration while Uploading!
	bool badCrossHydrate = false;
	try { eng.completeHydration("docs/report.md", "h2", 140); } catch (StateError e) { badCrossHydrate = true; }
	Console.print(badCrossHydrate);

	// Blocker #5: dirty item failing to Error can NEVER be evicted via Error -> Evicted!
	eng.failOperation("docs/report.md", "network timeout");
	bool blockedErrorEvict = false;
	try { eng.evict("docs/report.md"); } catch (StateError e) { blockedErrorEvict = true; }
	Console.print(blockedErrorEvict);

	// Recover via Error -> Uploading -> Hydrated -> Evicted
	eng.beginUpload("docs/report.md");
	eng.completeUpload("docs/report.md", 2);
	eng.evict("docs/report.md");
	CloudItem? afterEvict = eng.item("docs/report.md");
	Console.print(afterEvict != null && afterEvict.state == SyncState.Evicted && eng.committedJournalCount == 9);

	// Blocker #4: empty contentHash must NEVER be treated as equal (no silent data loss)
	Map<string, CloudItem> baseSnap = Map<string, CloudItem>();
	Map<string, CloudItem> localSnap = Map<string, CloudItem>();
	Map<string, CloudItem> remoteSnap = Map<string, CloudItem>();

	baseSnap.set("empty_hash.txt", CloudItem("empty_hash.txt", "h0", 1, 10, 100, SyncState.Hydrated));
	localSnap.set("empty_hash.txt", CloudItem("empty_hash.txt", "", 1, 10, 101, SyncState.Modified));
	remoteSnap.set("empty_hash.txt", CloudItem("empty_hash.txt", "", 2, 10, 102, SyncState.Hydrated));

	// Major #10: colliding conflict-copy path disambiguation (-2)
	baseSnap.set("note.txt", CloudItem("note.txt", "hN0", 1, 10, 100, SyncState.Hydrated));
	localSnap.set("note.txt", CloudItem("note.txt", "hN_loc", 1, 12, 105, SyncState.Modified));
	remoteSnap.set("note.txt", CloudItem("note.txt", "hN_rem", 2, 14, 106, SyncState.Hydrated));
	localSnap.set("note.conflict-local.txt", CloudItem("note.conflict-local.txt", "hExist", 1, 4, 100, SyncState.Hydrated));
	baseSnap.set("note.conflict-local.txt", CloudItem("note.conflict-local.txt", "hExist", 1, 4, 100, SyncState.Hydrated));
	remoteSnap.set("note.conflict-local.txt", CloudItem("note.conflict-local.txt", "hExist", 1, 4, 100, SyncState.Hydrated));

	// Major #10: edit-vs-delete under KeepBoth must keep surviving edit without bogus conflict copy
	baseSnap.set("edit_del.txt", CloudItem("edit_del.txt", "hED0", 1, 10, 100, SyncState.Hydrated));
	localSnap.set("edit_del.txt", CloudItem("edit_del.txt", "hED_loc", 1, 20, 108, SyncState.Modified));

	i64 journalBefore = eng.committedJournalCount;
	SyncPlan plan = eng.reconcile(baseSnap, localSnap, remoteSnap);
	Console.print(eng.committedJournalCount == journalBefore && plan.conflictCount == 3);
	Console.print(plan.actions[0].path == "edit_del.txt" && plan.actions[0].kind == SyncActionKind.ResolveConflictKeepLocal && plan.actions[0].conflictCopyPath.isEmpty);
	Console.print(plan.actions[1].path == "empty_hash.txt" && plan.actions[1].kind == SyncActionKind.ResolveConflictKeepBoth);
	Console.print(plan.actions[2].path == "note.txt" && plan.actions[2].conflictCopyPath == "note.conflict-local-2.txt");

	// Manual conflict policy transitions tracked item cleanly via canTransition
	CloudSyncEngine manEng = CloudSyncEngine(ConflictPolicy.Manual);
	manEng.registerPlaceholder("note.txt", 1, 10, 100, "hN0");
	SyncPlan manPlan = manEng.reconcile(baseSnap, localSnap, remoteSnap);
	CloudItem? cItem = manEng.item("note.txt");
	Console.print(manPlan.actions[2].kind == SyncActionKind.FlagManualConflict && cItem != null && cItem.state == SyncState.Conflict);
}
""")
        self.assertEqual(lines, ["true"] * 13)

    def test_daemon_frames_descriptors_security_and_lifecycle(self):
        lines = _run_prog("""import Library.Core.Bytes.Ascii;
import Library.Core.Bytes.CodecOps;
import Library.System.Daemon.Daemon;
import Library.System.Daemon.DaemonTables;

MemoryRange<u8> rawFrame(string jsonText) {
	MemoryRange<u8> body = jsonText.toBytes();
	MemoryRange<u8> wire = MemoryRange.allocate<u8>(4 + body.length);
	CodecOps.write_u32_be(wire, 0, u32(body.length));
	wire.copyRange(4, body, 0, body.length);
	return wire;
}

void main() {
	// DaemonFrame round-trip + U32_MAX cap + i32 code range check (Major #11)
	DaemonFrame req = DaemonFrame(DaemonMessageKind.Ping, 42, "hello \\"world\\"");
	MemoryRange<u8> wire = req.encode();
	DaemonFrame dec = DaemonFrame.decode(wire);
	Console.print(dec.kind == DaemonMessageKind.Ping && dec.requestId == 42 && dec.payload == "hello \\"world\\"");

	bool errOversize = false;
	try { DaemonFrame.decode(wire, 8); } catch (FormatError e) { errOversize = true; }
	bool errHugeCap = false;
	try { req.encode(i64(U32_MAX) + 1); } catch (InvalidArgumentError e) { errHugeCap = true; }
	bool errCodeRange = false;
	try { DaemonFrame.decode(rawFrame("{\\"kind\\":\\"error\\",\\"id\\":1,\\"code\\":9999999999}")); } catch (FormatError e) { errCodeRange = true; }
	Console.print(errOversize && errHugeCap && errCodeRange);

	// Blocker #2: XML escaping, systemd ExecStart $VAR doubling, Environment non-doubling, trailing backslash & leading '-' rejection
	DaemonConfig cfg = DaemonConfig("com.btrc.sync", "/opt/btrc/bin/worker", "Sync <Main> 100%", "/var/lib/btrc");
	cfg.arguments.push("--expr=$HOME/data");
	cfg.environment.set("TOKEN", "$RAW_DOLLAR%1");

	string plist = ServiceDescriptorGenerator.generate(ServiceBackend.Launchd, cfg);
	Console.print(plist.contains("<string>com.btrc.sync</string>") && plist.contains("<string>--expr=$HOME/data</string>"));
	string unit = ServiceDescriptorGenerator.generate(ServiceBackend.Systemd, cfg);
	Console.print(unit.contains("Description=Sync <Main> 100%%") && unit.contains("ExecStart=\\"/opt/btrc/bin/worker\\" \\"--expr=$$HOME/data\\"") && unit.contains("Environment=\\"TOKEN=$RAW_DOLLAR%%1\\""));

	bool errCtrlXml = false;
	try { ServiceDescriptorGenerator.escapeXml("bad" + string.fromByte(0x07)); } catch (InvalidArgumentError e) { errCtrlXml = true; }
	bool errTrailingSlash = false;
	try { ServiceDescriptorGenerator.escapeSystemdDirective("line\\\\"); } catch (InvalidArgumentError e) { errTrailingSlash = true; }
	bool errLeadingDashWd = false;
	try { ServiceDescriptorGenerator.generateSystemdUnit(DaemonConfig("svc", "/bin/true", "d", "-/tmp")); } catch (InvalidArgumentError e) { errLeadingDashWd = true; }
	bool errSpacedDashWd = false;
	try { ServiceDescriptorGenerator.generateSystemdUnit(DaemonConfig("svc", "/bin/true", "d", " -/tmp")); } catch (InvalidArgumentError e) { errSpacedDashWd = true; }
	bool errTildeWd = false;
	try { ServiceDescriptorGenerator.generateSystemdUnit(DaemonConfig("svc", "/bin/true", "d", "~")); } catch (InvalidArgumentError e) { errTildeWd = true; }
	bool errTildeSubWd = false;
	try { ServiceDescriptorGenerator.generateSystemdUnit(DaemonConfig("svc", "/bin/true", "d", "~/work")); } catch (InvalidArgumentError e) { errTildeSubWd = true; }
	Console.print(errCtrlXml && errTrailingSlash && errLeadingDashWd && errSpacedDashWd && errTildeWd && errTildeSubWd);

	// Blocker #1: MSVCRT backslash-run doubling + strict Windows SCM .cmd injection rejection
	string msvcrt = ServiceDescriptorGenerator.escapeWindowsArg("C:\\\\dir\\\\\\"x\\\\");
	Console.print(msvcrt == "\\"C:\\\\dir\\\\\\\\\\\\\\"x\\\\\\\\\\"");

	DaemonConfig winCfg = DaemonConfig("com.btrc.worker-1", "C:\\\\opt\\\\worker.exe", "BTRC Worker");
	winCfg.arguments.push("--mode=fast");
	string scm = ServiceDescriptorGenerator.generate(ServiceBackend.WindowsService, winCfg);
	Console.print(scm == "sc.exe create com.btrc.worker-1 binPath= \\"C:\\\\opt\\\\worker.exe --mode=fast\\" start= auto DisplayName= \\"BTRC Worker\\"");

	bool errWinLabel = false;
	try { ServiceDescriptorGenerator.generateWindowsScmCommand(DaemonConfig("bad&svc", "C:\\\\app.exe")); } catch (InvalidArgumentError e) { errWinLabel = true; }
	bool errWinMeta = false;
	DaemonConfig metaCfg = DaemonConfig("ok.svc", "C:\\\\app.exe");
	metaCfg.arguments.push("x&calc.exe");
	try { ServiceDescriptorGenerator.generateWindowsScmCommand(metaCfg); } catch (InvalidArgumentError e) { errWinMeta = true; }
	bool errWinPct = false;
	try { ServiceDescriptorGenerator.generateWindowsScmCommand(DaemonConfig("ok.svc", "C:\\\\app.exe", "100%")); } catch (InvalidArgumentError e) { errWinPct = true; }
	bool errWinQuote = false;
	DaemonConfig qCfg = DaemonConfig("ok.svc", "C:\\\\app.exe");
	qCfg.arguments.push("a\\"b");
	try { ServiceDescriptorGenerator.generateWindowsScmCommand(qCfg); } catch (InvalidArgumentError e) { errWinQuote = true; }
	bool errWinSpaceExe = false;
	try { ServiceDescriptorGenerator.generateWindowsScmCommand(DaemonConfig("ok.svc", "C:\\\\Program Files\\\\app.exe")); } catch (InvalidArgumentError e) { errWinSpaceExe = true; }
	bool errWinEmptyArg = false;
	DaemonConfig emptyArgCfg = DaemonConfig("ok.svc", "C:\\\\app.exe");
	emptyArgCfg.arguments.push("");
	try { ServiceDescriptorGenerator.generateWindowsScmCommand(emptyArgCfg); } catch (InvalidArgumentError e) { errWinEmptyArg = true; }
	Console.print(errWinLabel && errWinMeta && errWinPct && errWinQuote && errWinSpaceExe && errWinEmptyArg);

	// DaemonLifecycle computed properties + Shutdown in Failed returns Error frame (Major #11)
	DaemonLifecycle life = DaemonLifecycle(cfg);
	try {
		Console.print(life.state == DaemonState.Created && !life.isHealthy && !life.isClosed);
		life.start();
		Console.print(life.state == DaemonState.Running && life.recordHealthCheck() && life.healthChecks == 1);
		DaemonFrame pong = life.handleFrame(DaemonFrame(DaemonMessageKind.Ping, 1));
		DaemonFrame rel = life.handleFrame(DaemonFrame(DaemonMessageKind.Reload, 2));
		Console.print(pong.kind == DaemonMessageKind.Pong && rel.kind == DaemonMessageKind.Reload && life.reloads == 1 && life.requestsHandled == 2);
		life.fail("disk full");
		DaemonFrame sdFail = life.handleFrame(DaemonFrame(DaemonMessageKind.Shutdown, 3));
		Console.print(life.failureReason == "disk full" && sdFail.kind == DaemonMessageKind.Error && sdFail.errorCode == i32(DaemonErrorCode.InvalidState));
	} finally {
		life.close();
	}

	// Throwing-path cleanup on DaemonLifecycle
	bool caughtLifeThrow = false;
	DaemonLifecycle life2 = DaemonLifecycle(cfg);
	try {
		try {
			life2.reload();
		} finally {
			life2.close();
		}
	} catch (StateError e) {
		caughtLifeThrow = true;
	}
	Console.print(caughtLifeThrow);
}
""")
        self.assertEqual(lines, ["true"] * 13)

    def test_closes_obligations_enforced_e0141_all_four_resources(self):
        # Major #15: negative-compile E0141 leak tests for HidDevice, UsbDevice, BleDevice, and DaemonLifecycle
        leak_programs = [
            (
                "HidDevice",
                'import Library.Hardware.Hid;\nvoid main() {\n'
                '\tHidDevice d = HidDevice.openVirtual(HidDeviceInfo("/dev/hid0", 1, 2, 1, 5), MemoryRange.allocate<u8>(0));\n'
                '\tConsole.print(d.isClosed);\n}\n',
            ),
            (
                "UsbDevice",
                'import Library.Hardware.Usb;\nvoid main() {\n'
                '\tUsbDeviceInfo info = UsbDeviceInfo(1, 1, 1, 2, 0x0200, 0x0100, 0, 0, 0, 64, 1);\n'
                '\tUsbDevice u = UsbDevice.openVirtual(info, Vector<UsbConfigurationInfo>());\n'
                '\tConsole.print(u.isClosed);\n}\n',
            ),
            (
                "BleDevice",
                'import Library.Hardware.Bluetooth;\nvoid main() {\n'
                '\tBleDevice b = BleDevice.connectVirtual(BleAddress.parse("AA:BB:CC:DD:EE:FF"), "Pad");\n'
                '\tConsole.print(b.isClosed);\n}\n',
            ),
            (
                "DaemonLifecycle",
                'import Library.System.Daemon.Daemon;\nvoid main() {\n'
                '\tDaemonLifecycle l = DaemonLifecycle(DaemonConfig("svc", "/bin/true"));\n'
                '\tl.start();\n}\n',
            ),
        ]
        for label, src in leak_programs:
            with self.subTest(resource=label):
                diags = _build_diags(src)
                self.assertTrue(any("E0141" in d for d in diags), f"{label}: {diags}")

        # Double-close compile rejection (E0141) on all four resources
        double_close_programs = [
            (
                "HidDevice",
                'import Library.Hardware.Hid;\nvoid main() {\n'
                '\tHidDevice d = HidDevice.openVirtual(HidDeviceInfo("/dev/hid0", 1, 2, 1, 5), MemoryRange.allocate<u8>(0));\n'
                '\td.close();\n\td.close();\n}\n',
            ),
            (
                "UsbDevice",
                'import Library.Hardware.Usb;\nvoid main() {\n'
                '\tUsbDeviceInfo info = UsbDeviceInfo(1, 1, 1, 2, 0x0200, 0x0100, 0, 0, 0, 64, 1);\n'
                '\tUsbDevice u = UsbDevice.openVirtual(info, Vector<UsbConfigurationInfo>());\n'
                '\tu.close();\n\tu.close();\n}\n',
            ),
            (
                "BleDevice",
                'import Library.Hardware.Bluetooth;\nvoid main() {\n'
                '\tBleDevice b = BleDevice.connectVirtual(BleAddress.parse("AA:BB:CC:DD:EE:FF"), "Pad");\n'
                '\tb.close();\n\tb.close();\n}\n',
            ),
            (
                "DaemonLifecycle",
                'import Library.System.Daemon.Daemon;\nvoid main() {\n'
                '\tDaemonLifecycle l = DaemonLifecycle(DaemonConfig("svc", "/bin/true"));\n'
                '\tl.close();\n\tl.close();\n}\n',
            ),
        ]
        for label, src in double_close_programs:
            with self.subTest(double_close=label):
                diags = _build_diags(src)
                self.assertTrue(any("E0141" in d for d in diags), f"{label} double-close: {diags}")


if __name__ == "__main__":
    unittest.main()
