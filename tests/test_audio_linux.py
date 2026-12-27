"""Audio on Linux, live and without a sound card: a PipeWire daemon of the test's own with virtual devices, and ALSA on files.

The user's session is never touched: the daemon has its own runtime folder, and its devices are PipeWire's null sinks.

From the repository root:
    nix develop -c python3 -B -m unittest tests/test_audio_linux.py
"""

from __future__ import annotations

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


if __name__ == "__main__":
    unittest.main()
