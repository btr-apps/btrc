"""An SDK contributes stdlib groups only. Each app owns the records it reopens."""

import base64
import hashlib
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

from src.compiler.python import stdlib_seed
from src.compiler.python.syntax.ast.interface_file import InterfaceIndex
from tests.harness.native import NativeBindingPackage
from tests.unit.python.test_modular_headers import ROOT, UNITS_RE, _compiler_cmd
from tests.unit.python.test_modular_prebuilt_stdlib import _write_app


@pytest.mark.skipif(os.name != "posix", reason="module publication requires private directories")
@pytest.mark.parametrize("frontend", ["python", "btrcc"])
def test_installed_stdlib_seed_is_verified_and_promoted(frontend: str, request: pytest.FixtureRequest, tmp_path: Path):
    home = tmp_path / "sdk"
    home.mkdir(mode=0o755)
    for directory in ("language", "stdlib"):
        (home / directory).symlink_to(ROOT / "src" / directory, target_is_directory=True)
    seed = home / "prebuilt" / "modules-v1"
    producer = _write_app(tmp_path / "first", "int")
    client = tmp_path / "second"
    client.mkdir()
    (client / "btrc.toml").write_text('manifest-version = 1\n[package]\nname = "Signal"\ndsp_only = true\n')
    consumer = _write_app(client / "src", "double")

    def build(entry: Path, name: str, *, batch: bool = True, error: str = ""):
        out = tmp_path / name
        out.mkdir(exist_ok=True)
        cmd = [
            *_compiler_cmd(frontend, request),
            entry.name,
            "-o",
            str(out / "program.c"),
            "--emit-units",
            str(out / "program"),
            "--module-units",
            "--jobs",
            "1",
            "--no-stdlib",
        ]
        if frontend == "python":
            cmd.append("--profile")
        if batch:
            cmd.append("--batch-runtime")
        env = {
            **os.environ,
            "PYTHONPATH": str(ROOT),
            "BTRC_HOME": str(home),
            "BTRC_CACHE_DIR": str(out / "cache"),
            "BTRC_STATE_DIR": str(out / "state"),
            "BTRC_TIMING": "1",
        }
        env.pop("BTRC_MODULAR_ANALYSIS_ALWAYS", None)
        process = subprocess.run(cmd, cwd=entry.parent, env=env, capture_output=True, text=True, timeout=90)
        if error:
            assert process.returncode != 0 and error in process.stderr, process.stderr
            return process.stderr, {}
        assert process.returncode == 0, process.stderr
        outputs = {path.name: path.read_bytes() for path in out.glob("*.[ch]")}
        return process.stderr, outputs

    build(producer, "producer")
    _, clean = build(consumer, "clean")
    source = tmp_path / "producer/cache/modules-v1"
    shutil.copytree(source, seed, ignore=shutil.ignore_patterns(".*"))
    records = [p for p in seed.glob("*/record.txt") if p.read_bytes().split(b"\n", 3)[3] == b"stdlib-prebuilt-v3"]
    assert records

    def snapshot():
        return {p: (p.stat().st_ino, p.stat().st_mtime_ns) for p in seed.rglob("*")}

    before = snapshot()
    log, reused = build(consumer, "consumer")
    assert "prebuilt-stdlib=" in log, log
    assert reused == clean
    private = tmp_path / "consumer/cache/modules-v1"
    for record in records:
        actual = private / record.relative_to(seed)
        assert actual.read_bytes() == record.read_bytes()
        assert not actual.samefile(record)
        assert actual.stat().st_mode & 0o777 == 0o600
    mismatch, _ = build(consumer, "threaded", batch=False)
    assert "prebuilt-stdlib=" not in mismatch, mismatch
    forbidden = consumer.with_name("Forbidden.btrc")
    forbidden.write_text("#include <math.h>\n" + consumer.read_text())
    build(forbidden, "forbidden", error="E_DSP_PACKAGE_NATIVE")
    assert snapshot() == before

    # Losing Float's shard must leave its intact dependency available.
    owner = next(p for p in seed.glob("*/record.txt") if b"/Float.btrc\nflags\t" in p.read_bytes())
    owner.with_name("unit.c").write_bytes(b"corrupt")
    log, partial = build(consumer, "partial")
    assert "prebuilt-stdlib-miss=unit-Float-" in log and "prebuilt-stdlib=1" in log, log
    assert partial == clean

    for record in records:
        record.with_name("unit.c").write_bytes(b"corrupt")
    log, fallback = build(consumer, "fallback")
    assert "prebuilt-stdlib=" not in log, log
    assert fallback == clean

    seed.rename(home / "offline")
    log, warm = build(consumer, "consumer")
    assert "artifact-hit" in log, log
    assert warm == clean


def _sdk(tmp_path: Path, immutable_btrcc: Path) -> tuple[Path, Path, Path]:
    out = tmp_path / "out"
    home = out / "share/btrc"
    home.mkdir(parents=True)
    for name in ("language", "stdlib", "runtime"):
        (home / name).symlink_to(ROOT / "src" / name, target_is_directory=True)
    binary = out / "bin/btrcc"
    binary.parent.mkdir()
    binary.symlink_to(immutable_btrcc)
    return out, home, binary


@pytest.mark.skipif(os.name != "posix", reason="module publication requires private directories")
def test_packaged_portable_exports_match_cold_source(
    immutable_btrcc: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    out, home, binary = _sdk(tmp_path, immutable_btrcc)
    entry = tmp_path / "Client.btrc"
    exports = (*stdlib_seed.PORTABLE_EXPORTS, *stdlib_seed.UNIT_ONLY_EXPORTS)
    imports = "".join(f"import Library.{name};\n" for name in exports if not name.startswith("Core."))
    entry.write_text(
        imports
        + """import Library.Core.Text.Strings;
#include <wchar.h>
int main() {
    Fnv1a32 hash = Fnv1a32();
    hash.appendByte(1);
    UISemantics item = UISemantics(UI_SEMANTIC_ROLE_GROUP, HTTPStatus.reason(204));
    string label = item.label() + Strings.fromInt(204);
    int length = UIText.scalarCount(label, label.length);
    return GUIInt.add(length, 1) == 14 && hash.value() > 0u ? 0 : 1;
}
"""
    )

    def build(work: Path, flags: tuple[str, ...]):
        env = {
            "PATH": os.environ["PATH"],
            "HOME": str(work),
            "TMPDIR": str(work),
            "BTRC_HOME": str(home),
            "BTRC_CACHE_DIR": str(work / "cache"),
            "BTRC_STATE_DIR": str(work / "state"),
            "BTRC_TIMING": "1",
        }
        cmd = [binary, "--strict-imports", *flags, "--module-units", "--jobs", "1"]
        cmd.extend(["--emit-units", work / "program", entry, "-o", work / "program.c"])
        process = subprocess.run(cmd, cwd=tmp_path, env=env, capture_output=True, text=True, timeout=90)
        assert process.returncode == 0, process.stderr
        return process.stderr, {p.name: p.read_bytes() for p in work.glob("*.[ch]")}

    program = entry.read_text()
    runtimes = ((), ("--batch-runtime",))
    variants = [(flags, root) for flags in runtimes for root in ("", "@realtime int tick() { return 1; }\n")]
    clean = {}
    for flags, root in variants:
        entry.write_text(program + root)
        with tempfile.TemporaryDirectory(dir=tmp_path) as work:
            clean[flags, root] = build(Path(work), flags)[1]
    # macOS commonly exposes its temporary directory through the /var symlink.
    scratch = tmp_path / "scratch"
    scratch.mkdir(mode=0o700)
    alias = tmp_path / "alias"
    alias.symlink_to(scratch, target_is_directory=True)
    monkeypatch.setenv("TMPDIR", str(alias))
    monkeypatch.setattr(tempfile, "tempdir", None)
    stdlib_seed.install(out)
    assert not list(scratch.iterdir())
    for flags, root in variants:
        entry.write_text(program + root)
        with tempfile.TemporaryDirectory(dir=tmp_path) as work:
            log, seeded = build(Path(work), flags)
            assert "prebuilt-stdlib-miss" not in log, log
            assert "prebuilt-stdlib=" in log and "prebuilt-stdlib-interfaces=" in log, log
            # The hash, HTTP, text, semantics and geometry calls use distinct units.
            counts = UNITS_RE.search(log)
            assert counts and int(counts[2]) >= 5, log
            assert seeded == clean[flags, root]
            for owner in ("Semantics", "Text"):
                unit = next(contents for name, contents in seeded.items() if name.startswith(f"program.unit-{owner}-"))
                assert b"#include <wchar.h>" not in unit
            warm, repeated = build(Path(work), flags)
            assert "artifact-hit" in warm, warm
            assert repeated == seeded


@pytest.mark.skipif(os.name != "posix", reason="module publication requires private directories")
@pytest.mark.parametrize("owner", ["IRecycledRows", "Float"])
def test_installed_interfaces_match_a_native_client(immutable_btrcc: Path, tmp_path: Path, owner: str):
    """Check both native consumers and ordinary classes with full method bodies."""
    out, home, binary = _sdk(tmp_path, immutable_btrcc)
    entry = tmp_path / "Main.btrc"
    if owner == "IRecycledRows":
        NativeBindingPackage.require_reader()
        imports = "".join(f"import Library.{name};\n" for name in stdlib_seed.INTERFACE_ROOTS)
        entry.write_text(
            "import Library.UI.Native.IRecycledRows;\n"
            "int rows(IRecycledRows source) { return source.count(); }\n"
            "int main() { return 0; }\n"
        )
    else:
        imports = "import Library.Core.Math.Float;\n"
        entry.write_text(
            f"{imports}@nothrow int checked() {{ return 1; }}\n"
            "int main() { return (int)Float.fromHalf(15360) - checked(); }\n"
        )

    def build(name: str):
        work = tmp_path / name
        work.mkdir()
        env = {
            **os.environ,
            "BTRC_HOME": str(home),
            "BTRC_CACHE_DIR": str(work / "cache"),
            "BTRC_STATE_DIR": str(work / "state"),
            "BTRC_TIMING": "1",
        }
        env.pop("BTRC_MODULAR_ANALYSIS_ALWAYS", None)
        cmd = [binary, "--module-units", "--batch-runtime", "--jobs", "1"]
        cmd.extend(["--emit-units", work / "program", entry, "-o", work / "program.c"])
        process = subprocess.run(cmd, cwd=tmp_path, env=env, capture_output=True, text=True, timeout=90)
        assert process.returncode == 0, process.stderr
        return process.stderr, {p.name: p.read_bytes() for p in work.glob("*.[ch]")}

    _, clean = build("clean")
    prepared = tmp_path / "prepared"
    prepared.mkdir()
    source = out / "Imports.btrc"
    source.write_text(imports + "interface AppOnly { int value(); }\n")
    stdlib_seed.compile_seed(out, source, prepared, {}, (), interfaces_only=True)
    # Offer exactly one owner. A prelude hit could mask a missing export.
    seed = home / "prebuilt/modules-v1"
    seed.mkdir(parents=True)
    digest = None
    for record in prepared.glob("*/record.txt"):
        if not record.read_bytes().endswith(b"group-interface-v3"):
            continue
        data = base64.b64decode(record.with_name("unit.c").read_bytes(), validate=True)
        markers = {}
        declarations = InterfaceIndex(data).decode_all(markers)
        assert not markers
        names = {getattr(decl, "name", "") for decl in declarations}
        assert "AppOnly" not in names
        if owner in names:
            if owner == "Float":
                cls = next(decl for decl in declarations if getattr(decl, "name", "") == owner)
                method = next(member for member in cls.members if member.name == "fromHalf")
                assert method.body.statements
            digest = hashlib.sha256(data).hexdigest()
            shutil.copytree(record.parent, seed / record.parent.name)
    assert digest
    receipts = [
        record.parent.name
        for record in prepared.glob("*/record.txt")
        if record.read_bytes().endswith(b"stdlib-complete-interface-v1")
        and record.with_name("unit.c").read_text().startswith(digest)
    ]
    assert len(receipts) == 2  # threaded and batch
    for key in receipts:
        shutil.copytree(prepared / key, seed / key)
    seed.chmod(0o555)
    seed.parent.chmod(0o555)
    log, seeded = build("seeded")
    assert "prebuilt-stdlib-interfaces=1" in log and "prebuilt-stdlib=" not in log, log
    assert seeded == clean
    for name in ("clean", "seeded"):
        cache = tmp_path / name / "cache/modules-v1"
        (key,) = [key for key in receipts if (cache / key / "unit.c").is_file()]
        assert (cache / key / "unit.c").read_bytes() == (seed / key / "unit.c").read_bytes()
