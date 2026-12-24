"""Direct3D 12's debug layer for the tests' programs. It names every call that breaks Direct3D's own rules.

Windows has it where the optional Graphics Tools are installed. Elsewhere a program says that it runs without."""

from __future__ import annotations

import sys
from pathlib import Path

# What a program prints about the layer starts with this.
TOLD = "Direct3D's debug layer: "

LAYER_TOML = """
[[native.bindings]]
module = "@APP@.RawDebugLayer"
conventions = "debug_layer"
conventions-file = "debug_layer.btrd"
sdk-header = ["unknwnbase.h", "d3d12.h", "d3d12sdklayers.h"]
symbols = ["D3D12CreateDevice", "D3D12GetDebugInterface"]
com-calls = [
	{ name = "Debug_enable", handle = "ID3D12Debug", slot = 3, c-result = "void", params = [] },
	{ name = "Device_queryMessages", handle = "ID3D12Device", slot = 0, c-result = "HRESULT", status = "negative", params = [{ name = "riid", role = "handle", handle = "LayerGuid", c-type = "const GUID *" }, { name = "messages", role = "out_handle", handle = "ID3D12InfoQueue", c-type = "void **" }] },
	{ name = "Messages_read", handle = "ID3D12InfoQueue", slot = 5, c-result = "HRESULT", status = "negative", params = [{ name = "index", role = "value", c-type = "UINT64", type = "u64" }, { name = "message", role = "buffer", elem = "u8", nullable = true, c-type = "D3D12_MESSAGE *" }, { name = "length", role = "buffer", elem = "u64", c-type = "SIZE_T *" }] },
	{ name = "Messages_count", handle = "ID3D12InfoQueue", slot = 8, c-result = "UINT64", result = "u64", params = [] },
]

[native.bindings.overrides]
D3D12CreateDevice = { parameters = { adapter = "nullable", device = "out_handle:ID3D12Device" } }
D3D12GetDebugInterface = { parameters = { debug = "out_handle:ID3D12Debug" } }

[[native.bindings.records]]
name = "LayerGuid"
c-type = "GUID"
handle-pattern = "^REFIID$"
fields = [{ name = "Data1", type = "u32", c-type = "unsigned __LONG32" }, { name = "Data2", type = "u16", c-type = "unsigned short" }, { name = "Data3", type = "u16", c-type = "unsigned short" }, { name = "Data4", kind = "bytes", max-len = 8 }]
"""

LAYER_SRC = """import @APP@.RawDebugLayer;

LayerGuid guid(u32 a, u16 b, u16 c, Vector<u8> rest) {
	LayerGuid made = LayerGuid();
	made.setData1(a);
	made.setData2(b);
	made.setData3(c);
	MemoryRange<u8> bytes = MemoryRange.allocate<u8>(8);
	for (i64 i = 0; i < 8; i += 1) {
		bytes[i] = rest[i];
	}
	made.setData4(bytes);
	return made;
}

/// What the debug layer says about the device that a program uses. Direct3D has one device for each adapter in a
/// process, so these are the messages about the backend's calls.
public class DebugLayer {
	ID3D12InfoQueue? messages;

	DebugLayer(ID3D12InfoQueue? messages) {
		self.messages = messages;
	}

	/// Turns the layer on. Call it before the program opens a device.
	public static DebugLayer start() {
		try {
			Debug_enable(D3D12GetDebugInterface(guid(0x344488b7, 0x6846, 0x474b, [0xb9, 0x89, 0xf0, 0x27, 0x44, 0x82, 0x45, 0xe0])));
			ID3D12Device dev = D3D12CreateDevice(null, 0xB000, guid(0x189819f1, 0x1db6, 0x4b57, [0xbe, 0x54, 0x18, 0x21, 0x33, 0x9b, 0x85, 0xf7]));
			return DebugLayer(Device_queryMessages(dev, guid(0x0742a90b, 0xc387, 0x483f, [0xb9, 0x46, 0x30, 0xa7, 0xe4, 0xe6, 0x14, 0x58])));
		} catch (IError e) {
			return DebugLayer(null);
		}
	}

	/// Prints each error and warning once, with how often it came.
	public void finish() {
		ID3D12InfoQueue? told = self.messages;
		if (told == null) {
			Console.print("@TOLD@not on this system");
			return;
		}
		u64 count = Messages_count(told);
		Map<i32, i32> times = Map<i32, i32>();
		Map<i32, string> texts = Map<i32, string>();
		MemoryRange<u64> length = MemoryRange.allocate<u64>(1);
		for (u64 at = 0; at < count; at += 1) {
			Messages_read(told, at, null, length);
			MemoryRange<u8> message = MemoryRange.allocate<u8>(i64(length[0]));
			Messages_read(told, at, message, length);
			// D3D12_MESSAGE is the category, the severity, the number, the address of the text and its length. The text
			// follows it, with a 0 at its end.
			i32 severity = i32(message[4]);
			i32 number = i32(message[8]) | (i32(message[9]) << 8);
			if (severity <= 2) {
				times[number] = (times[number] || 0) + 1;
				texts[number] = (severity == 2 ? "warning" : "error") + " " + string.fromBytes(message.slice(32, message.length - 33));
			}
		}
		Console.print(f"@TOLD@{count} messages");
		for number, text in texts {
			Console.print(f"@TOLD@{times[number] || 0} times {number}, {text}");
		}
	}
}
"""


def add_debug_layer(app: Path, name: str, convention: Path) -> None:
    """Gives the program `name` in `app` the module `<name>.DebugLayer`. `convention` is the library's for Direct3D 12."""
    (app / "DebugLayer.btrc").write_text(LAYER_SRC.replace("@APP@", name).replace("@TOLD@", TOLD))
    (app / "debug_layer.btrd").write_text(convention.read_text().replace("convention d3d12_gpu;", "convention debug_layer;"))
    with (app / "btrc.toml").open("a") as manifest:
        manifest.write(LAYER_TOML.replace("@APP@", name))


def without_layer(printed: str) -> list[str]:
    """The lines that a program printed, without what the debug layer said. That goes to standard error, and an error
    among it fails the test."""
    lines = printed.splitlines()
    told = [line for line in lines if line.startswith(TOLD)]
    print(*told, sep="\n", file=sys.stderr)
    if wrong := [line for line in told if ", error " in line]:
        raise AssertionError("\n".join(wrong))
    return [line for line in lines if not line.startswith(TOLD)]
