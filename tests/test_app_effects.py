"""Effects and effect rules that a program declares: `annotation @network;` and
`@effect(forbids = [@network]) annotation @audioSafe;`.

From the repository root:
    nix develop -c python3 -B -m unittest tests/test_app_effects.py
"""

import sys
import unittest

from test_build import ROOT
from test_language import Case

sys.path.insert(0, str(ROOT / "engine" / "python"))

import tool_commands  # noqa: E402
from btrc import ide, jobs  # noqa: E402
from btrc.build import LANGUAGE  # noqa: E402
from formatted import format_source  # noqa: E402

SHAPES = '[package]\nname = "Shapes"\n'
RULES = """/// Talks to the network.
public annotation @network;

/// Only this package can name it.
annotation @inner;

/// For the audio thread: nothing here may wait or reach the network.
@effect(forbids = [@blocking, @network, @inner])
public annotation @audioSafe;

@network
public void sendPacket() {}

public interface IVoice {
	@audioSafe void render();
}
"""
IMPORT = "import Neighbor.Rules;\n\n"
REPORT = IMPORT + "void report() {\n\tsendPacket();\n}\n\n"


class AppEffects(Case):
    """The rules are in one package, and the program that uses them in another."""

    def test_a_changed_rule_checks_again_what_uses_it(self):
        workspace = self.workspace("Gallery")
        workspace.add("Shapes", SHAPES, Rules=RULES)
        workspace.main("mix();", before=REPORT.replace("Neighbor", "Shapes") + "@audioSafe void mix() {\n\treport();\n}\n\n")
        error = "Program.btrc:8:2: error E0136: 'mix' forbids 'network', reached 'network' via mix > report"
        self.assertEqual(workspace.build().diagnostics, [error])
        workspace.add("Shapes", SHAPES, Rules=RULES.replace("@blocking, @network", "@blocking"))
        self.assertEqual(workspace.build().diagnostics, [])
        workspace.add("Shapes", SHAPES, Rules=RULES)
        self.assertEqual(workspace.build().diagnostics, [error])


class AppEffectTools(Case):
    """The formatter, the docs and the editor."""

    def test_the_formatter_writes_a_programs_annotation_as_the_languages_own(self):
        loaded = jobs.language({"language": str(LANGUAGE), "identity": "test"})
        wrong = ("annotation   @ network;\n@effect( forbids=[ @blocking,@network ] )   public annotation @uiThread;\n\n"
                 "@uiThread @network void a() {}\n\n@( noThrow , uiThread ) void b(@uiThread Function<void()> f) {}\n")
        right = ("annotation @network;\n@effect(forbids = [@blocking, @network]) public annotation @uiThread;\n\n"
                 "@uiThread @network void a() {}\n\n@(noThrow, uiThread) void b(@uiThread Function<void()> f) {}\n")
        self.assertEqual(format_source(wrong, loaded), right)
        self.assertEqual(format_source(right, loaded), right)

    def test_the_docs_and_the_editor_show_a_rule(self):
        workspace = self.workspace("Gallery")
        workspace.add("Shapes", SHAPES, Rules=RULES)
        workspace.main("mix();", before="import Shapes.Rules;\n\n@audioSafe void mix() {}\n\n")
        text = "\n".join(page.read_text() for page in tool_commands.write_docs([workspace.root / "Shapes"], workspace.root / "pages"))
        self.assertIn("## `@audioSafe`\n\n```btrc\n@effect(forbids = [@blocking, @network, @inner])\n"
                      "public annotation @audioSafe\n```\n\nFor the audio thread", text)
        server = ide.IdeWorkspace(workspace.package, workspace.store, workspace.language)
        self.addCleanup(server.shutdown)
        hover = server.hover("Program.btrc", 3, 4)
        self.assertEqual(hover["type"], "@audioSafe forbids inner, network, blocks")
        self.assertIn("For the audio thread", hover["doc"])
        found = server.definition("Program.btrc", 3, 4)
        self.assertEqual((found["path"], found["line"], found["symbol"]), ("../Shapes/Rules.btrc", 9, "@audioSafe"))
        shown = [each["label"] for each in server.completions("Program.btrc", 3, 4) if each["kind"] == "Annotation"]
        self.assertIn("audioSafe", shown)


if __name__ == "__main__":
    unittest.main()
