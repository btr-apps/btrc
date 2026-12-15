"""Prebuilt stdlib groups keep only the native surface of their own closure."""

from pathlib import Path

import pytest

from tests.harness.native import NativeBindingPackage
from tests.unit.python.test_modular_headers import _run_compile
from tests.unit.python.test_modular_prebuilt_stdlib import _prebuilt_project


@pytest.mark.parametrize("frontend", ["python", "btrcc"])
def test_closed_group_survives_unrelated_native_prologues(
    frontend: str, request: pytest.FixtureRequest, tmp_path: Path
) -> None:
    NativeBindingPackage.require_reader()
    producer = tmp_path / "producer"
    producer.mkdir()
    (producer / "Main.btrc").write_text(
        "import Library.Core.Math.Float;\n"
        "import Library.Core.Text.Regex;\n"
        "import Library.Core.Text.Glob;\n"
        "#include <stdatomic.h>\n"
        'int main() { return Regex.matches("a", "a") && Glob.matches("a", "a") ? 0 : 1; }\n'
    )
    client = tmp_path / "client"
    client.mkdir()
    (client / "Counter.h").write_text("static inline int half(void) { return 1; }\n")
    (client / "btrc.toml").write_text(
        'manifest-version = 1\n[package]\nname = "TestCounter"\n'
        '[[native.bindings]]\nmodule = "Peer"\nheader = "Counter.h"\n'
        'language = "c"\nstandard = "c11"\nsymbols = ["half"]\n'
    )
    src = client / "src"
    src.mkdir()
    (src / "Peer.btrc").write_text("#include <wchar.h>\nint readCount() { return half(); }\n")
    (src / "Main.btrc").write_text(
        'import "./Peer.btrc";\n'
        "import Library.Core.Math.Float;\n"
        "int main() { return readCount() - (int)Float.fromHalf(15360); }\n"
    )

    def build(root: Path, name: str, cache: str):
        proc, units, headers, primary = _run_compile(
            frontend,
            request,
            root,
            "Main.btrc",
            tmp_path / name,
            tmp_path / cache,
            ["--strict-imports", "--batch-runtime"],
        )
        assert proc.returncode == 0, proc.stderr
        return proc.stderr, (units, headers, primary)

    _, (seed, _, _) = build(producer, "seed", "shared")
    assert any("#include <regex.h>" in unit and "Regex_matches(" in unit for unit in seed.values())
    assert any("#include <fnmatch.h>" in unit and "Glob_matches(" in unit for unit in seed.values())
    log, reused = build(src, "consumer", "shared")
    assert "prebuilt-stdlib=" in log, log
    _, clean = build(src, "clean", "fresh")
    assert reused == clean
    owner = next(text for name, text in seed.items() if "unit-Float-" in name)
    assert owner in reused[0].values()
    assert "#include <stdatomic.h>" in owner
    assert "regex.h" not in owner and "fnmatch.h" not in owner and "Counter.h" not in owner and "wchar.h" not in owner
    assert any("Counter.h" in unit and "#include <wchar.h>" in unit for unit in reused[0].values())


def test_stdlib_prologue_preserves_transitive_directives(compiler, request, tmp_path, monkeypatch):
    library, build = _prebuilt_project(compiler, request, tmp_path, monkeypatch, ["Foreign", "Peer", "Reader"])
    foreign = library / "Foreign.btrc"
    foreign.write_text("#include <wchar.h>\nclass Foreign { class int value() { return 1; } }\n")
    (library / "Peer.btrc").write_text(
        "import Library.Foreign;\nclass Peer { class int value() { return Foreign.value(); } }\n"
    )
    (library / "Reader.btrc").write_text(
        "import Library.Peer;\nclass Reader { class int value() { return Peer.value(); } }\n"
    )
    source = "import Library.Reader;\nint main() { return Reader.value() - 1; }\n"
    build("Seed", source)
    _, before = build("Client", source)
    assert any("#include <wchar.h>" in unit and "int Reader_value(" in unit for unit in before[1])
    foreign.write_text(foreign.read_text().replace("<wchar.h>", "<float.h>"))
    _, changed = build("Changed", source)
    assert any("#include <float.h>" in unit and "int Reader_value(" in unit for unit in changed[1])
    assert changed == build("Changed", source, fresh=True)[1]
