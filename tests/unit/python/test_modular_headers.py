"""Stage M4 modular header emission, signature-edit modularity, multi-shard lowering, and incremental error effects.

Covers both `btrcpy` and `btrcc` plus cross-compiler cache interchange, asserting:
- Body-only edits leave `unit-*.h` and `pkg-*.h` byte-identical.
- Signature edits (add method, add field, change signature + update caller, default argument edit,
  add non-cyclable class, signature revert) stay 100% modular (`modular-analysis=...`, 0 whole-program
  fallback), emit 0 clean-vs-incremental diffs across every `.c` and `.h` file, and compile & run cleanly.
- Multi-shard non-generic groups (`shards >= 2`) stay 100% modular on both body edits and upstream
  dependency signature edits.
- Incremental Horn-clause error-effect solving keeps local `try/catch` and non-throwing edits modular
  while safely falling back when an existing exported callable flips throwing <-> non-throwing.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from src.compiler.python.application.compiler import Compiler
from src.compiler.python.application.modular import ModularGenerationRecord
from src.compiler.python.application.results import CompilerOptions
from src.compiler.python.frontend.packages import NativeLinkPlan, PackageTarget
from src.compiler.python.ir.optimization.optimizer import IROptimizer
from src.runtime.link_plan.native_plan import NativePlanBuilder, _ObjectCache, _PreludeAccelerator
from tests.harness.module_records import RecordingCache
from tests.harness.native import NativeBindingPackage
from tests.harness.toolchains import HOST_CLANG, configured_c_compiler
from tests.unit.python.native_import_fixtures import apple_environment
from tests.unit.python.test_module_record_interchange import (
    _driver,
    module_record_driver,  # noqa: F401
)
from tests.unit.python.test_module_unit_staleness import _GPU_PROGRAM
from tests.unit.python.test_package_ownership import _export_project

ROOT = Path(__file__).resolve().parents[3]
MODULAR_RE = re.compile(r"modular-analysis=analyzed:(\d+),reused:(\d+),early-cutoff:(\d+)")
UNITS_RE = re.compile(r"module-units=lowered:(\d+),reused:(\d+)")


def _compiler_cmd(frontend: str, request: pytest.FixtureRequest) -> list[str]:
    if frontend == "python":
        return [sys.executable, "-m", "src.compiler.python.main"]
    return [str(request.getfixturevalue("immutable_btrcc"))]


def _run_compile(
    frontend: str,
    request: pytest.FixtureRequest,
    src_dir: Path,
    entry: str,
    out_dir: Path,
    cache_dir: Path,
    extra_flags: list[str] | None = None,
    *,
    jobs: int = 1,
) -> tuple[subprocess.CompletedProcess[str], dict[str, str], dict[str, str], str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    prefix = out_dir / "program"
    cmd = [
        *_compiler_cmd(frontend, request),
        entry,
        "-o",
        str(out_dir / "program.c"),
        "--emit-units",
        str(prefix),
        "--module-units",
        "--jobs",
        str(jobs),
        *(extra_flags or []),
    ]
    env = {
        **os.environ,
        "BTRC_HOME": str(ROOT / "src"),
        "PYTHONPATH": str(ROOT),
        "BTRC_CACHE_DIR": str(cache_dir),
        "BTRC_TIMING": "1",
    }
    env.pop("BTRC_MODULAR_ANALYSIS_ALWAYS", None)
    if frontend == "python":
        cmd.append("--profile")
    proc = subprocess.run(cmd, cwd=src_dir, env=env, capture_output=True, text=True, timeout=180)
    units: dict[str, str] = {}
    headers: dict[str, str] = {}
    primary = ""
    if proc.returncode == 0 and (out_dir / "program.c").exists():
        primary = (out_dir / "program.c").read_text(encoding="utf-8")
        for path in sorted(out_dir.glob("program.unit-*.c")):
            units[path.name] = path.read_text(encoding="utf-8")
        for path in sorted(out_dir.glob("*.h")):
            headers[path.name] = path.read_text(encoding="utf-8")
    return proc, units, headers, primary


@pytest.mark.parametrize("frontend", ["python", "btrcc"])
def test_gpu_uniform_layout_only_published_by_descriptor_owner(
    frontend: str, tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    """A typed dispatch packs the kernel's uniform layout without redefining it in the caller."""
    source = tmp_path / "src"
    source.mkdir()
    for name, text in _GPU_PROGRAM.items():
        (source / name).write_text(text, encoding="utf-8")
    out = tmp_path / "out"
    proc, units, headers, primary = _run_compile(
        frontend, request, source, "Main.btrc", out, tmp_path / "cache", ["--strict-imports", "--no-cache"]
    )
    assert proc.returncode == 0, proc.stderr
    files = {"program.c": primary, **units, **headers}
    tag = "struct twice__gpu__GpuUniforms"
    owners = [name for name, text in files.items() if f"{tag} {{" in text]
    assert len(owners) == 1 and owners[0].startswith("unit-Kernel-"), owners
    owner = headers[owners[0]]
    assert f"_Static_assert(sizeof({tag})" in owner
    assert "extern const BtrcGpuShaderDescriptor twice__gpu;" in owner
    consumer = next(text for name, text in headers.items() if name.startswith("unit-Use-"))
    assert '#include "btrc_gpu_driver.h"' in consumer
    assert any("Use" in name and tag in text for name, text in units.items())
    # The fixture's dispatch method is a stub, so this checks the packing code without a GPU device.
    assert (
        _compile_and_run(
            out,
            "-pedantic-errors",
            f"-I{ROOT / 'src/runtime/gpu'}",
            f"-I{ROOT / 'src/stdlib'}",
        )
        == 0
    )


def _parse_modular(stderr: str) -> tuple[int, int, int] | None:
    match = MODULAR_RE.search(stderr)
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def _compile_and_run(out_dir: Path, *extra_flags: str) -> int:
    c_files = [str(out_dir / "program.c"), *(str(p) for p in sorted(out_dir.glob("program.unit-*.c")))]
    exe = out_dir / "app"
    cc = subprocess.run(
        [
            *configured_c_compiler(),
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            *extra_flags,
            "-I",
            str(out_dir),
            *c_files,
            "-o",
            str(exe),
            "-lm",
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert cc.returncode == 0, cc.stderr
    run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=30)
    return run.returncode


def _write_project(src_dir: Path) -> None:
    src_dir.mkdir(parents=True, exist_ok=True)
    (src_dir / "Model.btrc").write_text(
        "class Model {\n"
        "\tpublic int value;\n"
        "\tpublic Model(int v) { self.value = v; }\n"
        "\tpublic int compute(int k = 2) { return self.value * k; }\n"
        "}\n"
        "int helperScale(int x, int factor = 3) { return x * factor; }\n",
        encoding="utf-8",
    )
    (src_dir / "Service.btrc").write_text(
        'import "./Model.btrc";\n'
        "int runService(int base) {\n"
        "\tModel m = new Model(base);\n"
        "\treturn m.compute() + helperScale(base);\n"
        "}\n",
        encoding="utf-8",
    )
    (src_dir / "PeerA.btrc").write_text(
        "int peerA(int x) {\n\tint helper = x + 1;\n\treturn helper;\n}\n",
        encoding="utf-8",
    )
    (src_dir / "PeerB.btrc").write_text(
        'import "./PeerA.btrc";\nint peerB(int x) { return peerA(x) * 2; }\n',
        encoding="utf-8",
    )
    (src_dir / "Main.btrc").write_text(
        'import "./Service.btrc";\nimport "./PeerB.btrc";\nint main() {\n\treturn runService(4) + peerB(3);\n}\n',
        encoding="utf-8",
    )


def _write_heavy_multishard_file(path: Path, import_line: str, call_expr: str, body_offset: int = 0) -> None:
    """Emit a non-generic class whose total method shard weight exceeds 1200 (>= 2 shards)."""
    methods: list[str] = []
    for idx in range(10):
        lines = [f"\tpublic int work{idx}(int x) {{", f"\t\tint acc = x + {idx + body_offset};"]
        for step in range(28):
            lines.append(f"\t\tif (acc > {step}) {{ acc = acc + 1; }} else {{ acc = acc + 2; }}")
        lines.append("\t\treturn acc;")
        lines.append("\t}")
        methods.append("\n".join(lines))
    methods.append(f"\tpublic int runAll(int x) {{ return {call_expr} + self.work0(x) + self.work9(x); }}")
    body = f"{import_line}\nclass HeavyController {{\n" + "\n".join(methods) + "\n}\n"
    path.write_text(body, encoding="utf-8")


@pytest.mark.skipif(sys.platform != "darwin", reason="requires the Objective-C Foundation SDK")
@pytest.mark.parametrize("frontend", ["python", "btrcc"])
def test_native_binding_consumers_share_adapters_and_forward_opaque_parameters(
    tmp_path: Path, request: pytest.FixtureRequest, frontend: str
) -> None:
    """Sibling imports use one wrapper owner, and each public prototype declares its opaque tag."""
    NativeBindingPackage.require_reader()
    src = tmp_path / "src"
    src.mkdir()
    (tmp_path / "Widget.h").write_text(
        "#pragma once\n#import <Foundation/Foundation.h>\n"
        "@interface NativeWidget : NSObject\n- (long)baseValue;\n@end\n"
    )
    manifest = 'manifest-version = 1\n[package]\nname = "nativeHeaders"\n'
    for module in ("Left", "Right"):
        manifest += (
            f'[[native.bindings]]\nmodule = "{module}"\nheader = "Widget.h"\nlanguage = "objective-c"\n'
            'standard = "c11"\nos = ["macos"]\nsymbols = ["+[NativeWidget new]", "-[NativeWidget baseValue]"]\n'
        )
        (src / f"{module}.btrc").write_text(
            f"long read{module}() {{\n"
            "    var widget = NativeWidget.new(); if (widget == null) { return 0L; }\n"
            "    long value = widget.baseValue(); release widget; return value;\n"
            "}\n"
        )
    (tmp_path / "btrc.toml").write_text(manifest)
    (src / "Consumer.btrc").write_text(
        'import "./Left.btrc";\nlong inspect(NativeWidget widget) { return widget.baseValue(); }\n'
    )
    (src / "Main.btrc").write_text(
        'import "./Consumer.btrc";\nimport "./Right.btrc";\nint main() { return (int)(readLeft() + readRight()); }\n'
    )

    out = tmp_path / "cold"
    proc, units, headers, _ = _run_compile(
        frontend, request, src, "Main.btrc", out, tmp_path / "cache", ["--no-stdlib"]
    )
    assert proc.returncode == 0, proc.stderr
    consumer = next(name for name in headers if name.startswith("unit-Consumer-"))
    assert "typedef struct __btrc_native_NativeWidget __btrc_native_NativeWidget;" in headers[consumer]
    wrappers = [name for name, text in headers.items() if "void __btrc_objc_NativeWidget_release(" in text]
    assert len(wrappers) == 1
    for module in ("Left", "Right"):
        text = next(c for name, c in units.items() if f".unit-{module}-" in name)
        assert f'#include "{wrappers[0]}"' in text
    checked = subprocess.run(
        [
            "/usr/bin/clang",
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-pedantic-errors",
            "-fsyntax-only",
            "-x",
            "c",
            str(out / consumer),
            str(out / "program.c"),
            *(str(out / name) for name in units),
        ],
        env=apple_environment(),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert checked.returncode == 0, checked.stderr


@pytest.mark.skipif(sys.platform != "darwin", reason="requires the Objective-C Foundation SDK")
@pytest.mark.parametrize("frontend", ["python", "btrcc"])
def test_shared_native_owner_follows_sibling_binding_and_body_edits(tmp_path, request, frontend):
    """A coalesced import keeps its own visibility and the canonical owner's methods."""
    NativeBindingPackage.require_reader()
    src = tmp_path / "src"
    src.mkdir()
    (tmp_path / "Widget.h").write_text(
        "#pragma once\n#import <Foundation/Foundation.h>\n"
        "@interface NativeWidget : NSObject\n- (long)baseValue;\n- (long)extraValue;\n- (long)spareValue;\n@end\n"
    )
    (src / "Main.btrc").write_text(
        'import "./Left.btrc";\nimport "./Right.btrc";\nint main() { return (int)(readLeft() + readRight()); }\n'
    )

    def build(name, *, extend=False, edit=False, cache="shared"):
        manifest = 'manifest-version = 1\n[package]\nname = "nativeHeaders"\n'
        for module in ("Left", "Right"):
            right = module == "Right"
            symbols = ["+[NativeWidget new]", "-[NativeWidget baseValue]"]
            if right and extend:
                symbols.extend(["-[NativeWidget extraValue]", "-[NativeWidget spareValue]"])
            manifest += (
                f'[[native.bindings]]\nmodule = "{module}"\nheader = "Widget.h"\nlanguage = "objective-c"\n'
                f'standard = "c11"\nos = ["macos"]\nsymbols = {json.dumps(symbols)}\n'
            )
            method = "extraValue" if right and extend else "baseValue"
            suffix = " + 1L" if right and edit else ""
            (src / f"{module}.btrc").write_text(
                f"long read{module}() {{\n"
                "    var widget = NativeWidget.new(); if (widget == null) { return 0L; }\n"
                f"    long value = widget.{method}(); release widget; return value{suffix};\n"
                "}\n"
            )
        (tmp_path / "btrc.toml").write_text(manifest)
        proc, units, headers, primary = _run_compile(
            frontend, request, src, "Main.btrc", tmp_path / name, tmp_path / cache, ["--no-stdlib"]
        )
        assert proc.returncode == 0, proc.stderr
        return proc.stderr, (units, headers, primary)

    _, seed = build("seed")
    assert all("NativeWidget_extraValue" not in unit for unit in seed[0].values())
    _, extended = build("extended", extend=True)
    assert extended == build("clean-extended", extend=True, cache="fresh")[1]
    for method in ("extraValue", "spareValue"):
        owners = [unit for unit, text in extended[0].items() if f"long NativeWidget_{method}(" in text]
        assert len(owners) == 1 and ".unit-Left-" in owners[0]
    log, edited = build("edited", extend=True, edit=True)
    counts = _parse_modular(log)
    assert counts and counts[:2] == (1, 2), log
    assert edited == build("clean-edit", extend=True, edit=True, cache="clean")[1]


def test_member_selectors_do_not_hide_a_separate_function_reference() -> None:
    """A function pointer initializer still requires the function's declaration."""
    members: set[str] = set()
    body = "int (*fn)(void) = readScore; x->payload.score += (*ops->readScore)();"
    names = IROptimizer.identifier_tokens(body, members=members)
    assert members == {"payload", "score", "readScore"}
    assert names == {"int", "fn", "void", "readScore", "x", "ops"}
    assert IROptimizer.identifier_tokens(body) == names | members


@pytest.mark.parametrize("frontend", ["python", "btrcc"])
def test_public_header_separates_layout_and_implementation_dependencies(
    tmp_path: Path, request: pytest.FixtureRequest, frontend: str
) -> None:
    """Only a by-value field needs its owner's complete definition in the public header."""
    src = tmp_path / "src"
    src.mkdir()
    cache = tmp_path / "cache"
    (src / "Layout.btrc").write_text("struct Pair { int left; int right; };\n")
    helper = src / "Helper.btrc"
    helper.write_text("int score() { return 7; }\n")
    (src / "Value.btrc").write_text("class Value { public int score; public Value(int n) { self.score = n; } }\n")
    (src / "Model.btrc").write_text(
        'import "./Layout.btrc";\nimport "./Value.btrc";\nimport "./Helper.btrc";\n'
        "class Model {\n"
        "    public Pair pair;\n"
        "    public Value payload;\n"
        "    public Model() { self.payload = Value(score()); }\n"
        "}\n"
    )
    (src / "Use.btrc").write_text(
        'import "./Model.btrc";\nint readScore() { Model m = Model(); return m.payload.score; }\n'
    )
    (src / "Main.btrc").write_text('import "./Use.btrc";\nint main() { return readScore(); }\n')

    def emit(label: str, store: Path):
        proc, units, headers, primary = _run_compile(
            frontend, request, src, "Main.btrc", tmp_path / label, store, ["--no-stdlib"]
        )
        assert proc.returncode == 0, proc.stderr
        return proc.stderr, units, headers, primary

    _, units, headers, _ = emit("cold", cache)
    model = next(name for name in headers if name.startswith("unit-Model-"))
    assert '#include "unit-Layout-' in headers[model]
    assert "typedef struct Value Value;" in headers[model]
    assert "unit-Value-" not in headers[model] and "unit-Helper-" not in headers[model]
    owner = next(text for name, text in units.items() if ".unit-Model-" in name)
    assert "unit-Helper-" in owner
    consumer = next(text for name, text in units.items() if ".unit-Use-" in name)
    assert "unit-Value-" in consumer and "unit-Helper-" not in consumer
    syntax = subprocess.run(
        [
            *configured_c_compiler(),
            "-std=c11",
            "-pedantic-errors",
            "-fsyntax-only",
            "-x",
            "c",
            str(tmp_path / "cold" / model),
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert syntax.returncode == 0, syntax.stderr
    assert _compile_and_run(tmp_path / "cold", "-pedantic-errors") == 7

    helper.write_text("int score(int value = 9) { return value; }\n")
    log, changed, changed_headers, primary = emit("edited", cache)
    assert _parse_modular(log), log
    assert changed_headers[model] == headers[model]
    assert _compile_and_run(tmp_path / "edited", "-pedantic-errors") == 9
    assert (changed, changed_headers, primary) == emit("clean", tmp_path / "clean-cache")[1:]


@pytest.mark.parametrize("frontend", ["python", "btrcc"])
def test_package_headers_and_native_objects_follow_direct_consumers(
    tmp_path: Path, request: pytest.FixtureRequest, frontend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A shared PCH must not pull private helpers or sibling exports into a consumer's object."""
    if HOST_CLANG is None:
        pytest.skip("the native plan builder needs clang")
    monkeypatch.setattr(_ObjectCache, "OBSERVED_SLACK_NS", 0)
    entry, widgets = _export_project(tmp_path.resolve(), '["GUI", "Peer", "Other"]')
    private = widgets / "src/Internal.btrc"
    peer = widgets / "src/Peer.btrc"
    private.write_text("import Library.Core.Math.Float;\nint hiddenValue() { return (int)Float.fromHalf(15360); }\n")
    peer.write_text("int peerValue() { return 3; }\n")
    (widgets / "src/Other.btrc").write_text("int otherValue() { return 5; }\n")
    app = entry.parent
    (app / "Left.btrc").write_text(
        "import widgets.GUI;\nimport widgets.Peer;\nint left() { return publicValue() + peerValue(); }\n"
    )
    (app / "Twin.btrc").write_text(
        "import widgets.Peer;\nimport widgets.GUI;\nint twin() { return peerValue() + publicValue(); }\n"
    )
    (app / "Right.btrc").write_text(
        "import widgets.Peer;\nimport widgets.Other;\nint right() { return peerValue() + otherValue(); }\n"
    )
    (app / "Single.btrc").write_text("import widgets.GUI;\nint single() { return publicValue(); }\n")
    entry.write_text(
        'import "./Left.btrc";\nimport "./Twin.btrc";\nimport "./Right.btrc";\nimport "./Single.btrc";\n'
        "int main() { return left() + twin() + right() + single(); }\n"
    )
    out = tmp_path.resolve() / "out"
    target = PackageTarget.parse(None).label

    def emit(compiler: str, dest: Path, cache: str):
        flags = ["--no-stdlib", "--target", target, "--emit-link-plan", str(dest / "plan.json")]
        proc, *output = _run_compile(compiler, request, app, entry.name, dest, tmp_path / cache, flags)
        assert proc.returncode == 0, proc.stderr
        return proc.stderr, output

    def native(expected: int):
        report = NativePlanBuilder().build(
            plan_path=out / "plan.json",
            generated_c=out / "program.c",
            output=out / "app",
            cc=HOST_CLANG,
            optimization=0,
            object_cache=tmp_path / "objects",
        )
        assert subprocess.run([str(out / "app")], timeout=30).returncode == expected
        return {Path(unit.source).name: unit.cache_status for unit in report.units}

    _, (units, headers, _) = emit(frontend, out, "shared")
    owners = {name.split("-")[1]: name for name in units if name.startswith("program.unit-")}
    packages = {name for name in headers if name.startswith("pkg-widgets-")}
    assert len(packages) == 2
    left = next(name for name in packages if "unit-GUI-" in headers[name])
    right = next(name for name in packages if "unit-Other-" in headers[name])
    assert left != right and all("unit-Peer-" in headers[name] for name in packages)
    assert all("unit-Internal-" not in headers[name] for name in packages)
    assert left in units[owners["Left"]] and left in units[owners["Twin"]]
    assert right in units[owners["Right"]] and "pkg-widgets-" not in units[owners["Single"]]
    assert "pkg-widgets-" not in units[owners["Main"]]
    native(17)

    private.write_text(
        "import Library.Core.Math.Float;\nint hiddenValue(int add = 2) { return add + (int)Float.fromHalf(15360); }\n"
    )
    log, edited = emit(frontend, out, "shared")
    assert _parse_modular(log), log
    assert edited == emit("python", tmp_path / "clean-private", "fresh-private")[1]
    statuses = native(23)
    assert all(statuses[owners[g]] == "hit" for g in ("Left", "Twin", "Right", "Single", "Float"))
    assert all(statuses[owners[g]] != "hit" for g in ("Internal", "GUI"))

    peer.write_text("int peerValue(int level = 4) { return level; }\n")
    log, edited = emit(frontend, out, "shared")
    assert _parse_modular(log), log
    assert edited == emit("python", tmp_path / "clean-public", "fresh-public")[1]
    statuses = native(26)
    assert all(statuses[owners[g]] != "hit" for g in ("Left", "Twin", "Right", "Peer"))
    assert all(statuses[owners[g]] == "hit" for g in ("Single", "GUI", "Other", "Float"))

    # Direct imports change while Main's transitive graph stays identical.
    entry.write_text(entry.read_text().replace("int main", "import widgets.GUI;\nimport widgets.Peer;\nint main"))
    _, direct = emit(frontend, out, "shared")
    assert left in direct[0][owners["Main"]]
    assert direct == emit("python", tmp_path / "clean-direct", "fresh-direct")[1]


@pytest.mark.parametrize("frontend", ["python", "btrcc"])
def test_nested_receiver_layout_in_scoped_unit_and_cached_fragment(
    tmp_path: Path, request: pytest.FixtureRequest, frontend: str
) -> None:
    """An indirect field access requires the concrete layout even if its C type never appears."""
    src = tmp_path / "src"
    src.mkdir()
    cache = tmp_path / "cache"
    (src / "Box.btrc").write_text("class Box<T> { public T item; public Box(T v) { self.item = v; } }\n")
    (src / "Holder.btrc").write_text(
        'import "./Box.btrc";\n'
        "class Holder {\n"
        "    public Box<int> first;\n"
        "    public Box<long> second;\n"
        "    public Holder() { self.first = Box(3); self.second = Box(5L); }\n"
        "}\n"
    )
    (src / "Reader.btrc").write_text(
        'import "./Holder.btrc";\n'
        "class Reader<T> {\n"
        "    public T marker;\n"
        "    public Reader(T marker) { self.marker = marker; }\n"
        "    public int peek(Holder h) { return h.first.item; }\n"
        "}\n"
    )
    use = src / "Use.btrc"
    original = 'import "./Holder.btrc";\nint peek(Holder h) { return h.first.item; }\n'
    use.write_text(original)
    (src / "Main.btrc").write_text(
        'import "./Holder.btrc";\nimport "./Reader.btrc";\nimport "./Use.btrc";\n'
        "int main() { Holder h = Holder(); Reader<int> r = Reader(1); return peek(h) + r.peek(h); }\n"
    )

    def emit(label: str, store: Path):
        proc, units, headers, primary = _run_compile(
            frontend, request, src, "Main.btrc", tmp_path / label, store, ["--no-stdlib"]
        )
        assert proc.returncode == 0, proc.stderr
        return proc.stderr, units, headers, primary

    _, units, headers, _ = emit("cold", cache)
    first = next(name for name in headers if name.startswith("inst-btrc-Box-int-"))
    second = next(name for name in headers if name.startswith("inst-btrc-Box-long-"))
    for group in ("Use", "Reader"):
        text = next(c for name, c in units.items() if f".unit-{group}-" in name and "->first->item" in c)
        assert text.count(f'#include "{first}"') == 1
        assert second not in text
    assert _compile_and_run(tmp_path / "cold", "-pedantic-errors") == 6

    use.write_text(original.replace("h.first.item", "(int)h.second.item"))
    log, changed, updated_headers, primary = emit("edited", cache)
    modular = _parse_modular(log)
    assert modular is not None and modular[0] == 1, log
    text = next(c for name, c in changed.items() if ".unit-Use-" in name)
    assert text.count(f'#include "{second}"') == 1
    assert first not in text
    assert updated_headers == headers
    assert _compile_and_run(tmp_path / "edited", "-pedantic-errors") == 8
    assert (changed, updated_headers, primary) == emit("clean", tmp_path / "clean-cache")[1:]


@pytest.mark.parametrize("frontend", ["python", "btrcc"])
def test_signature_edits_and_revert_stay_modular_and_match_clean(
    tmp_path: Path, request: pytest.FixtureRequest, frontend: str
) -> None:
    """Body edit, add method/field, signature change, default arg edit, add class, and revert stay 100% modular."""
    src = tmp_path / "src"
    cache = tmp_path / "cache"
    _write_project(src)
    flags = ["--no-stdlib"]

    # 0. Cold build
    r0, u0, h0, p0 = _run_compile(frontend, request, src, "Main.btrc", tmp_path / "cold", cache, flags)
    assert r0.returncode == 0, r0.stderr
    assert any(name.startswith("unit-Model-") and name.endswith(".h") for name in h0), sorted(h0)
    assert _compile_and_run(tmp_path / "cold") == (4 * 2 + 4 * 3) + ((3 + 1) * 2)

    # 1. Body-only edit in Model.btrc: header bytes stay 100% identical, importers cut off early.
    (src / "Model.btrc").write_text(
        "class Model {\n"
        "\tpublic int value;\n"
        "\tpublic Model(int v) { self.value = v; }\n"
        "\tpublic int compute(int k = 2) { return self.value * k + 1; }\n"
        "}\n"
        "int helperScale(int x, int factor = 3) { return x * factor; }\n",
        encoding="utf-8",
    )
    r1, _u1, h1, _p1 = _run_compile(frontend, request, src, "Main.btrc", tmp_path / "body", cache, flags)
    assert r1.returncode == 0, r1.stderr
    assert _parse_modular(r1.stderr) == (1, 4, 2), r1.stderr
    assert "modular-source-reused=4" in r1.stderr
    assert h1 == h0, "body-only edit must not change any emitted modular header"
    assert _compile_and_run(tmp_path / "body") == (4 * 2 + 1 + 4 * 3) + ((3 + 1) * 2)

    # 2. Signature edit: add method, field, default argument change, and new non-cyclable class; update Service.
    (src / "Model.btrc").write_text(
        "class ExtraModel {\n"
        "\tpublic int bonus;\n"
        "\tpublic ExtraModel(int b) { self.bonus = b; }\n"
        "}\n"
        "class Model {\n"
        "\tpublic int value;\n"
        "\tpublic int bias;\n"
        "\tpublic Model(int v) { self.value = v; self.bias = 5; }\n"
        "\tpublic int compute(int k = 4) { return self.value * k + self.bias; }\n"
        "\tpublic int extra(int d) { return self.value + d; }\n"
        "}\n"
        "int helperScale(int x, int factor = 2) { return x * factor; }\n",
        encoding="utf-8",
    )
    (src / "Service.btrc").write_text(
        'import "./Model.btrc";\n'
        "int runService(int base) {\n"
        "\tModel m = new Model(base);\n"
        "\tExtraModel e = new ExtraModel(3);\n"
        "\treturn m.compute() + m.extra(2) + helperScale(base) + e.bonus;\n"
        "}\n",
        encoding="utf-8",
    )
    r2, u2, h2, p2 = _run_compile(frontend, request, src, "Main.btrc", tmp_path / "sig", cache, flags)
    assert r2.returncode == 0, r2.stderr
    mod2 = _parse_modular(r2.stderr)
    assert mod2 is not None, f"signature edit fell back to whole-program:\n{r2.stderr}"
    # Model, Service, Main analyzed; PeerA and PeerB reused untouched!
    assert mod2[0] == 3 and mod2[1] == 2, f"unexpected modular stats {mod2}:\n{r2.stderr}"
    assert "modular-source-reused=3" in r2.stderr
    assert h2 != h0

    rc2, uc2, hc2, pc2 = _run_compile(
        frontend, request, src, "Main.btrc", tmp_path / "sig_clean", tmp_path / "cache_sig_clean", flags
    )
    assert rc2.returncode == 0, rc2.stderr
    assert u2 == uc2 and h2 == hc2 and p2 == pc2
    expected_v2 = (4 * 4 + 5) + (4 + 2) + (4 * 2) + 3 + ((3 + 1) * 2)
    assert _compile_and_run(tmp_path / "sig") == expected_v2

    # 3. Revert Model.btrc and Service.btrc back to v0: must stay 100% modular with zero stale cache reuse.
    _write_project(src)
    r3, u3, h3, p3 = _run_compile(frontend, request, src, "Main.btrc", tmp_path / "revert", cache, flags)
    assert r3.returncode == 0, r3.stderr
    mod3 = _parse_modular(r3.stderr)
    assert mod3 is not None, f"signature revert fell back to whole-program:\n{r3.stderr}"
    assert mod3[0] == 3 and mod3[1] == 2, f"unexpected revert stats {mod3}:\n{r3.stderr}"
    assert "modular-source-reused=3" in r3.stderr
    assert u3 == u0 and h3 == h0 and p3 == p0
    assert _compile_and_run(tmp_path / "revert") == (4 * 2 + 4 * 3) + ((3 + 1) * 2)


@pytest.mark.parametrize("frontend", ["python", "btrcc"])
def test_multishard_edit_keeps_sibling_native_headers(
    tmp_path: Path, request: pytest.FixtureRequest, frontend: str
) -> None:
    """An unparsed sibling's native symbols still affect the edited group's C header."""
    NativeBindingPackage.require_reader()
    src = tmp_path / "src"
    src.mkdir()
    cache = tmp_path / "cache"
    manifest = 'manifest-version = 1\n[package]\nname = "siblingHeaders"\n'
    for header, symbol in (("Width", "measureWidth"), ("Height", "measureHeight")):
        (tmp_path / f"{header}.h").write_text(f"static inline int {symbol}(void) {{ return 1; }}\n")
        manifest += (
            f'[[native.bindings]]\nmodule = "Peer"\nheader = "{header}.h"\n'
            f'language = "c"\nstandard = "c11"\nsymbols = ["{symbol}"]\n'
        )
    (tmp_path / "btrc.toml").write_text(manifest)
    (src / "Peer.btrc").write_text("int peerValue() { return measureWidth() + measureHeight(); }\n")
    (src / "Main.btrc").write_text(
        'import "./Heavy.btrc";\nimport "./Peer.btrc";\n'
        "int main() { return (new HeavyController()).runAll(peerValue()); }\n"
    )
    # Public fields and C function names can coincide without an import.
    # Include selection reads identifiers in the emitted public declarations.
    heavy = src / "Heavy.btrc"
    _write_heavy_multishard_file(heavy, "", "x")
    original = heavy.read_text().replace(
        "class HeavyController {", "class HeavyController {\n\tpublic int measureWidth;\n\tpublic int measureHeight;"
    )
    heavy.write_text(original)

    def emit(label: str, store: Path):
        return _run_compile(frontend, request, src, "Main.btrc", tmp_path / label, store, ["--no-stdlib"])

    cold, units, headers, _ = emit("cold", cache)
    assert cold.returncode == 0, cold.stderr
    assert len([name for name in units if "Heavy" in name]) >= 2
    header = next(text for name, text in headers.items() if "Heavy" in name)
    assert "Width.h" in header and "Height.h" in header

    heavy.write_text(original.replace("x + 0;", "x + 19;"))
    edited, changed, edited_headers, primary = emit("edited", cache)
    assert edited.returncode == 0, edited.stderr
    assert _parse_modular(edited.stderr) == (1, 2, 1), edited.stderr
    assert changed != units
    clean, fresh, clean_headers, fresh_primary = emit("clean", tmp_path / "clean_cache")
    assert clean.returncode == 0, clean.stderr
    assert (changed, edited_headers, primary) == (fresh, clean_headers, fresh_primary)
    assert edited_headers == headers


@pytest.mark.parametrize("frontend", ["python", "btrcc"])
def test_multishard_undo_requires_every_historical_shard(
    tmp_path: Path, request: pytest.FixtureRequest, frontend: str
) -> None:
    src = tmp_path / "src"
    src.mkdir()
    cache = tmp_path / "cache"
    heavy = src / "Heavy.btrc"
    (src / "Main.btrc").write_text(
        'import "./Heavy.btrc";\nint main() { HeavyController c = new HeavyController(); return c.runAll(1); }\n'
    )

    def emit(label: str, offset: int, jobs: int):
        _write_heavy_multishard_file(heavy, "", "x", body_offset=offset)
        proc, units, headers, primary = _run_compile(
            frontend, request, src, "Main.btrc", tmp_path / label, cache, ["--no-stdlib"], jobs=jobs
        )
        assert proc.returncode == 0, proc.stderr
        return proc.stderr, (units, headers, primary)

    _, cold = emit("cold", 0, 1)
    assert len([name for name in cold[0] if "Heavy" in name]) >= 2
    secondary = next(
        path.with_name("unit.c")
        for path in cache.glob("modules-v1/*/record.txt")
        if "Heavy.btrc#shard:" in path.read_text() and path.with_name("interface.header").is_file()
    )
    log, changed = emit("edit", 1, 2)
    assert _parse_modular(log) == (1, 1, 1), log
    assert changed[0] != cold[0] and changed[1] == cold[1]
    for label, offset, expected, jobs in (("undo", 0, cold, 2), ("redo", 1, changed, 1)):
        log, actual = emit(label, offset, jobs)
        assert _parse_modular(log) == (0, 2, 1), log
        assert "m2-scoped-lower" in log and "m2-lower-workers=" not in log, log
        if frontend == "btrcc":
            assert "module-units=lowered:0,reused:2" in log, log
        assert actual == expected

    # A valid analysis record and primary shard cannot cover a lost sibling.
    secondary.unlink()
    _, recovered = emit("recover", 0, 2)
    assert recovered == cold


@pytest.mark.parametrize("frontend", ["python", "btrcc"])
def test_multishard_group_body_and_dependency_signature_edits_stay_modular(
    tmp_path: Path, request: pytest.FixtureRequest, frontend: str
) -> None:
    """Multi-shard non-generic groups stay modular on both direct body edits and upstream signature edits."""
    src = tmp_path / "src"
    cache = tmp_path / "cache"
    src.mkdir()
    flags = ["--no-stdlib"]
    (src / "Model.btrc").write_text(
        "class Model {\n\tpublic int base;\n\tpublic Model(int b) { self.base = b; }\n\tpublic int get() { return self.base; }\n}\n",
        encoding="utf-8",
    )
    _write_heavy_multishard_file(src / "Heavy.btrc", 'import "./Model.btrc";', "(new Model(x)).get()", body_offset=0)
    (src / "Peer.btrc").write_text("int peerVal() { return 7; }\n", encoding="utf-8")
    (src / "Main.btrc").write_text(
        'import "./Heavy.btrc";\n'
        'import "./Peer.btrc";\n'
        "int main() {\n"
        "\tHeavyController c = new HeavyController();\n"
        "\treturn (c.runAll(1) + peerVal()) % 120;\n"
        "}\n",
        encoding="utf-8",
    )

    r0, u0, _h0, _p0 = _run_compile(frontend, request, src, "Main.btrc", tmp_path / "cold", cache, flags)
    assert r0.returncode == 0, r0.stderr
    heavy_shards = [name for name in u0 if "Heavy" in name]
    assert len(heavy_shards) >= 2, f"expected Heavy.btrc to shard (>=2 units), got {sorted(u0)}"
    cold_exit = _compile_and_run(tmp_path / "cold")

    # 1. Direct body edit on multi-shard Heavy.btrc stays 100% modular and matches clean build.
    _write_heavy_multishard_file(src / "Heavy.btrc", 'import "./Model.btrc";', "(new Model(x)).get()", body_offset=1)
    r1, u1, h1, p1 = _run_compile(frontend, request, src, "Main.btrc", tmp_path / "heavy_body", cache, flags, jobs=2)
    assert r1.returncode == 0, r1.stderr
    if hasattr(os, "fork"):
        assert "m2-lower-workers=2" in r1.stderr and "m2-finish-workers=2" in r1.stderr
    mod1 = _parse_modular(r1.stderr)
    assert mod1 == (1, 3, 1), f"multi-shard body edit failed modularity: {mod1}\n{r1.stderr}"
    rc1, uc1, hc1, pc1 = _run_compile(
        frontend, request, src, "Main.btrc", tmp_path / "heavy_body_clean", tmp_path / "cache_hb_clean", flags
    )
    assert rc1.returncode == 0, rc1.stderr
    assert u1 == uc1 and h1 == hc1 and p1 == pc1
    assert _compile_and_run(tmp_path / "heavy_body") != cold_exit

    # 2. Signature edit on Model.btrc imported by multi-shard Heavy.btrc stays 100% modular!
    (src / "Model.btrc").write_text(
        "class Model {\n"
        "\tpublic int base;\n"
        "\tpublic int extra;\n"
        "\tpublic Model(int b) { self.base = b; self.extra = 4; }\n"
        "\tpublic int get() { return self.base + self.extra; }\n"
        "\tpublic int bonus() { return self.extra * 2; }\n"
        "}\n",
        encoding="utf-8",
    )
    _write_heavy_multishard_file(src / "Heavy.btrc", 'import "./Model.btrc";', "(new Model(x)).bonus()", body_offset=1)
    r2, u2, h2, p2 = _run_compile(frontend, request, src, "Main.btrc", tmp_path / "heavy_sig", cache, flags, jobs=2)
    assert r2.returncode == 0, r2.stderr
    mod2 = _parse_modular(r2.stderr)
    assert mod2 is not None and mod2[0] == 3 and mod2[1] == 1, (
        f"multi-shard sig edit failed modularity: {mod2}\n{r2.stderr}"
    )
    rc2, uc2, hc2, pc2 = _run_compile(
        frontend, request, src, "Main.btrc", tmp_path / "heavy_sig_clean", tmp_path / "cache_hs_clean", flags
    )
    assert rc2.returncode == 0, rc2.stderr
    assert u2 == uc2 and h2 == hc2 and p2 == pc2
    assert _compile_and_run(tmp_path / "heavy_sig") == _compile_and_run(tmp_path / "heavy_sig_clean")


@pytest.mark.parametrize("frontend", ["python", "btrcc"])
def test_incremental_error_effects_local_catch_modular_and_throw_flip_fallback(
    tmp_path: Path, request: pytest.FixtureRequest, frontend: str
) -> None:
    """Adding a local try/catch stays modular via Horn solver; flipping an existing export's throws falls back safely."""
    src = tmp_path / "src"
    cache = tmp_path / "cache"
    src.mkdir()
    flags = ["--no-stdlib"]
    (src / "ErrLib.btrc").write_text(
        'int alwaysThrows(int x) {\n\tif (x < 0) { throw "neg"; }\n\treturn x;\n}\n'
        "int maybeThrows(int x) {\n\treturn x + 1;\n}\n",
        encoding="utf-8",
    )
    (src / "Caller.btrc").write_text(
        'import "./ErrLib.btrc";\nint runCaller(int x) {\n\treturn maybeThrows(x);\n}\n',
        encoding="utf-8",
    )
    (src / "Peer.btrc").write_text(
        'import "./ErrLib.btrc";\n'
        "int peerOk() {\n"
        "\ttry {\n"
        "\t\treturn alwaysThrows(-1);\n"
        "\t} catch (string e) {\n"
        "\t\treturn 10;\n"
        "\t}\n"
        "}\n",
        encoding="utf-8",
    )
    (src / "Main.btrc").write_text(
        'import "./Caller.btrc";\n'
        'import "./Peer.btrc";\n'
        "int main() {\n"
        "\ttry {\n"
        "\t\treturn runCaller(-2) + peerOk();\n"
        "\t} catch (string err) {\n"
        "\t\treturn 99;\n"
        "\t}\n"
        "}\n",
        encoding="utf-8",
    )

    r0, _, _, _ = _run_compile(frontend, request, src, "Main.btrc", tmp_path / "cold", cache, flags)
    assert r0.returncode == 0, r0.stderr
    assert _compile_and_run(tmp_path / "cold") == 9

    # 1. Body edit in Caller.btrc adds a local try/catch calling already-throwing alwaysThrows():
    # clauses_digest changes and local handler atom L:runCaller#1 becomes true, while T:runCaller stays false!
    (src / "Caller.btrc").write_text(
        'import "./ErrLib.btrc";\n'
        "int runCaller(int x) {\n"
        "\ttry {\n"
        "\t\treturn alwaysThrows(x);\n"
        "\t} catch (string e) {\n"
        "\t\treturn 42;\n"
        "\t}\n"
        "}\n",
        encoding="utf-8",
    )
    r1, u1, h1, p1 = _run_compile(frontend, request, src, "Main.btrc", tmp_path / "local_catch", cache, flags)
    assert r1.returncode == 0, r1.stderr
    mod1 = _parse_modular(r1.stderr)
    assert mod1 is not None and mod1[0] <= 2 and mod1[1] >= 2, (
        f"local try/catch edit should stay modular, got {mod1}:\n{r1.stderr}"
    )
    rc1, uc1, hc1, pc1 = _run_compile(
        frontend, request, src, "Main.btrc", tmp_path / "local_catch_clean", tmp_path / "cache_lc_clean", flags
    )
    assert rc1.returncode == 0, rc1.stderr
    assert u1 == uc1 and h1 == hc1 and p1 == pc1
    assert _compile_and_run(tmp_path / "local_catch") == 52

    # 2. Restore Caller calling maybeThrows, then flip existing export maybeThrows from non-throwing -> throwing!
    (src / "Caller.btrc").write_text(
        'import "./ErrLib.btrc";\nint runCaller(int x) { return maybeThrows(x); }\n',
        encoding="utf-8",
    )
    r2, _, _, _ = _run_compile(frontend, request, src, "Main.btrc", tmp_path / "restore_caller", cache, flags)
    assert r2.returncode == 0, r2.stderr

    (src / "ErrLib.btrc").write_text(
        'int alwaysThrows(int x) {\n\tif (x < 0) { throw "neg"; }\n\treturn x;\n}\n'
        'int maybeThrows(int x) {\n\tif (x < 0) { throw "flipped"; }\n\treturn x + 1;\n}\n',
        encoding="utf-8",
    )
    r3, u3, h3, p3 = _run_compile(frontend, request, src, "Main.btrc", tmp_path / "throw_flip", cache, flags)
    assert r3.returncode == 0, r3.stderr
    # Must safely fall back so Main's catch handler becomes reachable for maybeThrows!
    assert _parse_modular(r3.stderr) is None, f"throwing flip on existing export must fall back:\n{r3.stderr}"
    rc3, uc3, hc3, pc3 = _run_compile(
        frontend, request, src, "Main.btrc", tmp_path / "throw_flip_clean", tmp_path / "cache_tf_clean", flags
    )
    assert rc3.returncode == 0, rc3.stderr
    assert u3 == uc3 and h3 == hc3 and p3 == pc3
    assert _compile_and_run(tmp_path / "throw_flip") == 99


def test_cross_compiler_signature_edit_interchange_byte_identical(
    tmp_path: Path,
    module_record_driver: Path,  # noqa: F811
) -> None:
    """btrcpy cold -> btrcc signature edit -> btrcpy revert all reuse each other's store byte-identically."""

    root = tmp_path.resolve()
    src = root / "src"
    _write_project(src)
    main = src / "Main.btrc"

    # 1. Cold build by btrcpy populates shared store; verify btrcc cold build emits identical M2/M4 records.
    py_store = RecordingCache({})
    py_opts = CompilerOptions(
        include_stdlib=False,
        module_units=True,
        units_prefix=str(root / "cold_py"),
        use_cache=True,
    )
    py_cold = Compiler(cache=py_store).compile(main.read_text(encoding="utf-8"), str(main), py_opts)
    assert py_cold.successful, py_cold.failure

    cc_cold_req = root / "cold_cc.json"
    cc_cold_req.write_text(
        json.dumps({"prefix": str(root / "cold_cc"), "use_cache": True, "records": {}}),
        encoding="utf-8",
    )
    cc_cold_proc = _driver(module_record_driver, "pipeline", cc_cold_req, str(main))
    assert cc_cold_proc.returncode == 0, cc_cold_proc.stderr
    cc_cold = json.loads(cc_cold_proc.stdout)
    m4_kinds = {
        "group-analysis-v3",
        "group-interface-v3",
        "group-summary-v2",
        "modular-generation-v2",
        ModularGenerationRecord.LATEST_KIND,
        "unit-header-v1",
    }
    py_m4 = {k: v[:2] for k, v in py_store.records.items() if v[0] in m4_kinds}
    cc_m4 = {k: v[:2] for k, v in cc_cold["records"].items() if v[0] in m4_kinds}
    assert py_m4 == cc_m4 and len(py_m4) >= 12

    # 2. Direction 1: signature edit compiled by btrcc reusing btrcpy's modular store!
    (src / "Model.btrc").write_text(
        "class Model {\n"
        "\tpublic int value;\n"
        "\tpublic int bonus;\n"
        "\tpublic Model(int v) { self.value = v; self.bonus = 6; }\n"
        "\tpublic int compute(int k = 3) { return self.value * k + self.bonus; }\n"
        "}\n"
        "int helperScale(int x, int factor = 3) { return x * factor; }\n",
        encoding="utf-8",
    )
    inc_cc_req = root / "sig_cc.json"
    inc_cc_req.write_text(
        json.dumps({"prefix": str(root / "sig_cc"), "use_cache": True, "records": py_store.records}),
        encoding="utf-8",
    )
    inc_cc_proc = _driver(module_record_driver, "pipeline", inc_cc_req, str(main))
    assert inc_cc_proc.returncode == 0, inc_cc_proc.stderr
    inc_cc = json.loads(inc_cc_proc.stdout)
    assert (inc_cc["lowered"], inc_cc["reused"]) == (3, 2)

    py_sig_clean = Compiler(cache=RecordingCache({})).compile(
        main.read_text(encoding="utf-8"),
        str(main),
        CompilerOptions(include_stdlib=False, module_units=True, units_prefix=str(root / "sig_clean"), use_cache=False),
    )
    assert py_sig_clean.successful, py_sig_clean.failure
    assert inc_cc["output"] == py_sig_clean.c_source
    assert tuple(inc_cc["units"]) == py_sig_clean.c_units
    assert inc_cc["headers"] == dict(zip(py_sig_clean.c_header_names, py_sig_clean.c_headers, strict=True))

    # 3. Direction 2: revert compiled by btrcpy reusing btrcc's updated store!
    _write_project(src)
    py_from_cc = RecordingCache(inc_cc["records"])
    py_rev = Compiler(cache=py_from_cc).compile(
        main.read_text(encoding="utf-8"),
        str(main),
        CompilerOptions(
            include_stdlib=False,
            module_units=True,
            units_prefix=str(root / "rev_py"),
            use_cache=True,
            profile=True,
        ),
    )
    assert py_rev.successful, py_rev.failure
    # Undo rechecks the signature closure but reuses all five original units.
    assert not py_rev.module_units_lowered
    assert py_rev.module_units_reused == tuple(sorted(py_cold.module_units_lowered))
    assert py_rev.profile["m2-analyze(modular-analysis=analyzed:3,reused:2,early-cutoff:0)"] > 0
    assert py_rev.profile["m2-scoped-lower"] > 0
    assert py_rev.c_source == py_cold.c_source
    assert py_rev.c_units == py_cold.c_units
    assert py_rev.c_header_names == py_cold.c_header_names
    assert py_rev.c_headers == py_cold.c_headers


def _guarded_header_block(header_name: str) -> str:
    tag = hashlib.sha256(header_name.encode("utf-8")).hexdigest()[:16].upper()
    return f'#ifndef BTRC_INCLUDE_{tag}\n#define BTRC_INCLUDE_{tag}\n#include "{header_name}"\n#endif\n'


def test_prelude_prologue_accepts_modular_and_package_headers_and_rejects_arbitrary_relatives(tmp_path: Path) -> None:
    """_PreludeAccelerator accepts guarded unit-/pkg-/inst-/btrc_stdlib.h headers and rejects arbitrary relative names."""
    system = ["#define _DEFAULT_SOURCE", "#define _DARWIN_C_SOURCE"]
    rt_blk = _guarded_header_block("unit-runtime.h").rstrip("\n").split("\n")
    pkg_blk = _guarded_header_block("pkg-Core-0123456789abcdef.h").rstrip("\n").split("\n")
    unit_blk = _guarded_header_block("unit-Foo-0123456789ab.h").rstrip("\n").split("\n")
    inst_blk = _guarded_header_block("inst-Box_int-0123456789abcdef.h").rstrip("\n").split("\n")
    evil_blk = _guarded_header_block("../unit-evil.h").rstrip("\n").split("\n")
    native_rel = _guarded_header_block("Native.h").rstrip("\n").split("\n")

    full_src = tmp_path / "full.c"
    full_src.write_text("\n".join(system + rt_blk + pkg_blk + unit_blk + inst_blk + ["int x;"]) + "\n")
    pro = _PreludeAccelerator.prologue(full_src)
    assert pro == tuple(system + rt_blk + pkg_blk + unit_blk + inst_blk)
    assert _PreludeAccelerator._system_prefix(pro) == tuple(system + rt_blk)
    assert _PreludeAccelerator._package_prefix(pro) == tuple(system + rt_blk + pkg_blk)

    evil_src = tmp_path / "evil.c"
    evil_src.write_text("\n".join(system + rt_blk + evil_blk) + "\n")
    assert _PreludeAccelerator.prologue(evil_src) == tuple(system + rt_blk)

    rel_src = tmp_path / "rel.c"
    rel_src.write_text("\n".join(system + rt_blk + native_rel) + "\n")
    assert _PreludeAccelerator.prologue(rel_src) == tuple(system + rt_blk)


@pytest.mark.skipif(shutil.which("clang") is None, reason="Clang required for live modular PCH test")
def test_modular_package_header_pch_build_cache_invariance_and_invalidation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Units sharing unit-runtime.h + pkg-*.h share one PCH with identical object-cache keys and clean invalidation."""
    monkeypatch.setattr(_ObjectCache, "OBSERVED_SLACK_NS", 0)
    out = tmp_path / "out"
    out.mkdir()
    obj_cache = tmp_path / "obj-cache"

    (out / "unit-runtime.h").write_text(
        "#ifndef BTRC_HDR_UNIT_RUNTIME_H\n#define BTRC_HDR_UNIT_RUNTIME_H\n"
        "#include <stdint.h>\n#include <stdio.h>\n"
        "typedef int32_t btrc_i32;\n#endif\n",
        encoding="utf-8",
    )
    dep_hdr = out / "unit-Dep-0123456789ab.h"
    dep_hdr.write_text(
        "#ifndef BTRC_HDR_UNIT_DEP_H\n#define BTRC_HDR_UNIT_DEP_H\n#define DEP_BASE 100\n#endif\n",
        encoding="utf-8",
    )
    (out / "pkg-Core-0123456789abcdef.h").write_text(
        '#ifndef BTRC_HDR_PKG_CORE_H\n#define BTRC_HDR_PKG_CORE_H\n#include "unit-Dep-0123456789ab.h"\n#endif\n',
        encoding="utf-8",
    )

    count = _PreludeAccelerator.MINIMUM_UNITS + 4
    shared_prefix = (
        "#define _DEFAULT_SOURCE\n#define _DARWIN_C_SOURCE\n"
        + _guarded_header_block("unit-runtime.h")
        + _guarded_header_block("pkg-Core-0123456789abcdef.h")
    )
    units: list[Path] = []
    for idx in range(count):
        own_name = f"unit-Mod{idx}-0123456789ab.h"
        (out / own_name).write_text(
            f"#ifndef BTRC_HDR_MOD_{idx}_H\n#define BTRC_HDR_MOD_{idx}_H\nbtrc_i32 mod_{idx}(void);\n#endif\n",
            encoding="utf-8",
        )
        unit_path = out / f"program.unit-Mod{idx}-0123456789ab.c"
        unit_path.write_text(
            '/* Generated by btrc */\n#pragma GCC diagnostic ignored "-Wunused-function"\n'
            + shared_prefix
            + _guarded_header_block(own_name)
            + f"btrc_i32 mod_{idx}(void) {{ return DEP_BASE + {idx}; }}\n",
            encoding="utf-8",
        )
        units.append(unit_path)

    primary = out / "program.c"
    calls = " + ".join(f"mod_{idx}()" for idx in range(count))
    decls = "".join(f"int mod_{idx}(void);\n" for idx in range(count))
    primary.write_text(
        f'#include <stdio.h>\n{decls}int main(void) {{ printf("%d\\n", {calls}); return 0; }}\n',
        encoding="utf-8",
    )
    payload = NativeLinkPlan.empty(PackageTarget.parse(None)).as_dict()
    payload["emitted-units"] = [str(u) for u in units]
    plan = out / "program.json"
    plan.write_text(json.dumps(payload, separators=(",", ":"), sort_keys=True) + "\n", encoding="utf-8")

    # 1. Cold build: all `count` units share 1 package PCH even though each has a distinct own unit header.
    report1 = NativePlanBuilder().build(
        plan_path=plan,
        generated_c=primary,
        output=out / "program",
        cc="clang",
        cxx="clang++",
        optimization=0,
        debug_info=False,
        jobs=4,
        object_cache=obj_cache,
    )
    assert report1.prelude_status == "built-1"
    assert report1.as_dict()["prelude_units"] == count
    ran1 = subprocess.run([str(out / "program")], capture_output=True, text=True, check=True, timeout=30)
    assert ran1.stdout == f"{sum(100 + i for i in range(count))}\n"

    # 2. Warm rebuild against the same object cache: 100% cache hits (proves PCH-observed keys match direct keys!).
    report2 = NativePlanBuilder().build(
        plan_path=plan,
        generated_c=primary,
        output=out / "program",
        cc="clang",
        cxx="clang++",
        optimization=0,
        debug_info=False,
        jobs=4,
        object_cache=obj_cache,
    )
    assert report2.as_dict()["reused_units"] == count + 1
    assert report2.as_dict()["compiled_units"] == 0

    # 3. Transitive header edit inside pkg-Core-....h invalidates all cached objects and rebuilds with new PCH!
    dep_hdr.write_text(
        "#ifndef BTRC_HDR_UNIT_DEP_H\n#define BTRC_HDR_UNIT_DEP_H\n#define DEP_BASE 200\n#endif\n",
        encoding="utf-8",
    )
    report3 = NativePlanBuilder().build(
        plan_path=plan,
        generated_c=primary,
        output=out / "program",
        cc="clang",
        cxx="clang++",
        optimization=0,
        debug_info=False,
        jobs=4,
        object_cache=obj_cache,
    )
    assert report3.prelude_status == "built-1"
    assert report3.as_dict()["compiled_units"] == count
    ran3 = subprocess.run([str(out / "program")], capture_output=True, text=True, check=True, timeout=30)
    assert ran3.stdout == f"{sum(200 + i for i in range(count))}\n"


def test_prelude_accelerator_gcc_gch_and_failure_fallback(tmp_path: Path) -> None:
    """_PreludeAccelerator emits GCC .h.gch + -include with -iquote and falls back cleanly on PCH compile failure."""
    out = tmp_path / "units"
    out.mkdir()
    shared = (
        "#define _DEFAULT_SOURCE\n"
        + _guarded_header_block("unit-runtime.h")
        + _guarded_header_block("pkg-Core-0123456789abcdef.h")
    )
    commands: list[tuple[list[str], Path]] = []
    for idx in range(_PreludeAccelerator.MINIMUM_UNITS + 2):
        src = out / f"program.unit-M{idx}.c"
        src.write_text(shared + _guarded_header_block(f"unit-M{idx}.h") + "int f(void) { return 0; }\n")
        commands.append((["gcc", "-std=c11", "-O2", "-c", str(src), "-o", str(out / f"m{idx}.o")], src))

    seen_cmds: list[list[str]] = []

    def gcc_runner(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        seen_cmds.append(list(cmd))
        if "--version" in cmd:
            return subprocess.CompletedProcess(
                cmd, 0, stdout="gcc (GCC) 14.2.0\nCopyright (C) Free Software Foundation\n", stderr=""
            )
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    pch_dir = tmp_path / "pch-gcc"
    pch_dir.mkdir()
    accel = _PreludeAccelerator(gcc_runner, pch_dir)
    args_map = accel.arguments(commands, jobs=2)
    assert accel.status == "built-1"
    assert len(args_map) == len(commands)
    build_cmds = [c for c in seen_cmds if "-x" in c and "c-header" in c]
    assert len(build_cmds) == 1
    bcmd = build_cmds[0]
    assert "-iquote" in bcmd and bcmd[bcmd.index("-iquote") + 1] == str(out.resolve())
    assert bcmd[bcmd.index("-o") + 1].endswith("prelude-0.h.gch")
    expected_flag = ["-include", str(pch_dir / "prelude-0.h")]
    assert all(flags == expected_flag for flags in args_map.values())

    # Plain fallback when PCH compile fails:
    def failing_runner(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if "--version" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="clang version 19.0.0\n", stderr="")
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="simulated pch error")

    fail_dir = tmp_path / "pch-fail"
    fail_dir.mkdir()
    accel_fail = _PreludeAccelerator(failing_runner, fail_dir)
    assert accel_fail.arguments(commands, jobs=2) == {}
    assert accel_fail.status == "built-0-of-1"
