"""`Library.Audio.Devices` and `Library.Hardware.Backends` on all seven systems.

1. Each system builds both against its own real headers (tests/native_sdks.py), and the C that Windows, Android and
   Linux with glibc and with musl get is strict C11 against the same headers.
2. The status and format codes in the audio tables are the ones in those headers.
3. On a Mac: CoreAudio's devices, IOKit's HID and USB devices, and the virtual backend.
4. `@closes` refuses a stream that nobody closes, and `@dsp` a callback that allocates.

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

from btrc import build  # noqa: E402
from tests import native_sdks  # noqa: E402

LANGUAGE = ROOT / "spec"
STDLIB = ROOT / "stdlib"


def _make_consumer_pkg(tmp: Path, name: str, main_src: str) -> Path:
    pkg = (tmp / name).resolve()
    pkg.mkdir(parents=True, exist_ok=True)
    rel_core = os.path.relpath((STDLIB / "Core").resolve(), pkg)
    rel_crypto = os.path.relpath((STDLIB / "Crypto").resolve(), pkg)
    rel_audio = os.path.relpath((STDLIB / "Audio").resolve(), pkg)
    rel_hw = os.path.relpath((STDLIB / "Hardware").resolve(), pkg)
    (pkg / "package.btrd").write_text(
        f"package {name};\n"
        f'@path("{rel_core}") dependency Library.Core;\n'
        f'@path("{rel_crypto}") dependency Library.Crypto;\n'
        f'@path("{rel_audio}") dependency Library.Audio;\n'
        f'@path("{rel_audio}/Devices") dependency Library.Audio.Devices;\n'
        f'@path("{rel_hw}") dependency Library.Hardware;\n'
    )
    (pkg / "Main.btrc").write_text(main_src)
    return pkg


XPLAT_MAIN = """\
import Library.Audio.Devices.AudioBlock;
import Library.Audio.Devices.AudioDevice;
import Library.Audio.Devices.AudioHost;
import Library.Audio.Devices.AudioStream;
import Library.Hardware.Backends.HardwareHost;
import Library.Hardware.Backends.HardwareTypes;
import Library.Hardware.Hid;
import Library.Hardware.Usb;

class SilentCallback implements IAudioCallback {
\t@dsp public void process(AudioBlock block) {
\t\tVector<MemoryRange<f32>> outputs = block.outputs;
\t\tfor (i64 c = 0; c < outputs.length; c += 1) {
\t\t\toutputs[c].tryFillRange(0.0, 0, block.frames);
\t\t}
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
\tHardwareBackendKind hk = HardwareHost.platformBackendKind();
\tVector<HidDeviceInfo> hids = hhost.enumerateHidDevices();
\tVector<UsbDeviceInfo> usbs = hhost.enumerateUsbDevices();
\tConsole.print(f"{u8(ak)},{adevs.length},{defOut != null},{defIn != null},{u8(hk)},{hids.length},{usbs.length}");
}
"""


# Names in the audio tables for what a system has no name for: formats that it converts from.
NOT_IN_A_HEADER = ("AAUDIO_FORMAT_PCM_FLOAT_CONVERTED", "AAUDIO_FORMAT_PCM_U8_CONVERTED")


class CrossPlatformAudioHardwareTests(unittest.TestCase):
    def test_no_legacy_pointer_or_catchall_hacks(self):
        """Ensures zero `snprintf("%p")`, `InterlockedCompareExchangePointer`, or catch-all `*Buf` hacks remain."""
        audio_hw_files = [
            *(STDLIB / "Audio" / "Devices").rglob("*"),
            *(STDLIB / "Hardware" / "Backends").glob("*"),
            STDLIB / "Hardware" / "btrc.toml",
        ]
        forbidden = ("snprintf", "InterlockedCompareExchangePointer", "WasapiPtr", "CaBuf", "LinuxAudioBuf", "AAudioBuf", "WinHwBuf", "LinuxHwBuf", "AndroidHwBuf", "IoKitBuf")
        for path in audio_hw_files:
            if not path.is_file():
                continue
            txt = path.read_text()
            for needle in forbidden:
                self.assertNotIn(needle, txt, f"forbidden legacy hack '{needle}' found in {path}")
            for line in txt.splitlines():
                if 'recTag = "*"' in line:
                    self.assertIn("PwArgv", line, f"forbidden catch-all recTag found in {path}: {line}")

    def _builds(self, target: str, folder: Path, sdk: native_sdks.Sdk | None, strict: bool = False) -> None:
        """Builds a program with every audio and hardware backend of `target`, and with `strict` compiles their C."""
        with mock.patch.dict(os.environ):
            os.environ.pop("SDKROOT", None)
            if sdk is not None:
                os.environ["SDKROOT"] = str(sdk.root)
            if strict:
                os.environ.update(native_sdks.emits_only(self, folder))
            pkg = _make_consumer_pkg(folder, "XplatAudioHwApp", XPLAT_MAIN)
            res = build.build(pkg, folder / "store", language=LANGUAGE, target=target, check_only=not strict)
        self.assertEqual(res.diagnostics, [], res.diagnostics)
        if strict:
            units = [Path(p) for p in res.outputs if p.endswith(".c")
                     and any(part in p for part in ("Library.Audio.Devices.", "Library.Hardware.Backends."))]
            self.assertTrue(units, "no C for the audio and hardware backends")
            self.assertEqual("\n".join(native_sdks.refused(sdk, units, pkg / "build" / "c", folder)), "")

    def test_windows_builds_and_its_c_is_strict_c11(self):
        with tempfile.TemporaryDirectory() as td:
            self._builds("windows", Path(td).resolve(), native_sdks.windows(self), strict=True)

    def test_android_builds_and_its_c_is_strict_c11(self):
        with tempfile.TemporaryDirectory() as td:
            self._builds("android", Path(td).resolve(), native_sdks.android(self), strict=True)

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

    def _codes_are_real(self, sdk: native_sdks.Sdk, folder: Path, headers: str, schemas: tuple[str, ...]) -> None:
        """Compiles one assertion for each row of `schemas` in the audio tables: its symbol has its code in `headers`."""
        table = (STDLIB / "Audio" / "tables" / "audio_formats.btrd").read_text()
        rows = re.findall(r'^@row\("(\w+)", native_(?:name|symbol) = "(\w+)", native_code = (-?\d+)\)', table, re.M)
        rows = [(symbol, code) for schema, symbol, code in rows if schema in schemas and symbol not in NOT_IN_A_HEADER]
        if "wasapi_status" in schemas:
            backend = (STDLIB / "Audio" / "Devices" / "WasapiBackend.btrc").read_text()
            rows += re.findall(r"^const i64 (AUDCLNT_\w+) = (-?\d+);", backend, re.M)
        self.assertTrue(rows)
        source = folder / "codes.c"
        source.write_text(headers + "".join(
            f'_Static_assert((long long)({symbol}) == {code}LL, "{symbol} is not {code}");\n' for symbol, code in rows))
        self.assertEqual("\n".join(native_sdks.refused(sdk, [source], folder, folder)), "")

    def test_coreaudio_codes_are_the_ones_in_its_headers(self):
        with tempfile.TemporaryDirectory() as td:
            self._codes_are_real(native_sdks.apple(self, "macosx"), Path(td),
                                 "#include <CoreAudio/CoreAudio.h>\n#include <AudioToolbox/AudioToolbox.h>\n", ("coreaudio_status",))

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

    def test_wasapi_codes_are_the_ones_in_its_headers(self):
        with tempfile.TemporaryDirectory() as td:
            self._codes_are_real(native_sdks.windows(self), Path(td),
                                 "#include <windows.h>\n#include <mmreg.h>\n#include <audioclient.h>\n", ("wasapi_status",))

    def test_aaudio_codes_are_the_ones_in_its_headers(self):
        with tempfile.TemporaryDirectory() as td:
            self._codes_are_real(native_sdks.android(self), Path(td), "#include <aaudio/AAudio.h>\n",
                                 ("aaudio_status", "aaudio_format"))

    def test_alsa_and_pipewire_codes_are_the_ones_in_their_headers(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            self._codes_are_real(native_sdks.linux(self, "glibc", tmp / "sdk"), tmp,
                                 "#include <alsa/asoundlib.h>\n#include <spa/param/audio/raw.h>\n", ("alsa_format", "pipewire_format"))

    @unittest.skipUnless(sys.platform == "darwin", "live macOS CoreAudio + IOKit host test")
    def test_live_macos_coreaudio_iokit_and_virtual_dsp(self):
        """Runs live macOS CoreAudio HAL + IOKit HID/USB enumeration plus a graph and a ring on a device in memory."""
        main_src = """\
import Library.Audio.DSP.SignalGraph;
import Library.Audio.Devices.AudioCallbacks;
import Library.Audio.Devices.AudioDevice;
import Library.Audio.Devices.AudioHost;
import Library.Audio.Devices.AudioStream;
import Library.Audio.Devices.VirtualAudio;
import Library.Hardware.Backends.HardwareHost;
import Library.Hardware.Backends.HardwareTypes;
import Library.Hardware.Hid;
import Library.Hardware.Usb;

void main() {
\tAudioDeviceHost ahost = AudioDeviceHost.system();
\tVector<AudioDevice> adevs = ahost.devices();
\tAudioDevice? defOut = ahost.defaultOutput();
\tbool rateValid = defOut == null || (defOut.outputs.sampleRate > 0.0 && defOut.outputs.bufferFrames > 0);

\t// The same graph on a device in memory, at the rate of the real one.
\tf64 testRate = defOut != null ? defOut.outputs.sampleRate : 48000.0;
\ti64 testFrames = defOut != null ? Math.min(defOut.outputs.bufferFrames, 256) : 128;
\tSignalGraph g = SignalGraph(testRate);
\tu64 osc = g.addSineOsc(440.0, 0.5);
\tu64 outNode = g.addOutput();
\tg.connect(osc, outNode);
\tg.prepare(testFrames);
\tVirtualAudioBackend vback = VirtualAudioBackend.simple(testRate, testFrames);
\tAudioDeviceHost vhost = AudioDeviceHost.withBackend(vback);
\tAudioStream vstream = vhost.open(AudioStreamConfig(output = AudioEndpoint()), StereoOutput(g));
\ttry {
\t\tvstream.start();
\t\tvback.run(0.1);
\t} finally {
\t\tvstream.close();
\t}
\tf32 peak = 0.0;
\tfor sample in vback.played("virtual", 0) {
\t\tpeak = f32(Math.max(f64(peak), Math.absFloat(f64(sample))));
\t}

\t// A ring takes sound from this thread to the device's.
\tVector<MemoryRange<f32>> put = [MemoryRange.allocate<f32>(testFrames), MemoryRange.allocate<f32>(testFrames)];
\tVector<MemoryRange<f32>> taken = [MemoryRange.allocate<f32>(testFrames), MemoryRange.allocate<f32>(testFrames)];
\tg.processBlock(put[0], put[1], testFrames);
\tAudioRing ring = AudioRing(2, testFrames * 2);
\ti64 pushed = ring.put(put, testFrames);
\tbool ringMatch = pushed == testFrames && ring.take(taken, testFrames) == testFrames && taken[0][1] == put[0][1] && taken[1][1] == put[1][1];
\tRingCallback managed = RingCallback(ring);
\tAudioStream rstream = vhost.open(AudioStreamConfig(output = AudioEndpoint()), managed);
\ttry {
\t\tring.put(put, testFrames);
\t\tring.put(put, testFrames);
\t\trstream.start();
\t\tvback.run(1.5 * f64(testFrames) / testRate);
\t\tringMatch = ringMatch && managed.underrunCount == 0 && ring.available == testFrames;
\t\trstream.stop();
\t} finally {
\t\trstream.close();
\t}

\tHardwareHost hhost = HardwareHost.system();
\tVector<HidDeviceInfo> hids = hhost.enumerateHidDevices();
\tVector<UsbDeviceInfo> usbs = hhost.enumerateUsbDevices();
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

    def test_closes_and_dsp_effect_guarantees(self):
        """Static checks: an unclosed AudioStream -> E0141; allocating @dsp render -> E0136."""
        leak_src = """\
import Library.Audio.Devices.AudioBlock;
import Library.Audio.Devices.AudioHost;
import Library.Audio.Devices.AudioStream;
import Library.Audio.Devices.VirtualAudio;

class QuietCb implements IAudioCallback {
\t@dsp public void process(AudioBlock block) {}
}

void main() {
\tAudioDeviceHost host = AudioDeviceHost.withBackend(VirtualAudioBackend.simple(48000.0, 128));
\tAudioStream leaked = host.open(AudioStreamConfig(output = AudioEndpoint()), QuietCb());
\tleaked.start();
}
"""
        bad_dsp_src = """\
import Library.Audio.Devices.AudioBlock;

class BadAllocCb implements IAudioCallback {
\t@dsp public void process(AudioBlock block) {
\t\tVector<f32> illegal = Vector<f32>();
\t\tillegal.push(0.0);
\t}
}

void main() {}
"""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            pkg_leak = _make_consumer_pkg(tmp, "LeakStreamPkg", leak_src)
            res_leak = build.build(pkg_leak, tmp / "store_leak", language=LANGUAGE, check_only=True)
            self.assertTrue(any("E0141" in d for d in res_leak.diagnostics), res_leak.diagnostics)

            pkg_dsp = _make_consumer_pkg(tmp, "BadDspPkg", bad_dsp_src)
            res_dsp = build.build(pkg_dsp, tmp / "store_dsp", language=LANGUAGE, check_only=True)
            self.assertTrue(any("E0136" in d for d in res_dsp.diagnostics), res_dsp.diagnostics)


if __name__ == "__main__":
    unittest.main()
