"""Tests for `Library.Scripting` and Round-2 value-struct layout, hashing, codec, and DSP invariants.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python python3 -B -m unittest tests/test_stdlib_scripting_structs.py
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402
from manifests import manifest  # noqa: E402
from test_build import run_program  # noqa: E402


class _SharedStoreTestCase(unittest.TestCase):
    _tmp: tempfile.TemporaryDirectory[str]
    _store: Path
    _counter: int = 0

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls._store = Path(cls._tmp.name) / "store"
        cls._counter = 0

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def _run(self, deps: list[str], code: str, *, native: bool = False) -> list[str]:
        type(self)._counter += 1
        pkg = Path(self._tmp.name) / f"{self.__class__.__name__}_{type(self)._counter}"
        pkg.mkdir(parents=True, exist_ok=True)
        (pkg / "btrc.toml").write_text(manifest(pkg.name, *deps, native=native))
        (pkg / "Main.btrc").write_text(code)
        res = build(pkg, self._store, jobs=4)
        if res.diagnostics:
            raise AssertionError("\n".join(res.diagnostics))
        proc = run_program(res.executable, 60)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        return proc.stdout.splitlines()


class TestStdlibRound2Structs(_SharedStoreTestCase):
    def test_hardware_media_system_packed_layouts_and_realtime_codecs(self):
        lines = self._run([
            "Library.Core",
            "Library.Commands",
            "Library.Image",
            "Library.Hardware",
            "Library.System",
            "Library.Scripting",
        ], r"""
import Library.Commands.{Command, Commands, Field, Parameter};
import Library.Core.Bytes.Bytes;
import Library.Core.Data.JSON;
import Library.Core.Math.ParameterRange;
import Library.Hardware.{Bluetooth, Gamepad, HID, PacketHeaders, USB};
import Library.Image.{Exif, ExifTables, RawImage};
import Library.Scripting.{Bytecode, Opcode};
import Library.System.{Env, File, PowerState, ProcessMetrics};

u64 hashViaInterface(IHashable h) {
	return h.hashCode();
}

@layout(little) struct ReportHeader {
	u8 id = 0;
	u8 kind = 0;
	u16 length = 0;
}

@realtime bool realtimePacketRoundTrip(MemoryRange<u8> buf) {
	ReportHeader hdr = ReportHeader(u8(7), u8(2), u16(512));
	if (!buf.tryWrite(4, hdr)) {
		return false;
	}
	ReportHeader? dec = buf.tryRead<ReportHeader>(4);
	if (dec == null || !(dec == hdr)) {
		return false;
	}
	if (buf.tryWrite(buf.length - 2, hdr) || buf.tryWrite(-1, hdr)) {
		return false;
	}
	bool codecOpsOk = Bytes.tryWriteU64BE(buf, 0, u64(0x0102030405060708))
		&& (Bytes.tryReadU64BE(buf, 0) || u64(0)) == u64(0x0102030405060708)
		&& Bytes.tryReadU64BE(buf, buf.length - 4) == null
		&& !Bytes.tryWriteU64BE(buf, buf.length - 4, u64(1))
		&& Bytes.tryWriteF64LE(buf, 8, 3.25)
		&& (Bytes.tryReadF64LE(buf, 8) || 0.0) == 3.25;
	return codecOpsOk && buf.tryRead<ReportHeader>(buf.length - 2) == null;
}

@realtime bool verifyRealtimeConstructors() {
	GamepadState gs = GamepadState();
	HIDReportItem hi = HIDReportItem(HIDItemType.Main, u8(8), u8(1), u32(2), i32(2));
	HIDReportField hf = HIDReportField(HIDReportKind.Input, u8(0), u16(1), u32(1), u32(2), i32(-127), i32(127), u32(8), u32(2), u32(2));
	USBEndpointInfo ep = USBEndpointInfo(u8(0x81), u8(1), USBDirection.In, USBTransferType.Bulk, u16(64), u8(1));
	FileInfo fi = FileInfo(128, true, false, false, u32(0o644), 1000, u32(501));
	ProcessSnapshot ps = ProcessSnapshot(4096, 100, 200, 3);
	ProcessDelta pd = ProcessDelta(512, 50, 100, 1);
	ScriptInstruction si = ScriptInstruction(ScriptOpcode.Add, 1, 2, 3);
	return gs == GamepadState() && hi == HIDReportItem(HIDItemType.Main, u8(8), u8(1), u32(2), i32(2))
		&& hf == HIDReportField(HIDReportKind.Input, u8(0), u16(1), u32(1), u32(2), i32(-127), i32(127), u32(8), u32(2), u32(2))
		&& ep == USBEndpointInfo(u8(0x81), u8(1), USBDirection.In, USBTransferType.Bulk, u16(64), u8(1))
		&& fi == FileInfo(128, true, false, false, u32(0o644), 1000, u32(501))
		&& ps == ProcessSnapshot(4096, 100, 200, 3) && pd == ProcessDelta(512, 50, 100, 1)
		&& si == ScriptInstruction(ScriptOpcode.Add, 1, 2, 3);
}

void main() {
	Console.print(f"BLEAddress {@sizeOf<BLEAddress>()}, BluetoothUUID {@sizeOf<BluetoothUUID>()}");
	Console.print(f"HIDReportItem {@sizeOf<HIDReportItem>()}, GamepadState {@sizeOf<GamepadState>()}");
	Console.print(f"ExifEntry {@sizeOf<ExifEntry>()}, ScriptInstruction {@sizeOf<ScriptInstruction>()}");
	Console.print(f"PlatformInfo {@sizeOf<PlatformInfo>()}, FileInfo {@sizeOf<FileInfo>()}, PowerState {@sizeOf<PowerState>()}");

	BLEAddress pubAddr = BLEAddress.parse("AA:BB:CC:DD:EE:FF", BLEAddressType.Public);
	BLEAddress rndAddr = BLEAddress.parse("AA:BB:CC:DD:EE:FF", BLEAddressType.Random);
	MemoryRange<u8> pdu = MemoryRange.allocate<u8>(8);
	pdu[0] = 0x40; pdu[1] = 6;
	pdu[2] = 0xFF; pdu[3] = 0xEE; pdu[4] = 0xDD; pdu[5] = 0xCC; pdu[6] = 0xBB; pdu[7] = 0xAA;
	BLEAdvPacket parsedPDU = BLEAdvPacket.parsePDU(pdu, 0);
	BLEAddress? pduAddr = parsedPDU.advertiserAddress;
	Map<BluetoothUUID, i64> uuidMap = Map<BluetoothUUID, i64>();
	BluetoothUUID u1 = BluetoothUUID.fromShort16(u16(0x180F));
	BluetoothUUID u2 = BluetoothUUID.parse("180f");
	uuidMap[u1] = 99;
	MemoryRange<u8> adBytes = MemoryRange.allocate<u8>(2);
	adBytes[0] = 1; adBytes[1] = 2;
	BLEAdStructure ad1 = BLEAdStructure(u8(0x01), adBytes);
	BLEAdStructure ad2 = BLEAdStructure(u8(0x01), adBytes);
	ExifEntry ex1 = ExifEntry(u16(ExifTag.Orientation), ExifFieldType.Short, u32(1), ExifValue.Unsigned(u64(6)));
	ExifEntry ex2 = ExifEntry(u16(ExifTag.Orientation), ExifFieldType.Short, u32(1), ExifValue.Unsigned(u64(6)));
	CameraColorProfile cp1 = CameraColorProfile.linearSRGB(0.0, 65535.0);
	CameraColorProfile cp2 = CameraColorProfile.linearSRGB(0.0, 65535.0);
	Commands commands = Commands();
	CommandParameter src = CommandParameter("src", description = "input", positional = true);
	bool hwExifOk = pubAddr != rndAddr && pubAddr.toString() == "AA:BB:CC:DD:EE:FF" && f"{pubAddr}" == "AA:BB:CC:DD:EE:FF"
		&& pduAddr != null && pduAddr == rndAddr && pduAddr.addressType == BLEAddressType.Random
		&& u1 == u2 && u1.hashCode() == u2.hashCode() && hashViaInterface(u1) == u1.hashCode() && (uuidMap[u2] || -1) == 99
		&& ad1 == ad2 && ex1 == ex2 && ex1.tag == ExifTag.Orientation && ex1.tagName == "Orientation"
		&& cp1 == cp2 && PlatformInfo.current() == PlatformInfo.current()
		&& PowerState(BatteryStatus.Full, u8(100), true, false, true) == PowerState(BatteryStatus.Full, u8(100), true, false, true)
		&& commands.number("gain", "Gain", 0.5).range == ParameterRange(0.0, 1.0, 0.5)
		&& commands.number("cutoff", "Cutoff", 0.5, max = 2.0).range != ParameterRange(0.0, 1.0, 0.5)
		&& commands.text("title", "Title", "Untitled").value == "Untitled"
		&& src.name == "src" && src.required && src.positional && src.accepts(JSONValue.Text("a.btrc")) && !src.accepts(JSONValue.Int(1));
	Console.print(hwExifOk);

	// Compare the realtime packet writer with the layout of the same header.
	MemoryRange<u8> wire = MemoryRange.allocate<u8>(16);
	bool rtCodecOk = realtimePacketRoundTrip(wire);
	ReportHeader hEnc = ReportHeader(u8(7), u8(2), u16(512));
	MemoryRange<u8> refEnc = MemoryRange.allocate<u8>(Bytes.sizeOf<ReportHeader>());
	refEnc.write(0, hEnc);
	MemoryRange<u8> wire2 = MemoryRange.allocate<u8>(16);
	bool wireMatch = wire2.tryWrite(4, hEnc) && wire2[4] == refEnc[0] && wire2[5] == refEnc[1] && wire2[6] == refEnc[2] && wire2[7] == refEnc[3];
	Console.print(rtCodecOk && wireMatch && verifyRealtimeConstructors());
}
""", native=True)
        self.assertEqual(lines, [
            "BLEAddress 8, BluetoothUUID 16",
            "HIDReportItem 16, GamepadState 40",
            "ExifEntry 48, ScriptInstruction 32",
            "PlatformInfo 1, FileInfo 32, PowerState 6",
            "true", "true",
        ])


if __name__ == "__main__":
    unittest.main()
