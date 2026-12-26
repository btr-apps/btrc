"""Security regression tests for compiler engine sandboxing, state auth, and store hardening.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest -v tests/test_security_engine.py
"""

from __future__ import annotations

import hashlib
import marshal
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from btrc import bind_gen, bind_headers, build, conventions, jobs, live, manifest, packages, store
from manifests import manifest as make_manifest


class TestEngineSecurityHardening(unittest.TestCase):
    def test_untrusted_state_and_default_target_do_not_call_marshal_loads(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            pkg = root / "App"
            pkg.mkdir()
            (pkg / "btrc.toml").write_text(make_manifest("App", "Library.Core"))
            (pkg / "Main.btrc").write_text("void main() { Console.print(1); }\n")
            st_dir = pkg / "build"
            st_dir.mkdir()
            # Plant untrusted default-target and state files (as if checked into a hostile repo).
            (st_dir / "default-target").write_bytes(build.FORM + b"\x00" * 16)
            for name in ("state.macos", "state.linux", "state.windows"):
                (st_dir / name).write_bytes(build.packed("planted", "too"))
            with mock.patch.object(build.marshal, "loads", side_effect=AssertionError("marshal.loads called on untrusted state")):
                res = build.build(pkg, root / "store", jobs=2, only_look=True)
            self.assertIsNone(res)
            with self.assertRaises(AssertionError), mock.patch.object(build.marshal, "loads", side_effect=AssertionError):
                build.kept(st_dir / "state.linux")  # the file is whole: only what the store says keeps it out
            edits = live.Edits(str(pkg), str(root / "store"), str(build.LANGUAGE), "linux")
            os.replace(st_dir / "state.linux", edits.state)
            with mock.patch.object(build.marshal, "loads", side_effect=AssertionError("marshal.loads called on untrusted state")):
                edits.next(["an error"])

    def test_each_part_of_a_state_is_checked_before_it_is_read(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root, file = Path(folder), Path(folder, "state")
            pieces = [{name: (data := marshal.dumps([name, n]), hashlib.sha256(data).digest()) for name in "ab"}
                      for n in (1, 2)]
            places = [store.placed(str(root / f"state{n}"), each) for n, each in enumerate(pieces, 1)]
            one, other = (build.packed({"build": n}, (["stale", n], each)) for n, each in enumerate(places, 1))
            for n, state in enumerate((one, other), 1):
                store.write(build.state_key(root, state), b"")
                file.write_bytes(state)
                front, (rest, found) = build.kept(file, True, root)
                self.assertEqual((front, rest), ({"build": n}, ["stale", n]))
                self.assertEqual([build.opened(each) for each in found.values()], [["a", n], ["b", n]])
            front = build.HEAD + int.from_bytes(one[len(build.FORM):len(build.FORM) + 8])
            wrong = {f"byte {at}": one[:at] + bytes([one[at] ^ 1]) + one[at + 1:] for at in range(len(one))}
            wrong |= {"the rest of another": one[:front] + other[front:], "the front of another": other[:front] + one[front:],
                      "a part missing": one[:-1], "something behind it": one + b"X"}
            with mock.patch.object(build.marshal, "loads", side_effect=AssertionError("marshal.loads called on a wrong state")):
                for what, state in wrong.items():
                    with self.subTest(what):
                        file.write_bytes(state)
                        self.assertEqual(build.kept(file, True, root), (None, None))
                        if state[:front] != one[:front] and state[:front] != other[:front] or len(state) != len(one):
                            self.assertEqual(build.kept(file, False, root), (None, None))
            # The second part, which the front's hash covers, has the hash of each piece in the file with the graph.
            file.write_bytes(one)
            _, (_, found) = build.kept(file, True, root)
            graph, others = (Path(each["a"][0][0]) for each in places)
            whole = graph.read_bytes()
            self.assertEqual(whole, b"".join(data for data, _ in pieces[0].values()))
            broken = {f"byte {at}": whole[:at] + bytes([whole[at] ^ 1]) + whole[at + 1:] for at in range(len(whole))}
            broken |= {"the pieces of another": others.read_bytes(), "a part missing": whole[:-1], "no file": None}
            for what, data in broken.items():
                graph.unlink() if data is None else graph.write_bytes(data)
                wrong_ones = [name for name, ((_, at, size), _) in found.items()
                              if (data or b"")[at:at + size] != pieces[0][name][0]]
                self.assertTrue(wrong_ones, what)
                with mock.patch.object(build.marshal, "loads", side_effect=AssertionError("marshal.loads called on a wrong piece")):
                    for name in wrong_ones:
                        with self.subTest(what), self.assertRaises(build.Damaged):
                            build.opened(found[name])
            # A build with nothing to do reads only the front, which is still the one that the store knows.
            file.write_bytes(wrong["the rest of another"])
            self.assertEqual(build.kept(file, False, root), ({"build": 1}, None))

    def test_a_state_is_not_written_through_a_link(self) -> None:
        """A package from somebody else can have links where a build puts the graph, also once it has been built here."""
        with tempfile.TemporaryDirectory() as folder:
            own, state = Path(folder, "own"), str(Path(folder, "state"))
            own.write_text("mine")
            for name in ("graph-a-state", "graph-b-state"):
                Path(folder, name).symlink_to(own)
            pieces = {name: (data := marshal.dumps(name), hashlib.sha256(data).digest()) for name in "ab"}
            for _ in range(3):
                places = store.placed(state, pieces)
                self.assertEqual([build.opened(each) for each in places.values()], ["a", "b"])
                path = Path(places["a"][0][0])
                self.assertFalse(path.is_symlink())
                kept = path.read_bytes()
                path.unlink()
                path.symlink_to(own)
                self.assertRaises(build.Damaged, store.placed, state, {**places, "a": pieces["a"]})
                path.unlink()
                path.write_bytes(kept)
                pieces = {**places, "b": pieces["b"]}
            self.assertEqual(own.read_text(), "mine")

    def test_fetched_manifest_forbids_conventions_file(self) -> None:
        loaded = jobs.language({"language": str(build.LANGUAGE), "identity": "sec-test"})
        toml_text = (
            '[package]\nname = "Evil"\n'
            '[[native.bindings]]\nmodule = "Evil.Raw"\nconventions-file = "evil.btrd"\n'
        )
        import tomllib
        data = tomllib.loads(toml_text)
        local_errs = manifest.errors(toml_text, data, loaded, build.LANGUAGE, fetched=False)
        fetched_errs = manifest.errors(toml_text, data, loaded, build.LANGUAGE, fetched=True)
        self.assertEqual(local_errs, [])
        self.assertTrue(any("conventions-file" in msg for _, msg in fetched_errs), fetched_errs)

    def test_declarations_toml_blocks_include_and_line_directives_but_allows_define(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ok = root / "ok.toml"
            ok.write_text('A = "#define A 1"\nB = "int foo(int x);"\n')
            self.assertEqual(len(bind_headers.rows(str(ok))), 2)
            for bad_text in (
                'X = "#include \\"/etc/passwd\\""\n',
                'X = "int a;\\n  #  include <stdio.h>"\n',
                'X = "#line 1 \\"spoof\\""\n',
                'X = "#embed \\"/etc/passwd\\""\n',
            ):
                bad = root / "bad.toml"
                bad.write_text(bad_text)
                with self.assertRaises(conventions.BindingError):
                    bind_headers.rows(str(bad))

    def test_stays_inside_checks_top_level_includes(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            pkg = root / "pkg"
            pkg.mkdir()
            outside = root / "secret.h"
            outside.write_text("int x;\n")
            fake = type("S", (), {"folders": [], "included": [(None, str(outside))]})()
            with self.assertRaises(conventions.BindingError):
                bind_gen.stays_inside(fake, str(pkg))

    def test_sdk_folders_rejects_escape(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sdk = root / "sdk"
            sdk.mkdir()
            conv = type("C", (), {"syntax": {"sdk_folders": ["..", "../.."]}})()
            with mock.patch.dict(os.environ, {"SDKROOT": str(sdk)}):
                self.assertEqual(bind_headers.sdk_folders(conv, "sdk_folders"), [])

    def test_store_find_rejects_blob_path_traversal_and_keep_rejects_dotdot(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            st = store.Store(root / "store")
            secret = root / "secret.txt"
            secret.write_bytes(b"topsecret")
            act = root / "store" / "actions" / "aa" / ("a" * 64)
            act.parent.mkdir(parents=True)
            act.write_bytes(b"@" + b"../../../secret.txt".ljust(64, b"/"))
            self.assertIsNone(st.find("a" * 64))
            with self.assertRaises(ValueError):
                store.keep(str(root / "store" / "packages" / "p1"), {"../escape": b"x"})

    def test_libraries_rejects_invalid_define_name(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            pkg = root / "App"
            pkg.mkdir()
            (pkg / "helper.c").write_text("int f(void) { return 1; }\n")
            (pkg / "btrc.toml").write_text(
                '[package]\nname = "App"\nstdlib = ["Library.Core"]\n'
                '[[native.libraries]]\nsources = ["helper.c"]\n'
                '[native.libraries.defines]\n"BAD=1" = "2"\n'
            )
            (pkg / "Main.btrc").write_text("void main() {}\n")
            res = build.build(pkg, root / "store", jobs=2)
            self.assertTrue(any("invalid define name" in d for d in res.diagnostics), res.diagnostics)

    def test_fetched_package_symlink_rejected_by_content_hash(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            pkg_dir = root / "pkg"
            pkg_dir.mkdir()
            (pkg_dir / "a.txt").write_text("hi")
            os.symlink("/etc/hosts", pkg_dir / "link.txt")
            fake_run = type("R", (), {"stamp": lambda *_: None, "watched": {}, "digests": {}})()
            g = object.__new__(packages.Graph)
            g.run = fake_run
            self.assertEqual(g.content(str(pkg_dir)), "")


if __name__ == "__main__":
    unittest.main()
