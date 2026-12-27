"""Edits of a playing `SignalGraph`, `AudioBusMixer` and `EffectChain`, sound files of other programs, and streams.

From the repository root:
    nix develop -c python3 -B -m unittest tests/test_audio_graph.py
"""

from __future__ import annotations

import base64
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402
from tests import native_sdks  # noqa: E402
from manifests import manifest  # noqa: E402
from shared_tools import thread_sanitizer, without_sanitizer  # noqa: E402

IMPORTS = """import Library.Audio.DSP.BiquadFilter;
import Library.Audio.DSP.AudioBusMixer;
import Library.Audio.DSP.AudioParameters;
import Library.Audio.DSP.AudioProcessor;
import Library.Audio.DSP.EffectChain;
import Library.Audio.DSP.Effects;
import Library.Audio.DSP.SignalGraph;
import Library.Core.Concurrency.Atomic;
import Library.Core.Collections.Handle;
import Library.Core.Math.ParameterRange;
"""

# flac 1.5.0 -8 -b 192: linear prediction, side and mid/side stereo, Rice residuals.
FLAC_LPC_16 = (
    'W=vs20000Y0Kfpi006%L0WAu|Lht|p0rU{nL7ZF~{MkI{=BPInuTF#j04N{;0044jW@U0^ZewL2Y-wUfOhH2+F)lSOFd#B8GBq$VF);u'
    'D0095^8JGZDM*sf+EdVS)AeJIOIY)qF36iSTZy8nc7$e+C4o==5VT7PjVFQHVtt5rKz<|Z?SaddWIMVp^aV9mxiR)7LJS`ET1)<F9(IZ'
    'Vbm;V(gNr9R5Oo~`bh+<-bh$JYK2p2h|pmXe?3LO((X_oP5_^3lO%DygWlTn1!phPEx4@57*!pWl}NDAR1-~ZrD0F!_vFu>?|Iucim2)'
    'XkG?bs-;%`?*(N%9KY6+U_d(xoMhhMXnaesD&{4BaG~c?04R6Fv3#!M!ZYiIh*5<<<1_i;9<J?GX?v_Td@C=vYOq{I*geak`RCIIKnH{'
    'W6ApB!8wP@vM}8WD`P#K?Cz8li}c0V7kn;SfYCH?Hp}4rcLa_GkWC0<P4?bW5MyKz*Xe`_!*c1Tt)+2fyF@XAbgf0PCSHwX&cZroVD_d'
    'UEew3J%{sLYbdQKK&KwW;$0YuKvGfRmT07w?B3=bkVK$C@IkdokY2LYTQNE{-Ywi}j@)e#foMKw*iNC$E(Hs4u|;@8(h$Bd>*^Gk;@L%'
    '<<*1<=uH;wWxd)6SL0tE?uxUa~F!wgJA+sH(7Az@<E0ir}0#9WZ6dw@kyrpaT77^j$5rGp)*)xJTj06HzybCYs_=%(GAa#moZeG<ab&n'
    'B3`>!~iv+8n_?F3HfT*EYj$4h<bvb3ET7eRk(J3?t`G@m*4P)KEj6)ZX=Bq-rs5EC#@RakU9K0F%)AJT<M6GA>22nm=K7){3g9!|a)3<'
    'Bl=eTeE3V5ot26XUEatkYf4I)nfCX{Z8oAr>Bx9#b9i0Xa__G1@x91yak6y?Cw%7)o($U~Ocs$-*T**k~6TZXR9_T{xIJDEz9|?@js;Y'
    '`_yw^TtgMt%zoJywcIok=C0$B2hfU*4v>2c2c#;W@A}{lnnx6z>RQ5fFkS!su!vVl-`lnR9{WJ>s=I2iXx)^y9@tQy{Rv~45gmE^j<gV'
    's9aFlgn5j|-TLaS-+d3Q(}r}S^45D*nRtuUq>}xk9LJ5~sz<n5L?e*2V*'
)
# flac 1.5.0 -8, 32 bits: the side channel needs 33 bits, and the residual five-bit Rice parameters.
FLAC_STEREO_32 = (
    'W=vs20000Y5C9MW00H6v0pbg|1MmO<0C*^;_^*K)3Wtr3_gC+Tt}TQB08}6V0044jW@U0^ZewL2Y-wUfOhH2+F)lSOFd#B8GBq$VF);x'
    'E001Ze0037(Rz*fnQcXcrMOaitPE$!jOhsQqNI_0cMND5!K~qaTFnBO9Ff;%7YOVlxP!IxcThu|Ay8L4?i|;g)goTI`Xsyz(R3gUJK)C'
    'A;`=i=M%<L%(t=jyyQ2+?GFCj$5L)96fR<`Cu;NeN@Nw|I7#?KRp5VZ`<jgFT1(aitrSS&@b(Qab2(y_-a8c9f3hE{1IV9BdaZ9_MyGP'
    '}`J6d_ERX}e@s1%|5KRw?7hF`I*}2?`t$i?6vdMFfq}X;2aVbYDA%RK9q*XialWa4rA;{^$}<f!q;{FW{45G$LrEDhd0aXeGPm&i>S^P'
    '*B%zw(tY;kN`2T0*&wlBhUtH@C8l~0YH!i)NliLkN_r-0ZU*3H5+IE6HGGD276Ei$t-^%p!<0%TxSf1Ma=QFJ2D<32@mz-vQSk&ya4Q!'
    '0koU}9Mk}96anDe0$+dtO<JLV1k)cZ0Akz#U0eXiL;%|y0hN>jEqnpULl3i?=KoG6=)<q19iL-&!8>%}PBA|Mq}Fcl03Big6H@7b0W|S'
    '#017z(8|MH54FC-F00hYZ00jUEM*s{d02EgM6=eV$X8;}DcmO&$02T-U-53Ee2mqj101TJ_4EO*Fhya(!0Lyp)EkFR8d_@2Ws5bZjj)('
    'ww)#tC^Zxdx%KyDbmq9y0*;kqp`jR9j*K0wpk'
)


# Lists as CoreAudio hands them to a render callback, with old samples in them: one buffer for each channel, and one for both.
def _run(code: str, environment: dict[str, str] | None = None, memory: int = 0) -> list[str]:
    """Builds and runs a program and returns the lines it prints. On Linux, `memory` limits how many bytes it can take."""
    with tempfile.TemporaryDirectory() as raw:
        td = Path(raw)
        pkg = td / "AudioGraph"
        pkg.mkdir()
        (pkg / "btrc.toml").write_text(manifest("AudioGraph", "Library.Core", "Library.Audio", "Library.Audio.Devices", "Library.System"))
        (pkg / "Main.btrc").write_text(IMPORTS + code)
        res = build(pkg, td / "store", jobs=2)
        if res.diagnostics:
            raise AssertionError("\n".join(res.diagnostics))
        limit = ["sh", "-c", f'ulimit -v {memory // 1024}; exec "$0"'] if memory else []
        proc = subprocess.run([*limit, res.executable], capture_output=True, text=True, timeout=120,
                              env={**os.environ, **(environment or {})})
        if proc.returncode:
            raise AssertionError(f"exit {proc.returncode}\n{proc.stdout}\n{proc.stderr[:4000]}")
        return proc.stdout.splitlines()


class PlayingGraphTests(unittest.TestCase):
    def test_a_block_size_of_the_caller_that_is_wrong_ends_the_program(self):
        body = "void main() {\n\tSignalGraph graph = SignalGraph(48000.0);\n\tgraph.renderOffline(8, i64(3) - 3);\n}\n"
        with self.assertRaisesRegex(AssertionError, r"^exit 1\n(.|\n)*precondition failed in SignalGraph.renderOffline: "
                                                    r"blockSize > 0 \("):
            _run(body)
        # How long the render is can come from a user, so that stays an error to catch.
        self.assertEqual(_run("void main() {\n\ttry {\n\t\tSignalGraph(48000.0).renderOffline(i64(3) - 4);\n"
                              "\t} catch (InvalidArgumentError e) {\n\t\tConsole.print(e.message());\n\t}\n}\n"),
                         ["SignalGraph.renderOffline: totalFrames can't be negative"])

    def test_edits_and_parameters_do_not_race_with_the_audio_thread(self):
        with tempfile.TemporaryDirectory() as raw:
            with thread_sanitizer(self, Path(raw)):
                lines = _run("""
import Library.Core.Concurrency.{Atomic, Task};
void main() {
	AudioBusMixer mixer = AudioBusMixer(48000.0, 64);
	Handle<AudioBus> master = mixer.createBus("Master");
	Handle<AudioBus> voice = mixer.createBus("Voice", master);
	BiquadProcessor filter = BiquadProcessor();
	LevelMeterProcessor meter = LevelMeterProcessor();
	DynamicsProcessor limiter = DynamicsProcessor();
	mixer.addBusProcessor(voice, filter);
	mixer.addBusProcessor(voice, limiter);
	mixer.addBusProcessor(voice, meter);
	Handle<AudioBus> moved = mixer.createBus("Moved", master);
	EffectChain chain = EffectChain();
	chain.add(GainProcessor(-6.0));
	chain.prepare(48000.0, 64);
	ReverbProcessor reverb = ReverbProcessor();
	SignalGraph graph = SignalGraph(48000.0);
	Handle<SignalNode> sine = graph.addSineOsc(440.0, 0.5);
	Handle<SignalNode> wet = graph.addProcessor(reverb);
	Handle<SignalNode> out = graph.addOutput();
	graph.connect(sine, wet);
	graph.connect(sine, out, 0.5);
	graph.connect(wet, out, 0.5);
	graph.prepare(8);
	Atomic<bool> stop = Atomic<bool>(false);
	Atomic<i64> blocks = Atomic<i64>(0);
	Atomic<bool> finite = Atomic<bool>(true);
	Atomic<i64> silentBlocks = Atomic<i64>(0);

	AudioBusMixerPlayer buses = mixer.takePlayer();
	EffectChainPlayer stages = chain.takePlayer();
	SignalGraphPlayer nodes = graph.takePlayer();
	VoidTask audio = spawn(() => {
		MemoryRange<f32> tone = MemoryRange.allocate<f32>(64);
		tone.fill(0.25);
		MemoryRange<f32> left = MemoryRange.allocate<f32>(64);
		MemoryRange<f32> right = MemoryRange.allocate<f32>(64);
		while (!stop.get()) {
			buses.mixVoiceStereo(voice, tone, tone, 64);
			buses.processBlock(left, right, 64);
			stages.processBlock(left, right, 64);
			for (i64 i = 0; i < 64; i += 1) {
				if (!Math.isFinite(f64(left[i])) || Math.abs(left[i]) > 4.0) {
					finite.set(false);
				}
			}
			nodes.processBlock(left, right, 64);
			f32 peak = 0.0;
			for (i64 i = 0; i < 64; i += 1) {
				peak = Math.max(peak, Math.abs(left[i]));
			}
			if (peak < 0.1) {
				silentBlocks.add(1);
			}
			blocks.add(1);
		}
	});

	i64 edits = 0;
	f64 seen = 0.0;
	while (edits < 60 || blocks.get() < 200) {
		Handle<AudioBus> bus = mixer.createBus("Extra", master);
		Handle<IAudioProcessor> stage = chain.add(DelayProcessor(5.0));
		mixer.addBusProcessor(bus, reverb);
		mixer.addBusProcessor(moved, reverb);
		graph.prepare(8 + edits % 60);
		filter.parameters[BIQUAD_PARAM_FREQ_HZ] = f32(200 + edits % 50 * 100);
		filter.kind = edits % 2 == 0 ? BiquadType.HighPass : BiquadType.LowPass;
		mixer.controls(voice).gainDb = f32(-(edits % 12));
		mixer.controls(voice).isSolo = edits % 3 == 0;
		mixer.addDuckingRule(voice, bus);
		chain.setBypassed(stage, edits % 2 == 0);
		seen += f64(meter.peakLeft + limiter.gainReductionDb + mixer.controls(bus).duckMultiplier);
		meter.resetClip();
		mixer.removeBus(bus);
		chain.remove(stage);
		if (edits % 8 == 7) {
			// Takes the reverb off the bus it plays on and puts it on a new one at once.
			mixer.removeBus(moved);
			moved = mixer.createBus("Moved", master);
			mixer.addBusProcessor(moved, reverb);
		}
		edits += 1;
	}
	stop.set(true);
	audio.join();
	Console.print(f"{finite.get()} {Math.isFinite(seen)} {chain.length} {mixer.busCount} {silentBlocks.get()}");
}
""", {"TSAN_OPTIONS": "exitcode=66 halt_on_error=1"})
        self.assertEqual(lines, ["true true 1 3 0"])


class SoundFileTest(unittest.TestCase):
    @unittest.skipUnless(sys.platform.startswith("linux"), "macOS can't limit the memory of a program")
    def test_a_broken_flac_file_takes_no_memory_for_what_its_header_promises(self):
        without_sanitizer("it takes terabytes of addresses, so the program can't start with a limit")
        info = struct.pack(">HHHIHQ", 16, 65535, 0, 0, 0, 0)[:10] + struct.pack(">Q", 48000 << 44 | 7 << 41 | 15 << 36 | 3000 * 65535) + bytes(16)
        head = b"fLaC" + struct.pack(">I", 0x80000000 | len(info)) + info
        lines = _run("""import Library.Audio.FLACCodec;
import Library.Core.Bytes.Hex;

void main() {
	MemoryRange<u8> file = MemoryRange.allocate<u8>(100000);
	file.copyRange(0, Hex.decode("HEAD"), 0, SIZE);
	try {
		FLACCodec.decode(file);
	} catch (FormatError e) {
		Console.print("refused");
	} catch (IError e) {
		Console.print(e.message());
	}
}
""".replace("HEAD", head.hex()).replace("SIZE", str(len(head))), memory=1 << 30)
        self.assertEqual(lines, ["refused"])


DEVICE_IMPORTS = """import Library.Audio.Devices.AudioBlock;
import Library.Audio.Devices.AudioDevice;
import Library.Audio.Devices.AudioDeviceHost;
import Library.Audio.Devices.AudioStream;
import Library.Audio.Devices.DeviceBackend;
import Library.Audio.Devices.VirtualAudioBackend;
import Library.Core.Time.Clock;

/// What a test reads and sets while the audio thread plays silence.
class Counts {
	private const Atomic<i64> played = Atomic<i64>(0);
	private const Atomic<i64> lateBlocks = Atomic<i64>(0);
	private const Atomic<i64> work = Atomic<i64>(0);

	public Counts() {}

	@dsp @send public i64 frames { get => self.played.get(); }
	@dsp @send public i64 late { get => self.lateBlocks.get(); }

	/// The work that each of the next four late blocks does.
	@dsp @send public i64 rounds { get => self.work.get(); set { self.work.set(value); } }

	@dsp @send public void add(i64 frames) { self.played.add(frames); }
	@dsp @send public void addLate() { self.lateBlocks.add(1); }
}

/// Leaves every block silent. Every 30th block takes `rounds` of work, until there were four.
class Silence implements IAudioCallback {
	private const Counts counts;
	private i64 calls = 0;
	private f64 made = 0.0;

	public Silence(Counts counts) { self.counts = counts; }

	@dsp public void process(AudioBlock block) {
		self.counts.add(block.frames);
		i64 rounds = self.counts.rounds;
		if (rounds == 0) { return; }
		self.calls += 1;
		if (self.calls % 30 == 0 && self.calls <= 120) {
			self.counts.addLate();
			self.made = work(rounds);
		}
	}
}

@dsp f64 work(i64 rounds) {
	f64 value = 0.5;
	for (i64 i = 0; i < rounds; i += 1) {
		value = value * 0.999 + 0.0001 * f64(i & 7);
	}
	return value;
}

/// How many rounds of `work` this machine does in a second.
f64 workSpeed() {
	f64 fastest = 0.0;
	for (i64 i = 0; i < 5; i += 1) {
		i64 start = Clock.monotonicNanos();
		f64 made = work(4000000);
		if (made > 0.0) {
			fastest = Math.max(fastest, 4000000.0 * 1000000000.0 / f64(Clock.monotonicNanos() - start));
		}
	}
	return fastest;
}
"""


class DeviceStreamTest(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "darwin", "opens this Mac's default output")
    def test_the_default_output_of_this_mac_calls_back_in_step_with_the_clock(self):
        lines = _run(DEVICE_IMPORTS + """
void main() {
	AudioDeviceHost host = AudioDeviceHost.system();
	if (host.defaultOutput() == null) {
		Console.print("no output");
		return;
	}
	Counts counts = Counts();
	AudioStream stream = host.open(AudioStreamConfig(output = AudioEndpoint()), Silence(counts));
	try {
		stream.start();
		Clock.sleepMillis(400);
		AudioStreamTime start = stream.time;
		Clock.sleepMillis(400);
		AudioStreamTime end = stream.time;
		i64 now = Clock.monotonicNanos();
		bool running = stream.state == AudioStreamState.Running;
		stream.stop();
		i64 calls = stream.blockCount;
		i64 frames = counts.frames;
		Clock.sleepMillis(50);
		bool stopped = stream.blockCount == calls;
		Console.print(f"{running} {stopped} {calls} {frames} {stream.sampleRate} {stream.bufferFrames} {stream.outputLatency} {stream.xrunCount}");
		Console.print(f"{end.frame - start.frame} {end.nanoseconds - start.nanoseconds} {end.nanoseconds - now}");
	} finally {
		stream.close();
	}
}
""")
        if lines == ["no output"]:
            self.skipTest("this Mac has no audio output")
        running, stopped, calls, frames, rate, buffer, latency, _ = lines[0].split()
        self.assertEqual((running, stopped), ("true", "true"))
        self.assertGreater(int(calls), 0)
        self.assertGreaterEqual(int(frames), int(calls))
        self.assertGreaterEqual(int(latency), int(buffer))
        passed, elapsed, ahead = (int(n) for n in lines[1].split())
        self.assertGreater(passed, 0)
        # The device's own clock runs within one percent of the nominal rate.
        self.assertAlmostEqual(passed / (elapsed / 1e9) / float(rate), 1.0, delta=0.01)
        # The last block is heard about when it was asked for: not a second before or after.
        self.assertLess(abs(ahead), 1e9)

    @unittest.skipUnless(sys.platform == "darwin", "opens this Mac's default output")
    def test_each_block_that_this_mac_gets_too_late_is_one_xrun(self):
        # A late block takes twice as long as the device can wait: its buffer, and what lies between it and the speaker.
        program = DEVICE_IMPORTS + """
void main() {
	AudioDeviceHost host = AudioDeviceHost.system();
	if (host.defaultOutput() == null) {
		Console.print("no output");
		return;
	}
	f64 speed = workSpeed();
	Counts counts = Counts();
	AudioStream stream = host.open(AudioStreamConfig(output = AudioEndpoint(), bufferFrames = 256), Silence(counts));
	try {
		stream.start();
		Clock.sleepMillis(500);
		stream.stop();
		i64 without = stream.xrunCount;
		counts.rounds = i64(speed * 2.0 * f64(stream.bufferFrames + stream.outputLatency) / stream.sampleRate);
		stream.start();
		// A busy machine plays fewer blocks in the same time, so this waits for the fourth late one and some after it.
		for (i64 i = 0; i < 200 && counts.late < 4; i += 1) { Clock.sleepMillis(100); }
		Clock.sleepMillis(300);
		stream.stop();
		Console.print(f"{without} {stream.xrunCount - without} {counts.late}");
	} finally {
		stream.close();
	}
}
"""
        for _ in range(3):
            lines = _run(program)
            if lines == ["no output"]:
                self.skipTest("this Mac has no audio output")
            if lines == ["0 4 4"]:
                return
            # A busy machine can be late by itself once, not three times in a row.
        self.assertEqual(lines, ["0 4 4"])


if __name__ == "__main__":
    unittest.main()
