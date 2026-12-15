"""A consumer can change another module's destructor without changing its public API."""

from pathlib import Path

import pytest

from tests.unit.python.test_generic_instance_store import _run_cli
from tests.unit.python.test_modular_headers import _compiler_cmd, _parse_modular, _run_compile


@pytest.mark.parametrize("frontend", ["python", "btrcc"])
def test_weak_target_addition_and_removal_match_clean_units(
    tmp_path: Path, request: pytest.FixtureRequest, frontend: str
) -> None:
    command = _compiler_cmd(frontend, request)
    src = tmp_path / "src"
    src.mkdir()
    (src / "Target.btrc").write_text("class Target { public Target() {} }\n")
    (src / "Derived.btrc").write_text(
        "class Base { public Base() {} }\nclass Derived extends Base { public Derived() {} }\n"
    )
    (src / "Observer.btrc").write_text(
        "interface Listener { int id(); }\n"
        "interface ChildListener extends Listener { int value(); }\n"
        "class Observer implements ChildListener {\n"
        "    public Observer() {}\n"
        "    public int id() { return 1; }\n"
        "    public int value() { return 2; }\n"
        "}\n"
    )
    # A generic neighbor makes the concrete destructor part of a cached base fragment.
    (src / "Mixed.btrc").write_text(
        "class Mixed { public Mixed() {} }\n"
        "class Box<T> { public T value; public Box(T value) { self.value = value; } }\n"
    )
    main = src / "Main.btrc"
    preamble = (
        'import "./Target.btrc";\n'
        'import "./Derived.btrc";\n'
        'import "./Observer.btrc";\n'
        'import "./Mixed.btrc";\n'
        "int main() {\n"
        "    Target target = Target();\n"
        "    Derived derived = Derived();\n"
        "    Observer observer = Observer();\n"
        "    Mixed mixed = Mixed();\n"
        "    Box<int> box = Box(0);\n"
    )
    refs = (
        "    weak Target? w = target;\n"
        "    weak Base? b = derived;\n"
        "    weak Listener? listener = observer;\n"
        "    weak Mixed? m = mixed;\n"
        "    if (w == null || b == null || listener == null || m == null) { return 1; }\n"
    )

    def compile_units(label: str, cache: str, weak: bool) -> dict[str, bytes]:
        main.write_text(preamble + (refs if weak else "") + "    return box.value;\n}\n")
        units, _ = _run_cli(command, main, tmp_path / label, tmp_path / cache, jobs=1, extra_args=("--no-stdlib",))
        return units

    # Separate cache seeds ensure removing the references cannot hit the first whole build.
    plain = compile_units("plain", "from-plain", False)
    added = compile_units("added", "from-plain", True)
    weak = compile_units("weak", "from-weak", True)
    removed = compile_units("removed", "from-weak", False)
    for owner in ("Target", "Derived", "Observer", "Mixed"):
        name = next(name for name in weak if name.startswith(f"program.unit-{owner}-") and name.endswith(".c"))
        assert b"__btrc_weak_detach(" in weak[name]
        assert b"__btrc_weak_detach(" not in plain[name]
    assert added == weak
    assert removed == plain


@pytest.mark.parametrize("frontend", ["python", "btrcc"])
def test_owner_body_edit_keeps_external_weak_target_during_scoped_analysis(
    tmp_path: Path, request: pytest.FixtureRequest, frontend: str
) -> None:
    src = tmp_path / "src"
    src.mkdir()
    (src / "Main.btrc").write_text(
        'import "./Target.btrc";\n'
        "int main() {\n"
        "    Target target = Target();\n"
        "    weak Target? w = target;\n"
        "    return w == null ? 1 : target.value();\n"
        "}\n"
    )

    def build(value: int, output: str, cache: str):
        (src / "Target.btrc").write_text(
            f"class Target {{\n    public Target() {{}}\n    public int value() {{ return {value}; }}\n}}\n"
        )
        result, units, headers, primary = _run_compile(
            frontend, request, src, "Main.btrc", tmp_path / output, tmp_path / cache, ["--no-stdlib"]
        )
        assert result.returncode == 0, result.stderr
        return result.stderr, (units, headers, primary)

    build(1, "initial", "cache")
    timings, edited = build(2, "edited", "cache")
    assert _parse_modular(timings) is not None, timings
    _, clean = build(2, "clean", "fresh")
    assert edited == clean
