"""Effects and effect rules that a program declares: `annotation @network;` and
`@effect(forbids = [@network]) annotation @audioSafe;`.

From the repository root:
    nix develop -c python3 -B -m unittest tests/test_app_effects.py
"""

import sys
import unittest

from test_build import ROOT, Workspace
from test_language import Case
from manifests import manifest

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
RUN = REPORT + "void run(@audioSafe Function<void()> callback) {\n\tcallback();\n}\n\n"


class AppEffects(Case):
    """The rules are in one package, and the program that uses them in another."""

    def rules(self, *lines: str, before: str = IMPORT) -> Workspace:
        workspace = self.workspace("Gallery")
        workspace.write("btrc.toml", manifest("Gallery", "Library.Core", folders={"Neighbor": "../Neighbor"}))
        workspace.main(*lines, before=before)
        return workspace

    def refused(self, before: str, *errors: str) -> None:
        self.assertEqual(self.rules(before=before).build().diagnostics, [f"Program.btrc:{error}" for error in errors])

    def test_a_program_that_keeps_its_rules_builds(self):
        workspace = self.rules(
            "Sine sine = Sine();", "run(() => sine.render());", "Console.print(mix(10, 20));", before=RUN + (
                "i64 half(i64 value) {\n\treturn value / 2;\n}\n\n"
                "@(audioSafe, noThrow) i64 mix(i64 left, i64 right) {\n\treturn half(left) + half(right);\n}\n\n"
                "class Sine implements IVoice {\n\tpublic Sine() {}\n\n\t@audioSafe public void render() {}\n}\n\n"))
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), ["15"])

    def test_a_rule_is_checked_through_every_call(self):
        self.refused(REPORT + "@audioSafe void mix() {\n\tsendPacket();\n}\n\n",
                     "8:2: error E0136: 'sendPacket' has effect 'network', forbidden here (network)")
        self.refused(REPORT + "@audioSafe void mix() {\n\treport();\n}\n\n",
                     "8:2: error E0136: 'mix' forbids 'network', reached 'network' via mix > report")
        self.refused(IMPORT + "@audioSafe @network void both() {}\n\n",
                     "3:26: error E0136: effect 'network' conflicts with restriction 'network' on 'both'")

    def test_a_rule_forbids_the_languages_own_effects(self):
        before = ("@effect(forbids = [@throws, @allocates]) annotation @calm;\n\n"
                  "@calm i64 divide(i64 a, i64 b) {\n\treturn a / b;\n}\n\n"
                  "@calm Vector<i64> all() {\n\treturn [1, 2];\n}\n\n")
        errors = self.rules(before=before).build().diagnostics
        self.assertEqual([error.split(": ")[1] for error in errors], ["error E0136"] * 3)
        # Dividing can throw, and allocates the error that it throws.
        self.assertEqual([error.split(":")[1] for error in errors], ["4", "4", "8"])

    def test_an_implementation_keeps_the_rule_of_its_interface(self):
        self.refused(IMPORT + "class Loud implements IVoice {\n\tpublic Loud() {}\n\n\tpublic void render() {}\n}\n\n",
                     "3:7: error E0137: 'render' must keep effect restriction 'inner' from 'IVoice'")
        self.refused(REPORT + "class Chatty implements IVoice {\n\tpublic Chatty() {}\n\n"
                     "\t@audioSafe public void render() {\n\t\treport();\n\t}\n}\n\n",
                     "11:3: error E0136: 'Chatty.render' forbids 'network', "
                     "reached 'network' via Chatty.render > report")

    def test_a_function_type_has_a_rule(self):
        self.refused(RUN + "void closures() {\n\trun(() => sendPacket());\n\trun(() => report());\n}\n\n",
                     "12:12: error E0136: 'sendPacket' has effect 'network', forbidden here (network)")
        self.refused(RUN + "void closures() {\n\trun(() => report());\n}\n\n",
                     "12:12: error E0136: closure in 'closures' forbids 'network', "
                     "reached 'network' via closures > report")
        self.refused(RUN + "void pass(Function<void()> any) {\n\trun(any);\n}\n\n",
                     "12:6: error E0103: expected @audioSafe Function<void()>, found Function<void()>")
        self.refused(IMPORT + "void wrong(@network Function<void()> callback) {}\n\n",
                     "3:12: error E0139: effect qualifier on 'Function<void()>' must restrict an effect")

    def test_an_annotation_that_no_module_in_sight_declares(self):
        for before, column, name in (
                ("@unknown void typo() {}\n\n", 2, "unknown"), ("@(unknown, noThrow) void typo() {}\n\n", 3, "unknown"),
                ("@inner void hidden() {}\n\n", 2, "inner"),
                ("@effect(forbids = [@nothing]) annotation @missing;\n\n", 21, "nothing"),
                ("void typo(@sharp Function<void()> callback) {}\n\n", 11, "sharp")):
            with self.subTest(before):
                self.refused(IMPORT + before, f"3:{column}: error E0101: unknown annotation '@{name}'")
        self.refused("@network void send() {}\n\n", "1:2: error E0101: unknown annotation '@network'")

    def test_a_rule_lists_effects_and_not_rules(self):
        self.refused(IMPORT + "@effect(forbids = [@audioSafe]) annotation @nested;\n\n",
                     "3:21: error E0139: '@audioSafe' is a rule, and a rule forbids effects")

    def test_an_error_names_a_rule_that_its_module_doesnt_import(self):
        workspace = self.rules(before="import Gallery.Runner;\n\n"
                               "void pass(@ui Function<void()> any) {\n\trun(any);\n}\n\n")
        workspace.write("Runner.btrc", IMPORT + "public void run(@(audioSafe, noThrow) Function<void()> callback) {}\n")
        self.assertEqual(workspace.build().diagnostics, [
            "Program.btrc:4:6: error E0103: expected @audioSafe @noThrow Function<void()>, found @ui Function<void()>"])

    def test_a_rule_forbids_one_kind_of_blocking(self):
        before = ("@effect(forbids = [@blocking(io)]) annotation @noFiles;\n\n@blocking(io) void read() {}\n\n"
                  "@blocking(threadWait) void rest() {}\n\n"
                  "void run(@noFiles Function<void()> callback) {\n\tcallback();\n}\n\n"
                  "void runUi(@ui Function<void()> callback) {\n\tcallback();\n}\n\n"
                  "interface IVoice {\n\t@noFiles void render();\n}\n\n")
        fine = ("@noFiles void waits() {\n\trest();\n}\n\nvoid given(@ui Function<void()> any) {\n\trun(any);\n}\n\n"
                "class Quiet implements IVoice {\n\tpublic Quiet() {}\n\n\t@ui public void render() {}\n}\n\n")
        self.assertEqual(self.rules("run(() => waits());", before=before + fine).build().diagnostics, [])
        self.refused(before + "@noFiles void reads() {\n\tread();\n}\n\n",
                     "20:2: error E0136: 'read' has effect 'blocks:io', forbidden here (blocks:io)")
        self.refused(before + "void given(@noFiles Function<void()> any) {\n\trunUi(any);\n}\n\n",
                     "20:8: error E0103: expected @ui Function<void()>, found @noFiles Function<void()>")
        self.refused(before + "class Loud implements IVoice {\n\tpublic Loud() {}\n\n\tpublic void render() {}\n}\n\n",
                     "19:7: error E0137: 'render' must keep effect restriction 'blocks:io' from 'IVoice'")

    def test_an_annotation_is_declared_once(self):
        self.refused("annotation @calm;\n\nannotation @calm;\n\n",
                     "3:13: error E0111: '@calm' is already declared in Gallery.Program")

    def test_an_annotation_and_a_function_can_have_one_name(self):
        workspace = self.rules("network();", before="annotation @network;\n\n@network void network() {}\n\n")
        self.assertEqual(workspace.build().diagnostics, [])

    def test_the_words_are_still_names(self):
        self.prints(["3"], "i64 annotation = 1;", "i64 forbids = 2;", "Console.print(annotation + forbids);",
                    before="", corpus="Gallery")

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
