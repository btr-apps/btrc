# contrast-off.ps1: turns the person's high contrast off, through the system's own call, so that running programs hear of it. Whoever turned it on for the
# run turns it off as well once the program has ended.
Add-Type @"
using System;
using System.Runtime.InteropServices;
public static class Contrast {
	[StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)] public struct Settings { public uint size; public uint flags; public string scheme; }
	[DllImport("user32.dll", CharSet = CharSet.Unicode, SetLastError = true)] static extern bool SystemParametersInfoW(uint what, uint number, ref Settings value, uint keep);
	public static string Leave() {
		var s = new Settings();
		s.size = (uint)Marshal.SizeOf(typeof(Settings));
		if (!SystemParametersInfoW(0x42, s.size, ref s, 0)) return "error " + Marshal.GetLastWin32Error();
		s.flags &= ~1u;
		return SystemParametersInfoW(0x43, s.size, ref s, 2) ? "off" : "error " + Marshal.GetLastWin32Error();
	}
}
"@
"high contrast: " + [Contrast]::Leave()
