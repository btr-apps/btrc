"""Managed-to-raw representations are ephemeral, read-only borrows."""

from pathlib import Path

import pytest

from tests.unit.btrc.production_readiness_harness import (
    compile_diagnostic_pair,
    run_strict_pair,
)
from tests.unit.btrc.runtime_ownership_harness import (
    require_sanitizers,
    sanitized_build_and_run,
)
from tests.unit.btrc.string_coercion_harness import compile_pair

FIXTURES = Path(__file__).with_name("fixtures")

INVALID_CASES = (
    pytest.param(
        "class Box<T> { public void store(T value) { T* raw = value; } } int main() { return 0; }",
        "cannot persist a managed value as a raw representation",
        id="active-generic-parameter",
    ),
    pytest.param(
        "class Box {} int main() { Box owner = new Box(); void* raw = (void*)owner; return raw == null; }",
        "cannot persist a managed value as a raw representation",
        id="direct-local",
    ),
    pytest.param(
        "bool matchesAt(string text) { char* raw = (char*)text; return raw[0] == 'x'; } "
        'int main() { return matchesAt("x") ? 0 : 1; }',
        "cannot persist a managed value as a raw representation",
        id="string-cast-local",
    ),
    pytest.param(
        'int main() { string owner = "first"; char* aliases[1]; '
        'aliases[0] = (char*)owner; owner = "second"; '
        "return aliases[0][0]; }",
        "cannot persist a managed value as a raw representation",
        id="array-rebind-before-use",
    ),
    pytest.param(
        '#include <string.h>\nint main() { string owner = "abc"; '
        'char* found = strstr(owner, "b"); return found == NULL; }',
        "cannot persist a managed value as a raw representation",
        id="hosted-return-alias",
    ),
    pytest.param(
        "class Box {} int main() { Box owner = new Box(); void* raw = *(void**)&owner; (void)raw; return 0; }",
        "cannot persist a managed value as a raw representation",
        id="pointer-dereference",
    ),
    pytest.param(
        "class Box {} int main() { Box owner = new Box(); void* raw = ((void**)&owner)[0]; (void)raw; return 0; }",
        "cannot persist a managed value as a raw representation",
        id="pointer-index",
    ),
    pytest.param(
        "struct View { void* slot; }; class Box {} int main() { "
        "Box owner = new Box(); void* raw = ((View*)&owner).slot; "
        "(void)raw; return 0; }",
        "cannot persist a managed value as a raw representation",
        id="cast-struct-field",
    ),
    pytest.param(
        "void* unwrap(void** value) { return *value; } class Box {} "
        "int main() { Box owner = new Box(); "
        "void* raw = unwrap((void**)&owner); (void)raw; return 0; }",
        "parameter is not proven borrow-only",
        id="source-dereference-return",
    ),
    pytest.param(
        "class Box {} int main() { Box owner = new Box(); "
        "void* raw = unwrap((void**)&owner); (void)raw; return 0; } "
        "void* unwrap(void** value) { return *value; }",
        "parameter is not proven borrow-only",
        id="source-dereference-return-declared-after-caller",
    ),
    pytest.param(
        "#include <string.h>\nvoid wipe(void* value) { memset(value, 0, 8); } "
        "class Box {} int main() { Box owner = new Box(); "
        "wipe((void*)owner); return 0; }",
        "parameter is not proven borrow-only",
        id="mutating-memset-wrapper",
    ),
    pytest.param(
        "#include <string.h>\nvoid overwrite(void* value) { char byte[1]; "
        "byte[0] = 0; memcpy(value, byte, 1); } class Box {} "
        "int main() { Box owner = new Box(); overwrite((void*)owner); return 0; }",
        "parameter is not proven borrow-only",
        id="mutating-memcpy-wrapper",
    ),
    pytest.param(
        "void mutate(void* value) { *(int*)value = 1; } class Box {} "
        "int main() { Box owner = new Box(); mutate((void*)owner); return 0; }",
        "parameter is not proven borrow-only",
        id="direct-dereference-write-wrapper",
    ),
    pytest.param(
        "void mutate(void* value) { ((int*)value)[0]++; } class Box {} "
        "int main() { Box owner = new Box(); mutate((void*)owner); return 0; }",
        "parameter is not proven borrow-only",
        id="indexed-update-wrapper",
    ),
    pytest.param(
        "struct View { void* slot; }; void mutate(void* value) { "
        "((View*)value).slot = null; } class Box {} int main() { "
        "Box owner = new Box(); mutate((void*)owner); return 0; }",
        "parameter is not proven borrow-only",
        id="field-write-wrapper",
    ),
    pytest.param(
        "void mutate(void* value) { int* alias = (int*)value; "
        "alias[0] += 1; } class Box {} int main() { Box owner = new Box(); "
        "mutate((void*)owner); return 0; }",
        "parameter is not proven borrow-only",
        id="derived-alias-write-wrapper",
    ),
    pytest.param(
        "void retain(void* value) { var check = () => value != null; } "
        "class Box {} "
        "int main() { Box owner = new Box(); retain((void*)owner); return 0; }",
        "parameter is not proven borrow-only",
        id="lambda-capture-wrapper",
    ),
    pytest.param(
        "class Holder { public void* value; public Holder(void* value) { "
        "self.value = value; } } void forward(void* value) { "
        "new Holder(value); } class Box {} int main() { Box owner = new Box(); "
        "forward((void*)owner); return 0; }",
        "parameter is not proven borrow-only",
        id="constructor-forward-wrapper",
    ),
    pytest.param(
        "#include <string.h>\nclass Writer { class void wipe(void* value) { "
        "memset(value, 0, 1); } } void forward(void* value) { Writer.wipe(value); } "
        "class Box {} int main() { Box owner = new Box(); "
        "forward((void*)owner); return 0; }",
        "parameter is not proven borrow-only",
        id="static-method-mutating-forward",
    ),
    pytest.param(
        "extern void retain(void* value); class Box {} int main() { "
        "Box owner = new Box(); retain((void*)owner); return 0; }",
        "parameter is not proven borrow-only",
        id="unknown-extern-forward",
    ),
    pytest.param(
        "void forward(void* value, __fn_ptr<void, void*> strlen) { "
        "strlen(value); } void retain(void* value) { (void)value; } "
        "class Box {} int main() { Box owner = new Box(); "
        "forward((void*)owner, retain); return 0; }",
        "parameter is not proven borrow-only",
        id="hosted-name-local-callable-forward",
    ),
    pytest.param(
        "void invoke(void* value) { ((__fn_ptr<void>)value)(); } "
        "class Box {} int main() { Box owner = new Box(); "
        "invoke((void*)owner); return 0; }",
        "Function pointers cannot be cast",
        id="borrow-used-as-callable",
    ),
    pytest.param(
        "void relay(void* value) { throw value; } class Box {} "
        "int main() { Box owner = new Box(); relay((void*)owner); return 0; }",
        "parameter is not proven borrow-only",
        id="borrow-thrown-from-wrapper",
    ),
    pytest.param(
        "void launch(void* value) { var worker = spawn(() => "
        "value != null ? 1 : 0); worker.join(); } class Box {} "
        "int main() { Box owner = new Box(); launch((void*)owner); return 0; }",
        "parameter is not proven borrow-only",
        id="borrow-captured-by-spawn",
    ),
    pytest.param(
        "#include <string.h>\nclass Base { public void inspect(void* value) { "
        "memset(value, 0, 1); } public void wrap(void* value) { "
        "self.inspect(value); } } class Child extends Base { public void inspect("
        "void* value) { (void)value; } } class Box {} int main() { "
        "Child child = new Child(); Box owner = new Box(); "
        "child.wrap((void*)owner); return 0; }",
        "parameter is not proven borrow-only",
        id="inherited-wrapper-uses-lexical-mutating-method",
    ),
    pytest.param(
        "#include <string.h>\nclass Box {} int main() { Box owner = new Box(); memset((void*)owner, 0, 8); return 0; }",
        "parameter is not proven borrow-only",
        id="direct-mutating-hosted-call",
    ),
    pytest.param(
        "#include <unistd.h>\nclass Box {} int main() { Box owner = new Box(); read(0, (void*)owner, 1); return 0; }",
        "parameter is not proven borrow-only",
        id="direct-hosted-output-buffer",
    ),
    pytest.param(
        '#include <string.h>\nint main() { string owner = "abc"; free(strstr(owner, "b")); return 0; }',
        "free() cannot consume managed value",
        id="consume-hosted-return-alias",
    ),
    pytest.param(
        'int main() { free("literal"); return 0; }',
        "cannot consume static string storage",
        id="consume-static-literal",
    ),
    pytest.param(
        'int main() { realloc((void*)"literal", 16); return 0; }',
        "cannot consume static string storage",
        id="resize-static-literal-cast",
    ),
    pytest.param(
        "class Holder { public int values[1]; } int main() { int* raw = (new Holder()).values; return raw[0]; }",
        "cannot persist a managed value as a raw representation",
        id="temporary-class-array-local",
    ),
    pytest.param(
        "class Holder { public int values[1]; } int main() { "
        "int* raw = null; raw = (new Holder()).values; return raw[0]; }",
        "cannot persist a managed value as a raw representation",
        id="temporary-class-array-assignment",
    ),
    pytest.param(
        "class Holder { public int values[1]; } "
        "int* get() { return (new Holder()).values; } "
        "int main() { return get()[0]; }",
        "cannot persist a managed value as a raw representation",
        id="temporary-class-array-return",
    ),
    pytest.param(
        "struct Holder { int values[1]; }; "
        "Holder make() { Holder value = {{1}}; return value; } "
        "int main() { int* raw = make().values; return raw[0]; }",
        "cannot persist a managed value as a raw representation",
        id="temporary-struct-array-local",
    ),
    pytest.param(
        "class Holder { public int values[1]; } int main() { "
        "int* raw = (int*)((new Holder()).values); return raw[0]; }",
        "cannot persist a managed value as a raw representation",
        id="temporary-class-array-cast",
    ),
    pytest.param(
        "class Holder { public int values[1]; } int main() { "
        "int* raw = true ? (new Holder()).values : (new Holder()).values; "
        "return raw[0]; }",
        "cannot persist a managed value as a raw representation",
        id="temporary-class-array-ternary",
    ),
    pytest.param(
        "class Holder { public int values[1]; public Holder(int value) { "
        "self.values[0] = value; } } int main() { "
        "Holder owner = new Holder(1); int* raw = owner.values; "
        "owner = new Holder(2); return raw[0]; }",
        "cannot persist a managed value as a raw representation",
        id="stable-class-array-rebound",
    ),
    pytest.param(
        "class Holder { public int value; public Holder(int value) { "
        "self.value = value; } } int main() { "
        "Holder owner = new Holder(1); int* raw = &(owner.value); "
        "owner = new Holder(2); return raw[0]; }",
        "cannot persist a managed value as a raw representation",
        id="stable-class-field-address-rebound",
    ),
    pytest.param(
        "class Holder { public int values[1]; public Holder(int value) { "
        "self.values[0] = value; } } int main() { "
        "Holder owner = new Holder(1); int* raw = owner.values + 0; "
        "owner = new Holder(2); return raw[0]; }",
        "cannot persist a managed value as a raw representation",
        id="stable-class-array-offset-rebound",
    ),
    pytest.param(
        "int* identity(int* value) { return value; } "
        "class Holder { public int values[1]; } int main() { "
        "Holder owner = new Holder(); int* raw = identity(owner.values); "
        "return raw[0]; }",
        "parameter is not proven borrow-only",
        id="managed-array-forwarded-through-returning-call",
    ),
)


@pytest.mark.parametrize(("source", "diagnostic"), INVALID_CASES)
def test_opaque_borrow_escapes_fail_in_both_frontends(
    semantic_btrcc: Path,
    tmp_path: Path,
    source: str,
    diagnostic: str,
) -> None:
    for result in compile_diagnostic_pair(semantic_btrcc, tmp_path, source):
        assert result.returncode != 0
        assert diagnostic in result.stderr


# A raw-borrow proof follows the parameter through source callees. A call
# cycle settles as a greatest fixed point: it holds unless some member lets
# the parameter escape, and then no member holds, whichever is asked first.
ESCAPING_CYCLE = (
    "void* retained;",
    "void cycleA(void* value, int depth) { if (depth > 0) { cycleB(value, depth - 1); } }",
    "void cycleB(void* value, int depth) { if (depth > 0) { cycleC(value, depth - 1); } }",
    "void cycleC(void* value, int depth) { if (depth == 0) { retained = value; } else { cycleA(value, depth - 1); } }",
)


def escaping_cycle_source(entry: str, reverse: bool) -> str:
    declarations = ESCAPING_CYCLE[:1] + (ESCAPING_CYCLE[:0:-1] if reverse else ESCAPING_CYCLE[1:])
    main = f"class Box {{}} int main() {{ Box owner = new Box(); {entry}((void*)owner, 2); return 0; }}"
    return " ".join(declarations) + " " + main


ESCAPE_THROUGH_SUBEXPRESSION_CASES = (
    pytest.param(
        "int stash(void* value) { retained = value; return 0; } "
        "int pick(void* value, bool chosen) { return chosen ? stash(value) : 0; }",
        "pick((void*)owner, true)",
        id="ternary-branch-call",
    ),
    pytest.param(
        "struct Pair { int x; }; "
        "Pair stash(void* value) { retained = value; Pair pair = {1}; return pair; } "
        "int project(void* value) { return stash(value).x; }",
        "project((void*)owner)",
        id="field-access-on-call",
    ),
    pytest.param(
        "int stash(void* value) { retained = value; return 0; } "
        "int store(void* value) { int result = 0; result = stash(value); return result; }",
        "store((void*)owner)",
        id="assignment-operand-call",
    ),
)


@pytest.mark.parametrize("reverse", (False, True), ids=("declared-forward", "declared-reversed"))
@pytest.mark.parametrize("entry", ("cycleA", "cycleB", "cycleC"))
def test_call_cycle_with_one_escaping_member_rejects_every_member(
    semantic_btrcc: Path,
    tmp_path: Path,
    entry: str,
    reverse: bool,
) -> None:
    source = escaping_cycle_source(entry, reverse)
    for result in compile_diagnostic_pair(semantic_btrcc, tmp_path, source):
        assert result.returncode != 0
        assert f"Argument to '{entry}()' cannot forward a managed value" in result.stderr
        assert "parameter is not proven borrow-only" in result.stderr


@pytest.mark.parametrize(("declarations", "call"), ESCAPE_THROUGH_SUBEXPRESSION_CASES)
def test_escaping_call_inside_a_subexpression_rejects_in_both_frontends(
    semantic_btrcc: Path,
    tmp_path: Path,
    declarations: str,
    call: str,
) -> None:
    source = f"void* retained; {declarations} class Box {{}} int main() {{ Box owner = new Box(); {call}; return 0; }}"
    for result in compile_diagnostic_pair(semantic_btrcc, tmp_path, source):
        assert result.returncode != 0
        assert "parameter is not proven borrow-only" in result.stderr


READ_ONLY_CYCLE_DECLARATIONS = (
    "int countDown(void* value, int depth) { "
    "return depth == 0 ? (int)(*(unsigned char*)value) : countDown(value, depth - 1); }",
    "int evenPeek(void* value, int depth) { if (depth == 0) { return (int)(*(unsigned char*)value); } "
    "return oddPeek(value, depth - 1); }",
    "int oddPeek(void* value, int depth) { if (depth == 0) { return (int)(*(unsigned char*)value); } "
    "return evenPeek(value, depth - 1); }",
    "int seven() { return 7; }",
    "int addLocal(void* value, __fn_ptr<int> make) { return make() + (int)(*(unsigned char*)value); }",
    "int guarded(void* value) { int result = 0; try { result = (int)(*(unsigned char*)value); } "
    "catch (string error) { result = -1; } return result; }",
)

READ_ONLY_CYCLE_MAIN = """
int main() {
    string text = "abc";
    if (oddPeek((void*)text, 2) != 'a' || evenPeek((void*)text, 3) != 'a') { return 1; }
    if (countDown((void*)text, 3) != 'a') { return 2; }
    if (addLocal((void*)text, seven) != 'a' + 7) { return 3; }
    if (guarded((void*)text) != 'a') { return 4; }
    return 0;
}
"""


@pytest.mark.parametrize("reverse", (False, True), ids=("declared-forward", "declared-reversed"))
def test_read_only_recursion_and_mutual_recursion_remain_borrows(
    semantic_btrcc: Path,
    tmp_path: Path,
    reverse: bool,
) -> None:
    declarations = READ_ONLY_CYCLE_DECLARATIONS[::-1] if reverse else READ_ONLY_CYCLE_DECLARATIONS
    compiled = compile_pair(
        semantic_btrcc,
        tmp_path,
        "\n".join(declarations) + READ_ONLY_CYCLE_MAIN,
        "opaque-read-only-cycle",
        include_stdlib=False,
    )
    run_strict_pair(compiled, tmp_path)


READ_ONLY_SOURCE = (FIXTURES / "OpaqueBorrowReadOnlyRuntime.btrc").read_text()

COMPARISON_CAST_SOURCE = r"""
int main() {
    string owner = "x";
    int matches = (int)(owner == "x");
    return matches == 1 ? 0 : 1;
}
"""


def test_read_only_wrappers_scalar_reads_and_static_aliases_remain_valid(
    semantic_btrcc: Path,
    tmp_path: Path,
) -> None:
    compiled = compile_pair(
        semantic_btrcc,
        tmp_path,
        READ_ONLY_SOURCE,
        "opaque-read-only-boundary",
        include_stdlib=False,
    )
    run_strict_pair(compiled, tmp_path)


def test_comparison_result_cast_severs_managed_borrow_provenance(
    semantic_btrcc: Path,
    tmp_path: Path,
) -> None:
    compiled = compile_pair(
        semantic_btrcc,
        tmp_path,
        COMPARISON_CAST_SOURCE,
        "opaque-comparison-cast",
        include_stdlib=False,
    )
    run_strict_pair(compiled, tmp_path)


OWNED_COPY_SOURCE = (FIXTURES / "OpaqueBorrowOwnedCopyRuntime.btrc").read_text()

STDLIB_HOSTED_SHADOW_SOURCE = r"""
import Library.Core.Bytes;

void* retained_memcpy_source;

void* memcpy(void* destination, const void* source, size_t count) {
    (void)count;
    retained_memcpy_source = (void*)source;
    return destination;
}

int main() {
    Bytes bytes = Bytes();
    string owner = "abc";
    bytes.appendRaw((char*)owner, 3);
    return bytes.length == 3 && bytes.get(1) == 98 ? 0 : 1;
}
"""


def test_stdlib_borrow_proof_uses_stdlib_hosted_call_provenance(
    semantic_btrcc: Path,
    tmp_path: Path,
) -> None:
    compiled = compile_pair(
        semantic_btrcc,
        tmp_path,
        STDLIB_HOSTED_SHADOW_SOURCE,
        "opaque-stdlib-hosted-shadow",
        include_stdlib=True,
    )
    run_strict_pair(compiled, tmp_path)


def test_owned_raw_copy_survives_managed_rebind_under_sanitizers(
    semantic_btrcc: Path,
    tmp_path: Path,
) -> None:
    compiled = compile_pair(
        semantic_btrcc,
        tmp_path,
        OWNED_COPY_SOURCE,
        "opaque-owned-copy-rebind",
        include_stdlib=False,
    )
    run_strict_pair(compiled, tmp_path)
    toolchain = require_sanitizers(tmp_path)
    for frontend, generated in compiled:
        sanitized_build_and_run(
            generated,
            tmp_path / f"{frontend}-opaque-owned-copy-san",
            toolchain,
        )
