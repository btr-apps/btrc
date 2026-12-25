"""`Library.Audio.Devices` and `Library.Hardware.Backends` on all seven systems.

1. Each system builds both against its own headers, and the C that Windows, Android and
   Linux with glibc and with musl get is strict C11 against the same headers.
2. The numbers of those systems that btrc writes out are the ones in the headers.
3. On a Mac: CoreAudio's devices, IOKit's HID and USB devices, and the virtual backend.
4. `@closes` refuses a stream that nobody closes.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_stdlib_audio_hw_xplat
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

import real_headers  # noqa: E402
from btrc import build, loader, templates  # noqa: E402
from tests import native_sdks  # noqa: E402
from manifests import here, manifest  # noqa: E402

LANGUAGE = ROOT / "spec"
STDLIB = ROOT / "stdlib"


def _make_consumer_pkg(tmp: Path, name: str, main_src: str) -> Path:
    pkg = (tmp / name).resolve()
    pkg.mkdir(parents=True, exist_ok=True)
    rel_core = os.path.relpath((STDLIB / "Core").resolve(), pkg)
    rel_crypto = os.path.relpath((STDLIB / "Crypto").resolve(), pkg)
    rel_audio = os.path.relpath((STDLIB / "Audio").resolve(), pkg)
    rel_hw = os.path.relpath((STDLIB / "Hardware").resolve(), pkg)
    (pkg / "btrc.toml").write_text(manifest(name, folders={"Library.Core": rel_core, "Library.Crypto": rel_crypto, "Library.Audio": rel_audio, "Library.Audio.Devices": f"{rel_audio}/Devices", "Library.Hardware": rel_hw}))
    (pkg / "Main.btrc").write_text(main_src)
    return pkg


XPLAT_MAIN = """\
import Library.Audio.Devices.AudioBlock;
import Library.Audio.Devices.AudioDevice;
import Library.Audio.Devices.AudioDeviceHost;
import Library.Audio.Devices.AudioStream;
import Library.Hardware.Backends.HardwareHost;
import Library.Hardware.Backends.Providers;
import Library.Hardware.HID;
import Library.Hardware.USB;

class SilentCallback implements IAudioCallback {
\t@dsp public void process(AudioBlock block) {
\t\tfor output in block.outputs { output.tryFillRange(0.0, 0, block.frames); }
\t}
}

void main() {
\tAudioDeviceHost ahost = AudioDeviceHost.system();
\tAudioBackendKind ak = ahost.backend.kind;
\tVector<AudioDevice> adevs = ahost.devices();
\tAudioDevice? defOut = ahost.defaultOutput();
\tAudioDevice? defIn = ahost.defaultInput();
\tif (defOut != null) {
\t\tAudioStream stream = ahost.open(AudioStreamConfig(output = AudioEndpoint(), bufferFrames = 256), SilentCallback());
\t\ttry {
\t\t\tstream.start();
\t\t\tahost.update();
\t\t\tConsole.print(f"{stream.sampleRate} {stream.conversions.length} {stream.xrunCount} {stream.hasRealtimePriority}");
\t\t} finally {
\t\t\tstream.close();
\t\t}
\t}
\tHardwareHost hhost = HardwareHost.system();
\tHardwareBackendKind hk = hhost.usbProvider.kind;
\tVector<HIDDeviceInfo> hids = hhost.hidProvider.enumerateDevices();
\tVector<USBDeviceInfo> usbs = hhost.usbProvider.enumerateDevices();
\tConsole.print(f"{u8(ak)},{adevs.length},{defOut != null},{defIn != null},{u8(hk)},{hids.length},{usbs.length}");
}
"""


class CrossPlatformAudioHardwareTests(unittest.TestCase):
    def test_no_legacy_pointer_or_catchall_hacks(self):
        """No pointer goes through a text with `snprintf("%p")`, or is read with `InterlockedCompareExchangePointer`."""
        audio_hw_files = [
            *(STDLIB / "Audio" / "Devices").rglob("*"),
            *(STDLIB / "Hardware" / "Backends").glob("*"),
            STDLIB / "Hardware" / "btrc.toml",
        ]
        forbidden = ("snprintf", "InterlockedCompareExchangePointer")
        for path in audio_hw_files:
            if not path.is_file():
                continue
            txt = path.read_text()
            for needle in forbidden:
                self.assertNotIn(needle, txt, f"forbidden legacy hack '{needle}' found in {path}")

    def _builds(self, target: str, folder: Path, sdk: native_sdks.Sdk | real_headers.System | None,
                strict: bool = False) -> None:
        """Builds a program with every audio and hardware backend of `target`, and with `strict` compiles their C."""
        spec = templates.load(loader.load(LANGUAGE), target)
        # Android specifies AArch64 directly. Only targets with a choice take a processor name.
        processor = sdk.processor if spec.processors and isinstance(sdk, real_headers.System) else ""
        with mock.patch.dict(os.environ):
            os.environ.pop("SDKROOT", None)
            if sdk is not None:
                os.environ["SDKROOT"] = str(sdk.root)
            if strict and target == here():
                os.environ.update(native_sdks.emits_only(self, folder, sdk))
            pkg = _make_consumer_pkg(folder, "XplatAudioHwApp", XPLAT_MAIN)
            res = build.build(pkg, folder / "store", language=LANGUAGE, target=target, processor=processor,
                              check_only=not strict)
        self.assertEqual(res.diagnostics, [], res.diagnostics)
        if strict:
            written = pkg / "build" / build.joined(target, processor)
            units = []
            for group in ("Library.Audio.Devices", "Library.Hardware.Backends"):
                sources = list(written.glob(f"{group}.*.c"))
                self.assertTrue(sources, f"no C for {group}")
                units.extend(sources)
            # The headers must expose the same declarations they did when btrc read them.
            flags = spec.flags_for("")
            if isinstance(sdk, real_headers.System):
                sdk.compiler.extend([*flags, "-I", str(written)])
                sdk.compile(list(map(str, units)), folder)
                return
            compiler = native_sdks.Sdk(sdk.root, [*sdk.compiler, *flags])
            errors = native_sdks.refused(compiler, units, written, folder)
            self.assertFalse(errors, "\n".join(errors))

    def test_windows_builds_and_its_c_is_strict_c11(self):
        with tempfile.TemporaryDirectory() as td, real_headers.system("windows", self) as windows:
            self._builds("windows", Path(td).resolve(), windows, strict=True)

    def test_android_builds_and_its_c_is_strict_c11(self):
        with tempfile.TemporaryDirectory() as td, real_headers.system("android", self, "aarch64") as android:
            self._builds("android", Path(td).resolve(), android, strict=True)

    def test_linux_with_glibc_builds_and_its_c_is_strict_c11(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            self._builds("linux", tmp, native_sdks.linux(self, "glibc", tmp / "sdk"), strict=True)

    def test_linux_with_musl_builds_and_its_c_is_strict_c11(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            self._builds("linux", tmp, native_sdks.linux(self, "musl", tmp / "sdk"), strict=True)

    def test_macos_builds(self):
        with tempfile.TemporaryDirectory() as td:
            self._builds("macos", Path(td).resolve(), native_sdks.apple(self, "macosx"))

    def test_ios_builds(self):
        with tempfile.TemporaryDirectory() as td:
            self._builds("ios", Path(td).resolve(), native_sdks.apple(self, "iphoneos"))

    def test_ipados_builds(self):
        with tempfile.TemporaryDirectory() as td:
            self._builds("ipados", Path(td).resolve(), native_sdks.apple(self, "iphoneos"))

    def test_web_builds(self):
        with tempfile.TemporaryDirectory() as td:
            self._builds("web", Path(td).resolve(), None)

    def test_the_numbers_that_btrc_writes_out_for_coreaudio_are_the_ones_in_its_headers(self):
        source = (STDLIB / "Audio" / "Devices" / "CoreAudioConstants.btrc").read_text()
        numbers = [(name, int(value, 0)) for name, value in re.findall(r"u32 (\w+)\(\) \{\n\treturn (\w+);", source)]
        self.assertEqual(len(numbers), source.count("return"))
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(native_sdks.wrong_numbers(
                native_sdks.apple(self, "macosx"), ["CoreAudio/CoreAudio.h", "AudioToolbox/AudioToolbox.h"],
                [each for each in numbers if each[0] != "kAudioUnitSubType_RemoteIO"], Path(td)), "")
            self.assertEqual(native_sdks.wrong_numbers(
                native_sdks.apple(self, "iphoneos"), ["AudioToolbox/AudioToolbox.h"],
                [each for each in numbers if not re.match("kAudio(Hardware|Device|Object|UnitSubType_HAL|OutputUnitProperty_CurrentDevice)", each[0])],
                Path(td)), "")

    def test_the_numbers_that_btrc_writes_out_for_wasapi_are_the_ones_in_its_headers(self):
        source = (STDLIB / "Audio" / "Devices" / "WasapiBackend.btrc").read_text()
        numbers = [(name, int(value)) for name, value in re.findall(r"^const i64 (AUDCLNT_\w+) = (-?\d+);", source, re.M)]
        self.assertTrue(numbers)
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(native_sdks.wrong_numbers(
                native_sdks.windows(self), ["windows.h", "audioclient.h"], numbers, Path(td)), "")

    @unittest.skipUnless(sys.platform == "darwin", "live macOS CoreAudio + IOKit host test")
    def test_live_macos_coreaudio_iokit_and_virtual_dsp(self):
        """Runs live macOS CoreAudio HAL + IOKit HID/USB enumeration plus a graph and a ring on a device in memory."""
        main_src = """\
import Library.Audio.DSP.SignalGraph;
import Library.Audio.Devices.{AudioRing, StereoOutput};
import Library.Audio.Devices.AudioDevice;
import Library.Audio.Devices.AudioDeviceHost;
import Library.Audio.Devices.AudioStream;
import Library.Audio.Devices.VirtualAudioBackend;
import Library.Hardware.Backends.HardwareHost;
import Library.Hardware.Backends.Providers;
import Library.Hardware.HID;
import Library.Hardware.USB;

void main() {
\tAudioDeviceHost ahost = AudioDeviceHost.system();
\tVector<AudioDevice> adevs = ahost.devices();
\tAudioDevice? defOut = ahost.defaultOutput();
\tbool rateValid = defOut == null || (defOut.outputs.sampleRate > 0.0 && defOut.outputs.bufferFrames > 0);

\t// The same graph on a device in memory, at the rate of the real one.
\tf64 testRate = defOut != null ? defOut.outputs.sampleRate : 48000.0;
\ti64 testFrames = defOut != null ? Math.min(defOut.outputs.bufferFrames, 256) : 128;
\tSignalGraph g = SignalGraph(testRate);
\tvar osc = g.addSineOsc(440.0, 0.5);
\tvar outNode = g.addOutput();
\tg.connect(osc, outNode);
\tg.prepare(testFrames);
\tVirtualAudioBackend vback = VirtualAudioBackend.simple(testRate, testFrames);
\tAudioDeviceHost vhost = AudioDeviceHost.withBackend(vback);
\tAudioStream vstream = vhost.open(AudioStreamConfig(output = AudioEndpoint()), StereoOutput(g.takePlayer()));
\ttry {
\t\tvstream.start();
\t\tvback.run(0.1);
\t} finally {
\t\tvstream.close();
\t}
\tf32 peak = 0.0;
\tfor sample in vback.played("virtual", 0) {
\t\tpeak = f32(Math.max(f64(peak), Math.abs(f64(sample))));
\t}

\t// A ring takes sound from this thread to the device's.
\tvar (left, right) = g.renderOffline(testFrames, testFrames);
\tVector<MemoryRange<f32>> put = [left, right];
\tVector<MemoryRange<f32>> taken = [MemoryRange.allocate<f32>(testFrames), MemoryRange.allocate<f32>(testFrames)];
\tAudioRing ring = AudioRing(2, testFrames * 2);
\tAudioRingWriter into = ring.takeWriter();
\tAudioRingReader out = ring.takeReader();
\ti64 room = into.availableWrite;
\tbool ringMatch = true;
\t// Start with the graph's sound. After that, give each frame and channel a distinct sample across wraps.
\tfor (i64 first = 0; first < 3 * room; first += testFrames) {
\t\tif (first > 0) {
\t\t\tfor (i64 i = 0; i < testFrames; i += 1) {
\t\t\t\tleft[i] = f32(first + i + 1) / f32(4 * room);
\t\t\t\tright[i] = -left[i];
\t\t\t}
\t\t}
\t\ti64 pushed = into.put(put, testFrames);
\t\ti64 popped = out.take(taken, testFrames);
\t\tringMatch = ringMatch && pushed == testFrames && popped == testFrames;
\t\tfor (i64 i = 0; i < testFrames; i += 1) {
\t\t\tringMatch = ringMatch && taken[0][i] == left[i] && taken[1][i] == right[i];
\t\t}
\t}
\tringMatch = ringMatch && into.availableWrite == room && ring.overrunCount == 0 && ring.underrunCount == 0;
\tAudioStream rstream = vhost.open(AudioStreamConfig(output = AudioEndpoint()), RingCallback(out));
\ttry {
\t\tinto.put(put, testFrames);
\t\tinto.put(put, testFrames);
\t\trstream.start();
\t\tvback.run(1.5 * f64(testFrames) / testRate);
\t\tringMatch = ringMatch && ring.underrunCount == 0 && into.availableWrite == room - testFrames;
\t\trstream.stop();
\t} finally {
\t\trstream.close();
\t}

\tHardwareHost hhost = HardwareHost.system();
\tVector<HIDDeviceInfo> hids = hhost.hidProvider.enumerateDevices();
\tVector<USBDeviceInfo> usbs = hhost.usbProvider.enumerateDevices();
\tConsole.print(f"{ahost.backend.name}|{rateValid}|{peak > 0.1}|{ringMatch}|{hhost.hidProvider.name}|{hhost.usbProvider.name}|{adevs.length > 0 == (defOut != null || ahost.defaultInput() != null)}|{hids.length >= 0}|{usbs.length >= 0}");
}
"""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            pkg = _make_consumer_pkg(tmp, "LiveMacAudioHw", main_src)
            res = build.build(pkg, tmp / "store", language=LANGUAGE)
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            proc = subprocess.run([str(res.executable)], capture_output=True, text=True, timeout=20)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stdout.strip(), "CoreAudio|true|true|true|IOKit HID|IOKit USB|true|true|true")

    def test_a_stream_that_nobody_closes_is_refused(self):
        leak_src = """\
import Library.Audio.Devices.AudioBlock;
import Library.Audio.Devices.AudioDeviceHost;
import Library.Audio.Devices.AudioStream;
import Library.Audio.Devices.VirtualAudioBackend;

class QuietCb implements IAudioCallback {
\t@dsp public void process(AudioBlock block) {}
}

void main() {
\tAudioDeviceHost host = AudioDeviceHost.withBackend(VirtualAudioBackend.simple(48000.0, 128));
\tAudioStream leaked = host.open(AudioStreamConfig(output = AudioEndpoint()), QuietCb());
\tleaked.start();
}
"""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            pkg_leak = _make_consumer_pkg(tmp, "LeakStreamPkg", leak_src)
            res_leak = build.build(pkg_leak, tmp / "store_leak", language=LANGUAGE, check_only=True)
            self.assertTrue(any("E0141" in d for d in res_leak.diagnostics), res_leak.diagnostics)


if __name__ == "__main__":
    unittest.main()
