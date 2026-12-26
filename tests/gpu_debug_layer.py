"""Direct3D 12's debug layer for the tests' programs. It names every call that breaks Direct3D's own rules.

Windows has it where the optional Graphics Tools are installed. Without them the two libraries of Microsoft's package
Microsoft.Direct3D.D3D12 (`build/native/bin/x64`: D3D12Core.dll and d3d12SDKLayers.dll) do the same. BTRC_AGILITY_SDK says
which version and where, as the program's folder sees it: `621 ..\\..\\agility\\`. Windows takes them if the program exports
these two names. Elsewhere a program says that it runs without."""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

# What a program prints about the layer starts with this.
TOLD = "Direct3D's debug layer: "
# CHECKFEATURESUPPORT_SUPERSEDED: a newer call is only in the package that comes with some programs, which btrc's never have.
NOT_FOR_US = (989,)
# CLEARRENDERTARGETVIEW_MISMATCHINGCLEARVALUE and CLEARDEPTHSTENCILVIEW_MISMATCHINGCLEARVALUE: a clear to another value than the texture
# was made with. That's right where a pass reads a new texture, which gets zeros first, and slower than it could be anywhere else.
OTHER_CLEARS = (820, 821)

LAYER_TOML = """
[[native.bindings]]
module = "@APP@.RawDebugLayer"
sdk-header = ["unknwnbase.h", "d3d12.h", "d3d12sdklayers.h"]
symbols = [
	"D3D12CreateDevice", "D3D12GetDebugInterface", "ID3D12Debug_EnableDebugLayer", "ID3D12Device_QueryInterface",
	"messageLength", "ID3D12InfoQueue_GetMessage", "ID3D12InfoQueue_GetNumStoredMessages", "newerDevice", "ID3D12Device5_RemoveDevice",
]

[native.bindings.overrides]
D3D12CreateDevice = { parameters = { adapter = "nullable", device = "out_handle:ID3D12Device" } }
D3D12GetDebugInterface = { parameters = { debug = "out_handle:ID3D12Debug" } }
ID3D12Device_QueryInterface = { parameters = { arg2 = "out_handle:ID3D12InfoQueue" } }
newerDevice = { of = "ID3D12Device_QueryInterface", parameters = { arg2 = "out_handle:ID3D12Device5" } }
# MinGW expands the GetMessage macro in the method table too.
messageLength = { of = "ID3D12InfoQueue_GetMessageA", parameters = { arg2 = "null", arg3 = "out" } }
ID3D12InfoQueue_GetMessage = { of = "ID3D12InfoQueue_GetMessageA", parameters = { arg3 = "inout" } }
"""

LAYER_SRC = """import @APP@.RawDebugLayer;

/// Takes the program's device away, as an update of its driver does. Only Windows can: Wine has the call and does nothing.
public void removeDevice() {
	ID3D12Device dev = D3D12CreateDevice(null, 0xB000, GUID(0x189819f1, 0x1db6, 0x4b57, [0xbe, 0x54, 0x18, 0x21, 0x33, 0x9b, 0x85, 0xf7]));
	ID3D12Device5_RemoveDevice(newerDevice(dev, GUID(0x8b4f173b, 0x2fea, 0x4b80, [0x8f, 0x58, 0x43, 0x07, 0x19, 0x1a, 0xb9, 0x5d])));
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
			ID3D12Debug_EnableDebugLayer(D3D12GetDebugInterface(GUID(0x344488b7, 0x6846, 0x474b, [0xb9, 0x89, 0xf0, 0x27, 0x44, 0x82, 0x45, 0xe0])));
			ID3D12Device dev = D3D12CreateDevice(null, 0xB000, GUID(0x189819f1, 0x1db6, 0x4b57, [0xbe, 0x54, 0x18, 0x21, 0x33, 0x9b, 0x85, 0xf7]));
			return DebugLayer(ID3D12Device_QueryInterface(dev, GUID(0x0742a90b, 0xc387, 0x483f, [0xb9, 0x46, 0x30, 0xa7, 0xe4, 0xe6, 0x14, 0x58])));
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
		u64 count = ID3D12InfoQueue_GetNumStoredMessages(told);
		Map<i32, i32> times = Map<i32, i32>();
		Map<i32, string> texts = Map<i32, string>();
		for (u64 at = 0; at < count; at += 1) {
			// Direct3D puts the text into the same memory, after the message, so there have to be bytes for both.
			i64 length = messageLength(told, at);
			D3D12_MESSAGE message = D3D12_MESSAGE(length / D3D12_MESSAGE.byteSize() + 1);
			ID3D12InfoQueue_GetMessage(told, at, message, length);
			i32 severity = message.Severity;
			i32 number = message.ID;
			if (severity <= 2) {
				times[number] = (times[number] || 0) + 1;
				texts[number] = (severity == 2 ? "warning" : "error") + " " + (message.pDescription || "");
			}
		}
		Console.print(f"@TOLD@{count} messages");
		for number, text in texts {
			Console.print(f"@TOLD@{times[number] || 0} times {number}, {text}");
		}
	}
}
"""


# Direct3D reads both names from the program's own table of exports, before it opens a device.
AGILITY_SRC = """__declspec(dllexport) extern const unsigned int D3D12SDKVersion = @VERSION@;
__declspec(dllexport) extern const char* const D3D12SDKPath = @PATH@;
"""


def add_debug_layer(app: Path, name: str) -> None:
    """Gives the program `name` in `app` the module `<name>.DebugLayer`, and `agility.c`, which the link has to take along."""
    if agility := os.environ.get("BTRC_AGILITY_SDK"):
        version, path = agility.split(maxsplit=1)
        (app / "agility.c").write_text(AGILITY_SRC.replace("@VERSION@", str(int(version))).replace("@PATH@", json.dumps(path)))
    (app / "DebugLayer.btrc").write_text(LAYER_SRC.replace("@APP@", name).replace("@TOLD@", TOLD))
    with (app / "btrc.toml").open("a") as manifest:
        manifest.write(LAYER_TOML.replace("@APP@", name))


def with_layer(source: str, name: str) -> str:
    """The program `source`, which runs with the debug layer on and says at its end what that found. One that takes its own
    device away stays as it is: the layer calls that an error."""
    if "removeDevice();" in source:
        return source
    body, mains = re.subn(r"^void main\(\) \{", "void checkedMain() {", source, flags=re.MULTILINE)
    assert mains == 1, f"{name} has {mains} functions `void main()`"
    return f"import {name}.DebugLayer;\n{body}" + """
void main() {
	DebugLayer layer = DebugLayer.start();
	try {
		checkedMain();
	} finally {
		layer.finish();
	}
}
"""


def without_layer(printed: str, other_clears: int = 0) -> str:
    """What a program printed, without what the debug layer said. That goes to standard error, and an error or a warning among it fails
    the test. `other_clears` is how many clears are to another value than their texture was made with: those that a test means to have."""
    lines = printed.splitlines(keepends=True)
    told = [line for line in lines if line.startswith(TOLD)]
    print(*told, sep="", end="", file=sys.stderr)
    found = {int(said[2]): (int(said[1]), line) for line in told if (said := re.match(r".*: (\d+) times (\d+), ", line))}
    if wrong := [line for number, (_, line) in found.items() if number not in NOT_FOR_US + OTHER_CLEARS]:
        raise AssertionError("".join(wrong))
    clears = sum(found[number][0] for number in OTHER_CLEARS if number in found)
    if any(line.endswith(" messages\n") for line in told) and clears != other_clears:
        raise AssertionError(f"{clears} clears to another value than the texture was made with, not {other_clears}\n" + "".join(told))
    return "".join(line for line in lines if not line.startswith(TOLD))
