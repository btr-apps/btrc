"""Builds a release program with a list and prints what one frame of it costs, for each number of rows.

From the repository root, with nothing else running:
    nix develop -c env PYTHONPATH=tests python3 tests/benchmark_list.py --rows 1000 100000 --frames 2000 [--against ../other-worktree]

The window is 1,200 by 800 without a display, and a row is 24 high. In each frame the list scrolls by a few rows, or a row that is
seen changes, or a row comes in at the start and another one goes. "shown" is the time until the views have their new places and
texts, and "drawn" the time that our own backend takes for the picture; a backend of the system does that by itself. The retains are
those of both, counted in a second program whose C also counts. The time for a frame shouldn't grow with the rows.
"""

import argparse
import os
import statistics
import subprocess
import tempfile
from pathlib import Path
from unittest import mock

import benchmark_runtime
import test_counts

benchmark_runtime.PROGRAM = """import Library.Core.Reactive.StateList;
import Library.Core.Time.Clock;
import Library.UI.FrameBuffer;
import Library.UI.Inspection;
import Library.UI.Items.ItemLayout;
import Library.UI.Tree.Session;
import Library.UI.View.{UI, View};

/// Prints the nanoseconds of each frame until the views are in place, and until the picture is drawn.
i32 main(Vector<string> args) {
	string what = args[1];
	i64 rows = args[2].parseI64() || 1;
	i64 frames = args[3].parseI64() || 1;
	Vector<string> songs = Vector<string>(rows);
	for (i64 i = 0; i < rows; i += 1) {
		songs.push(f"Song {i}");
	}
	UISession session = UISession.headless(1200, 800, 120.0);
	try {
		StateList<string> list = StateList<string>(songs);
		View shown = UI.items<string>(list, (song) => UI.label(song.value), ItemLayout.Rows(24.0));
		UI.window("Songs", 1200, 800).body(shown).mount(session.host);
		FrameBuffer frame = FrameBuffer();
		session.sync();
		session.captureFrame(frame);
		UISyntheticEvent on = UISyntheticEvent.Scroll(shown.handle, 0.0, 70.0);
		UISyntheticEvent back = UISyntheticEvent.Scroll(shown.handle, 0.0, -70.0);
		Vector<i64> times = Vector<i64>(frames * 2);
		for (i64 i = 0; i < frames; i += 1) {
			string text = songs[i % rows];
			i64 began = Clock.monotonicNanos();
			if (what == "scroll") {
				session.dispatchEvent((i / 200) % 2 == 0 ? on : back);
			} else if (what == "change") {
				list.changeItem(list.keyAt(i % 8), (old) => text);
			} else {
				list.insert(0, text);
				list.removeItem(list.keyAt(list.length - 1));
			}
			session.sync();
			i64 placed = Clock.monotonicNanos();
			session.captureFrame(frame);
			i64 drawn = Clock.monotonicNanos();
			times.push(placed - began);
			times.push(drawn - placed);
		}
		for time in times {
			Console.print(time);
		}
	} finally {
		session.close();
	}
	return 0;
}
"""
benchmark_runtime.PACKAGES = ("Library.Core", "Library.Commands", "Library.Geometry", "Library.Image", "Library.UI")
WHAT = ("scroll", "change", "insert")


def ran(program: str, *words: object) -> subprocess.CompletedProcess:
    return subprocess.run([program, *map(str, words)], check=True, capture_output=True, text=True)


def microseconds(program: str, *words: object) -> list[float]:
    """The median of a frame until the views are in place, then of the picture, and the slowest of 100 frames for both together."""
    times = [int(line) / 1000 for line in ran(program, *words).stdout.split()]
    both = sorted(a + b for a, b in zip(times[::2], times[1::2]))
    return [statistics.median(times[::2]), statistics.median(times[1::2]), both[len(both) * 99 // 100]]


def retains(program: str, what: str, rows: int, frames: int) -> float:
    """What a frame counts, without what the program counts once."""
    few, many = (int(ran(program, what, rows, each).stderr.split()[-2]) for each in (frames, 2 * frames))
    return (many - few) / frames


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--rows", type=int, nargs="+", required=True)
    parser.add_argument("--frames", type=int, required=True)
    parser.add_argument("--jobs", type=int, default=2, help="compilers at once while building")
    parser.add_argument("--against", type=Path, help="another tree to build the same program with")
    options = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="btrc-bench-") as directory:
        folder = Path(directory)
        compiler = folder / "counting-cc"
        compiler.write_text(test_counts.WRAPPER)
        compiler.chmod(0o755)
        folder.joinpath("counting-cc.h").write_text(test_counts.COUNT)
        for n, tree in enumerate(each.resolve() for each in (options.against, benchmark_runtime.ROOT) if each):
            timed = benchmark_runtime.executable(tree, folder / f"{n}", options.jobs)
            with mock.patch.dict(os.environ, BTRC_CC=str(compiler)):
                counted = benchmark_runtime.executable(tree, folder / f"{n}-counted", options.jobs)
            print(f"{tree.name}: {options.frames} frames, load {os.getloadavg()[0]:.1f}, in microseconds")
            print(f"{'':<10}{'rows':>10}{'shown':>10}{'drawn':>10}{'99 of 100':>12}{'retains':>10}")
            for what in WHAT:
                for rows in options.rows:
                    shown, drawn, slow = microseconds(timed, what, rows, options.frames)
                    print(f"{what:<10}{rows:>10}{shown:>10.1f}{drawn:>10.1f}{slow:>12.1f}{retains(counted, what, rows, 100):>10.1f}")


if __name__ == "__main__":
    main()
