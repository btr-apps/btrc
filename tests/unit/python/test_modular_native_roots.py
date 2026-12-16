"""A scoped emission must carry the same linker roots as a cold compile."""

import json
from pathlib import Path

import pytest

from src.compiler.python.application.modular import ModularGenerationRecord
from tests.unit.python.test_modular_headers import _parse_modular, _run_compile


def test_prior_generation_without_module_roots_is_a_miss() -> None:
    gen = ModularGenerationRecord(program_module_roots=["persistent"])
    text = gen.to_text()
    assert ModularGenerationRecord.from_text(text) == gen
    assert ModularGenerationRecord.from_text(text.replace("btrc-modgen-v13", "btrc-modgen-v7", 1)) is None


@pytest.mark.parametrize("frontend", ["python", "btrcc"])
def test_module_roots_survive_edits_and_reverts(frontend: str, request: pytest.FixtureRequest, tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    (src / "Main.btrc").write_text('import "./State.btrc";\nint main() { return stateValue(); }\n')
    cache = tmp_path / "cache"

    def build(name: str, value: int) -> None:
        (src / "State.btrc").write_text(
            f"int retainedValue = 17;\nstatic int internalValue = 3;\nint stateValue() {{ return internalValue + {value}; }}\n"
        )
        out = tmp_path / name
        plan = out / "program.link.json"
        result, *_ = _run_compile(
            frontend, request, src, "Main.btrc", out, cache, ["--no-stdlib", "--emit-link-plan", str(plan)]
        )
        assert result.returncode == 0, result.stderr
        if name != "cold":
            assert _parse_modular(result.stderr) is not None, result.stderr
        # Module splitting gives even the source-static value external C linkage.
        assert json.loads(plan.read_text())["module-roots"] == ["internalValue", "retainedValue"]

    build("cold", 2)
    build("edit", 3)
    build("revert", 2)
