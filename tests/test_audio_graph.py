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

IMPORTS = """import Library.Audio.DSP.Biquad;
import Library.Audio.DSP.BusMixer;
import Library.Audio.DSP.Effects;
import Library.Audio.DSP.ProcessorState;
import Library.Audio.DSP.SignalGraph;
import Library.Core.Atomic;
"""

# Counts the states it makes and notes the rate of the last one, and passes its input on.
PROBE = """
class PrepareProbe extends AudioProcessorBase {
	public i64 states = 0;
	public f64 lastRate = 0.0;

	public PrepareProbe() {
		super([ParamSpec(0, "unused", "norm", 0.0, 1.0, 0.0, ParamTaper.Linear)]);
	}

	public override IAudioProcessorState newState(f64 sampleRate, i64 maxBlockSize) {
		self.states += 1;
		self.lastRate = sampleRate;
		return super.newState(sampleRate, maxBlockSize);
	}

	@dsp public override void reset() {}
	@dsp public override void processBlock(MemoryRange<f32> left, MemoryRange<f32> right, i64 frames) {}
}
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
# flac 1.5.0 -l 0 -b 256: fixed prediction in partitions, 24 bits of which the low four are always zero.
FLAC_FIXED_24 = (
    'W=vs20000Y0RRC2004Oa0MQq40dN2S0gz8LXGzkKwY8B%;HO;fTAzdf08}6V0044jW@U0^ZewL2Y-wUfOhH2+F)lSOFd#B8GBq$VF);x'
    'E001Ze0037(Rz*fnQcXcrMOaitPE$!jOhsQqNI_0cMND5!K~qaTFnBO9Ff{-8iwppf7Z3md12b@BuN2577?aGODDi^K@3`c<$rljqX`&'
    'kKnJ~{n7X%W6h~q{+A>p7QVW5EQ0R;kllq7=8)A+_VR7r?h4G@^)S}zc2p=d$BXWKz@IkctcX~vi|a#xQm0%Q(2I2cG6Gsu}BS(<sOT{'
    'yNT(w|UG#mvI+f>@G_Sy5kVgTl&(h&+dZg@BNq0U!tTxdi*QK~0xzN)n@5uF5V-Bel4p6uVb6<ukOg3+v=Xj@4yUP2vFg1Flv|7A83)i'
    'p;g$bSH5C_-hOSk1H1vV;(1{vXDX$%Y%>Q6VzeEj)Y_G%yS&bEQo21oHad-F}Ck;J%B|_$3jHIK*Ag?*Q6ThF4f48RyA+2D8j@L=|mq1'
    ')aQ`db6sx}84m>qAObuNSX0sogAI1U=^srww!@!sWqmB;Oy|}h(ZDUc'
)
# flac 1.5.0 -5, 8 bits.
FLAC_MONO_8 = (
    'W=vs20000Y5C9MW004;q0Eq$g0B`^R0W9T{L{BR~FF8H5VQbM39R!2`04N{;0044jW@U0^ZewL2Y-wUfOhH2+F)lSOFd#B8GBq$VF);u'
    'D0095^bOHbYE6o%E3jk?18l%3Bw~@^@gvt?!w2Dg>Sg2W8AjEPQgGs$ZA&HvW=3+5qOfD9r5umjsqLve!LuKxF$T1wq+MZ1kEka^q6T~'
    'ATQlcouj8EK#A*Za#<|fd@%90U+WWj49VpJvIy+~wt&4}k3Ak!u>8jTW4MNqVb;bg+1$O#G'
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
BUFFER_LISTS = """#include <CoreAudioTypes/CoreAudioBaseTypes.h>
#include <AudioToolbox/AUComponent.h>
static float samples_of_channel[2][3] = { { 9, 9, 9 }, { 9, 9, 9 } };
static float samples_of_both[6] = { 9, 9, 9, 9, 9, 9 };
static inline AudioBufferList *two_buffers(void) {
    static struct { UInt32 count; AudioBuffer buffers[2]; } list = { 2, {
        { 1, sizeof samples_of_channel[0], samples_of_channel[0] }, { 1, sizeof samples_of_channel[1], samples_of_channel[1] } } };
    return (AudioBufferList *)&list;
}
static inline AudioBufferList *one_buffer(void) {
    static AudioBufferList list = { 1, { { 2, sizeof samples_of_both, samples_of_both } } };
    return &list;
}
static inline AudioUnitRenderActionFlags *no_flags(void) { return 0; }
static inline const AudioTimeStamp *no_time(void) { return 0; }
static inline double sample_of(int channel, int frame) { return samples_of_channel[channel][frame]; }
static inline double sample_of_both(int index) { return samples_of_both[index]; }
"""


def _run(code: str, environment: dict[str, str] | None = None, memory: int = 0) -> list[str]:
    """Builds and runs a program and returns the lines it prints. On Linux, `memory` limits how many bytes it can take."""
    with tempfile.TemporaryDirectory() as raw:
        td = Path(raw)
        pkg = td / "AudioGraph"
        pkg.mkdir()
        (pkg / "package.btrd").write_text("package AudioGraph;\ndependency Library.Core;\ndependency Library.Audio;\ndependency Library.Audio.Devices;\ndependency Library.System;\n")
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


def _thread_sanitizer(folder: Path) -> str | None:
    """A compiler that builds with ThreadSanitizer, or `None` when no compiler here makes a program that runs with it."""
    source = folder / "probe.c"
    source.write_text("int main(void) { return 0; }\n")
    # Apple's own compiler looks for its SDK in these variables, which the development shell points elsewhere.
    for number, compiler in enumerate(("clang", "cc", "env -u DEVELOPER_DIR -u SDKROOT /usr/bin/clang")):
        wrapper = folder / f"tsan-{number}"
        wrapper.write_text(f'#!/bin/sh\nexec {compiler} -fsanitize=thread -g "$@"\n')
        wrapper.chmod(0o755)
        try:
            subprocess.run([wrapper, source, "-o", folder / "probe"], check=True, capture_output=True)
            subprocess.run([folder / "probe"], check=True, capture_output=True)
        except (OSError, subprocess.CalledProcessError):
            continue
        return str(wrapper)
    return None


def _noise(seed: int):
    while True:
        seed = (seed * 1103515245 + 12345) & 0x7FFFFFFF
        yield seed >> 16


def _tone(frames: int, amplitude: int, period: int, spread: int, seed: int) -> list[int]:
    """A wave of parabolas with a little noise, in whole numbers: the sound in the FLAC files above."""
    noise, out = _noise(seed), []
    for i in range(frames):
        x = 2 * (i % period) - period
        out.append(amplitude * 4 * (abs(x) * x - period * x) // (period * period) + next(noise) % (2 * spread + 1) - spread)
    return out


def _flac_frame(rate_hz: int, start: int, samples: list[int]) -> bytes:
    """A mono 16-bit frame of a stream with varying block sizes. Its residual is stored without Rice codes."""
    bits = f"{0x3FFE:014b}01" + f"{6:04b}{12:04b}" + f"{0:04b}{4:03b}0" + f"{start:08b}"
    bits += f"{len(samples) - 1:08b}{rate_hz // 1000:08b}"
    bits += f"{_crc(bits, 8, 0x07):08b}"
    bits += f"0{8:06b}0" + "00" + f"{0:04b}" + f"{15:04b}{16:05b}" + "".join(f"{v & 0xFFFF:016b}" for v in samples)
    bits += "0" * (-len(bits) % 8)
    bits += f"{_crc(bits, 16, 0x8005):016b}"
    return int(bits, 2).to_bytes(len(bits) // 8, "big")


def _crc(bits: str, width: int, polynomial: int) -> int:
    crc = 0
    for byte in int(bits, 2).to_bytes(len(bits) // 8, "big"):
        crc ^= byte << (width - 8)
        for _ in range(8):
            crc = (crc << 1 ^ (polynomial if crc >> (width - 1) & 1 else 0)) & ((1 << width) - 1)
    return crc


def _wav(tag: int, bits: int, valid: int, body: bytes, channels: int = 1) -> bytes:
    """A WAV file with the extensible header, as recorders write it for more than 16 bits or two channels."""
    align = channels * bits // 8
    guid = struct.pack("<H", tag) + bytes.fromhex("000000001000800000aa00389b71")
    fmt = struct.pack("<HHIIHHHHI", 0xFFFE, channels, 48000, 48000 * align, align, bits, 22, valid, 0) + guid
    data = b"WAVEfmt " + struct.pack("<I", len(fmt)) + fmt + b"data" + struct.pack("<I", len(body)) + body + bytes(len(body) & 1)
    return b"RIFF" + struct.pack("<I", len(data)) + data


def _sum(channels: list[list[int]]) -> int:
    total = 7
    for frame in zip(*channels):
        for value in frame:
            total = (total * 31 + value) & 0xFFFFFFFF
    return total


class PlayingGraphTests(unittest.TestCase):
    def test_a_graph_plays_on_while_it_is_edited(self):
        lines = _run("""
bool same(MemoryRange<f32> a, MemoryRange<f32> b) {
	for (i64 i = 0; i < a.length; i += 1) {
		if (Math.f32ToBits(a[i]) != Math.f32ToBits(b[i])) {
			return false;
		}
	}
	return true;
}

void main() {
	SignalGraph graph = SignalGraph(48000.0);
	u64 sine = graph.addSineOsc(440.0, 0.5);
	u64 out = graph.addOutput();
	graph.connect(sine, out);
	graph.prepare(64);
	var (wantLeft, _) = graph.renderOffline(256, 64);
	MemoryRange<f32> left = MemoryRange.allocate<f32>(64);
	MemoryRange<f32> right = MemoryRange.allocate<f32>(64);
	graph.processBlock(left, right, 64);
	Console.print(same(left, wantLeft.slice(0, 64)));

	// An unconnected node changes nothing, before or after the edit is prepared.
	u64 mixer = graph.addMixer(0.5);
	graph.processBlock(left, right, 64);
	Console.print(same(left, wantLeft.slice(64, 64)));
	graph.prepare(64);
	graph.processBlock(left, right, 64);
	Console.print(same(left, wantLeft.slice(128, 64)));

	// A new route is heard once it is prepared, and the oscillator keeps its phase.
	graph.disconnect(sine, out);
	graph.connect(sine, mixer);
	graph.connect(mixer, out);
	graph.prepare(64);
	graph.processBlock(left, right, 64);
	bool half = true;
	for (i64 i = 0; i < 64; i += 1) {
		half = half && Math.absFloat(f64(left[i]) - f64(wantLeft[192 + i]) * 0.5) < 1e-6;
	}
	Console.print(half);
}
""")
        self.assertEqual(lines, ["true"] * 4)

    def test_bus_edits_keep_every_tail_and_prepare_only_new_processors(self):
        lines = _run(PROBE + """
AudioBusMixer ringing(DelayProcessor delay, PrepareProbe probe) {
	AudioBusMixer mixer = AudioBusMixer(48000.0, 64);
	u64 master = mixer.createBus("Master");
	u64 wet = mixer.createBus("Wet", master);
	delay[DELAY_PARAM_TIME_L_MS] = 2.0;
	delay[DELAY_PARAM_TIME_R_MS] = 3.0;
	delay[DELAY_PARAM_FEEDBACK] = 0.7;
	ReverbProcessor reverb = ReverbProcessor();
	mixer.addBusProcessor(wet, delay);
	mixer.addBusProcessor(wet, reverb);
	mixer.addBusProcessor(wet, probe);
	MemoryRange<f32> impulse = MemoryRange.allocate<f32>(64);
	impulse[0] = 1.0;
	mixer.mixVoiceStereo(wet, impulse, impulse, 64);
	return mixer;
}

void main() {
	PrepareProbe probe = PrepareProbe();
	AudioBusMixer still = ringing(DelayProcessor(100.0), PrepareProbe());
	AudioBusMixer edited = ringing(DelayProcessor(100.0), probe);
	MemoryRange<f32> wantLeft = MemoryRange.allocate<f32>(64);
	MemoryRange<f32> wantRight = MemoryRange.allocate<f32>(64);
	MemoryRange<f32> left = MemoryRange.allocate<f32>(64);
	MemoryRange<f32> right = MemoryRange.allocate<f32>(64);
	bool exact = true;
	bool audible = false;
	u64 last = u64(0);
	for (i64 block = 0; block < 100; block += 1) {
		still.processBlock(wantLeft, wantRight, 64);
		edited.processBlock(left, right, 64);
		for (i64 i = 0; i < 64; i += 1) {
			exact = exact && Math.f32ToBits(left[i]) == Math.f32ToBits(wantLeft[i]) && Math.f32ToBits(right[i]) == Math.f32ToBits(wantRight[i]);
			audible = audible || block > 90 && left[i] != 0.0;
		}
		last = edited.createBus("Other", block % 2 == 1 ? last : null);
		edited.addBusProcessor(last, GainProcessor(-3.0));
		if (block % 3 == 0) {
			edited.removeBus(last);
			last = edited.createBus("Again");
		}
	}
	Console.print(f"{exact} {audible} {probe.states}");
}
""")
        self.assertEqual(lines, ["true true 1"])

    def test_a_block_longer_than_the_prepared_one_is_whole(self):
        lines = _run("""
void main() {
	SignalGraph graph = SignalGraph(48000.0);
	u64 sine = graph.addSineOsc(440.0, 0.5);
	u64 out = graph.addOutput();
	graph.connect(sine, out);
	graph.prepare(64);
	var (want, _) = graph.renderOffline(200, 64);
	MemoryRange<f32> left = MemoryRange.allocate<f32>(200);
	MemoryRange<f32> right = MemoryRange.allocate<f32>(200);
	left.fill(9.0);
	graph.processBlock(left, right, 200);
	bool whole = true;
	for (i64 i = 0; i < 200; i += 1) {
		whole = whole && left[i] == want[i];
	}
	Console.print(whole);

	// The same for a chain, which works in place, and a mixer.
	EffectChain chain = EffectChain();
	chain.add(GainProcessor(-6.0206));
	chain.prepare(48000.0, 64);
	left.fill(1.0);
	right.fill(1.0);
	chain.processBlock(left, right, 200);
	AudioBusMixer mixer = AudioBusMixer(48000.0, 64);
	MemoryRange<f32> mixed = MemoryRange.allocate<f32>(200);
	mixed.fill(9.0);
	mixer.processBlock(mixed, mixed, 200);
	bool halved = true;
	bool silent = true;
	for (i64 i = 0; i < 200; i += 1) {
		halved = halved && Math.absFloat(f64(left[i]) - 0.5) < 1e-4 && left[i] == right[i];
		silent = silent && mixed[i] == 0.0;
	}
	Console.print(halved && silent);
}
""")
        self.assertEqual(lines, ["true", "true"])

    def test_a_chain_keeps_state_until_the_rate_changes(self):
        lines = _run(PROBE + """
f32 peakAfter(EffectChain chain, i64 blocks) {
	MemoryRange<f32> left = MemoryRange.allocate<f32>(64);
	MemoryRange<f32> right = MemoryRange.allocate<f32>(64);
	f32 peak = 0.0;
	for (i64 block = 0; block < blocks; block += 1) {
		left.fill(0.0);
		right.fill(0.0);
		chain.processBlock(left, right, 64);
		for (i64 i = 0; i < 64; i += 1) {
			peak = Math.max(peak, Math.abs(left[i]));
		}
	}
	return peak;
}

void main() {
	DelayProcessor delay = DelayProcessor(100.0);
	delay[DELAY_PARAM_TIME_L_MS] = 2.0;
	delay[DELAY_PARAM_TIME_R_MS] = 2.0;
	delay[DELAY_PARAM_FEEDBACK] = 0.9;
	PrepareProbe probe = PrepareProbe();
	EffectChain chain = EffectChain();
	u64 delayStage = chain.add(delay);
	chain.add(probe);
	chain.prepare(48000.0, 64);
	MemoryRange<f32> left = MemoryRange.allocate<f32>(64);
	MemoryRange<f32> right = MemoryRange.allocate<f32>(64);
	left[0] = 1.0;
	chain.processBlock(left, right, 64);

	// Another stage and another call with the same rate leave the echoes ringing.
	chain.add(GainProcessor(0.0));
	chain.prepare(48000.0, 256);
	Console.print(peakAfter(chain, 4) > 0.3 && probe.states == 1);

	// A processor that was taken out and put back starts over, and so does the whole chain after a reset.
	chain.remove(delayStage);
	chain.add(delay);
	Console.print(peakAfter(chain, 4) == 0.0 && probe.states == 1);
	left[0] = 1.0;
	chain.processBlock(left, right, 64);
	chain.reset();
	Console.print(peakAfter(chain, 4) == 0.0);
	chain.prepare(96000.0, 64);
	Console.print(probe.states == 2 && probe.lastRate == 96000.0);
}
""")
        self.assertEqual(lines, ["true"] * 4)

    def test_a_filter_takes_a_parameter_up_with_its_next_block(self):
        lines = _run("""
void main() {
	BiquadProcessor filter = BiquadProcessor(BiquadType.LowPass, 100.0);
	filter.prepare(48000.0, 64);
	filter[BIQUAD_PARAM_FREQ_HZ] = 200.0;
	filter.kind = BiquadType.HighPass;
	MemoryRange<f32> left = MemoryRange.allocate<f32>(64);
	MemoryRange<f32> right = MemoryRange.allocate<f32>(64);
	BiquadFilter want = BiquadFilter();
	want.configure(BiquadType.HighPass, 200.0, f64(filter[BIQUAD_PARAM_Q]), 0.0, 48000.0);
	bool same = true;
	for (i64 block = 0; block < 4; block += 1) {
		left.fill(0.5);
		right.fill(0.5);
		filter.processBlock(left, right, 64);
		for (i64 i = 0; i < 64; i += 1) {
			same = same && Math.absFloat(f64(left[i]) - f64(want.processSample(0.5))) < 1e-5;
		}
	}
	Console.print(same && filter[BIQUAD_PARAM_FREQ_HZ] == 200.0 && filter.kind == BiquadType.HighPass);
}
""")
        self.assertEqual(lines, ["true"])

    def test_a_processor_on_two_buses_has_a_tail_on_each(self):
        lines = _run("""
DelayProcessor echo() {
	DelayProcessor delay = DelayProcessor(100.0);
	delay[DELAY_PARAM_TIME_L_MS] = 2.0;
	delay[DELAY_PARAM_TIME_R_MS] = 2.0;
	delay[DELAY_PARAM_FEEDBACK] = 0.5;
	return delay;
}

/// The sample at which each echo of an impulse on the first of two buses comes, for the first six blocks.
string echoes(IAudioProcessor first, IAudioProcessor second) {
	AudioBusMixer mixer = AudioBusMixer(48000.0, 64);
	u64 one = mixer.createBus("One");
	mixer.addBusProcessor(one, first);
	mixer.addBusProcessor(mixer.createBus("Two"), second);
	MemoryRange<f32> left = MemoryRange.allocate<f32>(64);
	MemoryRange<f32> right = MemoryRange.allocate<f32>(64);
	left[0] = 1.0;
	mixer.mixVoiceStereo(one, left, left, 64);
	string found = "";
	for (i64 block = 0; block < 6; block += 1) {
		mixer.processBlock(left, right, 64);
		for (i64 i = 0; i < 64; i += 1) {
			if (left[i] != 0.0) {
				found += f"{block * 64 + i} ";
			}
		}
	}
	return found;
}

void main() {
	Console.print(echoes(echo(), echo()));
	DelayProcessor shared = echo();
	Console.print(echoes(shared, shared));
}
""")
        self.assertEqual([line.split() for line in lines], [["0", "96", "192", "288"]] * 2)

    def test_edits_and_parameters_do_not_race_with_the_audio_thread(self):
        with tempfile.TemporaryDirectory() as raw:
            compiler = _thread_sanitizer(Path(raw))
            if compiler is None:
                self.skipTest("no compiler here links a program with ThreadSanitizer that runs")
            with mock.patch.dict(os.environ, {"BTRC_CC": compiler}):
                lines = _run("""
void main() {
	AudioBusMixer mixer = AudioBusMixer(48000.0, 64);
	u64 master = mixer.createBus("Master");
	u64 voice = mixer.createBus("Voice", master);
	BiquadProcessor filter = BiquadProcessor();
	LevelMeterProcessor meter = LevelMeterProcessor();
	DynamicsProcessor limiter = DynamicsProcessor();
	mixer.addBusProcessor(voice, filter);
	mixer.addBusProcessor(voice, limiter);
	mixer.addBusProcessor(voice, meter);
	u64 moved = mixer.createBus("Moved", master);
	EffectChain chain = EffectChain();
	chain.add(GainProcessor(-6.0));
	chain.prepare(48000.0, 64);
	ReverbProcessor reverb = ReverbProcessor();
	SignalGraph graph = SignalGraph(48000.0);
	u64 sine = graph.addSineOsc(440.0, 0.5);
	u64 wet = graph.addProcessor(reverb);
	u64 out = graph.addOutput();
	graph.connect(sine, wet);
	graph.connect(sine, out, 0.5);
	graph.connect(wet, out, 0.5);
	graph.prepare(8);
	Atomic<bool> stop = Atomic<bool>(false);
	Atomic<i64> blocks = Atomic<i64>(0);
	Atomic<bool> finite = Atomic<bool>(true);
	Atomic<i64> silentBlocks = Atomic<i64>(0);
	MemoryRange<f32> tone = MemoryRange.allocate<f32>(64);
	tone.fill(0.25);

	VoidTask audio = spawn(() => {
		MemoryRange<f32> left = MemoryRange.allocate<f32>(64);
		MemoryRange<f32> right = MemoryRange.allocate<f32>(64);
		while (!stop.get()) {
			mixer.mixVoiceStereo(voice, tone, tone, 64);
			mixer.processBlock(left, right, 64);
			chain.processBlock(left, right, 64);
			for (i64 i = 0; i < 64; i += 1) {
				if (!Math.isFinite(f64(left[i])) || Math.abs(left[i]) > 4.0) {
					finite.set(false);
				}
			}
			graph.processBlock(left, right, 64);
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
		u64 bus = mixer.createBus("Extra", master);
		u64 stage = chain.add(DelayProcessor(5.0));
		mixer.addBusProcessor(bus, reverb);
		mixer.addBusProcessor(moved, reverb);
		graph.prepare(8 + edits % 60);
		filter[BIQUAD_PARAM_FREQ_HZ] = f32(200 + edits % 50 * 100);
		filter.kind = edits % 2 == 0 ? BiquadType.HighPass : BiquadType.LowPass;
		mixer.setBusGainDb(voice, f32(-(edits % 12)));
		mixer.setBusSolo(voice, edits % 3 == 0);
		mixer.addDuckingRule(voice, bus);
		chain.setBypassed(stage, edits % 2 == 0);
		seen += f64(meter.peakLeft + limiter.gainReductionDb + mixer.busDuckMultiplier(bus));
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
    def _decode_flac(self, files: list[bytes]) -> list[str]:
        calls = "".join(f'\tshow("{raw.hex()}");\n' for raw in files)
        return _run("""import Library.Audio.FlacCodec;
import Library.Core.Bytes.Hex;

void show(string hex) {
	try {
		FlacAudio audio = FlacCodec.decode(Hex.decode(hex));
		i64 sum = 7;
		for (i64 f = 0; f < audio.frameCount; f += 1) {
			for (i64 c = 0; c < audio.channels; c += 1) {
				sum = (sum * 31 + i64(audio.channel(c)[f])) & 0xFFFFFFFF;
			}
		}
		Console.print(f"{audio.sampleRate} {audio.bitsPerSample} {audio.channels} {audio.frameCount} {sum}");
	} catch (IError e) {
		Console.print(e.message());
	}
}

void main() {
""" + calls + "}\n")

    def test_flac_files_of_the_reference_encoder_decode(self):
        lpc = _tone(500, 9000, 90, 6, 1)
        sounds = [(44100, 16, [lpc, [v * 3 // 4 + w for v, w in zip(lpc, _tone(500, 40, 17, 3, 2))]]),
                  (96000, 24, [[v * 16 for v in _tone(400, 200000, 120, 2, 3)]]),
                  (8000, 8, [_tone(300, 90, 60, 1, 4)]),
                  (48000, 32, [_tone(120, 2000000000, 50, 900, 5), _tone(120, -2000000000, 50, 900, 6)])]
        files = [base64.b85decode(text) for text in (FLAC_LPC_16, FLAC_FIXED_24, FLAC_MONO_8, FLAC_STEREO_32)]
        self.assertEqual(self._decode_flac(files),
                         [f"{rate} {bits} {len(pcm)} {len(pcm[0])} {_sum(pcm)}" for rate, bits, pcm in sounds])

    def test_a_flac_stream_of_unknown_length_decodes_to_its_end(self):
        sound = _tone(60, 9000, 25, 6, 9)
        info = struct.pack(">HHHIHQ", 16, 40, 0, 0, 0, 0)[:10] + struct.pack(">Q", 16000 << 44 | 15 << 36) + bytes(16)
        head = b"fLaC" + struct.pack(">I", 0x80000000 | len(info)) + info
        body = _flac_frame(16000, 0, sound[:40]) + _flac_frame(16000, 40, sound[40:])
        damaged = bytearray(head + body)
        damaged[-20] ^= 4
        self.assertEqual(self._decode_flac([head + body, bytes(damaged), head + body[:-9]]),
                         [f"16000 16 1 60 {_sum([sound])}", "FLAC frame footer CRC-16 mismatch", "FLAC file ends inside a frame"])

    # Today it asks for 6 GB for the samples that the header promises, before it looks at a frame.
    @unittest.expectedFailure
    @unittest.skipUnless(sys.platform.startswith("linux"), "macOS can't limit the memory of a program")
    def test_a_broken_flac_file_takes_no_memory_for_what_its_header_promises(self):
        info = struct.pack(">HHHIHQ", 16, 65535, 0, 0, 0, 0)[:10] + struct.pack(">Q", 48000 << 44 | 7 << 41 | 15 << 36 | 3000 * 65535) + bytes(16)
        head = b"fLaC" + struct.pack(">I", 0x80000000 | len(info)) + info
        lines = _run("""import Library.Audio.FlacCodec;
import Library.Core.Bytes.Hex;

void main() {
	MemoryRange<u8> file = MemoryRange.allocate<u8>(100000);
	file.copyRange(0, Hex.decode("HEAD"), 0, SIZE);
	try {
		FlacCodec.decode(file);
	} catch (FormatError e) {
		Console.print("refused");
	} catch (IError e) {
		Console.print(e.message());
	}
}
""".replace("HEAD", head.hex()).replace("SIZE", str(len(head))), memory=1 << 30)
        self.assertEqual(lines, ["refused"])

    # Today: "WAV RIFF chunkSize out of bounds". A program that writes into a pipe can't go back to fill in the sizes.
    @unittest.expectedFailure
    def test_a_wav_file_written_into_a_pipe_decodes_to_its_end(self):
        unknown = struct.pack("<I", 0xFFFFFFFF)
        whole = _wav(1, 16, 16, struct.pack("<4h", 0, 1, 2, 16384), channels=2)
        piped = whole[:4] + unknown + whole[8:-12] + unknown + whole[-8:]
        lines = _run("""import Library.Audio.WavCodec;
import Library.Core.Bytes.Hex;

void show(string hex) {
	try {
		WavAudio audio = WavCodec.decode(Hex.decode(hex));
		Console.print(f"{audio.channels} {audio.frameCount} {audio.channel(1)[1]}");
	} catch (FormatError e) {
		Console.print(e.message());
	}
}

void main() {
""" + "".join(f'\tshow("{raw.hex()}");\n' for raw in (whole, piped, piped[:-1])) + "}\n")
        self.assertEqual(lines, ["2 2 0.5", "2 2 0.5", "WAV data chunk length is not aligned to frame stride"])

    def test_wav_takes_the_extensible_header_and_every_sample_format(self):
        halves = [0.0, 0.5, -1.0]
        files = [_wav(1, 24, 24, b"".join(int(v * 0x800000).to_bytes(3, "little", signed=True) for v in halves)),
                 _wav(1, 32, 24, b"".join(int(v * 0x80000000).to_bytes(4, "little", signed=True) for v in halves)),
                 _wav(1, 8, 8, bytes(int(v * 128) + 128 for v in halves)),
                 _wav(3, 32, 32, struct.pack("<3f", *halves)),
                 _wav(3, 64, 64, struct.pack("<3d", *halves)),
                 _wav(1, 16, 16, struct.pack("<3h", 0, 16384, -32768), channels=3),
                 _wav(2, 16, 16, struct.pack("<3h", 0, 0, 0))]
        calls = "".join(f'\tshow("{raw.hex()}");\n' for raw in files)
        lines = _run("""import Library.Audio.Formats;
import Library.Audio.WavCodec;
import Library.Core.Bytes.Hex;

void show(string hex) {
	try {
		WavAudio audio = WavCodec.decode(Hex.decode(hex));
		i64 last = audio.frameCount - 1;
		i64 lastChannel = audio.channels - 1;
		WavAudio again = WavCodec.decode(WavCodec.encode(audio));
		Console.print(f"{sampleFormatName(audio.format)} {audio.channels} {audio.frameCount} {audio.channel(0)[0]} {audio.channel(lastChannel)[last]} {again.channel(lastChannel)[last]}");
	} catch (IError e) {
		Console.print(e.message());
	}
}

void main() {
""" + calls + "}\n")
        self.assertEqual(lines, ["i24 1 3 0 -1 -1", "i32 1 3 0 -1 -1", "u8 1 3 0 -1 -1", "f32 1 3 0 -1 -1", "f64 1 3 0 -1 -1",
                                 "i16 3 1 0 -1 -1", "WAV format 2 is not PCM or floating point"])


DEVICE_IMPORTS = """import Library.Audio.Devices.AudioBlock;
import Library.Audio.Devices.AudioDevice;
import Library.Audio.Devices.AudioHost;
import Library.Audio.Devices.AudioStream;
import Library.Audio.Devices.DeviceBackend;
import Library.Audio.Devices.VirtualAudio;
import Library.System.Clock;

/// Leaves every block silent. Some blocks take `rounds` of work.
class Silence implements IAudioCallback {
	public Atomic<i64> frames = Atomic<i64>(0);
	public Atomic<i64> late = Atomic<i64>(0);
	public i64 rounds = 0;
	i64 calls = 0;
	f64 made = 0.0;

	@dsp public void process(AudioBlock block) {
		self.frames.add(block.frames);
		self.calls += 1;
		if (self.rounds > 0 && self.calls % 30 == 0 && self.calls <= 120) {
			self.late.add(1);
			self.made = work(self.rounds);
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
    def test_a_stream_reports_latency_time_and_the_loss_of_its_device(self):
        with tempfile.TemporaryDirectory() as raw, mock.patch.dict(os.environ, native_sdks.host_audio(self, Path(raw))):
            lines = _run(DEVICE_IMPORTS + """
void main() {
	VirtualAudioBackend backend = VirtualAudioBackend.simple(48000.0, 480);
	AudioDeviceHost host = AudioDeviceHost.withBackend(backend);
	AudioStream stream = host.open(AudioStreamConfig(output = AudioEndpoint("virtual")), Silence());
	try {
		stream.start();
		Console.print(f"{stream.outputLatency} {stream.time.nanoseconds}");
		backend.run(0.01);
		i64 first = stream.time.nanoseconds;
		backend.run(0.01);
		Console.print(f"{stream.blockCount} {stream.time.frame} {stream.time.nanoseconds - first}");
		bool idle = host.update();
		backend.unplug("virtual");
		Console.print(stream.state == AudioStreamState.Failed);
		try { stream.start(); } catch (StateError e) { Console.print(e.message()); }
		bool changed = host.update();
		Console.print(f"{idle} {changed} {host.update()} {host.devices().length}");
	} finally {
		stream.close();
	}
	AudioDeviceHost none = AudioDeviceHost.withBackend(UnsupportedAudioBackend(AudioBackendKind.WebAudio, "no audio here"));
	try { none.open(AudioStreamConfig(output = AudioEndpoint()), Silence()).close(); } catch (AudioUnsupportedError e) { Console.print(e.message()); }
}
""")
        self.assertEqual(lines, ["480 0", "2 480 10000000", "true",
                                 "the audio stream lost its device; AudioDeviceHost.update starts it again when there is one",
                                 "false true false 0", "no audio here"])

    @unittest.skipUnless(sys.platform == "darwin", "needs CoreAudio's headers")
    def test_coreaudio_fills_the_buffer_of_each_channel(self):
        # The class that fills the buffers belongs to the package, so the program is a copy of it with a `main`.
        with tempfile.TemporaryDirectory() as raw:
            pkg = Path(raw) / "Audio" / "Devices"
            shutil.copytree(ROOT / "stdlib" / "Audio", pkg.parent)
            (pkg / "buffer_lists.h").write_text(BUFFER_LISTS)
            manifest = (pkg / "btrc.toml").read_text()
            bound = 'symbols = [\n\t"CFDataCreate", '
            self.assertEqual(manifest.count(bound), 1)
            views = {"two_buffers": "AudioBufferListRecView", "one_buffer": "AudioBufferListRecView",
                     "no_time": "AudioTimeStampRecView", "no_flags": "ForeignWriteView"}
            (pkg / "btrc.toml").write_text(manifest.replace(
                bound, 'header = ["buffer_lists.h"]\nsymbols = [\n\t'
                + "".join(f'"{name}", ' for name in (*views, "sample_of", "sample_of_both")) + '"CFDataCreate", ').replace(
                "[native.bindings.overrides.CFDataCreate]",
                "".join(f'[native.bindings.overrides.{name}]\nresult = "view:{view}"\n\n' for name, view in views.items())
                + "[native.bindings.overrides.CFDataCreate]"))
            (pkg / "Main.btrc").write_text("""import Library.Audio.Devices.CoreAudioBackend;
import Library.Audio.Devices.CoreAudioEndpoint;
import Library.Audio.Devices.DeviceBackend;
import Library.Audio.Devices.RawAudioUnit;
import Library.Audio.Devices.StreamProgress;

class Halves extends DeviceCallback {
	Halves() {
		super(MemoryRange.allocate<f32>(0), MemoryRange.allocate<f32>(8), StreamProgress());
	}

	@dsp public override void process(i64 frames, i64 inputTime, i64 outputTime) {
		MemoryRange<f32> packed = self.output;
		for (i64 i = 0; i < packed.length; i += 1) {
			packed[i] = i < frames * 2 ? (i % 2 == 0 ? 0.25 : 0.5) : 7.0;
		}
	}
}

void main() {
	DeviceFormat format = DeviceFormat(48000.0, 48000.0, 0, 2, 4, 4, 0, 0);
	CoreAudioRenderState state = CoreAudioRenderState(CoreAudioEndpoint(0, 0, format, 0, 0));
	Halves halves = Halves();
	state.callback = halves;
	state.runSlice(no_flags(), no_time(), 2, two_buffers());
	Console.print(f"{sample_of(0, 0)} {sample_of(0, 1)} {sample_of(0, 2)} {sample_of(1, 0)} {sample_of(1, 1)} {sample_of(1, 2)}");
	state.runSlice(no_flags(), no_time(), 2, one_buffer());
	Console.print(f"{sample_of_both(0)} {sample_of_both(1)} {sample_of_both(2)} {sample_of_both(3)} {sample_of_both(4)} {sample_of_both(5)}");
	// More frames than announced don't fit: nothing is called, and it counts as a gap.
	state.runSlice(no_flags(), no_time(), 5, one_buffer());
	Console.print(halves.progress.missCount);
}
""")
            res = build(pkg, Path(raw) / "store", jobs=2)
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            shown = subprocess.run([res.executable], capture_output=True, text=True, timeout=60, check=True).stdout
        # Each buffer has room for three frames and gets two; the third is silent.
        self.assertEqual(shown.splitlines(), ["0.25 0.25 0 0.5 0.5 0", "0.25 0.5 0.25 0.5 0 0", "1"])

    @unittest.skipUnless(sys.platform == "darwin", "opens this Mac's default output")
    def test_the_default_output_of_this_mac_calls_back_in_step_with_the_clock(self):
        lines = _run(DEVICE_IMPORTS + """
void main() {
	AudioDeviceHost host = AudioDeviceHost.system();
	if (host.defaultOutput() == null) {
		Console.print("no output");
		return;
	}
	Silence silence = Silence();
	AudioStream stream = host.open(AudioStreamConfig(output = AudioEndpoint()), silence);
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
		i64 frames = silence.frames.get();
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
	Silence silence = Silence();
	AudioStream stream = host.open(AudioStreamConfig(output = AudioEndpoint(), bufferFrames = 256), silence);
	try {
		stream.start();
		Clock.sleepMillis(500);
		stream.stop();
		i64 without = stream.xrunCount;
		silence.rounds = i64(speed * 2.0 * f64(stream.bufferFrames + stream.outputLatency) / stream.sampleRate);
		silence.calls = 0;
		stream.start();
		Clock.sleepMillis(1500);
		stream.stop();
		Console.print(f"{without} {stream.xrunCount - without} {silence.late.get()}");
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
