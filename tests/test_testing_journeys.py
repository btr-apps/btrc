"""btrc-drive tells the truth about a journey: a step that nothing took, or that showed something else, fails."""

import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path

from test_testing_tools import Programs, ROOT, UI, WINDOW
from btrc.build import build
from manifests import manifest


class Player(Programs):
    """btrc-drive, and a player for it to drive."""

    PLAYER = WINDOW + """import Library.Commands.{Command, Commands};
import Library.Core.Data.JSON;
import Library.Core.Time.Duration;
import Library.Core.Time.Stopwatch;
import Library.Core.Time.Clock;

void main() {
	UISession session = UISession.headless(640, 400, 120.0);
	try {
		Handle<View> root = window(session, 640.0, 400.0);
		Handle<View> play = button(session, root, "play");
		Handle<View> stop = button(session, root, "stop");
		session.tree.setEnabled(stop, false);
		ControlHost host = session.host;
		bool playing = false;
		Deadline loaded = Deadline.after(Duration.fromMillis(300));
		host.onClick(play, (Handle<View> clicked) => {
			playing = !playing;
			host.tree.setTitle(clicked, playing ? "Pause" : "Play");
		});
		session.commands.register(Command("player.view", description = "What the player shows"), (args) => {
			Map<string, JSONValue> track = {"name": JSONValue.Text("Intro"), "loaded": JSONValue.Bool(loaded.isExpired)};
			return JSONValue.Object({"playing": JSONValue.Bool(playing), "volume": JSONValue.Int(1), "track": JSONValue.Object(track)});
		});
		session.sync();
		AutoQAHarness.serveIfDriverSockSet(session, UITelemetry(120.0));
	} finally {
		session.close();
	}
}
"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        tool = Path(cls.folder.name) / "btrc-drive"
        shutil.copytree(ROOT / "tools" / "btrc-drive", tool, ignore=shutil.ignore_patterns("build"))
        app = Path(cls.folder.name) / "Player"
        app.mkdir()
        (app / "btrc.toml").write_text(manifest("Player", *UI))
        (app / "Player.btrc").write_text(cls.PLAYER)
        cls.tool, cls.app = build(tool, cls.store, jobs=2), build(app, cls.store, jobs=2)

    def journey(self, *steps: dict) -> tuple[bool, list]:
        """Whether a journey through the player passes, and why each of its steps fails (None for one that doesn't)."""
        self.assertEqual(self.tool.diagnostics + self.app.diagnostics, [])
        script = Path(self.folder.name) / f"{self.id()}.json"
        script.write_text(json.dumps({"name": "player", "steps": steps}))
        ran = subprocess.run([self.tool.executable, "run", "--cuj", str(script), self.app.executable],
                             capture_output=True, text=True, timeout=60, env={**os.environ, "BTRC_GUI_BACKGROUND": "1"})
        self.assertTrue(ran.stdout, ran.stderr)
        shown = json.loads(ran.stdout)
        self.assertEqual(ran.returncode, 0 if shown["passed"] else 1)
        return shown["passed"], [step.get("assertion_error") if isinstance(step, dict) else None
                                 for step in shown["results"]]


class Journeys(Player):
    def test_input_that_nobody_took_fails(self):
        self.assertEqual(self.journey(
            {"op": "click", "tag": "play"},
            {"op": "click", "tag": "stop"},
            {"op": "click", "tag": "stop", "dispatched": False},
            {"op": "click", "tag": "play", "dispatched": False},
            {"op": "events", "events": [{"type": "click", "tag": "play"}, {"type": "click", "tag": "stop"}]},
            {"op": "undo"},
        ), (False, [None, "the app took nothing", None, "the app took the input, and the step expects it to take nothing",
                    "the app took 1 of 2 events", "there was nothing to undo"]))

    def test_expect_and_query_compare_what_the_app_shows(self):
        view = {"op": "query", "id": "player.view"}
        self.assertEqual(self.journey(
            {**view, "expect": {"playing": False, "volume": 1.0, "track": {"name": "Intro"}}},
            {"op": "expect", "title": "Play"},
            {"op": "expect", "tag": "stop", "expect": {"enabled": False}},
            {"op": "expect", "tag": "record", "absent": True},
            {"op": "click", "tag": "play"},
            {"op": "expect", "tag": "play", "expect": {"title": "Pause"}},
            {**view, "expect": {"playing": True}},
        ), (True, [None] * 7))
        self.assertEqual(self.journey(
            {**view, "expect": {"track": {"name": "Outro"}}},
            {**view, "expect": {"track": {"length": 3}}},
            {"op": "expect", "tag": "play", "expect": {"title": "Pause"}},
            {"op": "expect", "tag": "play", "absent": True},
            {"op": "expect", "title": "Record"},
            {"op": "inspect", "tag": "record"},
        ), (False, ['track.name is "Intro" (expected "Outro")', "track.length is missing (expected 3)",
                    'title is "Play" (expected "Pause")', "the app still has this node", "the app has no such node",
                    "the app has no such node"]))

    def test_wait_lasts_until_what_it_expects_or_its_limit(self):
        loaded = {"op": "wait", "id": "player.view", "expect": {"track": {"loaded": True}}}
        self.assertEqual(self.journey(
            {"op": "query", "id": "player.view", "expect": {"track": {"loaded": False}}},
            {**loaded, "timeoutMs": 40}, loaded,
            {"op": "wait", "ms": 10}, {"op": "wait", "tag": "play"},
            {"op": "wait", "title": "Pause", "timeoutMs": 40},
        ), (False, [None, "track.loaded is false (expected true)", None, None, None, "the app has no such node"]))


if __name__ == "__main__":
    unittest.main()
