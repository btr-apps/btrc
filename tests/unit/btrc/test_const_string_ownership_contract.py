"""Const strings keep their qualifier through ownership lowering."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.harness.toolchains import HOST_C_COMPILERS
from tests.unit.btrc.allocation_tracking_harness import tracked_strict_matrix
from tests.unit.btrc.dual_frontend_harness import compile_snippet_pair
from tests.unit.btrc.production_readiness_harness import (
    compile_fixture_pair,
    run_strict_pair,
)

FIXTURE = Path(__file__).resolve().parents[2] / "corpus" / "basics" / "ConstQualifier.btrc"


def _validate_stdout(output: str) -> None:
    assert output == "PASS: test_const_qualifier\n"


@pytest.mark.skipif(not HOST_C_COMPILERS, reason="requires GCC or Clang")
def test_const_string_ownership_is_dual_frontend_strict_c11(
    semantic_btrcc: Path,
    tmp_path: Path,
) -> None:
    compiled = compile_fixture_pair(semantic_btrcc, tmp_path, FIXTURE)
    for _frontend, generated in compiled:
        source = generated.read_text()
        assert re.search(r"\bconst char\*(?: volatile)? greeting = ", source)
        assert "__btrc_string_retain(const char* value)" in source
        assert re.search(
            r"const char\* __btrc_scope_released_\d+ = greeting;",
            source,
        )
        assert not re.search(
            r"(?<!const )char\* __btrc_scope_released_\d+ = greeting;",
            source,
        )
    run_strict_pair(
        compiled,
        tmp_path,
        validate_stdout=_validate_stdout,
    )


@pytest.mark.skipif(not HOST_C_COMPILERS, reason="requires GCC or Clang")
def test_string_method_results_outlive_the_receiver_and_release_once(
    semantic_btrcc: Path,
    tmp_path: Path,
) -> None:
    source = """
        #include <assert.h>

        extern void arc_test_allocation_checkpoint();
        extern long arc_test_allocation_delta();

        void checkCopies(string text) {
            const string upper = text.trim().toUpper();
            string empty = upper.substring(1, 0);
            string copy = text.replace("", "!");
            string prefix = text.removePrefix("missing");
            string suffix = text.removeSuffix("missing");
            assert(upper == "HI" && empty.length == 0);
            assert(copy == text && prefix == text && suffix == text);
            assert((int)__btrc_string_live_count() == 5);
        }
        int main() {
            arc_test_allocation_checkpoint();
            checkCopies("hi");
            assert((int)__btrc_string_live_count() == 0);
            assert(arc_test_allocation_delta() == 0);
            return 0;
        }
    """
    for artifact in compile_snippet_pair(semantic_btrcc, tmp_path, source, "string_methods"):
        tracked_strict_matrix(artifact, tmp_path)
