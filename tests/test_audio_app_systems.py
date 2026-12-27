"""An app with windows, sound, a keyboard and what the system shows of its music, for each system that btrc builds for.

A package of the stdlib says only what is wrong in its own code. What a view may not do shows where a program brings both together: a view
may end what it has at any time, so nothing that it leads to may wait at its end. So this checks a whole app for each system.

From the repository root:
    nix develop -c python3 -B -m unittest tests.test_audio_app_systems
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from btrc.build import build
from manifests import here

from tests import native_sdks, real_headers
from tests.audio_app_sources import APP, GUITAR, PLAYER, SYNTH
from tests.test_audio_graph import manifest

STORE = tempfile.TemporaryDirectory()
unittest.addModuleCleanup(STORE.cleanup)

# What only the apps' own test uses, to look into a window.
ONLY_TEST = "import Library.UI.ControlCatalog;\n", "import Library.UI.Inspection;\n", "import Library.UI.Tree.{ControlHost, Session};\n"

KEYBOARD = """
import Library.Audio.Devices.{AudioBlock, AudioDevice, AudioEngine, AudioStream, AudioStreamControls, AudioStreamStatus};
import Library.Audio.MIDIMessage;
import Library.Audio.MIDIDevices.{MIDIDevice, MIDIEngine, MIDIInput, MIDIReader};
import Library.Audio.NowPlaying.{NowPlaying, Track};
import Library.Core.Concurrency.Atomic;
import Library.Core.Reactive.State;
"""

APPS = """
/// Plays the key that was pressed last.
class Keys implements IAudioCallback {
	const MIDIReader keys;
	const Atomic<f64> pitch;
	const Tone tone;

	Keys(@exclusive MIDIReader keys) {
		Atomic<f64> pitch = Atomic<f64>(440.0);
		self.keys = keys;
		self.pitch = pitch;
		self.tone = Tone(pitch);
	}

	@dsp public void process(AudioBlock block) {
		for message in self.keys.read(block) {
			if (message.kind == MIDIKind.NoteOn) { self.pitch.set(440.0 * Math.pow(2.0, (f64(message.note) - 69.0) / 12.0)); }
		}
		self.tone.process(block);
	}
}

/// A window that plays what a keyboard sends over a song, which the system shows.
View keyboardView(Commands commands, AudioEngine audio, MIDIEngine midi) {
	MIDIInput keys = midi.openInput();
	AudioStreamControls sound = audio.open(AudioStreamConfig(AudioEndpoint(), purpose = AudioPurpose.Instrument), Keys(keys.takeReader()));
	AudioPlayer song = audio.openFile("song.flac");
	NowPlaying shown = NowPlaying(commands, () => Track(song, "Song"));
	return UI.column([
		UI.button(commands.action("sound", "Sound", () => sound.toggle())),
		UI.items<MIDIDevice>(midi.inputs, (device) => UI.label(device.value.name), ItemLayout.Rows(28.0)),
		UI.label(f"{keys.deviceName} {keys.failure} {shown.failure}"),
	]);
}

void main() {
	AudioEngine audio = AudioEngine(records = true);
	MIDIEngine midi = MIDIEngine();
	UI.run((commands) => [
		UI.window("Player", 400, 400).body(playerView(commands, audio.openFile("song.flac"))),
		UI.window("Synth", 400, 400).body(synthView(commands, audio)),
		UI.window("Guitar", 400, 400).body(guitarView(commands, audio, "")),
		UI.window("Keyboard", 400, 400).body(keyboardView(commands, audio, midi)),
	]);
}
"""

# All of audio that has code of Apple's in it: streams, the question for the microphone, MIDI devices and the media keys.
SOUND = """import Library.Audio.Devices.{AudioEngine, AudioPlayer};
import Library.Audio.MIDIDevices.{MIDIEngine, MIDIInput};
import Library.Audio.NowPlaying.{NowPlaying, Track};
import Library.Commands.Commands;

void main() {
	AudioEngine audio = AudioEngine(records = true);
	MIDIEngine midi = MIDIEngine();
	MIDIInput keys = midi.openInput();
	AudioPlayer song = audio.openFile("song.flac");
	NowPlaying shown = NowPlaying(Commands(), () => Track(song, "Song"));
	Console.print(f"{keys.deviceName} {shown.failure}");
}
"""


def source() -> str:
    imports = APP
    for each in ONLY_TEST:
        imports = imports.replace(each, "")
    return imports + KEYBOARD + PLAYER + SYNTH + GUITAR + APPS


class AppTests(unittest.TestCase):
    def check(self, target: str, folder: Path, sdk: native_sdks.Sdk | real_headers.System | None, main: str = "", check_only: bool = True) -> None:
        package = folder / f"Studio-{target}"
        package.mkdir()
        (package / "btrc.toml").write_text(manifest(
            "Studio", "Library.Core", "Library.Audio", "Library.Audio.Devices", "Library.Audio.MIDIDevices", "Library.Audio.NowPlaying",
            "Library.Commands", "Library.System", "Library.UI"))
        (package / "Main.btrc").write_text(main or source())
        with mock.patch.dict(os.environ):
            os.environ.pop("SDKROOT", None)
            if sdk is not None:
                os.environ.update(SDKROOT=str(sdk.root), BTRC_CC=native_sdks._script(folder / "cc", list(sdk.compiler)))
            result = build(package, Path(STORE.name), jobs=2, target=target, check_only=check_only)
        self.assertEqual(result.diagnostics, [], result.diagnostics)

    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.folder = Path(holder.name).resolve()

    def test_android(self):
        self.check("android", self.folder, native_sdks.android_app(self, self.folder / "sdk"))

    def test_ios(self):
        self.check("ios", self.folder, native_sdks.apple(self, "iphoneos"))

    @unittest.skipUnless(sys.platform == "darwin", "needs Xcode")
    def test_the_c_for_sound_on_apples_systems_compiles(self):
        """A manifest can name a type for a block that the C of a program doesn't know, and only the C compiler finds that."""
        for target, sdk in ("macos", "macosx"), ("ios", "iphoneos"):
            with self.subTest(target):
                self.check(target, self.folder, native_sdks.apple(self, sdk), SOUND, check_only=False)

    def test_macos(self):
        self.check("macos", self.folder, None if here() == "macos" else native_sdks.apple(self, "macosx"))

    def test_linux(self):
        self.check("linux", self.folder, None if here() == "linux" else native_sdks.linux(self, "glibc", self.folder / "sdk"))

    def test_windows(self):
        with real_headers.system("windows", self) as windows:
            self.check("windows", self.folder, windows)

    def test_web(self):
        with real_headers.system("web", self) as web:
            self.check("web", self.folder, web)


if __name__ == "__main__":
    unittest.main()
