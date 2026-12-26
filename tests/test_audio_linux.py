"""Audio on Linux, live and without a sound card: a PipeWire daemon of the test's own with virtual devices, and ALSA on files.

The user's session is never touched: the daemon has its own runtime folder, and its devices are PipeWire's null sinks.

From the repository root:
    nix develop -c python3 -B -m unittest tests/test_audio_linux.py
"""

from __future__ import annotations

import array
import contextlib
import glob
import os
import re
import shutil
import subprocess
import sys
import time
import tomllib
import unittest
import unittest.mock
from collections.abc import Iterator
from pathlib import Path
from tempfile import TemporaryDirectory

from btrc.build import build
from tests import native_sdks
from tests.test_audio_devices import IMPORTS, Program

PIPEWIRE = "/nix/store/*-pipewire-1*/bin/pipewire"
WIREPLUMBER = "/nix/store/*-wireplumber-0*/bin/wireplumber"

# A sink and a source on clocks of their own, and the two halves of one card.
NODES = {
    "test-sink": "media.class = Audio/Sink audio.position = [ FL FR ]",
    "test-source": "media.class = Audio/Source/Virtual audio.rate = 44100 audio.position = [ FL FR ]",
    "card-out": "media.class = Audio/Sink device.id = 77 audio.position = [ AUX0 AUX1 AUX2 AUX3 ]",
    "card-in": "media.class = Audio/Source/Virtual device.id = 77 audio.position = [ AUX0 AUX1 AUX2 AUX3 ]",
}
MODULES = ("protocol-native", "metadata", "spa-node-factory", "client-node", "adapter", "link-factory", "access")


def newest(test: unittest.TestCase, pattern: str) -> Path:
    """The program of the latest version among those in the Nix store that match."""
    found = [Path(path) for path in glob.glob(pattern)]
    if not found:
        native_sdks._missing(test, f"program in its Nix store ({pattern})")
    # /nix/store/<hash>-pipewire-1.6.11/bin/pipewire
    return max(found, key=lambda path: [int(number) for number in re.findall(r"\d+", path.parts[3].partition("-")[2])])


def node(name: str) -> str:
    return f'{{ factory.name = support.null-audio-sink node.name = {name} node.description = "{name}" {NODES[name]} object.linger = true }}'


CONFIGURATION = "\n".join([
    "context.properties = { core.daemon = true core.name = pipewire-0 support.dbus = false default.clock.rate = 48000",
    "  default.clock.allowed-rates = [ 44100 48000 ] default.clock.quantum = 512 default.clock.min-quantum = 64 }",
    "context.spa-libs = { audio.convert.* = audioconvert/libspa-audioconvert audio.adapt = audioconvert/libspa-audioconvert",
    "  support.* = support/libspa-support }",
    f"context.modules = [ {' '.join(f'{{ name = libpipewire-module-{m} }}' for m in MODULES)} ]",
    f"context.objects = [ {{ factory = metadata args = {{ metadata.name = default }} }} "
    f"{' '.join(f'{{ factory = adapter args = {node(n)} }}' for n in NODES)} ]", ""])

# The session manager leaves the real sound cards, Bluetooth and cameras alone.
SESSION = "wireplumber.profiles = { main = { hardware.audio = disabled hardware.bluetooth = disabled hardware.video-capture = disabled } }\n"

# Plays a level of its own on each channel, and counts the blocks in which every input channel has the level of the output
# channel that it is wired to. `rounds` makes every 40th block late.
LEVELS = """
import Library.Core.Concurrency.Atomic;

/// What main reads of the blocks that `Levels` got, and how much work every 40th of them does.
class Tally {
	private const Atomic<i64> matched = Atomic<i64>(0);
	private const Atomic<i64> delayed = Atomic<i64>(0);
	private const Atomic<i64> work = Atomic<i64>(0);
	public Tally() {}

	@dsp @send public i64 heard { get => self.matched.get(); }
	@dsp @send public i64 late { get => self.delayed.get(); }
	@dsp @send public i64 rounds { get => self.work.get(); set { self.work.set(value); } }
	@dsp @send public void addHeard() { self.matched.add(1); }
	@dsp @send public void addLate() { self.delayed.add(1); }
}

class Levels implements IAudioCallback {
	private const Tally tally;
	private i64 calls = 0;
	private f64 made = 0.0;

	public Levels(Tally tally) { self.tally = tally; }

	@dsp public void process(AudioBlock block) {
		Vector<MemoryRange<f32>> outputs = block.outputs;
		Vector<MemoryRange<f32>> inputs = block.inputs;
		for (i64 c = 0; c < outputs.length; c += 1) {
			outputs[c].fill(f32(c + 1) * 0.1);
		}
		i64 right = 0;
		for (i64 c = 0; c < inputs.length; c += 1) {
			MemoryRange<f32> samples = inputs[c];
			i64 last = block.frames - 1;
			if (last >= 0 && last < samples.length && Math.abs(f64(samples[last]) - f64(c + 1) * 0.1) < 0.0001) {
				right += 1;
			}
		}
		if (inputs.length > 0 && right == inputs.length) {
			self.tally.addHeard();
		}
		self.calls += 1;
		i64 rounds = self.tally.rounds;
		if (rounds > 0 && self.calls % 40 == 0) {
			self.tally.addLate();
			self.made += work(rounds);
		}
	}
}

@dsp f64 work(i64 rounds) {
	f64 x = 0.5;
	for (i64 i = 0; i < rounds; i += 1) {
		x = x * 0.999 + 0.0001 * f64(i & 7);
	}
	return x;
}

/// How many rounds of `work` this machine does in a second.
f64 workSpeed() {
	f64 fastest = 0.0;
	for (i64 i = 0; i < 5; i += 1) {
		i64 start = Clock.monotonicNanos();
		if (work(4000000) > 0.0) {
			fastest = Math.max(fastest, 4000000.0 * 1000000000.0 / f64(Clock.monotonicNanos() - start));
		}
	}
	return fastest;
}

/// Updates `host` until `done` is true, for at most five seconds.
bool waitFor(AudioDeviceHost host, Function<bool()> done) {
	for (i64 i = 0; i < 250; i += 1) {
		host.update();
		if (done()) {
			return true;
		}
		Clock.sleepMillis(20);
	}
	return false;
}
"""


# The structs that the binding has from PipeWire, each with all of its fields.
PIPEWIRE_STRUCTS = {
    "pw_time": "now rate.num rate.denom ticks delay queued buffered queued_buffers avail_buffers size",
    "pw_buffer": "buffer user_data size requested time",
    "spa_buffer": "n_metas n_datas metas datas",
    "spa_data": "type flags fd mapoffset maxsize data chunk",
    "spa_chunk": "offset size stride flags",
    "spa_dict": "flags n_items items",
    "spa_dict_item": "key value",
    "spa_pod": "size type",
    "spa_hook": "link cb removed priv",
}

@unittest.skipUnless(sys.platform.startswith("linux"), "PipeWire and ALSA are Linux's")
class PipeWireTests(Program):
    @contextlib.contextmanager
    def daemon(self) -> Iterator[None]:
        """Runs PipeWire and its session manager for this test alone. `$PIPEWIRE_PID` is the daemon's process."""
        pipewire, wireplumber = newest(self, PIPEWIRE), newest(self, WIREPLUMBER)
        with TemporaryDirectory() as raw, contextlib.ExitStack() as running:
            folder = Path(raw)
            (folder / "test.conf").write_text(CONFIGURATION)
            (folder / "wireplumber/wireplumber.conf.d").mkdir(parents=True)
            (folder / "wireplumber/wireplumber.conf.d/test.conf").write_text(SESSION)
            own = {"XDG_RUNTIME_DIR": raw, "PIPEWIRE_RUNTIME_DIR": raw, "XDG_STATE_HOME": raw, "XDG_CONFIG_HOME": raw,
                   "XDG_DATA_DIRS": str(wireplumber.parents[1] / "share"), "PATH": f"{pipewire.parent}:{os.environ['PATH']}"}
            environment = {k: v for k, v in os.environ.items() if k != "DBUS_SESSION_BUS_ADDRESS"} | own
            for command in ([pipewire, "-c", folder / "test.conf"], [wireplumber]):
                process = subprocess.Popen(command, env=environment | {"HOME": raw}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                running.callback(process.wait)
                running.callback(process.kill)
                own.setdefault("PIPEWIRE_PID", str(process.pid))
                time.sleep(1)
            with unittest.mock.patch.dict(os.environ, own):
                yield

    def test_a_card_that_plays_and_records_runs_in_one_callback(self):
        with self.daemon():
            # Older session managers make what a sink plays the default input, which is no input of a device.
            subprocess.run(["pw-metadata", "0", "default.configured.audio.source", '{ "name": "test-source" }', "Spa:String:JSON"],
                           check=True, timeout=10, stdout=subprocess.DEVNULL)
            for channel in range(4):
                subprocess.run(["pw-link", f"card-out:monitor_AUX{channel}", f"card-in:input_AUX{channel}"], check=True, timeout=10)
            lines = self.run_lines(LEVELS + """
void main() {
	AudioDeviceHost host = AudioDeviceHost.system();
	for device in host.devices() {
		Console.print(f"{device.id} {device.inputs.count} {device.outputs.count} {device.outputs.isDefault} {device.inputs.isDefault}");
	}
	Tally levels = Tally();
	AudioStream stream = host.open(AudioStreamConfig(AudioEndpoint("card-out"), AudioEndpoint("card-in"), bufferFrames = 256), Levels(levels));
	try {
		stream.start();
		bool arrived = waitFor(host, () => levels.heard > 100);
		Console.print(f"{stream.sampleRate} {stream.bufferFrames} {stream.conversions.length} {arrived} {stream.blockCount - levels.heard < 60}");
	} finally {
		stream.close();
	}
}
""")
        self.assertEqual(lines, ["test-sink 0 2 true false", "test-source 2 0 false true", "card-out 0 4 false false",
                                 "card-in 4 0 false false", "48000 256 0 true true"])

    def test_each_block_that_the_graph_gets_too_late_is_one_xrun(self):
        with self.daemon():
            lines = self.run_lines(LEVELS + """
void main() {
	f64 speed = workSpeed();
	AudioDeviceHost host = AudioDeviceHost.system();
	for each in ["test-sink", "card-out"] {
		AudioEndpoint? input = each == "card-out" ? AudioEndpoint("card-in") : null;
		string result = "";
		// Another program can make a block late as well, and PipeWire can leave out one on its own, so there are three tries.
		for (i64 i = 0; i < 3 && result != "as many"; i += 1) {
			Tally levels = Tally();
			AudioStream stream = host.open(AudioStreamConfig(AudioEndpoint(each), input, bufferFrames = 256), Levels(levels));
			try {
				stream.start();
				Clock.sleepMillis(500);
				i64 without = stream.xrunCount;
				stream.stop();
				levels.rounds = i64(speed * 4.0 * 256.0 / stream.sampleRate);
				stream.start();
				Clock.sleepMillis(1500);
				stream.stop();
				i64 late = levels.late;
				i64 counted = stream.xrunCount - without;
				result = without == 0 && late > 3 && counted == late ? "as many" : f"{without} before, {late} late, {counted} counted";
			} finally {
				stream.close();
			}
		}
		Console.print(result);
	}
}
""")
        self.assertEqual(lines, ["as many", "as many"])

    def test_two_clocks_an_unplugged_input_a_new_default_and_the_end_of_the_daemon(self):
        with self.daemon():
            lines = self.run_lines("import Library.System.Env;\nimport Library.System.Process;\n" + LEVELS + """
string plays(AudioStream stream) {
	AudioDevice? output = stream.output;
	return output == null ? "" : output.id;
}

void tell(string program, Vector<string> arguments) {
	Process.run(program, arguments, timeoutMs = 10000);
}

void change(AudioDeviceHost host, AudioStream bridged, AudioStream follower) {
	bridged.start();
	follower.start();
	Console.print(f"{waitFor(host, () => bridged.blockCount > 100)} {string.join(bridged.conversions, "; ")}");

	tell("pw-cli", ["destroy", "test-source"]);
	Console.print(f"{waitFor(host, () => bridged.state == AudioStreamState.Failed)} {follower.state == AudioStreamState.Running}");
	tell("pw-cli", ["create-node", "adapter", "SOURCE"]);
	i64 before = bridged.blockCount;
	Console.print(f"{waitFor(host, () => bridged.state == AudioStreamState.Running && bridged.blockCount > before + 20)}");

	tell("pw-metadata", ["0", "default.configured.audio.sink", "{ \\"name\\": \\"card-out\\" }", "Spa:String:JSON"]);
	Console.print(f"{waitFor(host, () => plays(follower) == "card-out")} {plays(bridged)}");
	i64 moved = follower.blockCount;
	Console.print(f"{waitFor(host, () => follower.blockCount > moved + 20)}");

	tell("kill", ["-9", Env.get("PIPEWIRE_PID") || ""]);
	Console.print(f"{waitFor(host, () => follower.state == AudioStreamState.Failed && bridged.state == AudioStreamState.Failed)} {host.devices().length}");
}

void main() {
	AudioDeviceHost host = AudioDeviceHost.system();
	AudioStreamConfig both = AudioStreamConfig(AudioEndpoint("test-sink"), AudioEndpoint("test-source"), bufferFrames = 256);
	AudioStream bridged = host.open(both, Levels(Tally()));
	try {
		AudioStream follower = host.open(AudioStreamConfig(AudioEndpoint()), Levels(Tally()));
		try {
			change(host, bridged, follower);
		} finally {
			follower.close();
		}
	} finally {
		bridged.close();
	}
}
""".replace("SOURCE", node("test-source").replace('"', '\\"')))
        self.assertEqual(lines, ["true the input has a clock of its own and is resampled to the output's", "true true", "true",
                                 "true test-sink", "true", "true 0"])

    def test_exclusive_means_alone_and_a_stream_says_what_it_is(self):
        with self.daemon():
            lines = self.run_lines("import Library.Audio.Devices.AudioPurpose;\nimport Library.System.Process;\n" + LEVELS + """
string refusal(AudioDeviceHost host, f64 rate) {
	try {
		AudioStreamConfig alone = AudioStreamConfig(AudioEndpoint("test-sink"), sampleRate = rate, exclusive = true);
		host.open(alone, Levels(Tally())).close();
		return "opened";
	} catch (IError e) {
		return "refused";
	}
}

void main() {
	AudioDeviceHost host = AudioDeviceHost.system();
	AudioStreamConfig radio = AudioStreamConfig(AudioEndpoint("test-sink"), name = "The radio", purpose = AudioPurpose.Voice);
	AudioStream first = host.open(radio, Levels(Tally()));
	try {
		first.start();
		string graph = Process.run("pw-dump", [], timeoutMs = 10000).stdout;
		for property in ["\\"media.name\\": \\"The radio\\"", "\\"media.role\\": \\"Communication\\"", "\\"application.name\\""] {
			Console.print(graph.contains(property) ? "told" : property);
		}
		Console.print(refusal(host, 48000.0));
	} finally {
		first.close();
	}
	Console.print(f"{refusal(host, 48000.0)} {refusal(host, 96000.0)}");
}
""")
        # The daemon allows 44100 and 48000 Hz.
        self.assertEqual(lines, ["told", "told", "told", "refused", "opened refused"])

    def test_a_program_that_did_not_look_for_long_makes_a_new_picture_and_its_stream_plays_on(self):
        with self.daemon(), TemporaryDirectory() as raw, unittest.mock.patch.dict(os.environ, native_sdks.host_audio(self, Path(raw))):
            package = Path(raw) / "Devices"
            shutil.copytree(Path(__file__).parents[1] / "stdlib/Audio/Devices", package, ignore=shutil.ignore_patterns("build"))
            (package / "Main.btrc").write_text(IMPORTS + """import Library.Audio.Devices.PipeWireBackend;
import Library.Audio.Devices.PipeWireGraph;
import Library.System.Process;
""" + LEVELS + """
void flood(PipeWireBackend backend, AudioDeviceHost host, AudioStream stream) {
	stream.start();
	PipeWireGraph before = backend.graph;
	i64 version = backend.deviceVersion();
	for (i64 i = 0; i < 100; i += 1) {
		Process.run("pw-metadata", ["0", f"test.{i}", "1"], timeoutMs = 10000);
	}
	Console.print(f"{before.isOutdated} {backend.deviceVersion() > version} {backend.devices().length} {backend.graph === before} {backend.graph.isOutdated}");
	i64 blocks = stream.blockCount;
	Console.print(f"{waitFor(host, () => stream.blockCount > blocks + 20)} {stream.state == AudioStreamState.Running}");
}

void main() {
	PipeWireBackend backend = PipeWireBackend();
	// Room for what the daemon has at the start, but not for a hundred settings more.
	backend.graph = PipeWireGraph.open(backend.news, 64);
	AudioDeviceHost host = AudioDeviceHost.withBackend(backend);
	AudioStreamConfig config = AudioStreamConfig(AudioEndpoint("test-sink"), bufferFrames = 256);
	AudioStream stream = host.open(config, Levels(Tally()));
	try {
		flood(backend, host, stream);
	} finally {
		stream.close();
	}
}
""")
            built = build(package, Path(raw) / "store", jobs=2)
            self.assertEqual(built.diagnostics, [], built.diagnostics)
            ran = subprocess.run([built.executable], capture_output=True, text=True, timeout=120)
        self.assertEqual((ran.returncode, ran.stdout.splitlines()), (0, ["true true 4 false false", "true true"]), ran.stderr)


# PipeWire's own code for a format with 0 to 64 channels, the numbers of each one a line.
PIPEWIRES_BUILDER = """#include <stdio.h>
#include <spa/param/audio/format-utils.h>

int main(void) {
	uint32_t places[64];
	for (uint32_t count = 0; count <= 64; count++) {
		uint32_t words[128] = { 0 };
		struct spa_pod_builder builder = SPA_POD_BUILDER_INIT(words, sizeof words);
		struct spa_pod_frame frame;
		spa_pod_builder_push_object(&builder, &frame, SPA_TYPE_OBJECT_Format, SPA_PARAM_EnumFormat);
		spa_pod_builder_prop(&builder, SPA_FORMAT_mediaType, 0);
		spa_pod_builder_id(&builder, SPA_MEDIA_TYPE_audio);
		spa_pod_builder_prop(&builder, SPA_FORMAT_AUDIO_rate, 0);
		spa_pod_builder_int(&builder, 44100);
		spa_pod_builder_prop(&builder, SPA_FORMAT_AUDIO_position, 0);
		spa_pod_builder_array(&builder, 4, SPA_TYPE_Id, count, places);
		spa_pod_builder_pop(&builder, &frame);
		for (uint32_t i = 0; i < builder.state.offset / 4; i++) printf("%u ", words[i]);
		printf("\\n");
		if (count < 64) places[count] = count + 3;
	}
}
"""


@unittest.skipUnless(sys.platform.startswith("linux"), "PipeWire and ALSA are Linux's")
class PipeWireHeaderTests(Program):
    """What the package says itself in place of PipeWire's headers, against the headers of the version that is here."""

    def output(self, source: str, folder: Path) -> list[str]:
        headers = native_sdks._found(native_sdks.PIPEWIRE) or native_sdks._missing(self, "PipeWire headers in its Nix store")
        (folder / "said.c").write_text(source)
        subprocess.run([os.environ.get("BTRC_CC", "cc"), "-w", "-D_GNU_SOURCE", "-isystem", headers / "pipewire-0.3", "-isystem",
                        headers / "spa-0.2", "said.c", "-o", "said"], cwd=folder, check=True, timeout=120)
        return subprocess.run([folder / "said"], capture_output=True, text=True, timeout=20, check=True).stdout.splitlines()

    def test_a_format_has_the_bytes_of_pipewires_own_code(self):
        with TemporaryDirectory() as raw:
            theirs = self.output(PIPEWIRES_BUILDER, Path(raw))
        ours = self.run_lines("""import Library.Audio.Devices.PipeWirePod;
import Library.Audio.Devices.Linux.RawPipeWire;

PipeWirePod described(i64 most, Vector<u32> places) {
	PipeWirePod pod = PipeWirePod(most, SPA_TYPE_OBJECT_Format(), SPA_PARAM_EnumFormat());
	pod.addId(SPA_FORMAT_mediaType(), SPA_MEDIA_TYPE_audio());
	pod.addInt(SPA_FORMAT_AUDIO_rate(), 44100);
	pod.addIds(SPA_FORMAT_AUDIO_position(), places);
	pod.finish();
	return pod;
}

void main() {
	Vector<u32> places = [];
	for (i64 count = 0; count <= 64; count += 1) {
		PipeWirePod pod = described(64, places);
		string line = "";
		for (i64 i = 0; i < pod.count; i += 1) {
			line += f"{pod.pairs[i].size} {pod.pairs[i].type} ";
		}
		Console.print(line);
		places.push(u32(count + 3));
	}
	try {
		described(20, places);
	} catch (StateError error) {
		Console.print(error.message());
	}
}
""", "Library.Audio.Devices.Linux")
        self.assertEqual(len(theirs), 65)
        self.assertEqual(ours, [*theirs, "PipeWire's description of the format has no room"])

    def test_the_declarations_in_the_package_are_those_of_the_header(self):
        """Every field that the binding reads or calls is where the header has it, and every constant has its value."""
        package = Path(__file__).resolve().parents[1] / "stdlib/Audio/Devices/Linux"
        entry = next(each for each in tomllib.loads((package / "btrc.toml").read_text())["native"]["bindings"]
                     if each["module"].endswith("RawPipeWire"))
        declared = tomllib.loads((package / "pipewire.toml").read_text())
        sizes = [f"struct {name}" for name in PIPEWIRE_STRUCTS]
        fields = [(f"struct {name}", field) for name, each in PIPEWIRE_STRUCTS.items() for field in each.split()] + [
            ("struct spa_interface", "cb.funcs"), ("struct spa_interface", "cb.data"),
            ("struct pw_core_methods", "get_registry"), ("struct pw_registry_methods", "bind")]
        numbers = [name for name in entry["symbols"] if name.isupper() or name.startswith("SPA_")]
        body = "#include <stdio.h>\n#include <stddef.h>\nint main(void) {\n" + "".join(
            f'\tprintf("{name} %lld\\n", (long long)({value}));\n' for name, value in (
                *((name, name) for name in numbers), *((f"sizeof {name}", f"sizeof({name})") for name in sizes),
                *((f"{name} {field}", f"offsetof({name}, {field})") for name, field in fields))) + "}\n"
        with TemporaryDirectory() as raw:
            includes = "".join(f"#include <{name}>\n" for name in entry["sdk-header"])
            theirs = self.output(includes + body, Path(raw))
            ours = self.output("#include <stddef.h>\n#include <stdint.h>\n" + "\n".join(declared.values()) + "\n" + body, Path(raw))
        self.assertGreater(len(theirs), 60)
        self.assertEqual(ours, theirs)
        # Both methods are in every table of functions, so no version of an object is too old for them.
        core = (native_sdks._found(native_sdks.PIPEWIRE) / "pipewire-0.3/pipewire/core.h").read_text()
        for method in ("get_registry", "bind"):
            self.assertRegex(core, rf"\b{method},\s*0,")


@unittest.skipUnless(sys.platform.startswith("linux"), "PipeWire and ALSA are Linux's")
class AlsaTests(Program):
    def test_input_and_output_of_one_device_go_through_the_callback_in_order(self):
        with TemporaryDirectory() as raw:
            folder = Path(raw)
            recorded = array.array("f", (sign * n / 100000 for n in range(1, 60001) for sign in (1, -1)))
            (folder / "in").write_bytes(recorded.tobytes())
            # ALSA's file plugin over its null device: no sound card, and no microphone.
            (folder / "asound.conf").write_text(
                "pcm.nothing { type null }\npcm.files { type asym\n"
                f'  playback.pcm {{ type file slave.pcm nothing file "{raw}/out" format raw }}\n'
                f'  capture.pcm {{ type file slave.pcm nothing file "/dev/null" infile "{raw}/in" format raw }} }}\n')
            with unittest.mock.patch.dict(os.environ, {"ALSA_CONFIG_PATH": f"{raw}/asound.conf"}):
                lines = self.run_lines("""import Library.Core.Concurrency.Atomic;
import Library.Audio.Devices.ALSABackend;

/// Plays what it records, the two channels exchanged.
class Swap implements IAudioCallback {
	private const Atomic<i64> frames;

	public Swap(Atomic<i64> frames) { self.frames = frames; }

	@dsp public void process(AudioBlock block) {
		Vector<MemoryRange<f32>> outputs = block.outputs;
		Vector<MemoryRange<f32>> inputs = block.inputs;
		i64 frames = block.frames;
		for (i64 c = 0; c < outputs.length; c += 1) {
			i64 from = inputs.length - 1 - c;
			if (from >= 0 && from < inputs.length) {
				outputs[c].tryCopyRange(0, inputs[from], 0, frames);
			}
		}
		self.frames.add(frames);
	}
}

/// ALSA with one device, which no sound card has.
class FileBackend implements IAudioDeviceBackend {
	ALSABackend alsa = ALSABackend();

	@realtime public AudioBackendKind kind { get => AudioBackendKind.ALSA; }
	public string name { get => self.alsa.name; }

	public Vector<AudioDevice> devices() {
		// The file device plays at either rate. A device that offers only 48000 Hz would need a conversion.
		AudioDeviceChannels pair = AudioDeviceChannels(["1", "2"], [48000.0, 47952.05], 48000.0, 256, 64, 4096, true);
		return [AudioDevice("files", "files", pair, pair)];
	}

	public i64 deviceVersion() {
		return 1;
	}

	public bool runsTogether(DeviceRequest request) {
		return self.alsa.runsTogether(request);
	}

	public DeviceStream open(DeviceRequest request) {
		return self.alsa.open(request);
	}
}

void main() {
	Atomic<i64> frames = Atomic<i64>(0);
	// ALSA counts in whole frames a second. Film's 47952.05 Hz is 47952 for it.
	AudioStreamConfig odd = AudioStreamConfig(AudioEndpoint(), sampleRate = 47952.05);
	AudioStream film = AudioDeviceHost.withBackend(FileBackend()).open(odd, Swap(frames));
	try {
		Console.print(f"{film.sampleRate} {film.conversions.length}");
	} finally {
		film.close();
	}
	AudioStreamConfig both = AudioStreamConfig(AudioEndpoint(), AudioEndpoint(), bufferFrames = 256);
	AudioStream stream = AudioDeviceHost.withBackend(FileBackend()).open(both, Swap(frames));
	try {
		i64 primed = stream.outputLatency;
		stream.start();
		while (frames.get() < 50000 && stream.state == AudioStreamState.Running) {
			Clock.sleepMillis(1);
		}
		stream.stop();
		Console.print(f"{stream.bufferFrames} {primed} {stream.outputLatency} {stream.conversions.length} {frames.get() >= 50000}");
	} finally {
		stream.close();
	}
}
""")
            played = array.array("f")
            whole = (folder / "out").read_bytes()
            played.frombytes(whole[:len(whole) // 8 * 8])
        self.assertEqual(lines[0], "47952.05 0")
        block, primed, latency, conversions, enough = lines[1].split()
        # The null device drains immediately. Only the latency before start counts the silence queued for duplex startup.
        self.assertEqual([block, latency, conversions, enough], ["256", "0", "0", "true"])
        start = 2 * int(primed)
        self.assertGreater(start, 0)
        self.assertEqual(set(played[:start]), {0.0})
        # Skip the 10 ms fade-in and check every later frame in order.
        self.assertEqual([-v for v in played[start + 960:start + 80000]], list(recorded[960:80000]))


    def test_the_kernel_says_when_a_card_comes_or_goes(self):
        # A folder in place of /dev/snd, which only the kernel may change.
        self.assertEqual(self.run_lines("""import Library.Audio.Devices.ALSABackend;
import Library.Core.Concurrency.Atomic;
import Library.System.{Directory, File};

/// Waits until something was told, and the number of times that this program saw it doesn't matter.
bool isTold(Atomic<i64> events) {
	i64 end = Clock.monotonicNanos() + 10000000000;
	while (events.get() == 0 && Clock.monotonicNanos() < end) { Clock.sleepMillis(1); }
	Clock.sleepMillis(20);
	bool isTold = events.get() > 0;
	events.set(0);
	return isTold;
}

void main() {
	string folder = f"{Directory.makeTempDir()}/snd";
	Atomic<i64> events = Atomic<i64>(0);
	ALSABackend alsa = ALSABackend(folder);
	alsa.listen((event) => { events.add(1); });
	Console.print(f"{alsa.isListening}"); // There is no folder yet, so somebody has to look.
	Directory.create(folder);
	i64 version = alsa.deviceVersion();
	Console.print(f"{alsa.isListening} {version == alsa.deviceVersion()}");
	File.writeText(f"{folder}/pcmC1D0p", "");
	Console.print(f"{isTold(events)} {version == alsa.deviceVersion()}");
	version = alsa.deviceVersion();
	File.setPermissions(f"{folder}/pcmC1D0p", 0o600);
	Console.print(f"{isTold(events)} {version == alsa.deviceVersion()}");
	File.remove(f"{folder}/pcmC1D0p");
	Console.print(f"{isTold(events)} {alsa.isListening}");
	Directory.remove(folder);
	Console.print(f"{isTold(events)} {alsa.isListening}");
	Directory.create(folder);
	version = alsa.deviceVersion();
	Console.print(f"{alsa.isListening}");
}
"""), ["false", "true true", "true false", "true false", "true true", "true false", "true"])


if __name__ == "__main__":
    unittest.main()
