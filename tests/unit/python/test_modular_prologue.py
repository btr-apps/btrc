"""Prebuilt stdlib groups keep only the native surface of their own closure."""

from pathlib import Path

import pytest

from tests.harness.native import NativeBindingPackage
from tests.unit.python.test_modular_headers import _run_compile
from tests.unit.python.test_modular_prebuilt_stdlib import _prebuilt_project


@pytest.mark.parametrize("frontend", ["python", "btrcc"])
@pytest.mark.parametrize("check", ["", "@nothrow int checked() { return 1; }\n"])
def test_closed_group_survives_unrelated_native_prologues(
    frontend: str, check: str, request: pytest.FixtureRequest, tmp_path: Path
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
    (client / "Counter.h").write_text(
        "typedef struct Counter { int value; } Counter;\n"
        "static inline int half(const Counter* item) { return item->value; }\n"
    )
    (client / "btrc.toml").write_text(
        'manifest-version = 1\n[package]\nname = "TestCounter"\n'
        '[[native.bindings]]\nmodule = "Peer"\nheader = "Counter.h"\n'
        'language = "c"\nstandard = "c11"\nsymbols = ["Counter", "half"]\n'
        'owned-records = ["Counter"]\nrecord-inputs = ["half.item"]\n'
    )
    src = client / "src"
    src.mkdir()
    (src / "Peer.btrc").write_text(
        "#include <wchar.h>\nint readCount() { var item = CounterInput(); item.value = 1; return half(item); }\n"
    )
    (src / "Main.btrc").write_text(
        'import "./Peer.btrc";\n'
        "import Library.Core.Math.Float;\n"
        + check
        + "int main() { return readCount() - (int)Float.fromHalf(15360); }\n"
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
    # The nothrow check needs Float's source. It can still reuse the verified
    # C unit after analysis, without replacing the seed's declaration table.
    receipt = next(
        path
        for path in (tmp_path / "shared/modules-v1").glob("*/record.txt")
        if b"/Float.btrc\nflags\t" in path.read_bytes()
    )
    published = receipt.read_bytes()
    log, reused = build(src, "consumer", "shared")
    assert "prebuilt-stdlib-miss" not in log, log
    if not check:
        assert "prebuilt-stdlib=" in log, log
    assert receipt.read_bytes() == published
    _, clean = build(src, "clean", "fresh")
    assert reused == clean
    assert "CounterInput" in reused[1]["unit-program.h"]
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


def test_generic_dependencies_keep_directives_on_their_owners(compiler, request, tmp_path, monkeypatch):
    library, build = _prebuilt_project(compiler, request, tmp_path, monkeypatch, ["Box", "Reader"])
    box = library / "Box.btrc"
    template = """interface Value<T> { T read(); }
class Box<T> implements Value {
    public T value;
    public Box(T value) { self.value = value; }
    public T read() { return self.value; }
}
"""
    box.write_text(template)
    (library / "Reader.btrc").write_text(
        "import Library.Box;\nclass Reader { class int read() { Box<int> item = Box(1); return item.read(); } }\n"
    )
    app = (
        "import Library.Reader;\nimport Library.Box;\n#include <wchar.h>\n"
        "class Counter { public Counter() {} }\n"
        "int main() { Box<Counter> item = Box(Counter()); return Reader.read() - 1; }\n"
    )
    _, clean = build("Client", app)
    reader = next(text for text in clean[1] if "int Reader_read(" in text)
    assert "#include <wchar.h>" not in reader
    assert any(
        "unit-Box-" in name and "#include <wchar.h>" in text for name, text in zip(clean[0], clean[1], strict=True)
    )
    box.write_text("#include <locale.h>\n" + template)
    _, changed = build("Client", app)
    assert any("#include <locale.h>" in text and "int Reader_read(" in text for text in changed[1])
    assert changed == build("Client", app, fresh=True)[1]
