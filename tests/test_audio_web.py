"""Sound in a page of Chrome, which plays into nothing here. A person clicks, and the test hears what the page plays.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_audio_web
"""

from __future__ import annotations

import itertools
import math
from pathlib import Path

from tests import web_chrome
from tests.test_audio_apps import APP, GUITAR, SYNTH
from tests.test_web_page import PageTest

# Hears what goes to a speaker: `heard` has the blocks of the first channel, without those before the ear was there, and `contexts` what
# plays them. `microphones` has what the page records with, each of which takes a while to open.
EAR = """
window.heard = [];
window.contexts = new Set();
window.microphones = [];
if (window.MediaDevices) {
	const open = MediaDevices.prototype.getUserMedia;
	MediaDevices.prototype.getUserMedia = async function (wanted) {
		const stream = await open.call(this, wanted);
		await new Promise((done) => setTimeout(done, 300));
		microphones.push(...stream.getTracks());
		return stream;
	};
}
const connect = AudioNode.prototype.connect;
AudioNode.prototype.connect = function (to, ...more) {
	if (to instanceof AudioDestinationNode) {
		contexts.add(this.context);
		const context = this.context, code = `registerProcessor('ear', class extends AudioWorkletProcessor {
			process([from]) { if (from[0]) this.port.postMessage(from[0].slice()); return true; }
		})`;
		context.audioWorklet.addModule(URL.createObjectURL(new Blob([code], { type: 'text/javascript' }))).then(() => {
			const ear = new AudioWorkletNode(context, 'ear');
			ear.port.onmessage = ({ data }) => heard.push(...data);
			connect.call(this, ear);
			connect.call(ear, to);
		});
	}
	return connect.call(this, to, ...more);
};
"""

IMPORTS = APP.replace("import Library.UI.Inspection;\n", "").replace("import Library.UI.ControlCatalog;\n", "").replace(
    "import Library.UI.Tree.{ControlHost, Session};\n", "") + """
import Library.Audio.Devices.{AudioBlock, AudioDevice, AudioEngine, AudioStream, AudioStreamControls, AudioStreamStatus};
import Library.Core.Concurrency.Atomic;
import Library.Core.Reactive.State;
"""

TONE = """
void main() {
	AudioEngine audio = AudioEngine();
	UI.run((commands) => {
		AudioStreamControls sound = audio.open(AudioStreamConfig(AudioEndpoint(), purpose = AudioPurpose.Instrument), Tone(Atomic<f64>(440.0)));
		sound.start();
		Command play = commands.action("play", "Play", () => sound.toggle());
		return [UI.window("Tone", 400, 300).body(UI.column([
			UI.button(play), UI.label(f"{sound.state} {sound.failure}"), UI.label(sound.status.outputName),
		]))];
	});
}
"""

LIBRARIES = "Library.Audio", "Library.Audio.Devices", "Library.Commands", "Library.System", "Library.UI"


# A program with threads and without a window. Each line that the page writes is a step of the test.
STEPS = """import Library.Audio.Devices.{AudioBlock, AudioDevice, AudioDeviceHost, AudioPurpose, AudioStream};
import Library.Core.Concurrency.Atomic;
import Library.Core.Time.Clock;
"""

DIRECT = """
void play(AudioStream sound) {
	sound.start();
	Console.print("started");
	while (sound.blockCount < 100) {
		Clock.sleepMillis(10);
	}
	Console.print("plays");
	// The program's memory gets longer while the sound plays.
	Vector<Vector<i64>> kept = [];
	for (i64 i = 0; i < 40; i += 1) {
		kept.push(Vector<i64>(1000000));
		for (i64 at = 0; at < 1000000; at += 512) {
			kept[i].push(at);
		}
		Clock.sleepMillis(10);
	}
	Console.print(f"grew {kept.length}");
	i64 before = sound.blockCount;
	while (sound.blockCount < before + 400) {
		Clock.sleepMillis(10);
	}
	i64 away = Math.abs(Clock.monotonicNanos() - sound.time.nanoseconds);
	Console.print(f"the clock is near: {away < 1000000000}");
	sound.stop();
	Console.print("stopped");
	Clock.sleepMillis(300);
	sound.start();
	i64 again = sound.blockCount;
	while (sound.blockCount < again + 100) {
		Clock.sleepMillis(10);
	}
	Console.print("again");
}

void main() {
	AudioDeviceHost host = AudioDeviceHost.system();
	Console.print(host.devices().length > 0);
	AudioStream sound = host.open(AudioStreamConfig(AudioEndpoint(), purpose = AudioPurpose.Instrument), Tone(Atomic<f64>(440.0)));
	try {
		play(sound);
	} finally {
		sound.close();
	}
	// The program ends while this one plays.
	spawn(() => {
		AudioStream left = AudioDeviceHost.system().open(AudioStreamConfig(AudioEndpoint()), Tone(Atomic<f64>(440.0)));
		try {
			left.start();
			Clock.sleepMillis(100000);
		} finally {
			left.close();
		}
	}).detach();
	Clock.sleepMillis(1000);
	Console.print("left playing");
}
"""


# A stream that plays what it hears.
AMPLIFIER = """
class Through implements IAudioCallback {
	Through() {}

	@dsp public void process(AudioBlock block) {
		for (i64 c = 0; c < block.outputs.length; c += 1) {
			if (block.inputs.length > 0) { block.outputs[c].copyFrom(block.inputs[0]); }
		}
	}
}

/// Opens the stream once the browser has opened the microphone.
AudioStream openOnce(AudioDeviceHost host) {
	while (true) {
		try {
			return host.open(AudioStreamConfig(AudioEndpoint(), AudioEndpoint(), purpose = AudioPurpose.Instrument), Through());
		} catch (AudioPermissionError refused) {
			throw refused;
		} catch (StateError opening) {
			Clock.sleepMillis(20);
		}
	}
}

void main() {
	AudioStream through = openOnce(AudioDeviceHost.system(records = true));
	try {
		through.start();
		while (through.blockCount < 1500) { Clock.sleepMillis(10); }
		Console.print("heard");
	} finally {
		through.close();
	}
}
"""

# One that doesn't come back for its microphone.
LEFT = """
void main() {
	AudioDeviceHost host = AudioDeviceHost.system(records = true);
	try {
		AudioStream early = host.open(AudioStreamConfig(AudioEndpoint(), AudioEndpoint()), Through());
		early.close();
	} catch (StateError opening) {
		Console.print(opening.message());
	}
	Clock.sleepMillis(100000);
}
"""

# One whose block breaks its own rule.
BROKEN = """
@noThrow @requires(rate > 1000000.0) @dsp f64 highOf(f64 rate) { return rate; }

class Broken implements IAudioCallback {
	Broken() {}

	@dsp public void process(AudioBlock block) { highOf(block.sampleRate); }
}

void main() {
	AudioStream broken = AudioDeviceHost.system().open(AudioStreamConfig(AudioEndpoint()), Broken());
	try {
		broken.start();
		Console.print("started");
		Clock.sleepMillis(100000);
	} finally {
		broken.close();
	}
}
"""


class SoundTest(PageTest):
    """Opens pages with sound, and listens to them."""
    def hear(self, title: str, source: str, microphone: str = "") -> web_chrome.Browser:
        """Opens an app in a page and listens to it."""
        return self.listen(self.program(title, IMPORTS + source, *LIBRARIES), microphone)

    def listen(self, program: Path, microphone: str = "") -> web_chrome.Browser:
        web_chrome.write_page(program, program.parent / "page")
        server = web_chrome.Server(program.parent / "page", isolated=self.device == "chrome")
        self.addCleanup(server.close)
        chrome = self.browser(400, 400, 1.0, 600, *self.browser.MICROPHONE.get(microphone, ()))
        self.addCleanup(chrome.close)
        chrome.before(EAR)
        chrome.open(server.url)
        return chrome

    def text(self, chrome: web_chrome.Browser, text: str) -> None:
        chrome.wait_for(f"document.body.innerText.includes({text!r})", 120)

    def assert_sine(self, samples: list[float], hertz: float) -> None:
        """A sine wave without a gap or a click, once it has faded in."""
        rate, loud = 44100, max(map(abs, samples))
        self.assertAlmostEqual(loud, 0.25, delta=0.01)
        steps = max(abs(b - a) for a, b in itertools.pairwise(samples))
        self.assertLess(steps, 0.25 * math.tau * hertz / rate * 1.1)


class WebAudioTests(SoundTest):
    """Apps with a window, which run on the page's thread."""

    def test_a_page_is_silent_until_a_click_and_then_plays_without_a_click(self):
        chrome = self.hear("Tone", SYNTH + TONE)
        self.text(chrome, "AudioStreamState.Interrupted")
        self.assertEqual(chrome.ask("heard.filter((each) => each !== 0).length"), 0)
        chrome.click(300, 280)
        self.text(chrome, "AudioStreamState.Running")
        self.text(chrome, "Default")
        chrome.wait_for("heard.length > 48000", 60)
        self.assert_sine(chrome.ask("heard"), 440.0)
        chrome.click(*chrome.center("button"))
        self.text(chrome, "AudioStreamState.Stopped")
        # It fades out, and then the browser's audio thread rests.
        chrome.wait_for("[...contexts].every((each) => each.state === 'suspended') && Math.abs(heard.at(-1)) < 0.001", 60)
        heard = chrome.ask("heard")
        self.assert_sine(heard, 440.0)
        chrome.click(*chrome.center("button"))
        self.text(chrome, "AudioStreamState.Running")
        chrome.wait_for(f"heard.length > {len(heard) + 4800}", 60)
        self.assert_sine(chrome.ask("heard"), 440.0)

    def test_a_guitar_amplifier_hears_the_microphone_that_the_browser_allows(self):
        chrome = self.hear("Guitar", GUITAR + """
void main() {
	AudioEngine audio = AudioEngine(records = true);
	UI.run((commands) => [UI.window("Guitar", 400, 400).body(guitarView(commands, audio, ""))]);
}
""", microphone="allowed")
        chrome.wait_for("document.querySelector('button') !== null", 120)
        chrome.click(*chrome.center("button"))
        self.text(chrome, "Default to Default")
        # The browser's own microphone for tests beeps once a second in Chrome, and hums in Firefox.
        chrome.wait_for("heard.some((each) => Math.abs(each) > 0.1)", 60)
        # The one that asked the person is off, and only the stream's is open.
        self.assertEqual(chrome.ask("microphones.filter((each) => each.readyState === 'live').length"), 1)

    def test_a_no_of_the_person_is_said_in_the_window(self):
        chrome = self.hear("Refused", GUITAR + """
void main() {
	AudioEngine audio = AudioEngine(records = true);
	UI.run((commands) => [UI.window("Guitar", 400, 400).body(guitarView(commands, audio, ""))]);
}
""", microphone="refused")
        chrome.wait_for("document.querySelector('button') !== null", 120)
        chrome.click(*chrome.center("button"))
        self.text(chrome, "This app may not record.")


class WebAudioThreadTests(SoundTest):
    """A program with threads: the browser's audio thread calls it for each block."""

    device = "chrome"

    def test_the_sound_goes_on_while_the_page_is_busy_and_the_memory_grows(self):
        chrome = self.listen(self.program("Direct", STEPS + SYNTH[SYNTH.index("class Tone"):SYNTH.index("/// The switch of one device")] + DIRECT, *LIBRARIES[:4]))
        chrome.wait_lines(2)
        self.assertEqual((chrome.lines, chrome.errors), (["true", "started"], []), chrome.told())
        self.assertEqual(chrome.ask("heard.filter((each) => each !== 0).length"), 0)
        chrome.click(300, 280)
        chrome.wait_lines(3)
        # The page does nothing else for a second, and the program and its sound go on.
        before = chrome.ask("heard.length")
        chrome.ask("(() => { const end = performance.now() + 1000; while (performance.now() < end) {} })()")
        chrome.wait_for(f"heard.length > {before + 30000}", 60)
        chrome.wait_lines(6)
        self.assert_sine(chrome.ask("heard"), 440.0)
        self.assertEqual(chrome.lines[2:6], ["plays", "grew 40", "the clock is near: true", "stopped"], chrome.told())
        chrome.wait_lines(8)
        chrome.wait_for("[...contexts].every((each) => each.state !== 'running') || Math.abs(heard.at(-1)) < 0.001", 60)
        self.assertEqual((chrome.lines[6:], chrome.errors), (["again", "left playing"], []), chrome.told())
        self.assert_sine(chrome.ask("heard"), 440.0)

    def test_what_the_microphone_hears_is_played(self):
        chrome = self.listen(self.program("Through", STEPS + AMPLIFIER, *LIBRARIES[:4]), microphone="allowed")
        chrome.wait_for("microphones.length === 1", 60)
        chrome.click(300, 280)
        chrome.wait_lines(1)
        self.assertEqual((chrome.lines, chrome.errors), (["heard"], []), chrome.told())
        # The browser's own microphone for tests beeps once a second in Chrome, and hums in Firefox.
        self.assertGreater(chrome.ask("heard.reduce((most, each) => Math.max(most, Math.abs(each)), 0)"), 0.1)
        # The program tried again and again until the microphone was open, and the browser was asked once.
        self.assertEqual(chrome.ask("microphones.length"), 1)

    def test_a_microphone_that_no_stream_takes_is_let_go(self):
        through = AMPLIFIER[:AMPLIFIER.index("/// Opens the stream once")]
        chrome = self.listen(self.program("Left", STEPS + through + LEFT, *LIBRARIES[:4]), microphone="allowed")
        chrome.wait_lines(1)
        self.assertEqual((chrome.lines, chrome.errors), (["the browser is opening 'Default'"], []), chrome.told())
        chrome.wait_for("microphones.length === 1 && microphones[0].readyState === 'live'", 60)
        chrome.wait_for("microphones[0].readyState === 'ended'", 60)

    def test_an_error_in_a_block_ends_the_program_with_its_text(self):
        chrome = self.listen(self.program("Broken", STEPS + BROKEN, *LIBRARIES[:4]))
        chrome.wait_lines(1)
        chrome.click(300, 280)
        chrome.wait_lines(2)  # Or until the first error.
        self.assertEqual(chrome.lines, ["started"], chrome.told())
        self.assertIn("rate > 1000000.0", " ".join(chrome.errors))
