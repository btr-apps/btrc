"""The MIDI devices of a page in Chrome. The page gets devices of the test's in place of the browser's own, which are the machine's.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_midi_web
"""

from __future__ import annotations

import json

from tests import web_chrome
from tests.test_web_page import PageTest

# A keyboard, a synthesizer and the port of Linux that gives back what it gets. `answer` is what the person says, `sent` what the synthesizer
# got: the bytes, and how many milliseconds later it should play them. `plug` puts a device in, or pulls it out.
DEVICES = """
window.sent = [];
window.allow = null;
class Port extends EventTarget {
	constructor(id, name, type) { super(); Object.assign(this, { id, name, type, manufacturer: 'btrc', state: 'connected', connection: 'closed' }); }
	async open() { this.connection = 'open'; return this; }
	async close() { this.connection = 'closed'; return this; }
	play(...data) {
		if (this.connection !== 'open') return;
		const event = new Event('midimessage');
		Object.defineProperty(event, 'data', { value: new Uint8Array(data) });
		this.dispatchEvent(event);
	}
}
window.MIDIOutput = class extends Port {
	send(data, time) { sent.push([[...data], time === 0 ? 0 : time - performance.now()]); }
	clear() { sent.push('clear'); }
};
const access = Object.assign(new EventTarget(), {
	inputs: new Map([['keys', new Port('keys', 'Stage Piano', 'input')], ['loop', new Port('loop', 'Midi Through Port-0', 'input')]]),
	outputs: new Map([['synth', new MIDIOutput('synth', 'Synthesizer', 'output')]]),
});
window.keys = access.inputs.get('keys');
window.plug = (port, isIn) => { port.state = isIn ? 'connected' : 'disconnected'; access.dispatchEvent(new Event('statechange')); };
window.asked = [];
Navigator.prototype.requestMIDIAccess = function (wanted) {
	asked.push(wanted);
	return new Promise((done, failed) => { allow = (isAllowed) => isAllowed ? done(access) : failed(new DOMException('no', 'NotAllowedError')); });
};
"""

APP = """import Library.Audio.MIDIMessage;
import Library.Audio.MIDIDevices.{MIDIDevice, MIDIEngine, MIDIInput};
import Library.Commands.{Command, Commands};
import Library.Core.Concurrency.MainQueue;
import Library.Core.Reactive.{State, StateList};
import Library.Core.Time.Clock;
import Library.UI.View.{UI, View, Window};

string inputNames(IItems<MIDIDevice> items) {
	Vector<string> names = [];
	for each in items { names.push(each.name); }
	return string.join(names, ", ");
}

void main() {
	MIDIEngine midi = MIDIEngine();
	State<string> played = State<string>("nothing");
	MIDIInput keys = midi.openInput(heard = (message) => { played.value = f"{message.kind} {message.note}"; });
	MIDIOutput synth = midi.openOutput("synth");
	UI.run((commands) => {
		Command play = commands.action("play", "Play", () => {
			synth.send(MIDIMessage.noteOn(60, 1.0));
			synth.send(MIDIMessage.noteOff(60).at(Clock.monotonicNanos() + 400000000));
		});
		return [UI.window("MIDI", 400, 300).body(UI.column([
			UI.button(play), UI.label(f"{keys.state} {keys.deviceName} {keys.failure}"), UI.label(f"played {played.value}"),
			UI.label(inputNames(midi.inputs)),
		]))];
	});
}
"""

# The same without a window, in a program whose threads aren't the page's.
STEPS = """import Library.Audio.MIDIMessage;
import Library.Audio.MIDIDevices.{MIDIDevice, MIDIEngine, MIDIInput};
import Library.Core.Concurrency.MainQueue;
import Library.Core.Time.Clock;

void main() {
	MIDIEngine midi = MIDIEngine();
	Vector<string> played = [];
	MIDIInput keys = midi.openInput(heard = (message) => { played.push(f"{message.kind} {message.note} {Math.abs(Clock.monotonicNanos() - message.time) < 5000000000}"); });
	while (keys.state != MIDIState.Connected) { MainThread.waitForValues(1000000000); }
	Console.print(f"{keys.state} {keys.deviceName}");
	while (played.length < 2) { MainThread.waitForValues(1000000000); }
	Console.print(string.join(played, ", "));
	MIDIOutput synth = midi.openOutput("synth");
	while (synth.state != MIDIState.Connected) { MainThread.waitForValues(1000000000); }
	synth.send(MIDIMessage.noteOn(64, 1.0));
	Console.print("sent");
	while (keys.state != MIDIState.Waiting) { MainThread.waitForValues(1000000000); }
	Console.print(f"{keys.state}");
	midi.close(); // The note of the synthesizer ends.
	MainThread.waitForValues(300000000);
}
"""

LIBRARIES = "Library.Audio", "Library.Audio.MIDIDevices", "Library.Commands", "Library.System", "Library.UI"


class MIDITest(PageTest):
    """Opens a page with the test's devices."""

    def show(self, title: str, source: str, *libraries: str) -> web_chrome.Browser:
        program = self.program(title, source, *libraries)
        web_chrome.write_page(program, program.parent / "page")
        server = web_chrome.Server(program.parent / "page", isolated=self.device == "chrome")
        self.addCleanup(server.close)
        chrome = self.browser(400, 400, 1.0, 600)
        self.addCleanup(chrome.close)
        chrome.before(DEVICES)
        chrome.open(server.url)
        chrome.wait_for("allow !== null", 120)
        return chrome

    def sent(self, chrome: web_chrome.Browser) -> list:
        return json.loads(chrome.ask("JSON.stringify(sent)"))


class WindowTests(MIDITest):
    """An app with a window, which runs on the page's thread."""

    def text(self, chrome: web_chrome.Browser, text: str) -> None:
        chrome.wait_for(f"document.body.innerText.includes({text!r})", 120)

    def test_a_keyboard_plays_once_the_person_allows_it(self):
        chrome = self.show("Keys", APP, *LIBRARIES)
        self.text(chrome, "MIDIState.Waiting")
        self.assertEqual(json.loads(chrome.ask("JSON.stringify(asked)")), [{"sysex": False}])
        chrome.ask("allow(true)")
        self.text(chrome, "MIDIState.Connected Stage Piano")
        self.text(chrome, "Stage Piano, Midi Through Port-0")
        chrome.ask("keys.play(0x90, 60, 100)")
        self.text(chrome, "played MIDIKind.NoteOn 60")
        chrome.click(*chrome.center("button"))
        chrome.wait_for("sent.length === 2", 60)
        (on, now), (off, later) = self.sent(chrome)
        self.assertEqual((on, now, off[:2]), ([0x90, 60, 127], 0, [0x80, 60]))
        self.assertTrue(0 < later <= 400, later)
        chrome.ask("plug(keys, false)")
        self.text(chrome, "MIDIState.Waiting Stage Piano")
        chrome.ask("plug(keys, true)")
        self.text(chrome, "MIDIState.Connected Stage Piano")

    def test_a_no_of_the_person_is_said_in_the_window(self):
        chrome = self.show("Refused", APP, *LIBRARIES)
        chrome.ask("allow(false)")
        self.text(chrome, "MIDIState.Failed  this page may not use MIDI devices")
        self.assertEqual(chrome.ask("asked.length"), 1)


class ThreadTests(MIDITest):
    """A program with threads, whose devices are on the page's thread."""

    device = "chrome"

    def test_the_devices_of_the_page_play_into_a_program_beside_it(self):
        chrome = self.show("Beside", STEPS, *LIBRARIES[:2])
        chrome.ask("allow(true)")
        chrome.wait_lines(1)
        chrome.ask("keys.play(0x90, 60, 100)")
        chrome.ask("keys.play(0x80, 60, 0)")
        chrome.wait_lines(3)
        chrome.ask("plug(keys, false)")
        chrome.wait_lines(4)
        self.assertEqual((chrome.lines, chrome.errors), ([
            "MIDIState.Connected Stage Piano", "MIDIKind.NoteOn 60 true, MIDIKind.NoteOff 60 true", "sent", "MIDIState.Waiting"], []), chrome.told())
        chrome.wait_for("sent.length > 2", 60)
        sent = self.sent(chrome)
        self.assertEqual((sent[0], sent[1], sent[2][0][:2]), ([[0x90, 64, 127], 0], "clear", [0x80, 64]))
