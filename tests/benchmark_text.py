"""Builds a release program that resizes a window full of text, and prints what one size costs.

From the repository root, with nothing else running:
    nix develop -c env PYTHONPATH=tests BTRC_GUI_BACKGROUND=1 python3 tests/benchmark_text.py --words 1000 --sizes 1000 [--system]

The window is 1,600 by 1,200 with labels of ten words in five columns. For each size it gets four points narrower, down to 1,100, and
then wider again, and all labels break again where they have to. "laid out" is the time until the views have their new places. "drawn"
is that of the picture: our own backend's, or with `--system` that of AppKit for a real window, which gets one size for each refresh of
the display.
"""

import argparse
import os
import statistics
import subprocess
import tempfile
from pathlib import Path

import benchmark_runtime

PROGRAM = """import Library.Core.Time.Clock;
import Library.UI.FrameBuffer;
import Library.UI.Inspection;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.Session;
import Library.UI.View.{UI, View};
IMPORTS
/// Ten words, others for each label, so that not all of them break at the same width.
string wordsOf(i64 label) {
	Vector<string> known = ["a", "to", "the", "over", "quick", "window", "display", "language", "typesetter", "independent", "of"];
	string text = f"{label}";
	for (i64 i = 1; i < 10; i += 1) { text = f"{text} {known[(label * 7 + i * i * 3) % known.length]}"; }
	return text;
}

View wordsIn(i64 labels) {
	Vector<View> across = [];
	for (i64 c = 0; c < 5; c += 1) {
		Vector<View> down = [];
		for (i64 r = c; r < labels; r += 5) { down.push(UI.label(wordsOf(r))); }
		across.push(UI.column(down).grow());
	}
	return UI.row(across);
}

/// Prints the nanoseconds of each size until the views are in place, and until the picture is drawn.
i32 main(Vector<string> args) {
	i64 labels = (args[1].parseI64() || 10) / 10;
	i64 sizes = args[2].parseI64() || 1;
	Vector<i64> times = Vector<i64>(sizes * 2);
OPEN
		UI.window("Words", 1600, 1200).body(wordsIn(labels)).mount(session.host);
		session.sync();
		for (i64 i = 0; i < sizes; i += 1) {
			i64 step = i % 250;
			f64 width = f64(1600 - 4 * (step < 125 ? step : 250 - step));
			i64 began = Clock.monotonicNanos();
			RESIZE
			i64 placed = Clock.monotonicNanos();
			i64 waited = 0;
			DRAW
			i64 drawn = Clock.monotonicNanos();
			times.push(placed - began);
			times.push(drawn - placed - waited);
		}
CLOSE
	for time in times { Console.print(time); }
	return 0;
}
"""
OURS = {"IMPORTS": "", "OPEN": """	FrameBuffer frame = FrameBuffer();
	UISession session = UISession.headless(1600, 1200, 120.0);
	try {""", "RESIZE": """session.dispatchEvent(UISyntheticEvent.Resize(width, 1200.0));
			session.sync();""", "DRAW": "session.captureFrame(frame);", "CLOSE": "	} finally { session.close(); }"}
SYSTEM = {"IMPORTS": "import Library.UI.Backends.{AppKitBackend, AppKitWindow};\n", "OPEN": """	AppKitWindow window = AppKitWindow.create("Words", ThemeMode.Dark);
	try {
	window.setContentSize(1600.0, 1200.0);
	window.show();
	AppKitBackend backend = AppKitBackend(ThemeMode.Dark);
	try {
	backend.attachWindow(window);
	UISession session = UISession.withBackend(backend, 1600.0, 1200.0, 60.0, backend, ThemeMode.Dark, 1.0, 128, true);
	try {
		backend.attachSession(session);""", "RESIZE": "window.setContentSize(width, 1200.0);", "DRAW": """window.displayIfNeeded();
			// AppKit shows what has changed with the next refresh of the display.
			i64 waits = Clock.monotonicNanos();
			Clock.sleepNanos(i64(1e9 / session.displayRefreshHz));
			waited = Clock.monotonicNanos() - waits;
			backend.pumpEvents();""", "CLOSE": """	} finally { session.close(); }
	} finally { backend.close(); }
	} finally { window.close(); }"""}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--words", type=int, nargs="+", required=True)
    parser.add_argument("--sizes", type=int, required=True)
    parser.add_argument("--system", action="store_true", help="a real window of AppKit")
    parser.add_argument("--jobs", type=int, default=2, help="compilers at once while building")
    options = parser.parse_args()
    benchmark_runtime.PROGRAM = PROGRAM
    for name, code in (SYSTEM if options.system else OURS).items():
        benchmark_runtime.PROGRAM = benchmark_runtime.PROGRAM.replace(name, code)
    benchmark_runtime.PACKAGES = ("Library.Core", "Library.Commands", "Library.Geometry", "Library.Image", "Library.System", "Library.UI")
    with tempfile.TemporaryDirectory(prefix="btrc-bench-") as folder:
        program = benchmark_runtime.executable(benchmark_runtime.ROOT, Path(folder), options.jobs)
        print(f"{options.sizes} sizes, load {os.getloadavg()[0]:.1f}, in milliseconds")
        print(f"{'words':>8}{'laid out':>10}{'drawn':>10}{'both, 99 of 100':>17}{'slowest':>10}")
        for words in options.words:
            ran = subprocess.run([program, str(words), str(options.sizes)], check=True, stdout=subprocess.PIPE, text=True, timeout=300)
            times = [int(line) / 1e6 for line in ran.stdout.split()]
            both = sorted(a + b for a, b in zip(times[::2], times[1::2]))
            print(f"{words:>8}{statistics.median(times[::2]):>10.3f}{statistics.median(times[1::2]):>10.3f}{both[len(both) * 99 // 100]:>17.3f}{both[-1]:>10.3f}")


if __name__ == "__main__":
    main()
