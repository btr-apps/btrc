"""The build, end to end: builds the Hello package, edits it the way people do, and checks what
runs again.

From the repository root:
    nix develop -c python3 -B -m unittest discover -s tests
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc import queries, run, scheduler, toolchain  # noqa: E402
from btrc.build import (FORM, Result, build, kept, opened, packed, sources, state_key,  # noqa: E402
                        state_path)
from btrc.store import Store, digest, key, write  # noqa: E402
from benchmark import write_package  # noqa: E402
from manifests import core_imports, declare, here, manifest  # noqa: E402
from shared_tools import own_store  # noqa: E402

HELLO = ["385", "3000000000", "-2147483648"]  # what the Hello package prints
# Writes 4,000 entries into a store, as a build does. Every 20th is large enough for a blob.
WRITES = """import sys
from pathlib import Path
from btrc.store import INLINE, Store, key
store = Store(Path(sys.argv[1]))
for each in range(4000):
    store.write_entry(key(each), b"%d" % each + bytes(0 if each % 20 else INLINE))
"""


def run_program(executable, seconds: int = 40, **options) -> subprocess.CompletedProcess:
    """Runs a program that a test built. One that never ends is stopped by the processor time that it used, not by
    the clock, so a busy machine doesn't stop a program that is right."""
    return subprocess.run(["sh", "-c", f'ulimit -S -t {seconds}; exec "$0"', str(executable)], capture_output=True, text=True,
                          timeout=600, **options)


def declared(file: str, name: str) -> str:
    """Where the language declares a feature, as an error says it: the file, the line of its first annotation and its
    name."""
    lines = (ROOT / "spec" / "language" / file).read_text().splitlines()
    [line] = [at for at, text in enumerate(lines) if re.match(rf"\w.* {name}[<(]", text)]
    while lines[line - 1].startswith("@"):
        line -= 1
    return f"language/{file}:{line + 1}: '{name}'"


class Workspace:
    """A private copy of tests/corpus that builds one of its packages, with its own cache unless it
    is given one to share."""

    def __init__(self, test: unittest.TestCase, corpus: str = "Hello", store: Path | None = None):
        directory = tempfile.TemporaryDirectory(prefix="btrc-test-")
        test.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.package = self.root / corpus
        shutil.copytree(ROOT / "tests" / "corpus", self.root, dirs_exist_ok=True, ignore=shutil.ignore_patterns("build"))
        if "../Core" in (self.package / "btrc.toml").read_text():
            self.core()
        self.store = store or self.root / "store"
        self.language, self.target = ROOT / "spec", ""

    def core(self) -> None:
        """Puts a copy of Library.Core beside the package, for one that uses the Core in this folder."""
        shutil.copytree(ROOT / "stdlib" / "Core", self.root / "Core", ignore=shutil.ignore_patterns("build"))

    def own_language(self) -> Path:
        """Gives the workspace its own copy of the language, which a test can then change, and builds for plain C."""
        self.language, self.target = self.root / "spec", "c"
        shutil.copytree(ROOT / "spec", self.language)
        return self.language

    def build(self, jobs: int = 1, keep_days: float = 30, target: str = "", profile: str = "") -> Result:
        return build(self.package, self.store, jobs=jobs, language=self.language, keep_days=keep_days,
                     target=target or self.target, profile=profile)

    def write(self, name: str, text: str) -> None:
        """The file has the new text at once: a program that looks at it meanwhile never finds it empty."""
        made = self.package.parent / "written.btrc"
        made.write_text(text)
        os.replace(made, self.package / name)

    def add(self, name: str, declared: str, **modules: str) -> None:
        """Writes a package beside the workspace's own, or adds to one that is there: its package
        file and these modules."""
        folder = self.root / name
        folder.mkdir(parents=True, exist_ok=True)
        declare(folder, declared)
        for module, text in modules.items():
            (folder / f"{module}.btrc").write_text(text)

    def main(self, *lines: str, before: str = "") -> None:
        """Replaces Program.btrc with a `main` of these lines, after `before`."""
        body = "".join(f"\t{line}\n" for line in lines)
        self.write("Program.btrc", f"{core_imports(before + body)}{before}void main() {{\n{body}}}\n")

    def edit(self, name: str, old: str, new: str) -> None:
        path = self.package / name
        text = path.read_text()
        assert old in text, f"{old!r} isn't in {name}"
        path.write_text(text.replace(old, new, 1))

    def c(self, module: str, instances: bool = False) -> str:
        """The C file the build wrote for a module, or the one for the instances of its generic
        functions and classes."""
        return (self.package / "build" / (self.target or here()) / ("instances" if instances else "") / f"{module}.c").read_text()

    def output(self, result: Result) -> list[str]:
        return run_program(result.executable, check=True).stdout.splitlines()


class Incremental(unittest.TestCase):
    """After one full build, each kind of edit runs again only the jobs it can affect."""

    def setUp(self):
        self.workspace = Workspace(self)
        self.first = self.workspace.build()
        self.assertEqual(self.first.diagnostics, [])

    def rebuild(self) -> list[str]:
        result = self.workspace.build()
        self.assertEqual(result.diagnostics, [])
        return result.ran()

    def test_a_second_build_reads_nothing_and_looks_nothing_up(self):
        result = self.workspace.build()
        self.assertEqual(result.ran(), [])
        self.assertEqual((result.files_read, result.lookups), (0, 0))
        self.assertEqual(self.workspace.output(result), HELLO)

    def test_a_comment_edit_stops_after_parse(self):
        self.workspace.edit("Geometry.btrc", "//! Small integer helpers.", "//! Small integer helpers, edited.")
        self.assertEqual(self.rebuild(), ["parse Hello.Geometry"])

    def test_a_comment_inside_a_function_stops_after_parse(self):
        self.workspace.edit("Geometry.btrc", "return x * x;", "return x  *  x; // squared")
        self.assertEqual(self.rebuild(), ["parse Hello.Geometry"])

    def test_moving_a_declaration_stops_after_parse(self):
        self.workspace.edit("Geometry.btrc", "/// 1 + 4", "\n\n// Moved down.\n/// 1 + 4")
        self.assertEqual(self.rebuild(), ["parse Hello.Geometry"])

    def test_a_body_edit_checks_one_function_and_compiles_its_module(self):
        self.workspace.edit("Geometry.btrc", "return x * x;", "return x * x + x;")
        self.assertEqual(self.rebuild(), ["parse Hello.Geometry", "check Hello.Geometry.square",
                                          "compile Hello.Geometry", "link Hello"])

    def test_the_c_compiler_of_an_edit_starts_before_the_c_is_there(self):
        """It has ended and left no folder behind when its file is compiled, when the C is the same as before, and when
        the edit is wrong."""
        started, begin = [], toolchain.Early

        def early(command):
            started.append(begin(command))
            return started[-1]
        with mock.patch.object(toolchain, "Early", early):
            for old, new, compiles in (("x * x;", "x * x + 1;", True), ("x + 1;", "x + 1; // the same", False),
                                       ("x + 1;", "x +;", False)):
                self.workspace.edit("Geometry.btrc", old, new)
                ran = self.workspace.build().ran()
                self.assertEqual("compile Hello.Geometry" in ran, compiles, ran)
        self.assertIn(len(started), (0, 3))  # gcc has no command that this could start
        for each in started:
            self.assertIsNotNone(each.process.returncode)
            self.assertFalse(Path(each.folder.name).exists())

    def test_a_new_function_reaches_no_caller(self):
        self.workspace.edit("Geometry.btrc", "/// 1 + 4", "public i32 cube(i32 x) {\n\treturn x * x * x;\n}\n\n/// 1 + 4")
        self.assertEqual(self.rebuild(), ["parse Hello.Geometry", "check Hello.Geometry.cube",
                                          "compile Hello.Geometry", "link Hello"])

    def test_a_renamed_parameter_reaches_no_caller(self):
        # The name changes the C but not the object file, so the program isn't linked again either.
        self.workspace.edit("Geometry.btrc", "square(i32 x) {\n\treturn x * x;",
                            "square(i32 side) {\n\treturn side * side;")
        self.assertEqual(self.rebuild(), ["parse Hello.Geometry", "check Hello.Geometry.square",
                                          "compile Hello.Geometry"])

    def test_a_changed_signature_checks_only_the_functions_that_call_it(self):
        # sumOfSquares calls square. main calls sumOfSquares, so main isn't checked again.
        self.workspace.edit("Geometry.btrc", "square(i32 x) {", "square(i32 x, i32 scale) {")
        result = self.workspace.build()
        self.assertEqual(result.diagnostics, ["Geometry.btrc:12:12: error E0103: 'square' takes 2 arguments, not 1"])
        self.assertEqual(result.ran(), ["parse Hello.Geometry", "check Hello.Geometry.square",
                                        "check Hello.Geometry.sumOfSquares"])

    def test_fixing_an_error_brings_the_program_back(self):
        self.workspace.edit("Geometry.btrc", "return x * x;", "return x * true;")
        self.assertEqual(self.workspace.build().diagnostics,
                         ["Geometry.btrc:5:11: error E0106: no '*' takes (i32, bool)"])
        self.assertFalse((self.workspace.package / "build" / here() / "Hello.Geometry.c").exists())
        self.workspace.edit("Geometry.btrc", "return x * true;", "return x * x;")
        self.assertEqual(self.workspace.output(self.workspace.build()), HELLO)

    def test_a_deleted_output_comes_back_from_the_cache(self):
        Path(self.first.executable).unlink()
        result = self.workspace.build()
        self.assertEqual((result.ran(), result.files_read), ([], 0))
        self.assertEqual(self.workspace.output(result), HELLO)

    def test_a_deleted_module_leaves_no_output_behind(self):
        extra = self.workspace.package / "Extra.btrc"
        extra.write_text("public i32 one() {\n\treturn 1;\n}\n")
        self.rebuild()
        build = self.workspace.package / "build"
        outputs = [build / here() / "Hello.Extra.c", build / "objects" / here() / "Hello.Extra.o"]
        self.assertTrue(all(path.exists() for path in outputs))
        extra.unlink()
        self.assertEqual(self.rebuild(), [])  # the program is the first build's again, and the cache has its link
        self.assertEqual([path for path in outputs if path.exists()], [])

    def test_a_program_has_the_threads_of_core_when_a_form_needs_them(self):
        (self.workspace.package / "btrc.toml").write_text(manifest("Hello", "Library.Core"))
        self.workspace.main("i64 one = 1;", "Console.print(one);")
        self.rebuild()
        threads = self.workspace.package / "build" / here() / "Library.Core.Concurrency.Task.c"
        self.assertFalse(threads.exists())
        self.workspace.main("Task<i64> task = spawn(() => i64(3));", "Console.print(task.join());")
        result = self.workspace.build()
        self.assertEqual([], result.diagnostics)
        self.assertEqual(["3"], self.workspace.output(result))
        self.assertTrue(threads.exists())

    def test_an_error_is_reported_again_after_an_unrelated_edit(self):
        self.workspace.edit("Program.btrc", "void main() {", "void main() {\n\ti32 y = z;")
        first = self.workspace.build().diagnostics
        self.workspace.edit("Geometry.btrc", "//! Small integer helpers.", "//! Small integer helpers, edited.")
        result = self.workspace.build()
        self.assertEqual(result.ran(), ["parse Hello.Geometry"])
        self.assertEqual((len(first), result.diagnostics), (1, first))

    def test_a_comment_edit_in_the_language_checks_nothing_again(self):
        workspace = Workspace(self)
        language = workspace.own_language() / "language" / "btrc.btrd"
        self.assertEqual(workspace.build().diagnostics, [])
        language.write_text(language.read_text().replace("/// Negation.", "/// Negation of a number."))
        self.assertEqual(workspace.build().ran(), [])
        # Adding a comment above a language error still reports the updated line number.
        base = language.read_text()
        language.write_text(base + "\n@nope\nnode Broken;\n")
        first = workspace.build().diagnostics[0]
        language.write_text(base + "\n// extra line\n@nope\nnode Broken;\n")
        second = workspace.build().diagnostics[0]
        self.assertEqual(int(second.split(":")[2]) - int(first.split(":")[2]), 1)

    def test_a_private_member_edit_checks_no_other_module(self):
        self.workspace.write(
            "Counter.btrc",
            "public class Counter {\n\tprivate i64 secret = 1;\n\tpublic i64 value() {\n\t\treturn self.secret;\n\t}\n}\n")
        self.workspace.main("Console.print(Counter().value());", before="import Hello.Counter;\n\n")
        first = self.workspace.build()
        self.assertEqual((first.diagnostics, self.workspace.output(first)), ([], ["1"]))
        # Changing a private field's type and adding a private field check nothing in Program.
        self.workspace.write(
            "Counter.btrc",
            "public class Counter {\n\tprivate i32 secret = 2;\n\tprivate i64 extra = 3;\n"
            "\tpublic i64 value() {\n\t\treturn i64(self.secret) + self.extra;\n\t}\n}\n")
        second = self.workspace.build()
        self.assertEqual((second.diagnostics, self.workspace.output(second)), ([], ["5"]))
        self.assertFalse(any(step.startswith("check Hello.Program") for step in second.ran()), second.ran())
        # Adding a private helper method neither checks nor recompiles Program.
        self.workspace.write(
            "Counter.btrc",
            "public class Counter {\n\tprivate i32 secret = 2;\n\tprivate i64 extra = 3;\n"
            "\tprivate i64 helper() {\n\t\treturn self.extra * 2;\n\t}\n"
            "\tpublic i64 value() {\n\t\treturn i64(self.secret) + self.helper();\n\t}\n}\n")
        third = self.workspace.build()
        self.assertEqual((third.diagnostics, self.workspace.output(third)), ([], ["8"]))
        self.assertFalse(any("Hello.Program" in step.name for step in third.steps), third.steps)
        # Valid cross-module builds record zero `has private` edges in the graph.
        _, graph = kept(state_path(str(self.workspace.package), here(), ""), True)[1]
        self.assertEqual(queries.Graph(graph).nodes("has private"), [])
        # Failing private lookups still trigger lazy `has private` checks and update cleanly when fixed.
        self.workspace.main("Console.print(Counter().helper());", before="import Hello.Counter;\n\n")
        fourth = self.workspace.build()
        self.assertEqual(fourth.diagnostics, ["Program.btrc:4:26: error E0115: 'helper' is private to 'Counter'"])
        self.workspace.write(
            "Counter.btrc",
            "public class Counter {\n\tprivate i32 secret = 2;\n\tprivate i64 extra = 3;\n"
            "\tpublic i64 helper() {\n\t\treturn self.extra * 2;\n\t}\n"
            "\tpublic i64 value() {\n\t\treturn i64(self.secret) + self.helper();\n\t}\n}\n")
        fifth = self.workspace.build()
        self.assertEqual((fifth.diagnostics, self.workspace.output(fifth)), ([], ["6"]))
        _, graph = kept(state_path(str(self.workspace.package), here(), ""), True)[1]
        self.assertEqual(queries.Graph(graph).nodes("has private"), [])
        # Missing member error (E0101) upgrades to E0115 if a matching private member is added later.
        self.workspace.main("Console.print(Counter().later());", before="import Hello.Counter;\n\n")
        self.assertEqual(self.workspace.build().diagnostics,
                         ["Program.btrc:4:26: error E0101: 'Counter' has no member 'later'"])
        self.workspace.write(
            "Counter.btrc",
            "public class Counter {\n\tprivate i64 later() {\n\t\treturn 9;\n\t}\n}\n")
        self.assertEqual(self.workspace.build().diagnostics,
                         ["Program.btrc:4:26: error E0115: 'later' is private to 'Counter'"])
        # Adding a conflicting private member to a parent triggers E0127 on a subclass in another module.
        self.workspace.main("Console.print(Sub().tag());",
                            before="import Hello.Counter;\n\nclass Sub extends Counter {\n"
                                   "\tpublic i64 tag() { return 1; }\n}\n\n")
        self.assertEqual(self.workspace.build().diagnostics, [])
        self.workspace.write(
            "Counter.btrc",
            "public class Counter {\n\tprivate i64 tag() {\n\t\treturn 2;\n\t}\n}\n")
        self.assertEqual(self.workspace.build().diagnostics,
                         ["Program.btrc:4:13: error E0127: 'tag' is already a member of 'Counter'"])
        # Self-cycle inheritance must not mark own_type as private inside its own body.
        self.workspace.main("Console.print(true);",
                            before="class Loop extends Loop {\n\tprivate i64 f() { return self.f; }\n}\n\n")
        self.assertIn("Program.btrc:2:31: error E0103: expected i64, found Function<i64()>",
                      self.workspace.build().diagnostics)

    def test_an_unrelated_generic_instance_recompiles_no_other_vtable_module(self):
        self.workspace.write(
            "Box.btrc",
            "public class Box<T> {\n\tpublic T value;\n\tpublic Box(T value) {\n\t\tself.value = value;\n\t}\n"
            "\tpublic T get() {\n\t\treturn self.value;\n\t}\n}\n")
        self.workspace.write(
            "UseInt.btrc",
            "import Hello.Box;\n\npublic class IntBox extends Box<i64> {\n\tpublic IntBox(i64 v) { super(v); }\n}\n"
            "public i64 readInt() {\n\treturn IntBox(7).get();\n}\n")
        self.workspace.main("Console.print(readInt());", before="import Hello.Box;\nimport Hello.UseInt;\n\n")
        first = self.workspace.build()
        self.assertEqual((first.diagnostics, self.workspace.output(first)), ([], ["7"]))
        # Instantiating Box<f64> in Program must not recompile UseInt, even though IntBox has generic vtable entries.
        self.workspace.main("Console.print(readInt());", "Console.print(Box<f64>(2.5).get());",
                            before="import Hello.Box;\nimport Hello.UseInt;\n\n")
        second = self.workspace.build()
        self.assertEqual((second.diagnostics, self.workspace.output(second)), ([], ["7", "2.5"]))
        self.assertNotIn("compile Hello.UseInt", second.ran())

    def test_a_package_file_that_breaks_is_reported(self):
        # The package has no modules any more, and nothing asks about the ones it had: a rule asks again
        # only for what it read on the strength of what is still true.
        self.workspace.write("btrc.toml", "[package]\n")
        self.assertEqual(self.workspace.build().diagnostics,
                         ["btrc.toml:1:1: error E0144: 'package' has no 'name'"])
        (self.workspace.package / "btrc.toml").unlink()
        self.assertEqual(self.workspace.build().diagnostics,
                         ["btrc.toml: error E0004: a package needs a btrc.toml"])
        self.workspace.write("btrc.toml", manifest("Hello"))
        result = self.workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(self.workspace.output(result), HELLO)


class Scale(unittest.TestCase):
    def generated(self, modules: int, functions: int) -> Workspace:
        workspace = Workspace(self)
        shutil.rmtree(workspace.package)
        workspace.package = write_package(workspace.root, modules=modules, functions=functions)
        return workspace

    def test_a_build_folder_that_is_a_link_is_none_of_the_files(self):
        """It can be on another disk. The files of a tool are all that its folder has, whatever they end in."""
        with tempfile.TemporaryDirectory() as folder:
            os.makedirs(os.path.join(folder, "elsewhere"))
            os.makedirs(tool := os.path.join(folder, "tool"))
            Path(tool, "Main.btrc").write_text("")
            os.symlink(os.path.join(folder, "elsewhere"), os.path.join(tool, "build"))
            self.assertEqual([os.path.join(tool, "Main.btrc")], [*sources(tool, tool, ("",))])

    def test_a_function_that_needs_itself_for_a_bigger_type_each_time_is_reported(self):
        workspace = Workspace(self)
        grow = ("class Crate<T> {\n\tpublic T value;\n\n\tpublic Crate(T value) {\n\t\tself.value = value;\n\t}\n}\n\n"
                "i64 grow<U>(U a, i64 left) {\n\tif (left == 0) {\n\t\treturn 0;\n\t}\n"
                "\treturn 1 + grow<Crate<U>>(Crate<U>(a), left - 1);\n}\n\n")
        workspace.main("Console.print(grow<i64>(1, 3));", before=grow)
        # In a process of its own, so that the test ends when the build doesn't.
        process = subprocess.run([sys.executable, "-B", "-m", "btrc", "build", str(workspace.package), "--store",
                                  str(workspace.store), "--jobs", "1"], cwd=ROOT / "engine" / "python",
                                 capture_output=True, text=True, timeout=20)
        self.assertEqual(process.returncode, 1)
        self.assertIn("error E0132: recursive use of 'grow' keeps growing its type arguments", process.stderr)
        # A larger argument that stays the same from then on needs only one more instance.
        workspace.edit("Program.btrc", "grow<Crate<U>>(Crate<U>(a)", "grow<Crate<i64>>(Crate<i64>(1)")
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), ["3"])

    def test_a_body_edit_costs_the_same_however_much_else_there_is(self):
        # The saved graph reaches only what read the edited function, so nothing else is looked up.
        lookups = {}
        for functions in (2, 6):
            workspace = self.generated(3, functions)
            self.assertEqual(workspace.build().diagnostics, [])
            workspace.edit("Module0.btrc", "total + i * 0;", "total + i * 7;")
            result = workspace.build()
            self.assertEqual(result.diagnostics, [])
            lookups[functions] = result.lookups
        self.assertEqual(lookups[6], lookups[2])

    def test_a_part_of_the_graph_in_which_only_a_reader_or_a_dependency_changes_is_packed_again(self):
        """The parts are put back before the nodes that nothing reads are deleted, as an editor does between two edits."""
        reads = {"A": "B", "D": "C", "E": "B", "F": "G"}

        def file(name):
            yield from ()
            return reads[name]

        def declaration(_name):
            yield from ()
            return 1

        def parse(_name):
            yield [("declaration", "H")]
            return 1

        def healthy(name):
            [other] = yield [("file", name)]
            yield [("parse", other), ("declaration", "G")]
            return 1

        def modules():
            yield [("healthy", name) for name in reads]
            return 1

        def built(saved):
            engine = queries.Engine(queries.as_rules(file, declaration, parse, healthy, modules), queries.Graph(saved),
                                    [], mock.Mock(next=lambda wait: None), None)
            for each in reads:
                engine.change(("file", each), reads[each])
            engine.run(("modules",))
            engine.graph.release(lambda: None)
            engine.prune({("modules",)})
            return engine.graph.packed()

        def nodes(saved):
            return {node: entry for piece in saved.values() for node, entry in opened(piece).items()}
        first = built({})
        reads["A"] = reads["F"] = "C"  # each query but the file's has the same value as before
        second = built({**first})
        self.assertEqual(nodes(second), nodes(built({})))
        self.assertNotEqual(nodes(second)["healthy", "A"], nodes(first)["healthy", "A"])
        self.assertEqual({part for part in first if second[part] is first[part]}, {"D", "E"})

    def test_an_edit_packs_only_the_parts_of_the_graph_that_it_changes(self):
        packed, pack, seal = {}, queries.Graph.packed, queries.sealed
        for modules in (4, 9):
            workspace, parts, kept_ones = self.generated(modules, 2), set(), []
            self.assertEqual(workspace.build().diagnostics, [])

            def note(nodes, parts=parts):
                parts.add(os.path.basename(queries.Graph.part(next(iter(nodes)))))
                return seal(nodes)

            def look(graph, kept_ones=kept_ones):
                loaded = graph.loaded()
                kept_ones += [opened(piece) == loaded[part] for part, piece in graph.same.items()]
                return pack(graph)
            for old, new in (("total + i * 0;", "total + i * 7;"), ("total + i * 7;", "total + i * 0;")):
                workspace.edit("Module0.btrc", old, new)
                with mock.patch.object(queries, "sealed", note), mock.patch.object(queries.Graph, "packed", look):
                    self.assertEqual(workspace.build().diagnostics, [])
            self.assertGreater(len(kept_ones), 3)
            self.assertNotIn(False, kept_ones)
            packed[modules] = parts
        self.assertEqual(packed[4], packed[9])
        self.assertLessEqual(packed[4], {"", "Module0.btrc"})

    def test_an_edit_adds_only_what_changed_to_the_saved_graph(self):
        added = {}
        for modules in (4, 12):
            workspace, sizes, files = self.generated(modules, 2), [], set()
            self.assertEqual(workspace.build().diagnostics, [])
            for turn in range(30):
                before = {path: path.read_bytes() for path in (workspace.package / "build").glob("graph-*")}
                workspace.edit("Module0.btrc", f"total + i * {turn};", f"total + i * {turn + 1};")
                self.assertEqual(workspace.build().diagnostics, [])
                _, (_, pieces) = kept(state_path(str(workspace.package), here(), ""), True)
                (graph,) = {place[0] for place, _ in pieces.values()}
                files.add(graph)
                now, used = Path(graph).read_bytes(), sum(place[2] for place, _ in pieces.values())
                self.assertLessEqual(len(now), 2 * used)
                self.assertEqual([str(each) for each in (workspace.package / "build").glob("graph-*")], [graph])
                if (old := before.get(Path(graph))) and now.startswith(old):
                    sizes.append(len(now) - len(old))
            self.assertEqual(len(files), 2)  # once half of one is of no use, the other one takes its place
            self.assertGreater(len(sizes), 15)
            added[modules] = max(sizes)
        self.assertLess(added[12], 2 * added[4])

    def test_an_edit_unpacks_only_the_parts_of_the_graph_that_it_reaches(self):
        unpacked, load = {}, queries.Graph.load
        for modules in (4, 9):
            workspace, parts = self.generated(modules, 2), set()
            self.assertEqual(workspace.build().diagnostics, [])
            workspace.edit("Module0.btrc", "total + i * 0;", "total + i * 7;")

            def note(graph, part, parts=parts):
                parts |= {os.path.basename(part)} & {os.path.basename(each) for each in graph.saved}
                load(graph, part)
            with mock.patch.object(queries.Graph, "load", note):
                self.assertEqual(workspace.build().diagnostics, [])
            unpacked[modules] = parts
        self.assertEqual(unpacked[4], unpacked[9])
        # The others were saved as they were, so an edit in one of them finds all that it needs.
        for old, new, wanted in (("i * 0;", "i * 7;", {"parse", "check", "compile", "link"}), ("i * 7;", "i * 0;", set())):
            workspace.edit("Module7.btrc", old, new)
            self.assertEqual({each.split()[0] for each in workspace.build().ran()}, wanted)

    def test_a_new_function_reaches_only_the_functions_that_call_that_name(self):
        # Every function in Module1 has a variable named `total`. A new public function `total` in
        # Module0, which Module1 imports, is a name none of them calls, so none is checked again.
        workspace = self.generated(2, 3)
        self.assertEqual(workspace.build().diagnostics, [])
        with (workspace.package / "Module0.btrc").open("a") as module:
            module.write("public i32 total(i32 x) {\n\treturn x;\n}\n")
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(result.ran(), ["parse Generated.Module0", "check Generated.Module0.total",
                                        "compile Generated.Module0", "link Generated"])


class Cache(unittest.TestCase):
    def setUp(self):
        own_store(self)

    def test_a_clean_checkout_finds_everything_in_the_cache(self):
        first = Workspace(self)
        self.assertEqual(first.build().diagnostics, [])
        second = Workspace(self, store=first.store)
        result = second.build()
        self.assertEqual(result.ran(), [])
        self.assertEqual(second.output(result), HELLO)

    def test_two_checkouts_of_the_compiler_build_the_same_package(self):
        workspace = Workspace(self)
        (workspace.package / "btrc.toml").write_text(manifest("Hello", "Library.Core"))
        for name in ("one", "two", "one"):
            checkout = workspace.root / name
            if not checkout.exists():
                shutil.copytree(ROOT / "engine", checkout / "engine", ignore=shutil.ignore_patterns("__pycache__"))
                shutil.copytree(ROOT / "spec", checkout / "spec")
                shutil.copytree(ROOT / "tools", checkout / "tools", ignore=shutil.ignore_patterns("build"))
                shutil.copytree(ROOT / "stdlib" / "Core", checkout / "stdlib" / "Core",
                                ignore=shutil.ignore_patterns("build"))
            ran = subprocess.run([sys.executable, "-B", "-c", "import sys; from btrc.build import build; "
                                  "print(*build(*sys.argv[1:]).diagnostics)", workspace.package, workspace.store],
                                 env={**os.environ, "PYTHONPATH": str(checkout / "engine" / "python")},
                                 capture_output=True, text=True)
            self.assertEqual((ran.stdout, ran.stderr), ("\n", ""), name)

    def test_a_link_to_a_package_that_names_another_one_is_followed_again(self):
        workspace = Workspace(self)
        for name, number in (("first", 1), ("second", 2)):
            workspace.add(name, manifest("Library.Number"), Number=f"public i64 number() {{ return {number}; }}\n")
        (workspace.package / "btrc.toml").write_text(
            manifest("Hello", folders={"Library.Core": "../Core", "Library.Number": "../link"}))
        workspace.core()
        workspace.main("Console.print(number());", before="import Library.Number.Number;\n\n")
        for name, number in (("first", "1"), ("second", "2")):
            (workspace.root / "link").unlink(missing_ok=True)
            (workspace.root / "link").symlink_to(workspace.root / name)
            result = workspace.build()
            self.assertEqual((result.diagnostics, workspace.output(result)), ([], [number]))

    def test_a_damaged_store_is_read_as_if_it_were_empty(self):
        workspace = Workspace(self)
        first = workspace.build()
        self.assertEqual(first.diagnostics, [])
        kept = {path: path.read_bytes() for folder in ("actions", "blobs", "lang")
                for path in (workspace.store / folder).rglob("*") if path.is_file()}
        self.assertGreater(len(kept), 5)
        for name, damage in (("empty", lambda data: b""), ("cut short", lambda data: data[:len(data) // 2]),
                             ("zeros", lambda data: bytes(len(data)))):
            with self.subTest(name):
                shutil.rmtree(workspace.package / "build")
                for path, data in kept.items():
                    path.write_bytes(damage(data))
                result = workspace.build()
                self.assertEqual((result.diagnostics, workspace.output(result)), ([], HELLO))
                shutil.rmtree(workspace.package / "build")
                self.assertEqual(workspace.build().ran(), [])

    def test_a_sweep_deletes_what_the_last_build_didnt_use(self):
        workspace = Workspace(self)
        workspace.build()
        (workspace.store / "lang").mkdir(parents=True, exist_ok=True)
        stale = workspace.store / "lang" / "stale"
        stale.write_bytes(b"old")
        workspace.edit("Geometry.btrc", "return x * x;", "return x * x + x;")
        workspace.build(keep_days=0)  # deletes the first build's check of square, compile of Geometry and link
        self.assertFalse(stale.exists())
        workspace.edit("Geometry.btrc", "return x * x + x;", "return x * x;")
        self.assertEqual(workspace.build().ran(), ["parse Hello.Geometry", "check Hello.Geometry.square",
                                                   "compile Hello.Geometry", "link Hello"])

    def test_a_sweep_deletes_nothing_the_last_build_used(self):
        workspace = Workspace(self)
        workspace.build()
        workspace.edit("Geometry.btrc", "return x * x;", "return x * x + x;")
        workspace.build(keep_days=0)
        checkout = workspace.root / "checkout" / "Hello"
        shutil.copytree(workspace.package, checkout, ignore=shutil.ignore_patterns("build"))
        result = build(checkout, workspace.store, language=workspace.language)
        self.assertEqual((result.ran(), result.diagnostics), ([], []))

    def test_a_damaged_piece_of_the_state_is_used_by_nobody(self):
        workspace = Workspace(self)
        self.assertEqual(workspace.build().diagnostics, [])
        path = Path(state_path(str(workspace.package), here(), ""))
        for old, new in (("x * x;", "x * x + 1;"), ("x * x + 1;", "x * x + 2;")):
            _, (_, pieces) = kept(path, True)
            (graph,) = {place[0] for place, _ in pieces.values()}
            data = bytearray(Path(graph).read_bytes())
            for (_, at, size), _ in pieces.values():  # one byte of each piece
                data[at + size - 1] ^= 1
            Path(graph).write_bytes(data)
            Store(workspace.store).sweep(3600)
            workspace.edit("Geometry.btrc", old, new)
            result = workspace.build()
            self.assertEqual((result.diagnostics, workspace.output(result)[0]), ([], {"1": "395", "2": "405"}[new[-2]]))

    def test_a_build_that_ends_while_it_saves_changes_nothing_for_the_next(self):
        workspace = Workspace(self)
        self.assertEqual(workspace.build().diagnostics, [])
        path = Path(state_path(str(workspace.package), here(), ""))
        for old, new, files in (("x * x;", "x * x + 1;", 1), ("x * x + 1;", "x * x + 2;", 2)):
            with self.subTest(new):
                state, (graph,) = path.read_bytes(), (workspace.package / "build").glob("graph-*")
                if files == 2:  # so much of it is of no use that all goes to another file
                    graph.write_bytes(graph.read_bytes() * 3)
                workspace.edit("Geometry.btrc", old, new)
                with mock.patch.object(run, "packed", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                    workspace.build()  # the graph is written, and the state that names its new pieces isn't
                self.assertEqual((path.read_bytes(), graph.exists()), (state, True))
                self.assertEqual(len(list((workspace.package / "build").glob("graph-*"))), files)
                result = workspace.build()
                self.assertEqual((result.diagnostics, workspace.output(result)[0]), ([], {1: "395", 2: "405"}[files]))
                self.assertEqual(len(list((workspace.package / "build").glob("graph-*"))), 1)
                self.assertEqual(workspace.build().ran(), [])

    def test_a_state_whose_graph_does_not_fit_is_thrown_away(self):
        """As after a crash of the computer between the two writes, or in a copy that has only one of the two files."""
        def zeros(now, old):
            return now[:len(old)] + bytes(len(now) - len(old))
        for what, broken in {"the new parts never reached the disk": lambda now, old: old, "only their room did": zeros,
                             "one of them is cut": lambda now, old: now[:-1], "no graph": lambda now, old: None,
                             "an empty one": lambda now, old: b"", "another one": lambda now, old: now[::-1]}.items():
            with self.subTest(what):
                workspace = Workspace(self)
                self.assertEqual(workspace.build().diagnostics, [])
                path = Path(state_path(str(workspace.package), here(), ""))
                (graph,) = (workspace.package / "build").glob("graph-*")
                old = graph.read_bytes()
                workspace.edit("Geometry.btrc", "x * x;", "x * x + 1;")
                self.assertEqual(workspace.build().diagnostics, [])
                now = graph.read_bytes()
                self.assertTrue(now.startswith(old) and len(now) > len(old))
                graph.unlink() if (data := broken(now, old)) is None else graph.write_bytes(data)
                self.assertEqual(workspace.output(workspace.build())[0], "395")  # it reads neither, or both again
                workspace.edit("Geometry.btrc", "x * x + 1;", "x * x + 2;")
                result = workspace.build()
                self.assertEqual((result.diagnostics, workspace.output(result)[0]), ([], "405"))
                _, (_, pieces) = kept(path, True)
                self.assertTrue(all(opened(piece) for piece in pieces.values()))
                self.assertEqual(workspace.build().ran(), [])

    def test_a_copy_of_a_package_leaves_the_graph_of_the_first_alone(self):
        workspace = Workspace(self)
        self.assertEqual(workspace.build().diagnostics, [])
        (graph,) = (workspace.package / "build").glob("graph-*")
        data, package = graph.read_bytes(), workspace.package
        for number, left_out in enumerate(((), ("graph-*",), ("state.*",))):
            with self.subTest(left_out):
                workspace.package = workspace.root / f"copy{number}" / "Hello"
                shutil.copytree(package, workspace.package, ignore=shutil.ignore_patterns(*left_out))
                workspace.edit("Geometry.btrc", "x * x;", "x * x + 1;")
                result = workspace.build()
                self.assertEqual((result.diagnostics, workspace.output(result)[0]), ([], "395"))
                _, (_, pieces) = kept(state_path(str(workspace.package), here(), ""), True)
                self.assertEqual({Path(place[0]).parent for place, _ in pieces.values()}, {workspace.package / "build"})
                self.assertEqual(graph.read_bytes(), data)

    def test_a_sweep_passes_over_the_state_of_another_version(self):
        workspace = Workspace(self)
        self.assertEqual(workspace.build().diagnostics, [])
        path = Path(state_path(str(workspace.package), here(), ""))
        state = path.read_bytes().replace(FORM, FORM.replace(b"btrc", b"BTRC"), 1)
        path.write_bytes(state)
        Path(state_key(workspace.store, state)).touch()
        self.assertGreater(Store(workspace.store).sweep(0), 0)
        result = workspace.build()
        self.assertEqual((result.diagnostics, workspace.output(result)), ([], HELLO))

    def test_a_sweep_while_another_process_writes(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        for hours in (0, 1):  # with 0 it deletes what is there already, but nothing that is still being written
            store = Store(Path(folder.name) / str(hours))
            with subprocess.Popen([sys.executable, "-B", "-c", WRITES, str(store.root)], text=True,
                                  env={**os.environ, "PYTHONPATH": str(ROOT / "engine" / "python")},
                                  stderr=subprocess.PIPE) as writer:
                while writer.poll() is None:
                    write(store.root / "swept", packed(1))  # the last sweep was long ago
                    store.sweep(hours * 3600)
                self.assertEqual((writer.returncode, writer.stderr.read()), (0, ""))
        self.assertEqual([each for each in range(4000) if store.find(key(each)) is None], [])
        # An old blob that a build needs again is new from then on. A sweep that has read the actions before the
        # build's own is there would delete it otherwise.
        data = store.find(key(20))
        blob = store.root / "blobs" / digest(data)[:2] / digest(data)
        os.utime(blob, (0, 0))
        store.write_entry(key("another"), data)
        self.assertGreater(blob.stat().st_mtime, 0)


class Parallel(unittest.TestCase):
    def setUp(self):
        own_store(self)

    def test_any_number_of_jobs_writes_the_same_c(self):
        serial, parallel = Workspace(self), Workspace(self)
        first, second = serial.build(jobs=1), parallel.build(jobs=4)
        self.assertEqual((first.diagnostics, second.diagnostics), ([], []))
        self.assertEqual([step.name for step in first.steps], [step.name for step in second.steps])
        names = sorted(path.name for path in (serial.package / "build" / here()).iterdir())
        self.assertEqual(names, ["Hello.Geometry.c", "Hello.Program.c"])
        for name in names:
            self.assertEqual((serial.package / "build" / here() / name).read_bytes(),
                             (parallel.package / "build" / here() / name).read_bytes())
        self.assertEqual(parallel.output(second), HELLO)

    def test_workers_write_the_same_c_as_the_main_thread(self):
        serial, copies, threads = Workspace(self), Workspace(self), Workspace(self)
        for workspace in (serial, copies, threads):
            shutil.rmtree(workspace.package)
            workspace.package = write_package(workspace.root, modules=16, functions=25)
        self.assertEqual(serial.build(jobs=1).in_workers, 0)
        results = [copies.build(jobs=4)]
        # A process with threads of its own isn't copied: then the workers are new processes, as on Windows.
        end = threading.Event()
        threading.Thread(target=end.wait).start()
        with mock.patch.object(scheduler, "Copies", side_effect=AssertionError("a process with threads was copied")):
            try:
                results.append(threads.build(jobs=4))
            finally:
                end.set()
        for workspace, result in zip((copies, threads), results):
            self.assertEqual(result.diagnostics, [])
            self.assertGreater(result.in_workers, 0)
            for path in sorted((serial.package / "build" / here()).iterdir()):
                self.assertEqual(path.read_bytes(), (workspace.package / "build" / here() / path.name).read_bytes())

    def test_a_program_gives_the_same_c_wherever_its_nodes_are_in_memory(self):
        code = ("import sys; from btrc.build import build; used = [bytes(each % 400) for each in range(int(sys.argv[3]))]; "
                "del used[::2]; print(*build(sys.argv[1], sys.argv[2], jobs=1).diagnostics)")
        made = []
        for used in (0, 7919):
            workspace = Workspace(self, "Objects")
            ran = subprocess.run([sys.executable, "-c", code, workspace.package, workspace.store, str(used)], text=True,
                                 capture_output=True, env={**os.environ, "PYTHONPATH": str(ROOT / "engine" / "python")})
            self.assertEqual((ran.stdout, ran.stderr), ("\n", ""))
            made.append({path.name: path.read_text() for path in sorted((workspace.package / "build" / here()).rglob("*.c"))})
        self.assertEqual(*made)

    def test_step8_incremental_invalidation_and_parallel_determinism(self):
        # Editing a plain enum (adding variant / losing spare), data enum payload, or const used in switch
        # invalidates callers cleanly, and jobs=1 vs jobs=4 emit byte-identical C for cross-module layouts.
        def setup(ws: Workspace) -> None:
            ws.write("Defs.btrc", (
                "public const i64 CODE = 10;\n"
                "public enum Mode { Fast, Full }\n"
                "public enum Msg { Text(i64 tag), Done }\n"
                "public (Mode, Msg) packet() {\n\treturn (Mode.Fast, Msg.Text(CODE));\n}\n"
            ))
            ws.main(
                "var (m, msg) = packet();",
                "Mode? opt = m;",
                "switch (m) {",
                "\tcase Mode.Fast: Console.print(i64(1));",
                "\tcase Mode.Full: Console.print(i64(2));",
                "}",
                "switch (msg) {",
                "\tcase Msg.Text(t):",
                "\t\tswitch (t) {",
                "\t\t\tcase CODE: Console.print(i64(10));",
                "\t\t\tcase 20: Console.print(i64(20));",
                "\t\t\tdefault: Console.print(i64(0));",
                "\t\t}",
                "\tcase Msg.Done: Console.print(i64(3));",
                "}",
                "Console.print(opt != null);",
                before="import Hello.Defs;\n\n",
            )

        serial, parallel = Workspace(self), Workspace(self)
        setup(serial)
        setup(parallel)
        r1, r4 = serial.build(jobs=1), parallel.build(jobs=4)
        self.assertEqual((r1.diagnostics, r4.diagnostics), ([], []))
        self.assertEqual(serial.output(r1), ["1", "10", "true"])
        for path in sorted((serial.package / "build" / here()).iterdir()):
            self.assertEqual(path.read_bytes(), (parallel.package / "build" / here() / path.name).read_bytes())
        # Adding a variant to Mode invalidates switch in Program (E0135).
        serial.edit("Defs.btrc", "public enum Mode { Fast, Full }", "public enum Mode { Fast, Full, Ultra }")
        self.assertEqual(serial.build().diagnostics, ["Program.btrc:6:2: error E0135: missing: 'Mode.Ultra'"])
        serial.edit("Defs.btrc", "public enum Mode { Fast, Full, Ultra }", "public enum Mode { Fast, Full }")
        self.assertEqual(serial.build().diagnostics, [])
        # Changing CODE to 20 invalidates switch in Program (duplicate case value 20).
        serial.edit("Defs.btrc", "public const i64 CODE = 10;", "public const i64 CODE = 20;")
        self.assertEqual(serial.build().diagnostics, ["Program.btrc:14:10: error E0135: duplicate value 20"])

    def test_scaling_pass_early_cutoff_and_lazy_worker_determinism(self):
        # Editing an unrelated public function's signature in an imported module must not re-check
        # callers of another function in that module, and lazy worker templates must emit identical C.
        ws = Workspace(self)
        ws.write("Lib.btrc", (
            "public i64 alpha(i64 x) { return x + 1; }\n"
            "public i64 beta(i64 x) { return x + 2; }\n"
        ))
        ws.main("Console.print(alpha(5));", before="import Hello.Lib;\n\n")
        self.assertEqual(ws.build().diagnostics, [])
        # Changing beta's signature (i64 -> i32) must NOT re-check Program.main (which only calls alpha).
        ws.edit("Lib.btrc", "public i64 beta(i64 x) { return x + 2; }", "public i32 beta(i32 x) { return x + 2; }")
        r = ws.build()
        self.assertEqual(r.diagnostics, [])
        self.assertNotIn("check Hello.Program.main", r.ran())
        # Adding a second unrelated public function must NOT re-check Program.main either.
        ws.edit("Lib.btrc", "public i32 beta(i32 x) { return x + 2; }",
                "public i32 beta(i32 x) { return x + 2; }\npublic i64 gamma(i64 x) { return x + 3; }")
        r2 = ws.build()
        self.assertEqual(r2.diagnostics, [])
        self.assertNotIn("check Hello.Program.main", r2.ran())
        self.assertEqual(ws.output(r2), ["6"])


if __name__ == "__main__":
    unittest.main()
