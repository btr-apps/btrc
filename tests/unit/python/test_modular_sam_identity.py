"""Synthetic callback classes must have the same identity in scoped and whole-program analysis."""

import re
from pathlib import Path

import pytest

from tests.unit.python.test_modular_headers import _parse_modular, _run_compile


@pytest.mark.parametrize("frontend", ["python", "btrcc"])
def test_unrelated_callback_edits_leave_later_units_and_headers_unchanged(
    tmp_path: Path, request: pytest.FixtureRequest, frontend: str
) -> None:
    src = tmp_path / "src"
    src.mkdir()
    (src / "Main.btrc").write_text(
        'import "./Earlier.btrc";\n'
        'import "./Later.btrc";\n'
        "int main() { return Earlier.run() + Later.run() + extra(); }\n"
    )

    def build(label: str, cache: str, earlier_callback: bool, seed: int = 3):
        (src / "Callback.btrc").write_text(
            "interface Callback { int apply(int value); }\n"
            f"int invoke(Callback callback, int seed = {seed}) {{ return callback.apply(seed); }}\n"
        )
        # A captured object requires a cycle visitor. The callbacks in Later do
        # not, so reusing this adapter's name would fail the visitor check.
        earlier = "callEarlier((v) => v + p.base)" if earlier_callback else "3 + p.base"
        (src / "Earlier.btrc").write_text(
            "interface EarlierCallback { int apply(int value); }\n"
            "int callEarlier(EarlierCallback callback) { return callback.apply(3); }\n"
            "class Payload { public int base; }\n"
            "class Earlier {\n"
            "    class int run() {\n"
            "        Payload p = new Payload();\n"
            "        p.base = 1;\n"
            f"        return {earlier};\n"
            "    }\n"
            "}\n"
        )
        (src / "Later.btrc").write_text(
            'import "./Callback.btrc";\n'
            "class Later {\n"
            "    class int run() {\n"
            "        return invoke((v) => v + 1) + invoke((v) => v * 2);\n"
            "    }\n"
            "}\n"
            "int extra() { return invoke((v) => v - 1); }\n"
        )
        result, units, headers, primary = _run_compile(
            frontend, request, src, "Main.btrc", tmp_path / label, tmp_path / cache, ["--no-stdlib"]
        )
        assert result.returncode == 0, result.stderr
        return result.stderr, (units, headers, primary)

    _, original = build("plain", "start-plain", False)
    _, added = build("added", "start-plain", True)
    _, with_callback = build("clean", "start-with-callback", True)
    _, removed = build("removed", "start-with-callback", False)
    assert added == with_callback
    assert removed == original

    units, headers, _ = original
    later = next(name for name in units if name.startswith("program.unit-Later-"))
    header = next(name for name in headers if name.startswith("unit-Later-"))
    assert len(set(re.findall(r"void (BtrcSam_\w+)_destroy\(", units[later]))) == 3
    assert with_callback[0][later] == units[later]
    assert with_callback[1][header] == headers[header]

    # The default edit reanalyzes Later without Earlier's body.
    log, edited = build("edit", "start-plain", True, seed=5)
    scoped = _parse_modular(log)
    assert scoped is not None and scoped[1] >= 1, log
    _, clean_edit = build("clean-edit", "fresh", True, seed=5)
    assert edited[0][later] != units[later]
    assert edited == clean_edit
