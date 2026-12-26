"""A build after an edit gives what a full build gives: the same C, program, errors and graph.

A build after an edit unpacks only the parts of the saved graph that the edit reaches. A part that it should have
unpacked and didn't would be noticed by nobody: the build would keep an answer that isn't right any more. So here a
package goes through a row of random edits with one store and one saved graph all the way, and after each of them the
same files are built from nothing. `BTRC_EDIT_SEEDS="2 3 4"` makes other rows.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_edits
"""

import os
import random
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from manifests import here, manifest, tables

from btrc import build as builds, run
from btrc.queries import DEPENDENCIES, DEPENDENTS, FIRST, VALUE

SEEDS = [int(seed) for seed in os.environ.get("BTRC_EDIT_SEEDS", "1").split()]


class Module:
    """A module with functions, a class and a generic function, which uses those of the modules that it imports."""

    def __init__(self, package: str, name: str, uses: list["Module"], number: int):
        self.package, self.name, self.uses, self.note = package, name, uses, ""
        self.functions = {f"f{number}n{each}": each for each in range(3)}  # and the number that each adds
        self.size, self.wrong, self.more = number, "", ""

    def text(self) -> str:
        calls = "".join(f" + {[*each.functions][-1]}(x) + Box{each.name}(x).size() + Box{each.name}(x).twice + first{each.name}<i64>(x, 2)"
                        for each in self.uses)
        lines = [f"//! A module.{self.note}", "", *(f"import {each.package}.{each.name};" for each in self.uses), self.more, "",
                 f"public class Box{self.name} {{", "\ti64 side;", f"\tpublic Box{self.name}(i64 side) {{", "\t\tself.side = side;",
                 "\t}", "\tpublic i64 size() {", f"\t\treturn self.side * {self.size};", "\t}",
                 "\tpublic i64 twice { get; set; } = 2;", "}", "",
                 f"public class Pair{self.name}<T> {{", "\tpublic T one;", "\tpublic T two;",
                 f"\tpublic Pair{self.name}(T one, T two) {{", "\t\tself.one = one;", "\t\tself.two = two;", "\t}", "}", "",
                 f"public T first{self.name}<T>(T one, T two) {{", f"\tPair{self.name}<T> both = Pair{self.name}<T>(one, two);",
                 f"\treturn both.{'two' if self.size % 2 else 'one'};", "}", ""]
        for place, (name, number) in enumerate(self.functions.items()):
            lines += [f"public i64 {name}(i64 x) {{", f"\treturn x + {number}{calls if not place else ''};", "}", ""]
        return "\n".join([*lines, self.wrong, ""])


class Edits:
    """The files of a package, and the edits that they can get."""

    def __init__(self, folder: Path, chance: random.Random):
        self.folder, self.chance, self.made, self.written = folder, chance, 0, {}
        self.modules, self.core, self.parts, self.chosen = [], False, [], "One"
        for _ in range(5):
            self.a_new_file()
        self.parts = [self.module("Parts", []), self.module("Parts", [])]

    def module(self, package: str, uses: list[Module]) -> Module:
        self.made += 1
        return Module(package, f"M{self.made}", uses, self.made)

    def one(self) -> Module:
        return self.chance.choice(self.modules + self.parts)

    def users(self, module: Module) -> list[Module]:
        return [each for each in self.modules if module in each.uses]

    # The edits

    def a_body(self) -> None:
        module = self.one()
        module.functions[self.chance.choice([*module.functions])] += 100

    def a_method(self) -> None:
        self.one().size += 1

    def a_comment(self) -> None:
        self.one().note += " More."

    def a_new_function(self) -> None:
        self.made += 1
        self.one().functions[f"g{self.made}"] = self.made

    def a_renamed_function(self) -> None:
        module, self.made = self.one(), self.made + 1
        module.functions[f"r{self.made}"] = module.functions.pop([*module.functions][-1])

    def a_function_less(self) -> None:
        if len((module := self.one()).functions) > 1:
            module.functions.popitem()

    def a_new_file(self) -> None:
        self.modules.append(self.module("Edits", self.chance.sample(self.modules, min(2, len(self.modules)))))

    def a_renamed_file(self) -> None:
        self.made += 1
        self.chance.choice(self.modules).name = f"M{self.made}"

    def a_deleted_file(self) -> None:
        self.modules.remove(gone := self.chance.choice(self.modules[1:]))
        for each in self.users(gone):
            each.uses.remove(gone)

    def a_new_import(self) -> None:
        at = self.chance.randrange(1, len(self.modules))
        if new := [each for each in self.modules[:at] if each not in self.modules[at].uses]:
            self.modules[at].uses.append(self.chance.choice(new))

    def an_import_less(self) -> None:
        if (module := self.chance.choice(self.modules)).uses:
            module.uses.pop()

    def another_package(self) -> None:
        """The manifest and an import say that the package uses another one, or no longer."""
        part, using = self.parts[0], self.users(self.parts[0])
        for each in using or [self.modules[-1]]:
            (each.uses.remove if using else each.uses.append)(part)

    def another_file_for_a_module(self) -> None:
        self.chosen = "Two" if self.chosen == "One" else "One"

    def a_package_of_btrc(self) -> None:
        self.core = not self.core

    def a_mistake(self) -> None:
        self.chance.choice(self.modules).wrong = self.chance.choice([
            "public i64 wrong() {\n\treturn true;\n}", "public i64 wrong() {\n\treturn missing();\n}", "public i64 wrong( {",
            "import Edits.Nowhere;"])

    def a_deleted_file_that_is_used(self) -> None:
        if used := [each for each in self.modules if self.users(each)]:
            self.chance.choice(used).wrong = "deleted"

    def save(self) -> None:
        """Writes the files that differ now."""
        uses = {"Parts": "../Parts"} if self.users(self.parts[0]) else {}
        system = here()
        files = {
            "Edits/btrc.toml": manifest("Edits", *["Library.Core"] * self.core, folders=uses)
            + f'\n[[platform.modules]]\nmodule = "Edits.Chosen"\nos = ["{system}"]\nfile = "{self.chosen}.btrc"\n',
            "Parts/btrc.toml": manifest("Parts"),
            "Edits/One.btrc": "public i64 chosen() {\n\treturn 1;\n}\n", "Edits/Two.btrc": "public i64 chosen() {\n\treturn 2;\n}\n",
            **{f"{each.package}/{each.name}.btrc": each.text() for each in self.modules + self.parts if each.wrong != "deleted"}}
        last = self.modules[-1]
        slots = "\tSlotPool<i64> slots = SlotPool<i64>(4);\n\tConsole.print(slots.keyOf(0));\n" if self.core else ""
        files["Edits/Program.btrc"] = "\n".join([
            "import Edits.Chosen;", f"import Edits.{last.name};", *["import Library.Core.Memory.SlotPool;"] * self.core, "",
            "void main() {", f"\tConsole.print({[*last.functions][0]}(1) + chosen());", f"{slots}}}", ""])
        for name in self.written.keys() - files:
            (self.folder / name).unlink()
        for name, text in files.items():
            if self.written.get(name) != text:
                (self.folder / name).parent.mkdir(exist_ok=True)
                (self.folder / name).write_text(text)
        self.written = files

    def repair(self) -> None:
        for each in self.modules:
            each.wrong = ""


KINDS = [name for name, each in vars(Edits).items() if name.startswith(("a_", "an_", "another_"))]


class EditsGiveWhatAFullBuildGives(unittest.TestCase):
    def test_a_row_of_random_edits(self) -> None:
        for seed in SEEDS:
            with self.subTest(seed=seed), tempfile.TemporaryDirectory(prefix="btrc-edits-") as folder:
                self.row(Path(folder).resolve(), random.Random(seed))

    def setUp(self) -> None:
        self.reads: dict[str, set[str]] = {}  # which queries each query has read

    def row(self, folder: Path, chance: random.Random) -> None:
        edits, package = Edits(folder, chance), folder / "Edits"
        edits.save()
        self.same(package, folder, "the first build")
        kinds = KINDS * 2
        chance.shuffle(kinds)
        for number, kind in enumerate(kinds):
            both = [kind, *chance.sample(KINDS, chance.randrange(3))]  # one build can find more than one edit
            for each in both:
                getattr(edits, each)()
            edits.save()
            self.same(package, folder, f"edit {number}, {both}, after {kinds[max(0, number - 3):number]}")
            if chance.random() < 0.6:  # otherwise the next edit is made while this one is wrong
                edits.repair()
        for place, group in enumerate(FIRST):
            read, more = set(), {*group}
            while more:
                more = set().union(*(self.reads.get(name, ()) for name in more)) - read
                read |= more
            self.assertEqual(read & {name for each in FIRST[place:] for name in each}, set(), group)

    def test_a_file_with_something_else_in_it(self) -> None:
        """The import and the class both change, and the class has a property that stores its value, so what the file
        declares depends on the properties that the program replaces, and with it on which modules there are. The rule
        that finds those also starts the checks, and they mustn't be done with what the file declared before."""
        with tempfile.TemporaryDirectory(prefix="btrc-edits-") as name:
            package, parts = Path(name).resolve() / "Edits", Path(name).resolve() / "Parts"
            package.mkdir()
            parts.mkdir()
            (package / "btrc.toml").write_text(manifest("Edits", folders={"Parts": "../Parts"}))
            (parts / "btrc.toml").write_text(manifest("Parts"))
            for each in range(20):  # each is found through the one before, which takes longer than a check
                (parts / f"M{each}.btrc").write_text(
                    f"import Parts.M{each + 1};\n\n" * (each < 19) + f"public i64 one{each}(i64 x) {{\n\treturn x;\n}}\n")
            for each in (0, 1, 2, 0):
                (package / "Program.btrc").write_text("\n".join([
                    f"import Parts.M{each};", "", f"class Box{each} {{", "\tpublic i64 size { get; set; }",
                    f"\tpublic Box{each}(i64 size) {{", f"\t\tself.size = one{each}(size);", "\t}", "}", "",
                    "void main() {", f"\tBox{each} box = Box{each}(2);", "\tConsole.print(box.size);", "}", ""]))
                self.assertEqual(self.same(package, package.parent, f"import {each}")["diagnostics"], [])

    def test_a_query_that_is_settled_too_early_ends_the_build(self) -> None:
        """`diagnostics` reads the parse of its file and the checks, which read what is declared. If it were settled
        before that, an edit would leave the old checks standing, and nobody would see it."""
        with tempfile.TemporaryDirectory(prefix="btrc-edits-") as name:
            folder = Path(name).resolve()
            edits = Edits(folder, random.Random(1))
            edits.save()
            self.assertEqual(builds.build(folder / "Edits", folder / "store", jobs=4).diagnostics, [])
            changed = folder / "Edits" / f"{edits.modules[0].name}.btrc"
            changed.write_text(changed.read_text().replace("(i64 x)", "(i32 x)"))
            with mock.patch.object(run, "FIRST", (("declarations", "diagnostics"), ("declaration", "signatures"))):
                told = builds.build(folder / "Edits", folder / "store", jobs=4).diagnostics
            self.assertIn("see FIRST", "".join(told))

    def same(self, package: Path, folder: Path, what: str) -> dict:
        found = self.made(package, folder / "store")
        (package / "build").rename(folder / "kept")
        # What a full build does for a declaration that hasn't changed since the last one is in the store of full builds.
        wanted = self.made(package, folder / "full")
        shutil.rmtree(package / "build")
        (folder / "kept").rename(package / "build")
        for part, right in wanted.items():
            now = found[part]
            if isinstance(right, dict):  # only the files or the nodes that differ, since there are thousands of them
                differ = sorted((name for name in now | right if now.get(name) != right.get(name)), key=repr)[:3]
                now, right = ([[name, each.get(name)] for name in differ] for each in (now, right))
            self.assertEqual(now, right, f"{part} after {what}")
        return found

    def made(self, package: Path, store: Path) -> dict:
        result = builds.build(package, store, jobs=4)
        folder, right = package / "build" / here(), not result.diagnostics
        graph = {}
        if right:
            _, (_, parts) = builds.kept(builds.state_path(str(package), here()), whole=True)
            for part in parts.values():
                graph |= builds.opened(part)
            for node, entry in graph.items():
                self.reads.setdefault(node[0], set()).update(each[0] for each in entry[DEPENDENCIES])
        return {
            "diagnostics": sorted(result.diagnostics),
            "C": {str(file.relative_to(folder)): file.read_text() for file in sorted(folder.rglob("*.[ch]"))} if right else {},
            "program": Path(result.executable).read_bytes() if right else b"",
            "graph": {node: [entry[VALUE], sorted(map(repr, entry[DEPENDENCIES])), sorted(map(repr, entry[DEPENDENTS]))]
                      for node, entry in graph.items()}}


if __name__ == "__main__":
    unittest.main()
