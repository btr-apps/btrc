"""`--emit-units` splits a program into translation units that link and run like the single unit."""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from src.compiler.python.frontend.packages import PackageTarget
from src.runtime.link_plan.native_plan import NativePlanBuilder
from tests.harness.toolchains import TOOL_TIMEOUT, default_toolchain

ROOT = Path(__file__).resolve().parents[3]
PROGRAM = ROOT / "tests/corpus/collections/ForinInterfaceListLiteral.btrc"
GOLDEN = ROOT / "tests/corpus/collections/expected/ForinInterfaceListLiteral.stdout"
TOOLCHAIN = default_toolchain()


def test_split_definitions_are_rendered_once_with_their_final_linkage(monkeypatch):
    from src.compiler.python.backend.c_emitter import CEmitter
    from src.compiler.python.ir.nodes import CType, IRBlock, IRFunctionDef, IRLiteral, IRModule, IRReturn

    module = IRModule()
    module.function_defs = [
        IRFunctionDef(
            name=name,
            return_type=CType("int"),
            source_file=source,
            is_static=name != "published",
            c_export=name == "published",
            body=IRBlock([IRReturn(IRLiteral(text="7"))]),
        )
        for name, source in [("local", "First.btrc"), ("generated", ""), ("published", "Last.btrc")]
    ]
    emit = CEmitter._emit_function
    calls = []

    def observe(self, function):
        calls.append(function.name)
        emit(self, function)

    monkeypatch.setattr(CEmitter, "_emit_function", observe)
    first, last = CEmitter().emit_units(module, 1)
    assert calls == ["local", "generated", "published"]
    assert "\nint local(void) {" in first and "\nint generated(void) {" in first
    assert "__BTRC_EXPORT int published(void);" in first
    assert "__BTRC_EXPORT int published(void) {" in last
    assert first.endswith("}\n\n") and last.endswith("}\n\n")


@pytest.mark.parametrize("split", [False, True])
def test_parallel_c_ranges_preserve_program_order_and_digests(tmp_path, request, split):
    source = tmp_path / "Main.btrc"
    (tmp_path / "Values.btrc").write_text('@noThrow @export("double_input") int twice(int x) { return x + x; }\n')
    source.write_text(
        "import ./Values.btrc;\n"
        "struct Version { int number; };\n"
        '@export("C", name = "api_version") const struct Version api_version = {1};\n'
        '@noThrow @export("published") int result(int x) { return twice(x); }\n'
        "int main() { return result(3) - 6; }\n"
    )
    output = tmp_path / "result.c"
    plan = tmp_path / "plan.json"
    commands = [
        [sys.executable, "-m", "src.compiler.python.main"],
        [str(request.getfixturevalue("immutable_btrcc"))],
    ]
    expected = None
    for command in commands:
        for jobs in (1, 2):
            run = subprocess.run(
                [
                    *command,
                    "--no-cache",
                    "--no-stdlib",
                    "--strict-imports",
                    "--target",
                    "linux-x86_64",
                    "--jobs",
                    str(jobs),
                    "--emit-link-plan",
                    str(plan),
                    *(["--emit-units", str(output)] if split else []),
                    str(source),
                    "-o",
                    str(output),
                ],
                cwd=ROOT,
                env={**os.environ, "BTRC_HOME": str(ROOT / "src"), "BTRC_UNIT_LINES": "1", "BTRC_TIMING": "1"},
                capture_output=True,
                text=True,
                timeout=120,
            )
            assert run.returncode == 0, run.stderr
            if jobs == 1:
                assert "emit-function-workers=" not in run.stderr
            elif hasattr(os, "fork"):
                assert "emit-function-workers=2" in run.stderr
            payload = json.loads(plan.read_text())
            assert payload["exports"] == ["api_version", "double_input", "published"]
            units = [Path(path).read_bytes() for path in payload.get("emitted-units", [])]
            assert bool(units) == split
            assert payload.get("emitted-unit-digests", []) == [hashlib.sha256(unit).hexdigest() for unit in units]
            actual = [output.read_bytes(), *units]
            assert b"__BTRC_EXPORT const struct Version api_version = " in actual[0]
            for unit in units:
                assert b"extern const struct Version api_version;" in unit
                assert b"api_version = " not in unit
            if expected is None:
                expected = actual
            assert actual == expected


@pytest.mark.parametrize("split", [False, True])
def test_parallel_emission_reports_the_first_invalid_definition(monkeypatch, split):
    from src.compiler.python.application.pipeline import CompilationPipeline
    from src.compiler.python.backend.c_emitter import CEmitter
    from src.compiler.python.ir.lowering.types import CodegenError
    from src.compiler.python.ir.nodes import CType, IRBlock, IRFunctionDef, IRModule

    module = IRModule()
    module.function_defs = [
        IRFunctionDef(name=name, return_type=CType("void"), body=IRBlock([])) for name in ("first", "later")
    ]

    def fail(self, function):
        raise CodegenError(f"invalid {function.name}")

    monkeypatch.setattr(CEmitter, "_emit_function", fail)
    for jobs in (1, 2):
        emitter = CompilationPipeline._program_emitter(jobs, None)
        with pytest.raises(CodegenError, match="invalid first"):
            if split:
                emitter.emit_units(module, 1)
            else:
                emitter.emit(module)


@pytest.mark.parametrize("split", [False, True])
def test_debug_filename_encoding_is_shared_within_one_emission(monkeypatch, split):
    from collections import Counter

    from src.compiler.python.backend.c_emitter import CEmitter
    from src.compiler.python.ir.nodes import CType, IRBlock, IRFunctionDef, IRLineMarker, IRLiteral, IRModule, IRReturn

    encode = CEmitter._c_line_filename
    calls = []

    def counted(path):
        calls.append(path)
        return encode(path)

    monkeypatch.setattr(CEmitter, "_c_line_filename", staticmethod(counted))
    emitter = CEmitter()
    for generation in range(2):
        calls.clear()
        source = 'source-shared\\"??/line\n.btrc'
        generated = f'generated-{generation}".c'
        module = IRModule(debug=True, debug_cfile=generated)
        module.function_defs = [
            IRFunctionDef(
                name=f"function{index}",
                return_type=CType("int"),
                source_file=f"Module{index}.btrc",
                body=IRBlock(
                    [IRLineMarker(file=source, line=11), IRReturn(IRLiteral(text=str(index)))]
                    if index % 2 == 0
                    else [IRReturn(IRLiteral(text=str(index)))]
                ),
            )
            for index in range(6)
        ]
        units = emitter.emit_units(module, 1, generated) if split else [emitter.emit(module)]
        assert f'#line 11 "{encode(source)}"' in "\n".join(units)
        assert Counter(calls)[source] == 1
        assert calls and all(count == 1 for count in Counter(calls).values())
        assert f'generated-{1 - generation}\\".c' not in "\n".join(units)
        assert "@@BTRC_CLINE@@" not in "\n".join(units)
        for index, unit in enumerate(units):
            filename = generated if index == 0 else f"{generated}.unit-{index}.c"
            for number, line in enumerate(unit.splitlines(), 1):
                if line.startswith("#line ") and line.endswith(f'"{encode(filename)}"'):
                    assert line == f'#line {number + 1} "{encode(filename)}"'


def _presumed(text: str, own: str) -> tuple[list[tuple[str, object]], int]:
    """Each non-directive line's presumed (file, line), with the unit's own
    lines as (own, "C"); and how many directives restated the mapping the
    next line already had."""
    locations: list[tuple[str, object]] = []
    file, line, state, redundant = "", 0, None, 0
    for text_line in text.split("\n"):
        if text_line.startswith("#line "):
            number, _, name = text_line[len("#line ") :].partition(" ")
            file = name[1:-1] if name else file
            line = int(number)
            target = (file, "C") if file == own else (file, line)
            redundant += target == state
            state = target
            continue
        locations.append((file, "C") if file == own else (file, line))
        line += 1
        if state is not None and state[1] != "C":
            state = (state[0], state[1] + 1)
    return locations, redundant


def test_debug_line_directives_map_every_line_without_restating():
    """A directive that the next line's mapping already implies is left out,
    and one naming the file in effect gives only the line; every C line still
    maps where its line marker says."""
    from src.compiler.python.backend.c_emitter import CEmitter
    from src.compiler.python.ir.nodes import (
        CType,
        IRBlock,
        IRExprStmt,
        IRFunctionDef,
        IRLineMarker,
        IRLiteral,
        IRModule,
    )

    source, generated = "Program.btrc", "program.c"

    def statement(text: str) -> IRExprStmt:
        return IRExprStmt(IRLiteral(text=text))

    module = IRModule(debug=True, debug_cfile=generated)
    module.function_defs = [
        IRFunctionDef(
            name="stepped",
            return_type=CType("void"),
            body=IRBlock(
                [
                    IRLineMarker(file=source, line=5),
                    statement("first"),
                    statement("second"),
                    IRLineMarker(file=source, line=6),
                    statement("third"),
                    IRLineMarker(file=source, line=9),
                    statement("fourth"),
                ]
            ),
        ),
        IRFunctionDef(name="synthesized", return_type=CType("void"), body=IRBlock([statement("fifth")])),
        IRFunctionDef(
            name="resumed",
            return_type=CType("void"),
            body=IRBlock([IRLineMarker(file=source, line=10), statement("sixth")]),
        ),
    ]
    text = CEmitter().emit(module)
    locations, redundant = _presumed(text, generated)
    content = [line for line in text.split("\n") if not line.startswith("#line ")]
    where = {line.strip(): location for line, location in zip(content, locations, strict=True)}
    assert where["(void)(first);"] == (source, 5)
    assert where["(void)(second);"] == (source, 5)
    assert where["(void)(third);"] == (source, 6)
    assert where["(void)(fourth);"] == (source, 9)
    assert where["(void)(fifth);"] == (generated, "C")
    assert where["(void)(sixth);"] == (source, 10)
    assert redundant == 0
    directives = [line for line in text.split("\n") if line.startswith("#line ")]
    # Line 6 follows line 5's second statement, so it needs no directive, and
    # only a switch of file repeats a file name.
    assert '#line 6 "Program.btrc"' not in directives and "#line 6" not in directives
    assert sum(line.endswith('"Program.btrc"') for line in directives) == 2


def test_both_compilers_map_the_same_lines_without_restating(tmp_path, request):
    """Both compilers leave out restating directives and map the same btrc lines."""
    program = ROOT / "tests/corpus/memory/CycleAndThrow.btrc"
    environment = {**os.environ, "BTRC_HOME": str(ROOT / "src")}
    mapped = []
    for command in (
        [sys.executable, "-m", "src.compiler.python.main"],
        [str(request.getfixturevalue("immutable_btrcc"))],
    ):
        output = tmp_path / f"{len(mapped)}.c"
        completed = subprocess.run(
            [*command, "--no-cache", "--debug", str(program), "-o", str(output)],
            cwd=ROOT,
            env=environment,
            capture_output=True,
            text=True,
            timeout=600,
        )
        assert completed.returncode == 0, completed.stderr
        text = output.read_text()
        locations, redundant = _presumed(text, str(output))
        assert redundant == 0
        assert any(line.startswith("#line ") and '"' not in line for line in text.split("\n"))
        mapped.append({line for file, line in locations if file == str(program)})
    assert mapped[0] and mapped[0] == mapped[1]


@pytest.mark.skipif(os.name == "nt" or TOOLCHAIN is None, reason="POSIX filenames and a C toolchain")
@pytest.mark.parametrize("frontend", ["btrcpy", "btrcc"])
def test_debug_split_build_preserves_escaped_source_and_output_paths(tmp_path, request, monkeypatch, frontend):
    from src.compiler.python.backend.c_emitter import CEmitter

    # Nixpkgs' cc-wrapper encodes arguments into a @responseFile with bash
    # `printf %q`, which turns embedded newlines into `$'...\n...'` that clang
    # does not unescape. Bypass the wrapper response file so clang gets argv.
    monkeypatch.setenv("NIX_CC_USE_RESPONSE_FILE", "0")

    directory = tmp_path / 'quoted" backslash\\ question?? newline\n'
    directory.mkdir()
    source = directory / "Main.btrc"
    dependency = directory / "Other.btrc"
    dependency.write_text("int answer() { int value = 7; return value; }\n")
    source.write_text("import ./Other.btrc;\nint main() { return answer() - 7; }\n")
    output = directory / "program.c"
    plan = directory / "program.json"
    command = (
        [sys.executable, "-m", "src.compiler.python.main"]
        if frontend == "btrcpy"
        else [str(request.getfixturevalue("immutable_btrcc"))]
    )
    result = subprocess.run(
        [
            *command,
            "--no-cache",
            "--strict-imports",
            "--no-stdlib",
            "--target",
            PackageTarget.parse(None).label,
            "--debug",
            "--emit-units",
            str(output),
            "--emit-link-plan",
            str(plan),
            str(source),
            "-o",
            str(output),
        ],
        cwd=ROOT,
        env={**os.environ, "BTRC_HOME": str(ROOT / "src"), "BTRC_UNIT_LINES": "1"},
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    paths = [output, *(Path(path) for path in json.loads(plan.read_text())["emitted-units"])]
    text = "\n".join(path.read_text() for path in paths)
    for path in (source, dependency):
        assert f'"{CEmitter._c_line_filename(str(path))}"' in text
    executable = tmp_path / "program"
    NativePlanBuilder().build(plan_path=plan, generated_c=output, output=executable, optimization=0, debug_info=True)
    run = subprocess.run([str(executable)], capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stderr


@pytest.mark.parametrize("stdout", [False, True])
def test_split_generated_debug_locations_use_secondary_prefix(tmp_path, stdout):
    from src.compiler.python.backend.c_emitter import CEmitter
    from src.compiler.python.ir.nodes import CType, IRBlock, IRFunctionDef, IRLiteral, IRModule, IRReturn

    primary = "" if stdout else str(tmp_path / "primary.c")
    prefix = str(tmp_path / "parts" / "secondary")
    module = IRModule(debug=True, debug_cfile=primary)
    # Generated body lines have no btrc location; they must map to the actual
    # emitted C file rather than inheriting another unit's debug filename.
    module.function_defs = [
        IRFunctionDef(
            name=f"function{index}",
            return_type=CType("int"),
            source_file=f"Module{index}.btrc",
            body=IRBlock([IRReturn(IRLiteral(text=str(index)))]),
        )
        for index in range(3)
    ]
    units = CEmitter().emit_units(module, 1, prefix)
    assert len(units) == 3
    for index, unit in enumerate(units):
        expected = (primary or "<btrc-generated>") if index == 0 else f"{prefix}.unit-{index}.c"
        locations = [line for line in unit.splitlines() if line.startswith("#line ")]
        assert locations and all(line.endswith(f'"{expected}"') for line in locations)


def _compile(
    frontend: str,
    out: Path,
    plan: Path,
    request,
    *extra: str,
    units_prefix: str | None = None,
    program: Path = PROGRAM,
    target: str = "linux-x86_64",
) -> None:
    env = {**os.environ, "BTRC_HOME": str(ROOT / "src"), "BTRC_UNIT_LINES": "120"}
    if frontend == "btrcpy":
        command = [
            sys.executable,
            "-m",
            "src.compiler.python.main",
            "--no-cache",
            "--strict-imports",
            "--target",
            target,
            "--emit-link-plan",
            str(plan),
            "--emit-units",
            units_prefix if units_prefix is not None else str(out),
            *extra,
            str(program),
            "-o",
            str(out),
        ]
    else:
        command = [
            str(request.getfixturevalue("immutable_btrcc")),
            "--strict-imports",
            "--target",
            target,
            "--emit-link-plan",
            str(plan),
            "--emit-units",
            units_prefix if units_prefix is not None else str(out),
            *extra,
            "-o",
            str(out),
            str(program),
        ]
    completed = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True, timeout=600)
    assert completed.returncode == 0, completed.stderr


@pytest.mark.parametrize("frontend", ["btrcpy", "btrcc"])
@pytest.mark.parametrize("prefix_tail", ["parts", "..", ".", "", "../parts"])
def test_explicit_unit_paths_stay_stable_when_outputs_already_exist(tmp_path, request, frontend, prefix_tail):
    actual = tmp_path / "storage" / "actual"
    actual.mkdir(parents=True)
    alias = tmp_path / "alias"
    alias.symlink_to(actual, target_is_directory=True)
    prefix = f"{alias}/{prefix_tail}"
    out = tmp_path / "primary.c"
    plan = tmp_path / "plan.json"
    _compile(frontend, out, plan, request, "--debug", units_prefix=prefix)
    baseline = plan.read_bytes()
    payload = json.loads(baseline)
    paths = payload["emitted-units"]
    assert payload["schema"] == 5 and paths
    assert paths == [os.path.realpath(f"{prefix}.unit-{index}.c") for index in range(1, len(paths) + 1)]
    contents = {path: Path(path).read_bytes() for path in paths}
    generated_locations = 0
    for path in paths:
        for line in Path(path).read_text().splitlines():
            if line.startswith("#line ") and line.endswith('.c"'):
                assert os.path.samefile(line.split('"', 1)[1][:-1], path)
                generated_locations += 1
    assert generated_locations > 0
    _compile(frontend, out, plan, request, "--debug", units_prefix=prefix)
    assert plan.read_bytes() == baseline
    assert {path: Path(path).read_bytes() for path in paths} == contents


@pytest.mark.parametrize("frontend", ["btrcpy", "btrcc"])
def test_a_change_confined_to_a_secondary_unit_changes_the_primary_outputs(tmp_path, request, frontend):
    """Build rules that depend only on the primary C file or the link plan
    must relink when one secondary unit changes, and nothing is rewritten
    when nothing changed. The publication state directory is the CLI's
    default one, as for any compile."""
    program = tmp_path / "Program.btrc"
    program.write_text(PROGRAM.read_text())
    out = tmp_path / "program.c"
    plan = tmp_path / "program.json"
    _compile(frontend, out, plan, request, program=program)
    payload = json.loads(plan.read_text())
    units = [Path(path) for path in payload["emitted-units"]]
    assert payload["schema"] == 5
    assert payload["emitted-unit-digests"] == [hashlib.sha256(unit.read_bytes()).hexdigest() for unit in units]
    literal = "PASS: test_forin_interface_list_literal"
    holder = next(unit for unit in units if literal in unit.read_text())
    assert literal not in out.read_text()

    def snapshot():
        return {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in (out, plan, *units)}

    before = snapshot()
    _compile(frontend, out, plan, request, program=program)
    assert snapshot() == before, "an unchanged program rewrote an output"

    program.write_text(program.read_text().replace(literal, literal + " (edited)"))
    _compile(frontend, out, plan, request, program=program)
    after = snapshot()
    assert after[holder][0] != before[holder][0]
    # The plan's text records every unit's digest; the primary's text is
    # unchanged, so it keeps its native object, but it is published again.
    assert after[plan][0] != before[plan][0]
    assert after[out][0] == before[out][0]
    for primary in (out, plan):
        assert after[primary][1] != before[primary][1], f"{primary.name} was not republished with its secondary unit"
    for unit in units:
        if unit != holder:
            assert after[unit] == before[unit], "an unaffected unit was rewritten"
    assert json.loads(plan.read_text())["emitted-unit-digests"] == [
        hashlib.sha256(unit.read_bytes()).hexdigest() for unit in units
    ]


@pytest.fixture(params=[False, True], ids=["single-threaded", "threaded"])
def runtime_program(tmp_path, request):
    """An exported entry can run on a foreign thread, so only it needs TLS."""
    state = "__btrc_tls_record __btrc_tls;"
    if not request.param:
        return PROGRAM, state
    program = tmp_path / "Threaded.btrc"
    program.write_text(PROGRAM.read_text() + '\n@noThrow @export("read_pings") int readPings() { return pings; }\n')
    return program, f"_Thread_local {state}"


@pytest.mark.skipif(TOOLCHAIN is None, reason="needs a C toolchain")
@pytest.mark.parametrize("frontend", ["btrcpy", "btrcc"])
def test_split_units_link_and_run_like_one(tmp_path, request, frontend, runtime_program):
    program, state = runtime_program
    out = tmp_path / "program.c"
    plan = tmp_path / "program.json"
    _compile(frontend, out, plan, request, program=program, target=PackageTarget.parse(None).label)
    units = sorted(tmp_path.glob("program.c.unit-*.c"))
    assert len(units) >= 1, "a 120-line target must split this program"
    plan_text = plan.read_text()
    assert json.loads(plan_text)["emitted-units"] == [
        str(path) for path in sorted(units, key=lambda p: int(p.stem.rsplit("-", 1)[1]))
    ]
    assert json.loads(plan_text)["schema"] == 5
    primary = out.read_text()
    assert primary.splitlines().count(state) == 1
    assert f"static {state}" not in primary
    for unit in units:
        secondary = unit.read_text()
        assert secondary.splitlines().count(f"extern {state}") == 1
        assert state not in secondary.splitlines()
        assert f"static {state}" not in secondary
        assert "static void* __btrc_cleanup_take" not in secondary
    executable = tmp_path / "program"
    NativePlanBuilder().build(plan_path=plan, generated_c=out, output=executable, cc=TOOLCHAIN[0], cxx=TOOLCHAIN[1])
    result = subprocess.run([str(executable)], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    assert result.stdout == GOLDEN.read_text()


def test_single_unit_output_keeps_static_runtime_state(tmp_path, runtime_program):
    program, state = runtime_program
    out = tmp_path / "program.c"
    env = {**os.environ, "BTRC_HOME": str(ROOT / "src")}
    command = [
        sys.executable,
        "-m",
        "src.compiler.python.main",
        "--no-cache",
        "--strict-imports",
        "--target",
        "linux-x86_64",
        str(program),
        "-o",
        str(out),
    ]
    completed = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True, timeout=600)
    assert completed.returncode == 0, completed.stderr
    text = out.read_text()
    assert text.splitlines().count(f"static {state}") == 1
    assert f"extern {state}" not in text
    assert not list(tmp_path.glob("program.c.unit-*.c"))


@pytest.mark.skipif(sys.platform != "linux" or TOOLCHAIN is None, reason="needs a Linux C toolchain")
@pytest.mark.parametrize("frontend", ["btrcpy", "btrcc"])
def test_debug_split_units_map_lines_and_run(tmp_path, request, frontend):
    """--debug stamps #line back to the .btrc source in every unit, each unit
    names itself for synthesized code, and -g binaries still match the golden."""
    out = tmp_path / "program.c"
    plan = tmp_path / "program.json"
    _compile(frontend, out, plan, request, "--debug")
    units = sorted(tmp_path.glob("program.c.unit-*.c"))
    assert units
    program_lines = 0
    for path in [out, *units]:
        directives = [line for line in path.read_text().splitlines() if line.startswith("#line ")]
        program_lines += sum(line.endswith(f'"{PROGRAM}"') for line in directives)
        generated = {line.rsplit(" ", 1)[1] for line in directives if line.endswith('.c"')}
        assert generated <= {f'"{path}"'}, f"{path.name} resets #line to another unit: {generated}"
    assert program_lines > 0, "no unit maps a line back to the program"
    executable = tmp_path / "program"
    NativePlanBuilder().build(
        plan_path=plan,
        generated_c=out,
        output=executable,
        cc=TOOLCHAIN[0],
        cxx=TOOLCHAIN[1],
        optimization=0,
        debug_info=True,
    )
    result = subprocess.run([str(executable)], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    assert result.stdout == GOLDEN.read_text()
    with_debug = subprocess.run(
        ["readelf", "--debug-dump=line", str(executable)], capture_output=True, text=True, timeout=TOOL_TIMEOUT
    )
    if with_debug.returncode == 0:
        assert "ForinInterfaceListLiteral.btrc" in with_debug.stdout


@pytest.mark.skipif(TOOLCHAIN is None, reason="needs a C toolchain")
@pytest.mark.parametrize("debug", [False, True])
@pytest.mark.parametrize("separate_prefix", [False, True])
def test_cached_split_cli_restores_complete_executable_generation(tmp_path, debug, separate_prefix):
    """A fresh CLI process restores all units/plan and preserves source maps."""
    source = tmp_path / "Main.btrc"
    dependency = tmp_path / "Values.btrc"
    dependency.write_text("\n".join(f"int value{index}() {{ return {index}; }}" for index in range(40)))
    source.write_text(
        'import ./Values.btrc;\nint main() { printf("%d\\n", '
        + " + ".join(f"value{index}()" for index in range(40))
        + "); return 0; }\n"
    )
    out = tmp_path / "program.c"
    unit_directory = tmp_path / "units with spaces" if separate_prefix else tmp_path
    unit_directory.mkdir(exist_ok=True)
    prefix = unit_directory / "parts" if separate_prefix else out
    plan = tmp_path / "program.json"
    cache = tmp_path / "cache"
    environment = {**os.environ, "BTRC_CACHE_DIR": str(cache), "BTRC_UNIT_LINES": "120"}
    command = [
        sys.executable,
        "-m",
        "src.compiler.python.main",
        str(source),
        "--no-stdlib",
        "--emit-units",
        str(prefix),
        "--emit-link-plan",
        str(plan),
        "-o",
        str(out),
        *(["--debug"] if debug else []),
    ]

    def compile_program(*extra):
        result = subprocess.run(
            [*command, *extra], cwd=ROOT, env=environment, capture_output=True, text=True, timeout=60
        )
        assert result.returncode == 0, result.stderr
        return result

    assert "(cached)" not in compile_program().stdout
    units = sorted(unit_directory.glob(f"{prefix.name}.unit-*.c"))
    assert units
    baseline = {path: path.read_bytes() for path in [out, *units, plan]}
    for path in baseline:
        path.unlink()
    # Byte-identical input touches and missing output files must still reuse C.
    source.touch()
    assert "(cached)" in compile_program().stdout
    assert {path: path.read_bytes() for path in baseline} == baseline
    if debug:
        assert any(str(source) in path.read_text() for path in [out, *units])
        assert any("#line " in unit.read_text() for unit in units)
        for path in [out, *units]:
            resets = {
                line.split('"', 1)[1][:-1]
                for line in path.read_text().splitlines()
                if line.startswith("#line ") and line.endswith('.c"')
            }
            assert resets <= {str(path)}, (path, resets)
    executable = tmp_path / "program"
    report = NativePlanBuilder().build(
        plan_path=plan, generated_c=out, output=executable, cc=TOOLCHAIN[0], cxx=TOOLCHAIN[1], debug_info=debug
    )
    assert len(report.units) == 1 + len(units)
    executed = subprocess.run([str(executable)], capture_output=True, text=True, timeout=30)
    assert executed.returncode == 0, executed.stderr
    assert executed.stdout == "780\n"
    # A damaged secondary invalidates the whole generation, then recovers.
    generation = next(cache.glob("*.artifacts"))
    (generation / "unit-1.c").unlink()
    assert "(cached)" not in compile_program().stdout
    assert "(cached)" in compile_program().stdout
    assert {path: path.read_bytes() for path in baseline} == baseline
    assert "(cached)" not in compile_program("--no-cache").stdout
    # Profiling keeps the artifact cache, as btrcc's timing does, and marks the hit.
    profiled = compile_program("--profile")
    assert "(cached)" in profiled.stdout
    assert "artifact-hit" in profiled.stderr
    # Source edits must resolve again and change actual executable behavior.
    dependency.write_text(dependency.read_text().replace("return 39;", "return 49;"))
    assert "(cached)" not in compile_program().stdout
    NativePlanBuilder().build(plan_path=plan, generated_c=out, output=executable, cc=TOOLCHAIN[0], cxx=TOOLCHAIN[1])
    executed = subprocess.run([str(executable)], capture_output=True, text=True, timeout=30)
    assert executed.returncode == 0, executed.stderr
    assert executed.stdout == "790\n"


def test_compiled_generation_keys_emission_options_and_reresolves_imports(tmp_path, monkeypatch):
    from dataclasses import replace

    from src.compiler.python import Compiler, CompilerOptions
    from src.compiler.python.artifacts.cache import CompilerCache

    source = tmp_path / "Main.btrc"
    dependency = tmp_path / "Value.btrc"
    dependency.write_text("int answer() { return 7; }\n")
    program = "import ./Value.btrc;\nint unused() { return 12; }\nint main() { return answer(); }\n"
    source.write_text(program)
    monkeypatch.setenv("BTRC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("BTRC_UNIT_LINES", "120")
    compiler = Compiler(cache=CompilerCache())
    ordinary = CompilerOptions(include_stdlib=False, generated_c_path=str(tmp_path / "output.c"))
    debug = replace(ordinary, debug=True)
    split = replace(debug, units_prefix=str(tmp_path / "output.c"))
    variants = [
        ordinary,
        replace(ordinary, dce=False),
        debug,
        replace(debug, generated_c_path=str(tmp_path / "other.c")),
        split,
        replace(split, units_prefix=str(tmp_path / "other.c")),
    ]
    for options in variants:
        first = compiler.compile(program, str(source), options)
        assert first.successful and not first.cache_hit
        warm = compiler.compile(program, str(source), options)
        assert warm.successful and warm.cache_hit
        clean = compiler.compile(program, str(source), replace(options, use_cache=False))
        assert (warm.c_source, warm.c_units, warm.native_plan) == (clean.c_source, clean.c_units, clean.native_plan)
    monkeypatch.setenv("BTRC_UNIT_LINES", "200")
    assert not compiler.compile(program, str(source), split).cache_hit
    assert compiler.compile(program, str(source), split).cache_hit
    dependency.write_text("int answer() { return 8; }\n")
    changed = compiler.compile(program, str(source), ordinary)
    assert changed.successful and not changed.cache_hit
    dependency.unlink()
    missing = compiler.compile(program, str(source), ordinary)
    assert not missing.successful and not missing.cache_hit
