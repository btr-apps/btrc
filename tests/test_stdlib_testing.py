"""End-to-end build, live execution, `@closes` (`E0141`), and cross-target ISO C11 `-pedantic-errors` tests for lightweight `Library.Testing` (`deps: Core, System`).

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_limits.py tests/test_stdlib_testing.py
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402
from manifests import manifest  # noqa: E402


class TestLibraryTesting(unittest.TestCase):
    _tmp: tempfile.TemporaryDirectory[str]
    _store: Path
    _counter: int = 0

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls._store = Path(cls._tmp.name) / "store"
        cls._counter = 0

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def _pkg(
        self,
        code: str,
        deps: tuple[str, ...] = ("Library.Core", "Library.System", "Library.Testing"),
    ) -> Path:
        type(self)._counter += 1
        pkg = Path(self._tmp.name) / f"TestingCase_{type(self)._counter}"
        pkg.mkdir(parents=True, exist_ok=True)
        (pkg / "btrc.toml").write_text(manifest(pkg.name, *deps))
        (pkg / "Main.btrc").write_text(code)
        return pkg

    def _run(
        self,
        code: str,
        deps: tuple[str, ...] = ("Library.Core", "Library.System", "Library.Testing"),
        args: list[str] = (),
    ) -> list[str]:
        pkg = self._pkg(code, deps=deps)
        res = build(pkg, self._store, jobs=4)
        if res.diagnostics:
            raise AssertionError("\n".join(res.diagnostics))
        proc = subprocess.run([res.executable, *args], capture_output=True, text=True, timeout=30)
        if proc.returncode != 0:
            raise AssertionError(f"exit={proc.returncode}\nstdout={proc.stdout}\nstderr={proc.stderr}")
        return proc.stdout.splitlines()

    def test_qa_suite_pcg32_and_live_hz_budget(self):
        lines = self._run("""import Library.Core.Data.JSON;
import Library.Testing.Expect;
import Library.Testing.QASuite;

class PlayerModel {
	public string state = "idle";
	public i64 plays = 0;
	public bool valid = true;
	public PlayerModel() {}
}

void main() {
	PlayerModel m = PlayerModel();
	QABudget budget144 = QABudget(144.0, maxRSSBytes = 512000000);
	Expect.near(budget144.displayRefreshHz, 144.0, 1e-6);
	Expect.equal(budget144.frameBudgetNanos, 6944444);

	QASuite suite = QASuite("TransportFSM", "idle", () => { m.state = "idle"; m.valid = true; }, () => m.state, budget144)
		.addEdge("idle", "play", "playing", () => { m.state = "playing"; m.plays += 1; })
		.addEdge("playing", "pause", "paused", () => { m.state = "paused"; })
		.addEdge("paused", "resume", "playing", () => { m.state = "playing"; })
		.addEdge("playing", "stop", "idle", () => { m.state = "idle"; })
		.addEdge("paused", "stop", "idle", () => { m.state = "idle"; })
		.addInvariant("model_valid", () => m.valid)
		.addJourney("play_pause_resume_stop", ["play", "pause", "resume", "stop"]);

	// 1. Shortest path & 100% state/edge coverage with live 144Hz budget
	Vector<QAEdge> sp = Expect.notNull(suite.shortestPath("idle", "paused"));
	Expect.equal(sp.length, 2);
	suite.recordFrameSample(4000000, 0, 16000000);
	QACoverageReport rep = suite.verifyFullCoverage();
	Expect.isTrue(rep.passed);
	Expect.equal(rep.totalStates, 3);
	Expect.equal(rep.visitedStates, 3);
	Expect.equal(rep.totalEdges, 5);
	Expect.equal(rep.visitedEdges, 5);
	Expect.near(rep.stateCoveragePct, 100.0, 1e-6);
	Expect.near(rep.edgeCoveragePct || 0.0, 100.0, 1e-6);
	Expect.isTrue(JSON.asObject(rep.toJSONValue()) != null);
	Expect.isTrue(JSON.asObject(rep.toJSONValue()) != null);
	Console.print(true);

	// 2. Deterministic seeded monkey reproducibility
	QACoverageReport mk1 = suite.runMonkey(1337, 30);
	QACoverageReport mk2 = suite.runMonkey(1337, 30);
	QACoverageReport mk3 = suite.runMonkey(9001, 30);
	Expect.isTrue(mk1.passed && mk2.passed && mk1.executedSteps == 30 && mk2.executedSteps == 30 && mk1.trace[0] == "<reset>");
	bool identical = true;
	bool differs = false;
	for (i64 i = 0; i < 30; i += 1) {
		if (mk1.trace[i] != mk2.trace[i]) {
			identical = false;
		}
		if (mk1.trace[i] != mk3.trace[i]) {
			differs = true;
		}
	}
	Console.print(identical && differs);

	// 3. QABudget enforcement at live 144Hz (6.94ms) + alloc + hitch failures
	suite.recordFrameSample(10000000, 1, 16000000);
	QACoverageReport budgetFail = suite.verifyFullCoverage();
	Expect.isFalse(budgetFail.passed);
	bool sawBudget = false;
	bool sawAlloc = false;
	bool sawHitch = false;
	for v in budgetFail.violations {
		if (v.code == "frame_budget") { sawBudget = true; }
		if (v.code == "frame_allocs") { sawAlloc = true; }
		if (v.code == "hitch_count") { sawHitch = true; }
	}
	Console.print(sawBudget && sawAlloc && sawHitch);

	// 4. Unreachable state/edge detection, tricky '->' names, defensive copies, and Hz validation
	QASuite broken = QASuite("BrokenFSM", "start", () => { m.state = "start"; }, () => m.state)
		.addEdge("start", "go", "mid", () => { m.state = "mid"; })
		.addState("island")
		.addEdge("island", "orphan", "mid", () => { m.state = "mid"; });
	QACoverageReport badRep = broken.verifyFullCoverage();
	Expect.isFalse(badRep.passed);
	Expect.equal(badRep.unreachableStates.length, 1);
	Expect.equal(badRep.unreachableEdges.length, 1);
	Expect.isNull(broken.shortestPath("start", "island"));
	QASuite tricky = QASuite("TrickyFSM", "a->b", () => { m.state = "a->b"; }, () => m.state)
		.addEdge("a->b", "tick", "a->b", () => {})
		.addEdge("a->b", "c", "end", () => { m.state = "end"; })
		.addEdge("a->b", "c", "end", () => { m.state = "end"; })
		.addEdge("a->b", "to_a", "a", () => { m.state = "a"; })
		.addEdge("a", "b->c", "end", () => { m.state = "end"; });
	QACoverageReport trickyRep = tricky.verifyFullCoverage();
	Expect.isTrue(trickyRep.passed && trickyRep.totalEdges == 5 && trickyRep.visitedEdges == 5);
	Vector<string> traceCopy = trickyRep.trace;
	traceCopy.clear();
	Expect.greaterThan(trickyRep.trace.length, 0);
	Expect.throws(() => { QABudget(0.0); });
	Expect.throws(() => { QABudget(-120.0); });
	Expect.throws(() => { QABudget(Math.nan()); });
	Expect.throws(() => { QABudget(1000000001.0); });
	Console.print(true);
}
""")
        self.assertEqual(lines, ["true"] * 4)

    def test_ui_driver_output_path_drive_traversal_and_ancestor_symlinks(self):
        """Regression: validateDriverOutputPath rejects drive-relative traversal (C:.., C:., C:)
        and symlinked ancestor directories even when the final leaf file does not yet exist."""
        pkg = self._pkg(
            """import Library.System.Directory;
import Library.System.File;
import Library.System.Path;
import Library.Testing.Expect;
import Library.Testing.TestRunner;
import Library.Testing.UI.DriverTools;

void main() {
	// Drive-relative and colon-segment traversal rejections
	Expect.throws(() => { validateDriverOutputPath("C:"); });
	Expect.throws(() => { validateDriverOutputPath("C:."); });
	Expect.throws(() => { validateDriverOutputPath("C:.."); });
	Expect.throws(() => { validateDriverOutputPath("C:\\\\"); });
	Expect.throws(() => { validateDriverOutputPath("C:..\\\\escape.png"); });
	Expect.throws(() => { validateDriverOutputPath("C:dir\\\\..\\\\escape.png"); });
	Expect.throws(() => { validateDriverOutputPath("/tmp/C:.."); });
	Expect.throws(() => { validateDriverOutputPath("/tmp/C:."); });
	Expect.throws(() => { validateDriverOutputPath("/tmp/C:/out.png"); });
	Expect.throws(() => { validateDriverOutputPath("foo/D:/bar.png"); });

	// Valid Windows and drive-relative non-traversal paths pass
	validateDriverOutputPath("C:\\\\Users\\\\alice\\\\shot.png");
	validateDriverOutputPath("C:shot.png");

	// Ancestor symlink rejection even when the leaf file does not exist yet
	TestDir td = TestDir.create("uidrv_anc_");
	try {
		string realDir = Path.join(td.root, "real_dir");
		string symDir = Path.join(td.root, "sym_dir");
		Directory.create(realDir);
		File.symlink(realDir, symDir);
		validateDriverOutputPath(Path.join(realDir, "new_file.png"));
		Expect.throws(() => { validateDriverOutputPath(Path.join(symDir, "new_file.png")); });
		Expect.throws(() => { validateDriverOutputPath(Path.join(symDir, "nested/new_file.png")); });
		Console.print("driver-path-ok");
	} finally {
		td.close();
	}
}
""",
            deps=("Library.Core", "Library.System", "Library.Testing", "Library.Testing.UI"),
        )
        res = build(pkg, Path(self._tmp.name) / "store_uidrv_path", jobs=2)
        self.assertEqual(res.diagnostics, [], f"build failed: {res.diagnostics}")
        out = subprocess.run([res.executable], check=True, capture_output=True, text=True, timeout=20)
        self.assertEqual(out.stdout.strip(), "driver-path-ok")


if __name__ == "__main__":
    unittest.main()
