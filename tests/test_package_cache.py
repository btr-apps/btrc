"""Packages from git repositories: the lock file, the cache in the store, and what a repository can't do to its user.

    python3 -m unittest tests.test_package_cache
"""

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc import cli  # noqa: E402
from btrc.build import build  # noqa: E402
from btrc.manifest import OLD  # noqa: E402

GIT = {"GIT_AUTHOR_NAME": "test", "GIT_AUTHOR_EMAIL": "test@example.org", "GIT_COMMITTER_NAME": "test",
       "GIT_COMMITTER_EMAIL": "test@example.org", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
ROOM = "public i64 room() {\n\treturn %d;\n}\n"


class PackageCache(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="btrc-test-")
        self.addCleanup(folder.cleanup)
        self.root = Path(os.path.realpath(folder.name))
        self.store, self.app = self.root / "store", self.root / "App"
        self.write(self.app, {"Program.btrc": "import Shapes.Rooms;\n\nvoid main() {\n\tConsole.print(room());\n}\n"})
        self.shapes = self.repository("Shapes", {"Rooms.btrc": ROOM % 1}, "v1")
        self.uses("Shapes", "v1")

    def write(self, folder: Path, files: dict[str, str]) -> None:
        for name, text in files.items():
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            (folder / name).write_text(text)

    def git(self, folder: Path, *words: str, text: str | None = None) -> str:
        done = subprocess.run(["git", "-C", str(folder), *words], capture_output=True, text=True, input=text,
                              env={**{name: os.environ[name] for name in os.environ if name != "DEVELOPER_DIR"}, **GIT})
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()

    def repository(self, name: str, files: dict[str, str], version: str, more: str = "") -> Path:
        """A repository with a package, and a version of it."""
        folder = self.root / "repositories" / name
        folder.mkdir(parents=True)
        self.git(folder, "init", "--quiet")
        self.publish(folder, {"btrc.toml": f'[package]\nname = "{name}"\n{more}', **files}, version)
        return folder

    def publish(self, folder: Path, files: dict[str, str], version: str) -> str:
        """Commits files, gives the commit a tag, and returns the commit."""
        self.write(folder, files)
        self.git(folder, "add", "--all", "--force")
        self.git(folder, "commit", "--quiet", "--allow-empty", "-m", version)
        self.git(folder, "tag", "--force", version)
        return self.git(folder, "rev-parse", "HEAD")

    def wants(self, name: str, version: str) -> str:
        return f'{name} = {{ git = "file://{self.root}/repositories/{name}", version = "{version}" }}\n'

    def uses(self, name: str, version: str, more: str = "") -> None:
        self.write(self.app, {"btrc.toml": '[package]\nname = "App"\nstdlib = ["Library.Core"]\n\n[dependencies]\n'
                                           f'{self.wants(name, version)}{more}'})

    def prints(self, *expected: str) -> None:
        result = build(self.app, self.store)
        self.assertEqual(result.diagnostics, [])
        done = subprocess.run([result.executable], capture_output=True, text=True, timeout=10, check=True)
        self.assertEqual(done.stdout.split(), [*expected])

    def refuses(self, *parts: str) -> None:
        said = "\n".join(build(self.app, self.store).diagnostics)
        for part in parts:
            self.assertIn(part, said)

    def lock(self) -> list[dict]:
        return tomllib.loads((self.app / "btrc.lock").read_text())["packages"]

    def cached(self) -> Path:
        [folder] = [each for each in (self.store / "packages").iterdir() if each.name == self.lock()[0]["sha256"]]
        return folder

    def without_git(self):
        """A computer without git has no way to the network either."""
        return mock.patch("btrc.packages.executable_on_path", return_value=None)

    def test_a_build_with_a_lock_and_a_cache_needs_no_network(self):
        self.prints("1")
        [entry] = self.lock()
        self.assertEqual([entry[key] for key in ("name", "git", "version", "commit")],
                         ["Shapes", f"file://{self.shapes}", "v1", self.git(self.shapes, "rev-parse", "HEAD")])
        said = (self.app / "btrc.lock").read_text()
        shutil.rmtree(self.shapes)
        with self.without_git():
            shutil.rmtree(self.app / "build")
            self.prints("1")
            program = self.app / "Program.btrc"
            program.write_text(program.read_text().replace("room()", "room() + 1"))
            self.prints("2")
        self.assertEqual((self.app / "btrc.lock").read_text(), said)

    def test_without_the_network_a_package_that_is_not_there_is_an_error(self):
        with self.without_git():
            self.refuses("Shapes comes from a repository, and there's no git on the PATH")
        self.prints("1")
        shutil.rmtree(self.store / "packages")
        self.shapes.rename(self.root / "elsewhere")
        self.refuses("Shapes can't be fetched: ", "repositories/Shapes")

    def test_another_computer_gets_the_same_files_or_an_error(self):
        self.prints("1")
        lock = (self.app / "btrc.lock").read_text()
        shutil.rmtree(self.store)
        self.prints("1")
        self.assertEqual((self.app / "btrc.lock").read_text(), lock)
        old = self.lock()[0]["commit"]
        new = self.publish(self.shapes, {"Rooms.btrc": ROOM % 7}, "v1")
        self.prints("1")
        shutil.rmtree(self.store)
        self.refuses(f"Shapes isn't what it was: the commit of v1 of file://{self.shapes} is {new}, and btrc.lock says {old}")
        self.assertEqual((self.app / "btrc.lock").read_text(), lock)
        # Whoever wants the new files says so, by taking the package out of the lock.
        (self.app / "btrc.lock").unlink()
        self.prints("7")

    def test_a_wrong_hash_in_the_lock(self):
        self.prints("1")
        file, right = self.app / "btrc.lock", self.lock()[0]["sha256"]
        file.write_text(file.read_text().replace(right, "0" * 64))
        self.refuses(f"Shapes isn't what it was: the sha256 of v1 of file://{self.shapes} is {right}, and btrc.lock says {'0' * 64}")
        file.write_text(file.read_text().replace("0" * 64, "../../elsewhere"))
        self.refuses("btrc.lock:8: '../../elsewhere' in 'packages.sha256' isn't a SHA-256 hash")
        file.write_text('[bindings]\n"App.Raw" = "0"\n')
        self.refuses("error E0145: btrc.lock:1: ")
        file.write_text("[[packages]\n")
        self.refuses("error E0145: btrc.lock:1: ")

    def test_a_changed_file_in_the_cache(self):
        self.prints("1")
        rooms = self.cached() / "Rooms.btrc"
        rooms.write_text(ROOM % 5)
        self.refuses("doesn't have the files of Shapes that btrc.lock says. Delete it, and the next build fetches them")
        shutil.rmtree(self.cached())
        self.prints("1")
        (self.cached() / "More.btrc").write_text(ROOM % 6)
        self.refuses("doesn't have the files of Shapes that btrc.lock says")

    def test_a_package_that_nobody_uses_goes(self):
        self.prints("1")
        old = self.cached()
        self.publish(self.shapes, {"Rooms.btrc": ROOM % 2}, "v2")
        self.uses("Shapes", "v2")
        self.prints("2")
        self.assertTrue(old.is_dir())
        self.write(self.app, {"More.btrc": ROOM % 3})
        self.assertEqual(build(self.app, self.store, keep_days=0).diagnostics, [])
        self.assertEqual([*(self.store / "packages").iterdir()], [self.cached()])

    def test_another_version(self):
        self.prints("1")
        commit = self.publish(self.shapes, {"Rooms.btrc": ROOM % 2}, "v2")
        self.uses("Shapes", "v2")
        self.prints("2")
        self.assertEqual([(each["version"], each["commit"]) for each in self.lock()], [("v2", commit)])
        self.publish(self.shapes, {"Rooms.btrc": ROOM % 3}, "v3")
        self.uses("Shapes", commit)
        self.prints("2")
        self.assertEqual([(each["version"], each["commit"]) for each in self.lock()], [(commit, commit)])

    def command(self, *words: str) -> tuple[int, str]:
        """What `btrc-build` prints for a command about the app."""
        said = io.StringIO()
        with redirect_stdout(said), redirect_stderr(said):
            code = cli.main([words[0], str(self.app), *words[1:], "--store", str(self.store)])
        return code, said.getvalue().strip()

    def test_commands_add_a_dependency_and_update_it(self):
        for version, value in (("v1.2", 2), ("v1.10", 10), ("next", 3)):
            self.publish(self.shapes, {"Rooms.btrc": ROOM % value}, version)
        head = '# mine\n[package]\nname = "App"\nstdlib = ["Library.Core"]\n'
        self.write(self.app, {"btrc.toml": head})
        address = f"file://{self.shapes}"
        said = "btrc-build: Shapes can't be fetched: fatal: couldn't find remote ref refs/tags/v9"
        self.assertEqual(self.command("add", address, "v9"), (1, said.replace("Shapes", address)))
        self.assertEqual((self.app / "btrc.toml").read_text(), head)
        for words, version, value in (
                (("add", address, "v1"), "v1", 1), (("update", "Shapes", "v1.2"), "v1.2", 2), (("update",), "v1.10", 10),
                (("update", "Shapes", "next"), "next", 3), (("update", "Shapes"), "v1.10", 10)):
            with self.subTest(words):
                commit = self.git(self.shapes, "rev-parse", version)
                self.assertEqual(self.command(*words), (0, f"Shapes {version}, commit {commit}"))
                self.assertEqual((self.app / "btrc.toml").read_text(), (
                    f'{head}\n[dependencies]\nShapes = {{ git = "{address}", version = "{version}" }}\n'))
                self.assertEqual([(each["version"], each["commit"]) for each in self.lock()], [(version, commit)])
                self.prints(str(value))
        self.assertEqual(self.command("update"), (0, "nothing new"))
        # A tag that moved is new only for whoever asks for it.
        self.command("update", "Shapes", "next")
        commit = self.publish(self.shapes, {"Rooms.btrc": ROOM % 4}, "next")
        self.assertEqual(self.command("update"), (0, "nothing new"))
        self.prints("3")
        self.assertEqual(self.command("update", "Shapes", "next"), (0, f"Shapes next, commit {commit}"))
        self.prints("4")
        for words, wrong in ((("update", "Shapes", "v9"), said),
                             (("update", "Doors"), "btrc-build: btrc.toml has no 'Doors' from a repository"),
                             (("add", address), "btrc-build: btrc.toml has 'Shapes' already, and `update` gives it another "
                                                "version"),
                             (("add", "ext::sh -c x"), "btrc-build: 'ext::sh -c x' isn't a folder or the address of a git "
                                                       "repository")):
            with self.subTest(words):
                self.assertEqual(self.command(*words), (1, wrong))
        self.prints("4")

    def test_a_command_adds_the_package_of_a_folder(self):
        self.write(self.root / "Mine", {"btrc.toml": '[package]\nname = "Mine.Own"\n'})
        self.prints("1")
        self.assertEqual(self.command("add", str(self.root / "Mine")), (0, "Mine.Own in ../Mine"))
        said = tomllib.loads((self.app / "btrc.toml").read_text())["dependencies"]
        self.assertEqual((said.pop("Shapes")["version"], said), ("v1", {"Mine.Own": {"path": "../Mine"}}))
        self.assertEqual(self.command("add", str(self.root / "Mine"), "v1"), (1, "btrc-build: a folder has no versions"))

    def test_two_packages_that_need_each_other(self):
        more = "[dependencies]\n"
        doors = self.repository("Doors", {"Doors.btrc": "import Shapes.Rooms;\n\npublic i64 doors() {\n\treturn "
                                                        "room() * 10;\n}\n"}, "v1", more + self.wants("Shapes", "v2"))
        self.assertTrue(doors.is_dir())
        self.publish(self.shapes, {"btrc.toml": f'[package]\nname = "Shapes"\n{more}{self.wants("Doors", "v1")}',
                                   "Rooms.btrc": ROOM % 4,
                                   "Walls.btrc": "import Doors.Doors;\n\npublic i64 walls() {\n\treturn doors();\n}\n"},
                     "v2")
        self.uses("Shapes", "v2")
        self.write(self.app, {"Program.btrc": "import Shapes.Walls;\n\nvoid main() {\n\tConsole.print(walls());\n}\n"})
        self.prints("40")
        self.assertEqual([each["name"] for each in self.lock()], ["Doors", "Shapes"])

    def test_two_versions_of_one_package(self):
        self.repository("Doors", {}, "v1", f'[dependencies]\n{self.wants("Shapes", "v2")}')
        self.uses("Shapes", "v1", self.wants("Doors", "v1"))
        address = f"file://{self.shapes}"
        self.refuses(f"a program has one Shapes: App wants v1 of {address}, and Doors wants v2 of {address}")
        self.assertFalse((self.app / "btrc.lock").exists())

    def test_a_package_in_two_folders(self):
        for name, value in (("One", 1), ("Two", 2)):
            self.write(self.root / name, {"btrc.toml": '[package]\nname = "Shapes"\n', "Rooms.btrc": ROOM % value})
        self.write(self.root / "Doors", {"btrc.toml": '[package]\nname = "Doors"\n[dependencies]\n'
                                                      'Shapes = { path = "../Two" }\n'})
        self.write(self.app, {"btrc.toml": '[package]\nname = "App"\nstdlib = ["Library.Core"]\n\n[dependencies]\n'
                                           'Shapes = { path = "../One" }\nDoors = { path = "../Doors" }\n'})
        self.refuses("a program has one Shapes: App wants ../One, and Doors wants ../Two")

    def test_what_the_bindings_of_a_fetched_package_read(self):
        """The author of a program can name any file of the computer. A package from a repository names its own, and the
        headers that the SDK has. It has the conventions that come with btrc, and no file of others."""
        self.write(self.root, {"elsewhere/size.h": "static inline int size(void) { return 7; }\n"})
        bound = '\n[[native.bindings]]\nmodule = "{}.Raw"\nconventions = "c"\nheader = ["size.h"]\nsymbols = ["size"]\n'
        rooms = "import {}.Raw;\n\npublic i64 room() {{\n\treturn size();\n}}\n"
        head = (self.shapes / "btrc.toml").read_text()
        files = {"native/size.h": "static inline int size(void) { return 5; }\n", "Rooms.btrc": rooms.format("Shapes")}
        inside = head + bound.format("Shapes")
        self.publish(self.shapes, {**files, "btrc.toml": f'{inside}include-dirs = [".", "native"]\n'}, "v5")
        self.uses("Shapes", "v5")
        self.prints("5")
        outside, inner = f"{self.root}/elsewhere", "isn't a path that stays in its folder"
        for n, (key, value, why) in enumerate((
                ("header", f"{outside}/size.h", inner), ("header", "native/../../../elsewhere/size.h", inner),
                ("sdk-header", f"{outside}/size.h", inner), ("include-dirs", outside, inner),
                ("include-dirs", "native/..", inner),
                ("conventions-file", "native/c.btrd", "isn't allowed in a package from a repository"))):
            with self.subTest(key, value=value):
                said = value if key == "conventions-file" else [value]
                text = inside.replace('header = ["size.h"]\n', "") if key == "header" else inside
                self.publish(self.shapes, {**files, "btrc.toml": f"{text}{key} = {json.dumps(said)}\n"}, f"v6.{n}")
                self.uses("Shapes", f"v6.{n}")
                self.refuses(f"'{value}' in 'native.bindings.{key}' {why}")
        # A package in a folder of this computer is the author's own.
        self.write(self.root / "Doors", {"btrc.toml": f'[package]\nname = "Doors"\n{bound.format("Doors")}'
                                                      f'include-dirs = ["{outside}"]\n',
                                         "Rooms.btrc": rooms.format("Doors")})
        self.write(self.app, {"btrc.toml": '[package]\nname = "App"\nstdlib = ["Library.Core"]\n\n[dependencies]\n'
                                           'Doors = { path = "../Doors" }\n',
                              "Program.btrc": "import Doors.Rooms;\n\nvoid main() {\n\tConsole.print(room());\n}\n"})
        self.prints("7")

    def test_what_the_headers_of_a_fetched_package_include(self):
        self.write(self.root, {"elsewhere/size.h": "static inline int size(void) { return 7; }\n"})
        manifest = ('[package]\nname = "Shapes"\n\n[[native.bindings]]\nmodule = "Shapes.Raw"\nconventions = "c"\n'
                    'header = ["native/all.h"]\nsymbols = ["size"]\n')
        rooms = "import Shapes.Raw;\n\npublic i64 room() {\n\treturn size();\n}\n"
        outside = f"{self.root}/elsewhere/size.h"
        for n, (text, wrong) in enumerate((
                ('#include "../parts/size.h"\n', ""), (f'#include "{outside}"\n', outside),
                (f'#define PLACE "{outside}"\n#include PLACE\n', outside),
                ('#include "../parts/deep.h"\n', "elsewhere/size.h"))):
            with self.subTest(text):
                up = "../" * len((self.store / "packages" / "x" / "parts").parts) + outside[1:]
                self.publish(self.shapes, {
                    "btrc.toml": manifest, "Rooms.btrc": rooms, "native/all.h": f"#include <stddef.h>\n{text}",
                    "parts/size.h": "static inline int size(void) { return 5; }\n",
                    "parts/deep.h": f'#include "{up}"\n'}, f"v7.{n}")
                self.uses("Shapes", f"v7.{n}")
                if wrong:
                    self.refuses("Shapes.Raw: ", f"{wrong}, which is outside of its package")
                else:
                    self.prints("5")

    def test_packages_inside_one_repository(self):
        self.publish(self.shapes, {
            "btrc.toml": '[package]\nname = "Shapes"\n[dependencies]\nInner = { path = "Inner" }\n',
            "Rooms.btrc": "import Inner.Deep;\n\npublic i64 room() {\n\treturn deep();\n}\n",
            "Inner/btrc.toml": '[package]\nname = "Inner"\n',
            "Inner/Deep.btrc": "public i64 deep() {\n\treturn 9;\n}\n"}, "v2")
        self.uses("Shapes", "v2")
        self.prints("9")

    # What a repository can hold and what it can't.

    def test_a_repository_reaches_nothing_outside_its_folder(self):
        self.write(self.root / "Secret", {"btrc.toml": '[package]\nname = "Secret"\n', "Rooms.btrc": ROOM % 3})
        said = "Shapes comes from a repository and wants Secret from this computer: "
        for number, wants in enumerate((f'{{ path = "{self.root}/Secret" }}', '{ path = "../../../Secret" }'), 2):
            self.publish(self.shapes, {"btrc.toml": f'[package]\nname = "Shapes"\n[dependencies]\nSecret = {wants}\n'},
                         f"v{number}")
            self.uses("Shapes", f"v{number}")
            with self.subTest(wants):
                self.refuses(said)

    def test_a_package_from_the_network_names_no_repository_of_this_computer(self):
        self.repository("Doors", {"Doors.btrc": "public i64 doors() {\n\treturn 1;\n}\n"}, "v1")
        doors = self.wants("Doors", "v1")
        self.publish(self.shapes, {"btrc.toml": f'[package]\nname = "Shapes"\n[dependencies]\n{doors}'}, "v2")
        self.uses("Shapes", "v2")
        self.prints("1")
        for name in ("btrc.toml", "btrc.lock"):  # the cache has the files, so nobody asks this address for them
            text = (self.app / name).read_text()
            (self.app / name).write_text(text.replace(f"file://{self.shapes}", "https://shapes.invalid/Shapes"))
        self.refuses(f"Shapes comes from a repository and wants Doors from this computer: v1 of file://{self.root}")

    def test_a_repository_with_something_else_than_files(self):
        blob = self.git(self.shapes, "hash-object", "-w", "--stdin", text="/etc/passwd")
        commit = self.git(self.shapes, "rev-parse", "HEAD")
        inside = self.git(self.shapes, "mktree", text=f"100644 blob {blob}\tRooms.btrc\n")
        for number, (rows, path, why) in enumerate((
                (f"120000 blob {blob}\tLink.btrc\n", "Link.btrc", "is a link or a submodule"),
                (f"160000 commit {commit}\tModule\n", "Module", "is a link or a submodule"),
                (f"100644 blob {blob}\tCON.btrc\n", "CON.btrc", "has a name that isn't one"),
                (f"100644 blob {blob}\ta:b\n", "a:b", "has a name that isn't one"),
                (f"100644 blob {blob}\tends.\n", "ends.", "has a name that isn't one"),
                (f"100644 blob {blob}\ta\\b\n", "a\\\\b", "has a name that isn't one"),
                (f"100644 blob {blob}\tRooms\n100644 blob {blob}\trooms\n", "rooms", "or isn't its own"),
                (f"100644 blob {blob}\tRooms\n040000 tree {inside}\trooms\n", "rooms/Rooms.btrc",
                 "or isn't its own")), 2):
            tree = self.git(self.shapes, "mktree", "--missing", text=rows)
            made = self.git(self.shapes, "commit-tree", tree, "-m", "made")
            self.git(self.shapes, "tag", f"v{number}", made)
            self.uses("Shapes", f"v{number}")
            with self.subTest(path):
                self.refuses(f"Shapes v{number} can't be a package: '{path}' {why}" if why[0] != "o" else path, why)
                self.assertFalse((self.store / "packages").exists())

    def test_nothing_of_a_repository_runs(self):
        ran = self.root / "ran"
        hook = self.shapes / ".git" / "hooks" / "post-checkout"
        self.write(hook.parent, {name: f"#!/bin/sh\ntouch '{ran}'\n"
                                 for name in ("post-checkout", "post-merge", "reference-transaction", "pre-push")})
        for each in hook.parent.iterdir():
            each.chmod(0o755)
        self.publish(self.shapes, {"Makefile": f"all:\n\ttouch '{ran}'\n", ".gitattributes": "* filter=run\n",
                                   "run.sh": f"#!/bin/sh\ntouch '{ran}'\n",
                                   ".gitmodules": '[submodule "a"]\n\tpath = a\n\turl = ext::sh -c touch% ran\n'}, "v2")
        if ran.exists():
            ran.unlink()  # the hooks also ran for the commit, which is the repository's own
        self.uses("Shapes", "v2")
        self.prints("1")
        self.assertFalse(ran.exists())

    def test_an_address_is_never_an_option_or_a_command(self):
        for address in ("--upload-pack=touch ran", "ext::sh -c touch% ran", "ssh://-oProxyCommand=touch/ran",
                        "../Shapes", "http://example.org/shapes.git", "https://-example.org"):
            self.write(self.app, {"btrc.toml": f'[package]\nname = "App"\n\n[dependencies]\nShapes = {{ git = '
                                               f'"{address}", version = "v1" }}\n'})
            with self.subTest(address):
                self.refuses(f"btrc.toml:5:1: error E0144: '{address}' in 'dependencies.Shapes.git' isn't the address "
                             "of a git repository")
        for version in ("--all", "v1:refs/heads/main", "a..b/../c d", "*"):
            self.uses("Shapes", version)
            with self.subTest(version):
                self.refuses(f"'{version}' in 'dependencies.Shapes.version' isn't a tag or a whole commit")

    # The manifest

    def test_what_a_manifest_says_about_its_package(self):
        head = '[package]\nname = "App"\n'
        for text, expected in (
                ('[package]\n', "btrc.toml:1:1: error E0144: 'package' has no 'name'"),
                (f'{head}stdlib = ["Library.Nothing"]\n', "btrc.toml:3: no package 'Library.Nothing' comes with btrc"),
                (f'{head}[dependencies]\nShapes = {{}}\n', "btrc.toml:4: 'Shapes' needs a `path`, or a `git` and a "
                                                           "`version`"),
                (f'{head}[dependencies]\nShapes = {{ git = "https://example.org/a" }}\n', "btrc.toml:4: 'Shapes' needs"),
                (f'{head}[dependencies]\nShapes = "v1"\n', "btrc.toml:4:1: error E0144: 'dependencies.Shapes' has to be "
                                                           "a table"),
                (f'{head}[dependencies]\n"Shapes" = {{ path = "../None" }}\n',
                 "../None/btrc.toml: error E0004: a package needs a btrc.toml"),
                (f'{head}authors = "me"\n', "btrc.toml:3:1: error E0144: 'package.authors' isn't one of its keys, which "
                                            "are name, stdlib, prelude, native")):
            self.write(self.app, {"btrc.toml": text})
            with self.subTest(text):
                self.refuses(expected)
        self.uses("Shapes", "v1")
        self.write(self.app, {OLD: ""})
        self.refuses(f"{OLD}: error E0004: delete this file: ")


if __name__ == "__main__":
    unittest.main()
