"""Direct records: a cached object named without preprocessing, and every change that must still miss."""

from __future__ import annotations

import hashlib
import json
import os
import pickle
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from src.compiler.python.frontend.packages import NativeLinkPlan, PackageTarget
from src.runtime.link_plan.direct_records import DirectRecords, HeaderNames
from src.runtime.link_plan.native_plan import (
    NativePlanBuilder,
    NativePlanError,
    _EmittedInputs,
    _ObjectCache,
    _PreludeAccelerator,
)
from tests.harness.toolchains import HOST_CLANG, RUN_TIMEOUT, TOOL_TIMEOUT, host_c_compiler


@pytest.fixture(params=["preprocessed", "observed"])
def program(tmp_path, monkeypatch, request):
    """A one-unit program built through the real builder, its object cache and its tools.

    `build()` returns (program output, report); `commands` keeps every tool
    invocation of the last build, so a test can tell a preprocessing run
    (`-E`) and a compile (`-c`) apart from a direct hit, which runs neither.
    Its first object is named either by preprocessing the unit or by the
    files its compile reported (an observed compile); a record must answer
    the same way after either. A test's files are written just before it
    builds, so observed compiles here accept files changed up to the moment
    the compile starts."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CPATH", raising=False)
    if request.param == "preprocessed":
        monkeypatch.setenv("BTRC_NATIVE_OBSERVED_COMPILES", "0")
    else:
        # Only Clang can report skipped headers while compiling. The custom
        # runners below must use the same driver as the ordinary build helper.
        if HOST_CLANG is None:
            pytest.skip("observed compiles require Clang")
        monkeypatch.setenv("CC", shlex.quote(HOST_CLANG))
        monkeypatch.delenv("BTRC_NATIVE_OBSERVED_COMPILES", raising=False)
        monkeypatch.setattr(_ObjectCache, "OBSERVED_SLACK_NS", 0)
    plan = tmp_path / "program.link.json"
    plan.write_text(NativeLinkPlan(PackageTarget.parse(None)).canonical_json())
    source = tmp_path / "program.c"
    output = tmp_path / "program"
    commands: list[list[str]] = []

    def run(command, **kwargs):
        commands.append(command)
        return subprocess.run(command, **kwargs)

    def build(**options):
        commands.clear()
        report = NativePlanBuilder(runner=run).build(
            plan_path=plan, generated_c=source, output=output, object_cache=tmp_path / "objects", **options
        )
        result = subprocess.run([str(output)], capture_output=True, text=True, check=True, timeout=RUN_TIMEOUT)
        return result.stdout, report

    def preprocessed() -> int:
        return sum("-E" in command and "-v" not in command for command in commands)

    def compiled() -> int:
        return sum("-c" in command for command in commands)

    class Program:
        pass

    state = Program()
    state.observed = request.param == "observed"
    state.tmp, state.source, state.commands = tmp_path, source, commands
    state.build, state.preprocessed, state.compiled = build, preprocessed, compiled
    return state


def _warm(program, expected, **options):
    """Build twice; the second build must reuse the object without preprocessing."""
    first, report = program.build(**options)
    assert first == expected
    assert report.direct_records == 1, "a compiled unit leaves a direct record"
    # An observed compile names the object without preprocessing the unit;
    # a compiler that cannot report its files preprocesses it.
    [status] = {unit.preprocessing_status for unit in report.units}
    assert status == "ordinary" or (program.observed and status == "observed")
    assert program.preprocessed() == (0 if status == "observed" else 2)
    second, report = program.build(**options)
    assert second == expected
    assert report.direct_hits == 1
    assert program.preprocessed() == 0 and program.compiled() == 0
    assert {unit.preprocessing_status for unit in report.units} == {"direct-hit"}


def _include_dirs(*directories: Path) -> tuple[str, ...]:
    return tuple(f"-I{directory}" for directory in directories)


def test_generated_input_scan_agrees_across_worker_counts_and_detects_replacement(tmp_path, monkeypatch):
    sources = []
    for index in range(6):
        source = tmp_path / f"unit-{index}.c"
        source.write_bytes(
            f'/* generated */\r\n#include <stdio.h>\r\n#line 1 "Track{index}.btrc"\r\nint owner{index};\r\n'.encode()
        )
        sources.append(source)
    sources[-1].write_bytes(sources[-1].read_bytes() + b'#include "btrc_gpu_driver.h"\n')
    serial = _EmittedInputs.read(sources, 1, hot=True, cacheable=True)
    parallel = _EmittedInputs.read(sources, 3, hot=True, cacheable=True)
    assert serial == parallel and list(parallel.prologues) == sources
    assert parallel.sources[sources[1]] == {"Track1.btrc"}
    assert parallel.prologues[sources[2]] == ("#include <stdio.h>",)
    assert parallel.gpu_includes and not parallel.runtime

    cache = _ObjectCache(tmp_path / "objects", subprocess.run, target="host", inputs=parallel.digests)
    reads = []

    def read(path):
        reads.append(path)
        return _ObjectCache._file_digest(path)

    monkeypatch.setattr(cache, "_file_digest", read)
    previous = [cache._cached_file_digest(path) for path in sources]
    assert not reads
    changed = sources[2]
    old = changed.stat()
    replacement = tmp_path / "fresh.c"
    replacement.write_bytes(changed.read_bytes().replace(b"owner", b"other"))
    os.utime(replacement, ns=(old.st_atime_ns, old.st_mtime_ns))
    replacement.replace(changed)
    assert cache._cached_file_digest(changed) != previous[2]
    assert reads == [changed]


def test_compile_process_copies_file_identities_without_parent_job_state(tmp_path):
    source = tmp_path / "entry.c"
    source.write_text("int answer(void) { return 42; }\n")
    inputs = _EmittedInputs.read([source], 1, hot=False, cacheable=True)
    parent = _ObjectCache(tmp_path / "objects", subprocess.run, target="host", inputs=inputs.digests)
    parent._lookups[("cc", str(source))] = "lookup"
    parent._manifests["parent"] = {"inputs": []}
    worker = pickle.loads(pickle.dumps(parent))
    assert not worker._lookups and not worker._manifests and worker._direct is None
    assert not worker._emitted_digests
    assert worker._digest_cache == inputs.digests
    worker._manifests["unit"] = {"inputs": []}
    worker.clear_unit()
    assert not worker._manifests
    assert worker._digest_cache == inputs.digests
    assert "parent" in parent._manifests and parent._lookups


def test_unchanged_build_names_its_object_without_preprocessing(program):
    program.source.write_text('#include <stdio.h>\nint main(void) { puts("one"); }\n')
    _warm(program, "one\n")


def _seed_sdk(program, monkeypatch, **options):
    """Compile a seed with the real builder, then consume it as a read-only SDK."""
    sdk = program.tmp / "sdk"
    (sdk / "objects").mkdir(parents=True)
    (sdk / "btrc_stdlib.h").write_text('#include "unit-math.h"\n')
    (sdk / "unit-math.h").write_text('#include "pkg-value.h"\n')
    (sdk / "pkg-value.h").write_text("#define VALUE 1\n")
    plan = program.tmp / "program.link.json"
    plan.write_text(json.dumps({**json.loads(plan.read_text()), "stdlib-archive": str(sdk)}))
    with monkeypatch.context() as seed:
        seed.setenv("BTRC_POPULATE_STDLIB_OBJECTS", "1")
        output, report = program.build(**options)
        assert output == "1\n" and report.direct_records == 1
    return sdk


def test_prebuilt_nested_header_reuses_only_the_recorded_inputs(program, monkeypatch):
    program.source.write_text('#include <stdio.h>\n#include "btrc_stdlib.h"\nint main(void) { printf("%d\\n", VALUE); }\n')
    sdk = _seed_sdk(program, monkeypatch)
    objects = sdk / "objects" / "native-v2"

    def inventory():
        return {p.relative_to(objects): p.stat().st_mtime_ns for p in objects.rglob("*") if p.is_file()}

    before = inventory()
    assert before
    (sdk / "pkg-unused.h").write_text("#define UNUSED 2\n")
    output, report = program.build()
    assert output == "1\n" and report.direct_hits == 1
    assert program.compiled() == 0 and program.preprocessed() == 0
    header = sdk / "pkg-value.h"
    saved = header.stat()
    header.write_text("#define VALUE 3\n")
    os.utime(header, ns=(saved.st_atime_ns, saved.st_mtime_ns))
    output, report = program.build()
    assert output == "3\n" and report.direct_hits == 0 and program.compiled() == 1
    assert inventory() == before


def test_prebuilt_search_order_rejects_a_new_earlier_macro_include(program, monkeypatch):
    early, late = program.tmp / "early", program.tmp / "late"
    early.mkdir()
    late.mkdir()
    flags = _include_dirs(early, late)
    (late / "select.h").write_text("#define PI\\\nCK <chosen.h>\n#include PICK\n")
    (late / "chosen.h").write_text("#define CHOICE 1\n")
    program.source.write_text('#include <stdio.h>\n#include <select.h>\nint main(void) { printf("%d\\n", CHOICE); }\n')
    _seed_sdk(program, monkeypatch, compile_flags=flags)
    assert program.build(compile_flags=flags)[0] == "1\n" and program.compiled() == 0
    (early / "chosen.h").write_text("#define CHOICE 2\n")
    output, report = program.build(compile_flags=flags)
    assert output == "2\n" and report.direct_hits == 0 and program.compiled() == 1


def test_corrupt_prebuilt_object_is_left_alone_on_local_rebuild(program, monkeypatch):
    program.source.write_text('#include <stdio.h>\nint main(void) { puts("1"); }\n')
    sdk = _seed_sdk(program, monkeypatch)
    (obj,) = (sdk / "objects" / "native-v2").glob("*.o")
    obj.write_bytes(b"damaged")
    output, report = program.build()
    assert output == "1\n" and report.direct_hits == 0 and program.compiled() == 1
    assert obj.read_bytes() == b"damaged"


@pytest.mark.skipif(os.name != "posix", reason="shared SDK cache uses POSIX ownership")
def test_sdk_object_reused_across_app_processes_and_invalidated_by_real_inputs(tmp_path):
    sdk = tmp_path / "sdk"
    sdk.mkdir()
    source = sdk / "btrc_stdlib.c"
    header = sdk / "value.h"
    (sdk / "btrc_stdlib.h").write_text("int answer(void);\n")
    header.write_text("#define VALUE 11\n")
    body = '#include "value.h"\nint answer(void) { return VALUE; }\n'
    source.write_text(body)
    shared = tmp_path / "modules"
    plan = json.loads(NativeLinkPlan(PackageTarget.parse(None)).canonical_json())
    plan["stdlib-archive"] = str(sdk)

    def build(name, root=shared, optimization=1):
        app = tmp_path / name
        app.mkdir()
        (app / "program.link.json").write_text(json.dumps(plan))
        (app / "program.c").write_text('#include <btrc_stdlib.h>\nint main(void) { return answer(); }\n')
        env = {
            **os.environ,
            "PYTHONPATH": str(Path(__file__).resolve().parents[3]),
            "BTRC_MODULE_CACHE_DIR": str(root),
            "BTRC_NATIVE_DIRECT_RECORDS": "1",
            "BTRC_NATIVE_OBSERVED_COMPILES": "0",
        }
        env.pop("BTRC_POPULATE_STDLIB_OBJECTS", None)
        env.pop("CPATH", None)
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "src.runtime.link_plan.native_plan",
                "--plan",
                str(app / "program.link.json"),
                "--generated-c",
                str(app / "program.c"),
                "--output",
                str(app / "run"),
                "--object-cache",
                str(app / "objects"),
                "--report-json",
                str(app / "report.json"),
                "--jobs",
                "2",
                "--debug-info",
                "--optimization",
                str(optimization),
            ],
            cwd=app,
            env=env,
            capture_output=True,
            text=True,
            timeout=TOOL_TIMEOUT,
        )
        assert proc.returncode == 0, proc.stderr
        report = json.loads((app / "report.json").read_text())
        assert report["units"][0]["cache_status"] != "hit"
        row = next(unit for unit in report["units"] if unit["source"] == str(source))
        return row, subprocess.run([str(app / "run")], timeout=RUN_TIMEOUT).returncode

    cold, result = build("first")
    assert result == 11 and cold["publication_status"] == "stored"
    warm, result = build("second")
    assert result == 11 and warm["cache_key"] == cold["cache_key"]
    assert warm["cache_status"] == "hit" and warm["preprocessing_status"] == "direct-hit"
    other, result = build("other-flags", optimization=2)
    assert result == 11 and other["cache_key"] != cold["cache_key"] and other["cache_status"] != "hit"
    source.write_text(body.replace("return VALUE;", "return VALUE + 3;"))
    edited, result = build("body")
    assert result == 14 and edited["cache_status"] != "hit"
    source.write_text(body)
    restored, result = build("undo")
    assert result == 11 and restored["preprocessing_status"] == "direct-hit"
    saved = header.stat()
    header.write_text("#define VALUE 29\n")
    os.utime(header, ns=(saved.st_atime_ns, saved.st_mtime_ns))
    changed, result = build("changed-header")
    clean, expected = build("clean", tmp_path / "isolated")
    assert result == expected == 29 and changed["cache_status"] != "hit"
    assert changed["cache_key"] == clean["cache_key"] != cold["cache_key"]
    blob = shared / "native-objects-v1" / (changed["object_digest"] + ".o")
    blob.write_bytes(b"corrupt")
    recovered, result = build("recovered")
    assert result == expected and recovered["cache_status"] != "hit"


@pytest.mark.skipif(os.name != "posix", reason="shared SDK cache uses POSIX ownership")
def test_sdk_object_identity_keeps_target_sysroot_ordered_flags_and_driver(tmp_path, monkeypatch):
    monkeypatch.setenv("BTRC_MODULE_CACHE_DIR", str(tmp_path / "shared"))
    monkeypatch.setenv("BTRC_NATIVE_DIRECT_RECORDS", "1")
    monkeypatch.setattr(_ObjectCache, "_sdk_environment", staticmethod(lambda: True))
    source = tmp_path / "sdk.c"
    driver = tmp_path / "compiler"
    driver.write_bytes(b"first")
    output = tmp_path / "output.o"

    def version(command, **kwargs):
        return subprocess.CompletedProcess(command, 0, "same version")

    def lookup(target, *flags):
        local = _ObjectCache(tmp_path / "local", version, target=target)
        command = [str(driver), *flags, "-c", str(source), "-o", str(output)]
        local.share_sdk([(command, source, output)], {source})
        owner = local.for_command(command)
        return owner._direct_lookup(command) if owner is not local else None

    flags = ("-O1", "-I/first", "-I/second")
    key = lookup("host+sdk-a", *flags)
    assert key
    assert key != lookup("other+sdk-a", *flags)
    assert key != lookup("host+sdk-b", *flags)
    assert key != lookup("host+sdk-a", "-O1", "-I/second", "-I/first")
    assert lookup("host+sdk-a", "-Irelative") is None
    assert lookup("host+sdk-a", "@response") is None
    driver.write_bytes(b"second")
    assert key != lookup("host+sdk-a", *flags)


@pytest.mark.skipif(os.name != "posix", reason="shared SDK cache uses POSIX ownership")
def test_sdk_publication_is_atomic_for_competing_writers(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    # Force the first writer's metadata to arrive after the second writer's
    # complete entry. Both produced valid, different bytes for the same key.
    root = tmp_path / "objects"
    cache = _ObjectCache(root, subprocess.run, target="host", cwd=tmp_path)
    key = "a" * 64
    cache._manifests[key] = {"target": "host"}
    first, second = tmp_path / "one.o", tmp_path / "two.o"
    first.write_bytes(b"one")
    second.write_bytes(b"two")
    waiting, resume = Event(), Event()
    replace = os.replace

    def interleave(src, dst):
        if Path(dst).suffix == ".o" and Path(src).read_bytes() == b"one":
            replace(src, dst)
            waiting.set()
            assert resume.wait(TOOL_TIMEOUT)
        else:
            replace(src, dst)

    monkeypatch.setattr(os, "replace", interleave)
    with ThreadPoolExecutor(max_workers=1) as pool:
        one = pool.submit(cache.store, key, first)
        try:
            assert waiting.wait(TOOL_TIMEOUT)
            assert cache.store(key, second) == hashlib.sha256(b"two").hexdigest()
            assert cache.restore(key, tmp_path / "during.o") == "hit"
            assert (tmp_path / "during.o").read_bytes() == b"two"
        finally:
            resume.set()
        assert one.result() == hashlib.sha256(b"one").hexdigest()
    assert cache.restore(key, tmp_path / "after.o") == "hit"
    assert (tmp_path / "after.o").read_bytes() == b"one"


def test_sdk_prelude_reuse_validates_its_own_header_graph(program, monkeypatch):
    if HOST_CLANG is None:
        pytest.skip("shared SDK preludes require Clang")
    monkeypatch.setenv("CC", shlex.quote(HOST_CLANG))
    monkeypatch.setattr(_PreludeAccelerator, "MINIMUM_UNITS", 1)
    body = '#include <btrc_stdlib.h>\n#include <stdio.h>\nint main(void) { printf("%d\\n", VALUE); }\n'
    program.source.write_text(body)
    sdk = _seed_sdk(program, monkeypatch)
    # A new body requires an object but can use the seed's header.
    monkeypatch.setattr(_PreludeAccelerator, "MINIMUM_UNITS", 2)
    program.source.write_text(body.replace("VALUE", "VALUE + 5"))
    output, report = program.build()
    assert output == "6\n" and report.units[0].precompiled_prelude
    assert not any("c-header" in command and "-E" not in command for command in program.commands)
    monkeypatch.setattr(_PreludeAccelerator, "MINIMUM_UNITS", 1)
    # Change a dependency without altering the visible prologue or mtime.
    nested = sdk / "pkg-value.h"
    saved = nested.stat()
    nested.write_text("#define VALUE 4\n")
    os.utime(nested, ns=(saved.st_atime_ns, saved.st_mtime_ns))
    output, report = program.build()
    assert output == "9\n" and report.units[0].precompiled_prelude
    assert any("c-header" in command and "-E" not in command for command in program.commands)


def _modular_program(program, monkeypatch):
    """Two owners with different private headers share a package header."""
    if HOST_CLANG is None:
        pytest.skip("persistent package preludes require Clang")
    monkeypatch.setenv("CC", shlex.quote(HOST_CLANG))
    monkeypatch.setattr(_PreludeAccelerator, "MINIMUM_UNITS", 2)

    def guarded(name):
        guard = "BTRC_INCLUDE_" + hashlib.sha256(name.encode()).hexdigest()[:16].upper()
        return f'#ifndef {guard}\n#define {guard}\n#include "{name}"\n#endif\n'

    nested = program.tmp / "unit-common.h"
    nested.write_text("#define BASE 10\n")
    (program.tmp / "pkg-shared.h").write_text('#include "unit-common.h"\n')
    units = []
    for name in ("left", "right"):
        own = f"unit-{name}.h"
        (program.tmp / own).write_text(f"int {name}(void);\n")
        unit = program.tmp / f"program.unit-{name}.c"
        unit.write_text(guarded("pkg-shared.h") + guarded(own) + f"int {name}(void) {{ return BASE; }}\n")
        units.append(unit)
    program.source.write_text(
        '#include <stdio.h>\nint left(void);\nint right(void);\n'
        'int main(void) { printf("%d\\n", left() + right()); }\n'
    )
    plan = program.tmp / "program.link.json"
    plan.write_text(json.dumps({**json.loads(plan.read_text()), "emitted-units": [str(unit) for unit in units]}))
    output, report = program.build(jobs=2)
    assert output == "20\n" and report.prelude_status == "built-1"
    assert report.as_dict()["prelude_units"] == 2
    return units[0], nested


def test_leaf_reuses_package_header_below_build_threshold(program, monkeypatch):
    leaf, nested = _modular_program(program, monkeypatch)
    leaf.write_text(leaf.read_text().replace("return BASE;", "return BASE + 3;"))
    output, report = program.build(jobs=2)
    assert output == "23\n" and report.prelude_status == "reused-1"
    assert report.as_dict()["compiled_units"] == report.as_dict()["prelude_units"] == 1
    assert not any("c-header" in command for command in program.commands)

    saved = nested.stat()
    nested.write_text("#define BASE 20\n")
    os.utime(nested, ns=(saved.st_atime_ns, saved.st_mtime_ns))
    output, report = program.build(jobs=2)
    assert output == "43\n" and report.prelude_status == "built-1"
    assert report.as_dict()["compiled_units"] == 2

    # The ordinary unit receipt must survive eviction of its accelerator.
    for header in (program.tmp / "objects").glob("prelude-*.h"):
        header.unlink()
    output, report = program.build(jobs=2)
    assert output == "43\n" and report.direct_hits == 3


def test_cached_prelude_does_not_shadow_a_local_package_header(program, monkeypatch):
    leaf, _ = _modular_program(program, monkeypatch)
    (program.tmp / "objects/pkg-shared.h").write_text("#define BASE 99\n")
    leaf.write_text(leaf.read_text().replace("return BASE;", "return BASE + 1;"))
    output, report = program.build(jobs=2)
    assert output == "21\n" and report.as_dict()["prelude_units"] == 0
    # With fresh command flags both units need compilation. Their header
    # must still come from the generated sources, even on a new cache fill.
    output, report = program.build(jobs=2, compile_flags=("-DNEW_BUILD",))
    assert output == "21\n" and report.as_dict()["prelude_units"] == 2


def test_source_edit_misses(program):
    program.source.write_text('#include <stdio.h>\nint main(void) { puts("one"); }\n')
    _warm(program, "one\n")
    program.source.write_text('#include <stdio.h>\nint main(void) { puts("two"); }\n')
    output, report = program.build()
    assert output == "two\n" and report.direct_hits == 0 and program.compiled() == 1


def test_header_edit_with_preserved_size_and_mtime_misses(program):
    header = program.tmp / "value.h"
    header.write_text("#define VALUE 41\n")
    program.source.write_text('#include <stdio.h>\n#include "value.h"\nint main(void) { printf("%d\\n", VALUE); }\n')
    _warm(program, "41\n")
    before = header.stat()
    header.write_text("#define VALUE 42\n")
    os.utime(header, ns=(before.st_atime_ns, before.st_mtime_ns))
    output, report = program.build()
    assert output == "42\n" and report.direct_hits == 0 and program.compiled() == 1


def test_deleted_header_misses_and_fails(program):
    header = program.tmp / "value.h"
    header.write_text("#define VALUE 41\n")
    program.source.write_text('#include <stdio.h>\n#include "value.h"\nint main(void) { printf("%d\\n", VALUE); }\n')
    _warm(program, "41\n")
    header.unlink()
    with pytest.raises(NativePlanError, match=r"value\.h"):
        program.build()


@pytest.mark.parametrize("spelling", ["<choice.h>", '"choice.h"', "<nested/choice.h>"])
def test_new_header_earlier_on_the_search_path_misses(program, spelling):
    early, late = program.tmp / "early", program.tmp / "late"
    name = spelling[1:-1]
    (late / name).parent.mkdir(parents=True)
    early.mkdir()
    (late / name).write_text("#define VALUE 1\n")
    program.source.write_text(
        f'#include <stdio.h>\n#include {spelling}\nint main(void) {{ printf("%d\\n", VALUE); }}\n'
    )
    flags = _include_dirs(early, late)
    _warm(program, "1\n", compile_flags=flags)
    (early / name).parent.mkdir(parents=True, exist_ok=True)
    (early / name).write_text("#define VALUE 2\n")
    output, report = program.build(compile_flags=flags)
    assert output == "2\n", "a header created earlier on the search path must shadow the cached one"
    assert report.direct_hits == 0 and program.compiled() == 1


def test_new_header_beside_the_includer_misses(program):
    # A quoted include looks in the including file's directory first.
    headers = program.tmp / "headers"
    headers.mkdir()
    (headers / "choice.h").write_text("#define VALUE 1\n")
    program.source.write_text('#include <stdio.h>\n#include "choice.h"\nint main(void) { printf("%d\\n", VALUE); }\n')
    flags = _include_dirs(headers)
    _warm(program, "1\n", compile_flags=flags)
    (program.tmp / "choice.h").write_text("#define VALUE 2\n")
    output, report = program.build(compile_flags=flags)
    assert output == "2\n" and report.direct_hits == 0


def test_shadowing_through_a_system_header_include_misses(program):
    # The new header is named only inside another header, not in the unit.
    early, late = program.tmp / "early", program.tmp / "late"
    early.mkdir()
    late.mkdir()
    (late / "outer.h").write_text("#include <inner.h>\n")
    (late / "inner.h").write_text("#define VALUE 1\n")
    program.source.write_text('#include <stdio.h>\n#include <outer.h>\nint main(void) { printf("%d\\n", VALUE); }\n')
    flags = _include_dirs(early, late)
    _warm(program, "1\n", compile_flags=flags)
    (early / "inner.h").write_text("#define VALUE 2\n")
    output, report = program.build(compile_flags=flags)
    assert output == "2\n" and report.direct_hits == 0


def test_has_include_probe_that_starts_to_succeed_misses(program):
    headers = program.tmp / "headers"
    headers.mkdir()
    program.source.write_text(
        "#include <stdio.h>\n"
        "#if __has_include(<optional.h>)\n#define VALUE 2\n#else\n#define VALUE 1\n#endif\n"
        'int main(void) { printf("%d\\n", VALUE); }\n'
    )
    flags = _include_dirs(headers)
    _warm(program, "1\n", compile_flags=flags)
    (headers / "optional.h").write_text("/* now present */\n")
    output, report = program.build(compile_flags=flags)
    assert output == "2\n" and report.direct_hits == 0


def test_search_directory_created_after_the_build_misses(program):
    # Clang drops a search directory that does not exist; creating it later
    # adds places to look.
    early, late = program.tmp / "early", program.tmp / "late"
    late.mkdir()
    (late / "choice.h").write_text("#define VALUE 1\n")
    program.source.write_text('#include <stdio.h>\n#include <choice.h>\nint main(void) { printf("%d\\n", VALUE); }\n')
    flags = _include_dirs(early, late)
    _warm(program, "1\n", compile_flags=flags)
    early.mkdir()
    (early / "choice.h").write_text("#define VALUE 2\n")
    output, report = program.build(compile_flags=flags)
    assert output == "2\n" and report.direct_hits == 0


def test_cached_header_places_keep_spelling_and_search_context(tmp_path):
    records = DirectRecords(tmp_path, "host", lambda path: "")
    first, second, system = (str(tmp_path / name) for name in ("first", "second", "system"))

    def places(includer, kind, name, *angles):
        search = {"quote": [], "angle": [[directory, False] for directory in angles]}
        return records._mutable_places(includer, [(kind, name)], search, json.dumps(search))

    assert places(first, "angle", "Map.h", system) == {os.path.join(system, "Map.h")}
    assert places(first, "quote", "Map.h", system) == {os.path.join(d, "Map.h") for d in (first, system)}
    assert places(second, "quote", "Map.h", system) == {os.path.join(d, "Map.h") for d in (second, system)}
    assert places(second, "quote", "map.h", system) == {os.path.join(d, "map.h") for d in (second, system)}
    assert places(first, "angle", "Map.h", second, system) == {os.path.join(d, "Map.h") for d in (second, system)}


def test_computed_definitions_share_only_verified_immutable_inputs(tmp_path, monkeypatch):
    records = DirectRecords(tmp_path, "host", lambda path: "")
    fixed, mutable = tmp_path / "sdk.h", tmp_path / "local.h"
    text = b"#define PICK <one.h>\n"
    digest = hashlib.sha256(text).hexdigest()
    for header in (fixed, mutable):
        header.write_bytes(text)
    monkeypatch.setattr(records, "immutable", lambda path: path == str(fixed))
    reads = []
    read_bytes = Path.read_bytes

    def read(path):
        reads.append(path)
        return read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", read)
    for _ in range(2):
        assert records._definitions(str(fixed), digest, "PICK") == (("angle", "one.h"),)
        assert records._definitions(str(fixed), digest, "OTHER") == ()
    assert reads == [fixed, fixed]
    assert records._definitions(str(fixed), "0" * 64, "PICK") is None
    assert records._definitions(str(mutable), digest, "PICK") == (("angle", "one.h"),)
    mutable.write_bytes(b"#define PICK <two.h>\n")
    assert records._definitions(str(mutable), digest, "PICK") is None


@pytest.mark.parametrize("splice", [b"", b"\\\n", b"\\\r\n"], ids=["plain", "lf", "crlf"])
def test_computed_include_follows_its_macro(program, splice):
    early, late = program.tmp / "early", program.tmp / "late"
    early.mkdir()
    late.mkdir()
    (late / "config.h").write_text("#define VALUE 1\n")
    (late / "select.h").write_bytes(b"#define CONFIG_HEA" + splice + b"DER <config.h>\n")
    program.source.write_text(
        '#include <stdio.h>\n#include "select.h"\n#include CONFIG_HEADER\nint main(void) { printf("%d\\n", VALUE); }\n'
    )
    flags = _include_dirs(early, late)
    _warm(program, "1\n", compile_flags=flags)
    (early / "config.h").write_text("#define VALUE 2\n")
    output, report = program.build(compile_flags=flags)
    assert output == "2\n" and report.direct_hits == 0


@pytest.mark.parametrize(
    "flags",
    [("-DEXTRA=1",), ("-O1",), ("-Wno-unused-macros",)],
)
def test_changed_compile_flags_miss(program, flags):
    program.source.write_text('#include <stdio.h>\nint main(void) { puts("one"); }\n')
    _warm(program, "one\n")
    output, report = program.build(compile_flags=flags)
    assert output == "one\n" and report.direct_hits == 0 and program.compiled() == 1


def test_forced_include_reuses_the_first_build_and_tracks_header_changes(program):
    header = program.tmp / "forced.h"
    header.write_text('#define MESSAGE "one"\n')
    program.source.write_text("#include <stdio.h>\nint main(void) { puts(MESSAGE); }\n")
    flags = ("-include", str(header))
    output, first = program.build(compile_flags=flags)
    assert output == "one\n" and first.direct_records == 0
    output, second = program.build(compile_flags=flags)
    assert output == "one\n" and second.units[0].cache_status == "hit"
    header.write_text('#define MESSAGE "two"\n')
    output, third = program.build(compile_flags=flags)
    assert output == "two\n" and third.units[0].cache_status != "hit"


def test_changed_environment_misses(program, monkeypatch):
    headers = program.tmp / "headers"
    headers.mkdir()
    program.source.write_text('#include <stdio.h>\nint main(void) { puts("one"); }\n')
    _warm(program, "one\n")
    monkeypatch.setenv("CPATH", str(headers))
    output, report = program.build()
    assert output == "one\n" and report.direct_hits == 0


def test_changed_compiler_misses(program):
    if os.name == "nt":
        pytest.skip("this compiler-wrapper fixture uses a POSIX shell")
    compiler = [HOST_CLANG] if program.observed else host_c_compiler()
    if compiler is None:
        pytest.skip("a native C compiler is unavailable")
    wrapper = program.tmp / "compiler"
    script = f'#!/bin/sh\nexec {shlex.join(compiler)} "$@"\n'
    wrapper.write_text(script)
    wrapper.chmod(0o755)
    program.source.write_text('#include <stdio.h>\nint main(void) { puts("one"); }\n')
    _warm(program, "one\n", cc=str(wrapper))
    wrapper.write_text(script + "# a different compiler with the same --version\n")
    output, report = program.build(cc=str(wrapper))
    assert output == "one\n" and report.direct_hits == 0 and program.compiled() == 1


def test_clock_dependent_unit_gets_no_record(program):
    program.source.write_text('#include <stdio.h>\nint main(void) { puts(__DATE__ ? "one" : "two"); }\n')
    _, report = program.build()
    assert report.direct_records == 0
    if program.observed:
        # Only a record names an observed object: the unit moves to the
        # preprocessing path, which names its object without one.
        _, report = program.build()
        assert report.direct_hits == 0 and program.compiled() == 1 and program.preprocessed() == 2
    _, report = program.build()
    assert report.direct_hits == 0 and program.preprocessed() == 1 and program.compiled() == 0


def test_header_created_while_the_unit_compiles_leaves_no_record(program):
    # The preprocessor has already passed over `early/choice.h` when it
    # appears; a record written now would wrongly say it was always there.
    early, late = program.tmp / "early", program.tmp / "late"
    early.mkdir()
    late.mkdir()
    (late / "choice.h").write_text("#define VALUE 1\n")
    program.source.write_text('#include <stdio.h>\n#include <choice.h>\nint main(void) { printf("%d\\n", VALUE); }\n')
    flags = _include_dirs(early, late)
    plan = program.tmp / "program.link.json"
    output = program.tmp / "program"

    def run(command, **kwargs):
        completed = subprocess.run(command, **kwargs)
        if "-c" in command:
            (early / "choice.h").write_text("#define VALUE 2\n")
        return completed

    report = NativePlanBuilder(runner=run).build(
        plan_path=plan,
        generated_c=program.source,
        output=output,
        object_cache=program.tmp / "objects",
        compile_flags=flags,
    )
    assert report.direct_records == 0
    result, report = program.build(compile_flags=flags)
    assert result == "2\n" and report.direct_hits == 0


@pytest.mark.parametrize("damage", ["record", "object", "manifest"])
def test_damaged_cache_entry_misses(program, damage):
    program.source.write_text('#include <stdio.h>\nint main(void) { puts("one"); }\n')
    _warm(program, "one\n")
    objects = program.tmp / "objects"
    if damage == "record":
        targets = [path for path in (objects / "direct-v1").glob("*.json") if not path.name.startswith("set-")]
    else:
        targets = list(objects.glob("*.o" if damage == "object" else "*.json"))
    assert len(targets) == 1
    targets[0].write_bytes(b"interrupted or corrupt cache entry")
    output, report = program.build()
    assert output == "one\n"
    assert {unit.preprocessing_status for unit in report.units} != {"direct-hit"}
    assert report.direct_hits == 0
    # A damaged record only costs the preprocessing it saved; a damaged entry
    # compiles again. A damaged object is found when it is restored: its
    # record still names it, but its bytes no longer match.
    # An observed object has no other name than its record's.
    assert program.compiled() == (0 if damage == "record" and not program.observed else 1)
    # Either way the next build is a direct hit again.
    output, report = program.build()
    assert output == "one\n" and report.direct_hits == 1 and program.compiled() == 0


@pytest.mark.parametrize(
    ("text", "names"),
    [
        (
            b'#include <a.h>\n# include "b.h"\n#import <c/d.h>\n',
            [("angle", "a.h"), ("quote", "b.h"), ("angle", "c/d.h")],
        ),
        (b"#include_next <e.h>\n#if 0\n#include <dead.h>\n#endif\n", [("angle", "e.h"), ("angle", "dead.h")]),
        (b'#if __has_include(<f.h>) || __has_include_next("g.h")\n#endif\n', [("angle", "f.h"), ("quote", "g.h")]),
        (b"#ifndef __has_include\n#define __has_include(x) 0\n#endif\n#if defined(__has_include)\n#endif\n", []),
        (b"#/* a null directive */\n#in\\\nclude <h.h>\n", [("angle", "h.h")]),
        # Comments read as spaces before directives are: these are directives.
        (b"/* x */ #include <i.h>\n/* a\n b */ # /* c */ include <j.h> // k\n", [("angle", "i.h"), ("angle", "j.h")]),
        (b"#\ninclude <not-a-directive.h>\nint include;\n", []),
        # A comment that mentions a directive is not one (glibc's limits.h).
        (b"/* every\n   #include's guard protects itself\n */\n#include <k.h>\n", [("angle", "k.h")]),
        (b"#error don't\n#include <l.h>\n", [("angle", "l.h")]),
        # A comment that spans lines inside a directive continues it.
        (b"# /* spans\n lines */ include <n.h>\n", [("angle", "n.h")]),
        (b'const char *open = "/*";\n#include <m.h>\n', [("angle", "m.h")]),
    ],
)
def test_header_names_are_read_from_every_branch(text, names):
    found = HeaderNames.read(text)
    assert found is not None and list(found[0]) == names


@pytest.mark.parametrize(
    "text",
    [
        b"#include HEADER(x)\n",
        # A comment marker inside a literal does not hide what follows.
        b'const char *open = "/*";\n#include HEADER(x)\n',
        b'const char *raw = R"(/*)";\n#include HEADER(x)\n',
        b"%:include <a.h>\n",
        b"??=include <a.h>\n",
        b"#embed <data.bin>\n",
        b"#if __has_include(NAME)\n#endif\n",
        b'#pragma GCC dependency "other.c"\n',
        b"const char *built = __DATE__;\n",
        b"const char *built = __TIMESTAMP__;\n",
        b"@import Foundation;\n",
    ],
)
def test_header_names_refuse_what_they_cannot_name(text):
    assert HeaderNames.read(text) is None


def test_computed_include_names_its_macro():
    assert HeaderNames.read(b"#include CONFIG_HEADER // chosen elsewhere\n") == ((), ("CONFIG_HEADER",))
    assert HeaderNames.definitions(b"#define CONFIG_HEADER <config.h>\n", "CONFIG_HEADER") == [("angle", "config.h")]
    assert HeaderNames.definitions(b"#define CONFIG_HEADER PICK(1)\n", "CONFIG_HEADER") == [None]
    assert HeaderNames.definitions(b"#define CONFIG_HEADER(x) <x>\n", "CONFIG_HEADER") == [None]


@pytest.fixture
def private_directory(tmp_path):
    """A directory with no group- or world-writable ancestor, which the
    header reader needs before it keeps receipts (unlike /tmp)."""
    if sys.platform != "darwin":
        yield tmp_path
        return
    private = subprocess.run(
        ["/usr/bin/getconf", "DARWIN_USER_TEMP_DIR"], capture_output=True, text=True, check=False, timeout=TOOL_TIMEOUT
    ).stdout.strip()
    if not private:
        pytest.skip("the per-user temporary directory is unavailable")
    directory = Path(tempfile.mkdtemp(dir=private))
    try:
        yield directory
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def test_receipt_provider_records_and_invalidates(private_directory, monkeypatch):
    monkeypatch.chdir(private_directory)
    # Exercise the platform preprocessing path even when observed builds are available.
    monkeypatch.setenv("BTRC_NATIVE_OBSERVED_COMPILES", "0")
    monkeypatch.delenv("CPATH", raising=False)
    plan = private_directory / "program.link.json"
    plan.write_text(NativeLinkPlan(PackageTarget.parse(None)).canonical_json())
    early, late = private_directory / "early", private_directory / "late"
    early.mkdir()
    late.mkdir()
    (late / "choice.h").write_text("#define VALUE 41\n")
    source = private_directory / "program.c"
    source.write_text('#include <stdio.h>\n#include <choice.h>\nint main(void) { printf("%d\\n", VALUE); }\n')
    output = private_directory / "program"

    def build():
        report = NativePlanBuilder().build(
            plan_path=plan,
            generated_c=source,
            output=output,
            object_cache=private_directory / "objects",
            compile_flags=_include_dirs(early, late),
        )
        result = subprocess.run([str(output)], capture_output=True, text=True, check=True, timeout=RUN_TIMEOUT)
        return result.stdout, report

    first, report = build()
    if sys.platform != "darwin":
        assert report.preprocessing_provider == "dependency-scan: host has no receipt provider"
    elif report.preprocessing_provider != "reader-receipts":
        pytest.skip(f"receipts are unavailable here: {report.preprocessing_provider}")
    assert first == "41\n" and report.direct_records == 1
    second, report = build()
    assert second == "41\n" and report.direct_hits == 1
    assert [unit.preprocessing_status for unit in report.units] == ["direct-hit"]
    # An edit that keeps size and mtime.
    header = late / "choice.h"
    before = header.stat()
    header.write_text("#define VALUE 42\n")
    os.utime(header, ns=(before.st_atime_ns, before.st_mtime_ns))
    third, report = build()
    assert third == "42\n" and report.direct_hits == 0 and report.direct_records == 1
    # A header created earlier on the search path.
    (early / "choice.h").write_text("#define VALUE 43\n")
    fourth, report = build()
    assert fourth == "43\n" and report.direct_hits == 0


def test_search_list_probe_keeps_the_source_language(tmp_path):
    seen = []

    def run(command, **kwargs):
        seen.append(command)
        return subprocess.CompletedProcess(command, 1, "", "")

    records = DirectRecords(tmp_path, "host", lambda path: "")
    for name, flags in (("unit.cpp", []), ("unit.c", ["-xc"]), ("unit.inc", [])):
        source = tmp_path / name
        records._search(run, ["cc", *flags, "-c", str(source), "-o", "unit.o"], source)
    assert seen == [
        ["cc", "-x", "c++", os.devnull, "-E", "-v", "-o", os.devnull],
        ["cc", "-xc", os.devnull, "-E", "-v", "-o", os.devnull],
    ], "a source whose language the driver would guess from its name gets no record"


def _observed_program(program):
    assert program.observed
    header = program.tmp / "value.h"
    header.write_text("#define VALUE 41\n")
    program.source.write_text('#include <stdio.h>\n#include "value.h"\nint main(void) { printf("%d\\n", VALUE); }\n')
    return header


def _changing_during_compile(program, path: Path, text: str):
    """A runner that rewrites `path` while the unit's compile runs."""

    def run(command, **kwargs):
        program.commands.append(command)
        if "-c" in command:
            path.write_text(text)
        return subprocess.run(command, **kwargs)

    return run


@pytest.mark.parametrize("program", ["observed"], indirect=True)
def test_mutable_framework_search_reuses_the_first_compile(program, monkeypatch):
    header = _observed_program(program)
    frameworks = program.tmp / "Frameworks"
    frameworks.mkdir()
    parse = DirectRecords._parse_search

    def with_framework(text):
        return parse(text.replace("End of search list.", f" {frameworks} (framework directory)\nEnd of search list."))

    monkeypatch.setattr(DirectRecords, "_parse_search", staticmethod(with_framework))
    output, cold = program.build()
    assert output == "41\n" and program.compiled() == 1
    assert cold.units[0].preprocessing_status != "observed"
    output, warm = program.build()
    assert output == "41\n" and program.compiled() == 0 and warm.direct_hits == 0
    header.write_text("#define VALUE 42\n")
    assert program.build()[0] == "42\n" and program.compiled() == 1


@pytest.mark.parametrize("program", ["observed"], indirect=True)
def test_body_undo_restores_the_observed_object_and_rechecks_its_headers(program):
    header = _observed_program(program)
    original = program.source.read_text()
    output, first = program.build()
    assert output == "41\n" and first.units[0].preprocessing_status == "observed"
    program.source.write_text(original.replace(", VALUE);", ", VALUE + 1);"))
    output, edited = program.build()
    assert output == "42\n" and edited.units[0].preprocessing_status == "observed"
    assert program.preprocessed() == 0 and program.compiled() == 1

    program.source.write_text(original)
    output, restored = program.build()
    assert output == "41\n" and restored.direct_hits == 1
    assert restored.units[0].cache_key == first.units[0].cache_key
    assert program.compiled() == program.preprocessed() == 0

    saved = header.stat()
    header.write_text(header.read_text().replace("41", "52"))
    os.utime(header, ns=(saved.st_atime_ns, saved.st_mtime_ns))
    output, changed = program.build()
    assert output == "52\n" and changed.direct_hits == 0 and program.compiled() == 1


@pytest.mark.parametrize("program", ["observed"], indirect=True)
def test_observed_compile_names_its_object_by_the_files_it_read(program):
    _observed_program(program)
    output, report = program.build()
    assert output == "41\n" and program.preprocessed() == 0 and program.compiled() == 1
    [unit] = report.units
    assert (unit.preprocessing_status, unit.publication_status) == ("observed", "stored")
    stored = json.loads((program.tmp / "objects" / f"{unit.cache_key}.json").read_bytes())["inputs"]
    assert stored["observed"] == "compile" and "preprocessed" not in stored
    assert {Path(row["path"]).name for row in stored["dependencies"]} >= {"program.c", "value.h", "stdio.h"}
    # A preprocessing probe of the same unit cannot name the observed object.
    _, report = program.build()
    assert report.direct_hits == 1 and program.compiled() == 0


@pytest.mark.parametrize("changed", ["source", "header"])
@pytest.mark.parametrize("program", ["observed"], indirect=True)
def test_an_input_changed_during_an_observed_compile_sends_it_to_the_preprocessing_path(program, changed):
    header = _observed_program(program)
    path, text = (
        (program.source, '#include <stdio.h>\n#include "value.h"\nint main(void) { printf("%d\\n", VALUE + 1); }\n')
        if changed == "source"
        else (header, "#define VALUE 52\n")
    )
    plan = program.tmp / "program.link.json"
    report = NativePlanBuilder(runner=_changing_during_compile(program, path, text)).build(
        plan_path=plan, generated_c=program.source, output=program.tmp / "program", object_cache=program.tmp / "objects"
    )
    # The observed object is not stored; the unit is compiled again on the
    # preprocessing path, whose scans see the changed file.
    [unit] = report.units
    assert unit.preprocessing_status == "ordinary"
    assert sum("-c" in command for command in program.commands) == 2
    output, _ = program.build()
    assert output == ("42\n" if changed == "source" else "52\n")


@pytest.mark.parametrize("program", ["observed"], indirect=True)
def test_observed_compile_falls_back_when_the_compiler_cannot_report(program, monkeypatch):
    _observed_program(program)
    monkeypatch.setattr(_ObjectCache, "observable", lambda self, command: False)
    output, report = program.build()
    assert output == "41\n" and report.units[0].preprocessing_status == "ordinary" and program.preprocessed() == 2


@pytest.mark.parametrize("program", ["observed"], indirect=True)
def test_failed_observed_compile_reports_the_units_own_command(program):
    _observed_program(program)
    program.source.write_text("int main(void) { return missing; }\n")
    with pytest.raises(NativePlanError) as failure:
        program.build()
    assert "-MD" not in str(failure.value) and "missing" in str(failure.value)
