"""Edits of an `AudioBusMixer`, an `EffectChain` and a `SignalGraph` in which the program's own code edits the same one.

An edit asks processors for a state, and it lets go of processors and plans, whose destructors run then. All of that can be
code of the program, so an edit can find its own mixer changed after it. The destructor of a state can't do that: the audio
thread has the state, so the compiler refuses one that changes what threads share. The one of a plan may end on any thread too, and
publishes the next plan with what every thread may use. Each test runs an edit again and again, and the
change comes in the first call of the program's code that the edit makes, then in the second, until it makes no more. After each
run, everything that is still there is heard once, and nothing else is: each part of the sound is another power of two.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest tests.test_audio_destructors
"""

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402
from manifests import manifest  # noqa: E402

PLACES = """
/// Which change comes, and in which call of the program's code.
class Place {
	public i64 left = 0;
	public i64 changed = 0;
	public i64 wrong = 0;
	public Function<void()>? change = null;
	public Place() {}
}
class Places {
	public static Place now = Place();
	/// What the program's code does each time that an edit calls it.
	public static void pass() {
		Place now = Places.now;
		if (now.left == 0) { return; }
		now.left -= 1;
		Function<void()>? change = now.change;
		if (now.left > 0 || change == null) { return; }
		now.changed += 1;
		try {
			change();
		} catch (IError error) {}
	}
}
/// A processor that leaves the sound as it is.
class Hook extends AudioProcessorBase {
	public Hook() { super([AudioParameter("unused", "", ParameterRange(0.0, 1.0, 0.0))]); }
	~Hook() { Places.pass(); }
	@exclusive public override IAudioProcessorState newState(f64 sampleRate, i64 maxBlockSize) {
		Places.pass();
		return HookState();
	}
}
class HookState implements IAudioProcessorState {
	public HookState() {}
	@dsp public void reset() {}
	@dsp public void processBlock(MemoryRange<f32> left, MemoryRange<f32> right, i64 frames) {}
}
/// Runs `call` with `change` inside it at each place in turn. `make` returns both and a check for one run.
i64 atEachPlace(string name, Function<(Function<void()>, Function<void()>, Function<bool()>)()> make) {
	i64 places = 0;
	while (places < 500) {
		var (call, change, isRight) = make();
		Places.now.changed = 0;
		Places.now.change = change;
		Places.now.left = places + 1;
		string error = "";
		try {
			call();
		} catch (IError thrown) {
			error = thrown.message();
		}
		Places.now.left = 0;
		Places.now.change = null;
		if (Places.now.changed == 0) { break; }
		places += 1;
		if (!isRight()) {
			Places.now.wrong += 1;
			Console.print(f"{name}, call {places} of the program: wrong {error}");
		}
	}
	return places;
}
void tell(i64 places) { Console.print(f"wrong {Places.now.wrong} inside {places > 0}"); }
"""

IMPORTS = """import Library.Audio.DSP.AudioBusMixer;
import Library.Audio.DSP.AudioParameters;
import Library.Audio.DSP.AudioProcessor;
import Library.Audio.DSP.EffectChain;
import Library.Audio.DSP.Effects;
import Library.Audio.DSP.SignalGraph;
import Library.Audio.DSP.IStereoSource;
import Library.Audio.Realtime.PlanSwitch;
import Library.Core.Collections.Handle;
import Library.Core.Concurrency.Atomic;
import Library.Core.Math.ParameterRange;
"""


class DestructorsInside(unittest.TestCase):
    def test_a_state_whose_destructor_edits_is_refused(self):
        silent = "	public HookState() {}\n"
        self.assertIn(silent, PLACES)
        with tempfile.TemporaryDirectory() as folder:
            program = Path(folder) / "Inside"
            program.mkdir()
            (program / "btrc.toml").write_text(manifest("Inside", "Library.Core", "Library.Audio"))
            (program / "Main.btrc").write_text(IMPORTS + PLACES.replace(silent, f"{silent}	~HookState() {{ Places.pass(); }}\n") + """
void main() {
	EffectChain chain = EffectChain();
	chain.add(Hook());
	EffectChainPlayer player = chain.takePlayer();
}
""")
            result = build(program, Path(folder) / "store", jobs=2, check_only=True)
        self.assertTrue(any("E0136" in each and "'HookState'" in each for each in result.diagnostics), result.diagnostics)


if __name__ == "__main__":
    unittest.main()
