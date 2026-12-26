"""Sound in a page: apps with a window in Chrome, which plays into nothing here. A person clicks, and the test hears what the page plays.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_audio_web
"""

from __future__ import annotations

import math

from tests import web_chrome
from tests.test_audio_apps import APP, GUITAR, SYNTH
from tests.test_web_page import ChromeTest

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


class WebAudioTests(ChromeTest):
    def hear(self, title: str, source: str, *flags: str) -> web_chrome.Chrome:
        """Opens an app in a page and listens to it."""
        program = self.program(title, IMPORTS + source, *LIBRARIES)
        web_chrome.write_page(program, program.parent / "page")
        server = web_chrome.Server(program.parent / "page")
        self.addCleanup(server.close)
        chrome = web_chrome.Chrome(400, 400, 1.0, 600, *flags)
        self.addCleanup(chrome.close)
        chrome.send("Page.addScriptToEvaluateOnNewDocument", source=EAR)
        chrome.open(server.url)
        return chrome

    def text(self, chrome: web_chrome.Chrome, text: str) -> None:
        chrome.wait_for(f"document.body.innerText.includes({text!r})", 120)

    def assert_sine(self, samples: list[float], hertz: float) -> None:
        """A sine wave without a gap or a click, once it has faded in."""
        rate, loud = 44100, max(map(abs, samples))
        self.assertAlmostEqual(loud, 0.25, delta=0.01)
        steps = max(abs(b - a) for a, b in zip(samples, samples[1:], strict=False))
        self.assertLess(steps, 0.25 * math.tau * hertz / rate * 1.1)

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
""", "--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream")
        chrome.wait_for("document.querySelector('button') !== null", 120)
        chrome.click(*chrome.center("button"))
        self.text(chrome, "Default to Default")
        # Chrome's own microphone for tests beeps once a second.
        chrome.wait_for("heard.some((each) => Math.abs(each) > 0.1)", 60)
        # The one that asked the person is off, and only the stream's is open.
        self.assertEqual(chrome.ask("microphones.filter((each) => each.readyState === 'live').length"), 1)

    def test_a_no_of_the_person_is_said_in_the_window(self):
        chrome = self.hear("Refused", GUITAR + """
void main() {
	AudioEngine audio = AudioEngine(records = true);
	UI.run((commands) => [UI.window("Guitar", 400, 400).body(guitarView(commands, audio, ""))]);
}
""", "--use-fake-device-for-media-stream", "--deny-permission-prompts")
        chrome.wait_for("document.querySelector('button') !== null", 120)
        chrome.click(*chrome.center("button"))
        self.text(chrome, "This app may not record.")
