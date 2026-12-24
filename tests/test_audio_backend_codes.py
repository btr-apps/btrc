"""The names and numbers that `BackendCodes` has for the sample formats and the states of a stream on each system.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_audio_backend_codes
"""

from __future__ import annotations

import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from tests import native_sdks  # noqa: E402
from tests.test_stdlib_audio import _run_audio  # noqa: E402


class AudioBackendCodesTests(unittest.TestCase):
    def test_a_format_and_a_state_have_the_name_and_the_number_of_each_system(self):
        self.assertEqual(_run_audio("""import Library.Audio.BackendCodes;
import Library.Audio.Formats;

void main() {
	Console.print(audioStatusCount() == 10);
	Console.print(sampleFormatOn(SampleFormat.F32, AudioBackend.CoreAudio).symbol == "kAudioFormatFlagIsFloat | kAudioFormatFlagIsPacked"
		&& sampleFormatOn(SampleFormat.I24, AudioBackend.Alsa).symbol == "SND_PCM_FORMAT_S24_3LE"
		&& sampleFormatOn(SampleFormat.F32, AudioBackend.PipeWire).symbol == "SPA_AUDIO_FORMAT_F32_LE");
	Console.print(sampleFormatOn(SampleFormat.I16, AudioBackend.Wasapi).symbol == "WAVE_FORMAT_PCM"
		&& sampleFormatOn(SampleFormat.I16, AudioBackend.AAudio).symbol == "AAUDIO_FORMAT_PCM_I16"
		&& sampleFormatOn(SampleFormat.F32, AudioBackend.WebAudio).symbol == "f32-planar");
	Console.print(audioStatusIsRetryable(AudioStatus.BufferUnderrun) && !audioStatusIsRetryable(AudioStatus.DeviceDisconnected)
		&& audioStatusOn(AudioStatus.BufferUnderrun, AudioBackend.PipeWire).symbol == "EPIPE"
		&& audioStatusOn(AudioStatus.DeviceDisconnected, AudioBackend.AAudio).code == -899);
}
"""), ["true"] * 4)

    def _wrong(self, sdk: native_sdks.Sdk, headers: list[str], functions: list[str], folder: Path) -> str:
        """The rows of `functions` in BackendCodes whose symbol has another number in `headers`."""
        source = (ROOT / "stdlib" / "Audio" / "BackendCodes.btrc").read_text()
        numbers = []
        for function in functions:
            body = re.search(rf"BackendCode {function}\(.*?\n}}\n", source, re.S)[0]
            rows = re.findall(r'BackendCode\("([^"]*)", (-?\d+)\);', body)
            self.assertEqual(len(rows), body.count("case "))
            # A state without a name is the one without an error. The names of `errno` stand for the negative numbers.
            self.assertEqual([value for name, value in rows if not name], ["0"] if function in ("alsaStatus", "pipeWireStatus") else [])
            numbers += [(f"-{name}" if re.fullmatch("E[A-Z]+", name) else name, int(value)) for name, value in rows if name]
        return native_sdks.wrong_numbers(sdk, headers, numbers, folder)

    def test_coreaudio_codes_are_the_ones_in_its_headers(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(self._wrong(native_sdks.apple(self, "macosx"), ["CoreAudio/CoreAudio.h", "AudioToolbox/AudioToolbox.h"],
                                         ["coreAudioStatus", "coreAudioFormat"], Path(td)), "")

    def test_wasapi_codes_are_the_ones_in_its_headers(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(self._wrong(native_sdks.windows(self), ["windows.h", "mmreg.h", "audioclient.h"],
                                         ["wasapiStatus", "wasapiFormat"], Path(td)), "")

    def test_aaudio_codes_are_the_ones_in_its_headers(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(self._wrong(native_sdks.android(self), ["aaudio/AAudio.h"],
                                         ["aaudioStatus", "aaudioFormat"], Path(td)), "")

    def test_alsa_and_pipewire_codes_are_the_ones_in_their_headers(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            self.assertEqual(self._wrong(native_sdks.linux(self, "glibc", tmp / "sdk"), ["errno.h", "alsa/asoundlib.h", "spa/param/audio/raw.h"],
                                         ["alsaFormat", "alsaStatus", "pipeWireFormat", "pipeWireStatus"], tmp), "")


if __name__ == "__main__":
    unittest.main()
