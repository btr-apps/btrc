"""Ownership of a generic capture depends on the selected concrete receiver."""

from __future__ import annotations

import os
import sys
from string import ascii_uppercase

from src.compiler.python.analyzer.analyzer import SemanticAnalyzer
from src.compiler.python.lexer.lexer import Lexer
from src.compiler.python.parser.parser import Parser
from tests.unit.python.test_generic_instance_store import _run_cli
from tests.unit.python.test_module_unit_scheduler import _refused


def _sources(*, invalid: bool) -> tuple[str, str]:
    # Each class specialization can be split across several ranges. Keep
    # the two failing spawns apart and give each its own capture name.
    names = [f"read{letter}" for letter in ascii_uppercase]
    methods = "".join(
        f"    public T {name}() {{ T item = self.value; var read = () => item; return read(); }}\n"
        for name in names
    )
    worker = (
        "class Worker<T> {\n"
        "    public T value;\n"
        "    public Worker(T value) { self.value = value; }\n"
        "    public T begin() { T first = self.value; var t = spawn(() => first); return t.join(); }\n"
        + methods
        + "    public T end() { T last = self.value; var t = spawn(() => last); return t.join(); }\n"
        "    public U echo<U>(U item) { var read = () => item; return read(); }\n"
        "}\n"
    )
    second = 'Worker<(string, int)> b = new Worker<(string, int)>(("hi", 1));' if invalid else (
        "Worker<double> b = new Worker<double>(2.0);"
    )
    entry = (
        "int main() {\n"
        "    Worker<int> a = new Worker<int>(1);\n"
        f"    {second}\n"
        + "".join(f"    (void)a.{name}(); (void)b.{name}();\n" for name in names)
        + "    (void)a.begin(); (void)b.begin(); (void)b.end();\n"
        "    return a.echo(0);\n"
        "}\n"
    )
    return worker, entry


def test_specialized_captures_preserve_c_and_diagnostics(immutable_btrcc, tmp_path):
    root = tmp_path.resolve()
    main = root / "Main.btrc"
    worker = root / "Worker.btrc"
    expected = None
    for compiler, command in (
        ("python", [sys.executable, "-m", "src.compiler.python.main"]),
        ("btrcc", [str(immutable_btrcc)]),
    ):
        for invalid in (False, True):
            template, entry = _sources(invalid=invalid)
            worker.write_text(template)
            main.write_text('import "./Worker.btrc";\n' + entry)
            if invalid:
                serial = _refused(command, main, root / f"{compiler}-serial", root / f"{compiler}-one", 1)
                assert "spawn cannot capture shallow aggregate 'first'" in serial
                for jobs in (2, 4):
                    work = root / f"{compiler}-error-{jobs}"
                    assert _refused(command, main, work, work / "cache", jobs) == serial
                continue
            for jobs in (1, 2):
                work = root / f"{compiler}-valid-{jobs}"
                output, timing = _run_cli(
                    command, main, work, work / "cache", jobs=jobs, extra_args=("--no-stdlib",), timing=True
                )
                if jobs == 1:
                    assert "generic-captures-workers=" not in timing
                elif hasattr(os, "fork"):
                    assert f"generic-captures-workers={jobs}" in timing
                if expected is None:
                    expected = output
                assert output == expected


def test_incomplete_wave_replays_in_specialization_order():
    class Unavailable:
        jobs = 2
        attempted = False

        def run(self, checks, session, *, phase="semantic-check", results=None):
            if phase == "generic-captures":
                self.attempted = True
                assert results is None
                # A successful prefix must not hide a later failed check.
                checks[0]()
            return False

    def analyze(runner):
        source = "".join(_sources(invalid=True))
        program = Parser(Lexer(source, "<capture>").tokenize()).parse()
        return SemanticAnalyzer().analyze(program, verification_runner=runner).errors

    serial = analyze(None)
    assert serial and "spawn cannot capture shallow aggregate 'first'" in str(serial[0])
    runner = Unavailable()
    assert analyze(runner) == serial
    assert runner.attempted
