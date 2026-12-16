"""Both compilers agree on which quotients and remainders require a runtime check."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.harness.toolchains import HOST_C_COMPILERS
from tests.unit.btrc.diagnostic_harness import diagnostic_identity
from tests.unit.btrc.dual_frontend_harness import REPO

PROGRAM = """
@realtime float ratio(float a, float b) { return a / b; }

@realtime double halve(double a, int b) { return a / b; }

@realtime void scale(float* samples, int count, float divisor) {
    for (int index = 0; index < count; index++) {
        samples[index] /= divisor;
    }
}

@realtime bool literalQuotients() {
    float nan = 0.0f / 0.0f;
    float up = 1.0f / 0.0f;
    double down = -1.0 / 0.0;
    double signedZero = 1 / -0.0;
    double mixed = 1 / 0.0;
    double integerZero = -1.0 / 0;
    float suffixed = 1.0f / 0x0U;
    double negatedInteger = 1.0 / -0;
    float negatedFloat = 1.0f / -0.0f;
    float positive = 1.0f;
    double negative = -1.0;
    positive /= 0.0f;
    negative /= 0;
    if (!(integerZero < -1.0e300 && suffixed > 3.0e38f)) { return false; }
    if (!(negatedInteger > 1.0e300 && negatedFloat < -3.0e38f)) { return false; }
    return nan != nan && up > 3.0e38f && down < -1.0e300 && signedZero < -1.0e300
        && mixed > 1.0e300 && positive > 3.0e38f && negative < -1.0e300;
}

double mean(double total, int count) { return total / count; }

int main() {
    float zero = 0.0f;
    float block[2] = {1.0f, -1.0f};
    scale(block, 2, zero);
    float up = ratio(1.0f, zero);
    float undefined = ratio(zero, zero);
    if (!(up > 3.0e38f) || undefined == undefined || !(block[1] < -3.0e38f)) { return 1; }
    if (!(halve(1.0, 0) > 1.0e300)) { return 2; }
    if (!literalQuotients()) { return 4; }
    double none = mean(0.0, 0);
    return none == none ? 3 : 0;
}
"""

INTEGER_PROGRAM = """
@realtime int quotient(int value) { return value / 12; }
@realtime int remainder(int value) { return value % 12; }
@realtime int grouped(int value) { return (value / 7) % 0x7fff; }
@realtime int identity(int value) { return value / 1; }

struct Dimensions { int stride; };
@realtime long long page(long long position, struct Dimensions* sizes) {
    int width = sizes->stride;
    if (width <= 0) {
        if (width == 0) { return -1LL; }
        else { return -2LL; }
    }
    long long result = position / width;
    for (int pass = 0; pass < 2; pass++) { result += (position + pass) % width; }
    return result;
}

int main() {
    int value = -85;
    struct Dimensions sizes = {5};
    if (page(17LL, &sizes) != 8LL) { return 2; }
    sizes.stride = 0;
    if (page(17LL, &sizes) != -1LL) { return 3; }
    sizes.stride = -1;
    if (page(17LL, &sizes) != -2LL) { return 4; }
    return quotient(value) == -7 && remainder(value) == -1
        && grouped(value) == -12 && identity(value) == value ? 0 : 1;
}
"""

REFUSED = {
    **{
        f"unstable-{label}": (
            f"@realtime int share(int value, int size) {{ int width = size; {body} }}\n"
            "int main() { return share(4, 2); }\n",
            f"checked '{op}' operator",
        )
        for label, op, body in (
            ("zero-only", "/", "if (width == 0) { return 0; } return value / width;"),
            ("partial", "%", "if (width <= 0) { if (value > 0) { return 0; } } return value % width;"),
            ("write", "/", "if (width <= 0) { return 0; } width = size - 1; return value / width;"),
            ("else", "%", "if (width <= 0) { return 0; } else { width = 0; } return value % width;"),
            ("address", "/", "if (width <= 0) { return 0; } int* alias = &width; *alias = 0; return value / width;"),
            ("update", "%", "if (width <= 0) { return 0; } width--; return value % width;"),
            ("shadow", "/", "if (width <= 0) { return 0; } { int width = size - 1; return value / width; }"),
            (
                "loop",
                "%",
                "if (width <= 0) { return 0; } for (int i = 0; i < 2; i++) { value = value % width; width--; } return value;",
            ),
        )
    },
    **{
        f"literal-{op}-{divisor}": (
            f"@realtime int checked(int x) {{ return x {op} {divisor}; }}\n"
            "int main() { return checked(4); }\n",
            f"checked '{op}' operator",
        )
        for op in ("/", "%")
        for divisor in ("0", "-1", "32768", "(1 << 3)")
    },
    **{
        f"literal-update-{op}": (
            f"@realtime int checked(int x) {{ x {op}= 7; return x; }}\n"
            "int main() { return checked(4); }\n",
            f"checked '{op}' operator",
        )
        for op in ("/", "%")
    },
    "float-modulo-integer-literal": (
        "@realtime float wrap(float phase) { return phase % 7; }\n"
        "int main() { return wrap(1.5f) > 0.0f ? 0 : 1; }\n",
        "checked '%' operator",
    ),
    "integer-divide": (
        "@realtime int share(int total, int parts) { return total / parts; }\n"
        "int main() { return share(4, 2) == 2 ? 0 : 1; }\n",
        "checked '/' operator",
    ),
    "integer-divide-assign": (
        "@realtime int share(int total, int parts) { total /= parts; return total; }\n"
        "int main() { return share(4, 2) == 2 ? 0 : 1; }\n",
        "checked '/' operator",
    ),
    "integer-modulo": (
        "@realtime int wrap(int index, int size) { return index % size; }\n"
        "int main() { return wrap(5, 4) == 1 ? 0 : 1; }\n",
        "checked '%' operator",
    ),
    "integer-modulo-assign": (
        "@realtime int wrap(int index, int size) { index %= size; return index; }\n"
        "int main() { return wrap(5, 4) == 1 ? 0 : 1; }\n",
        "checked '%' operator",
    ),
    "float-modulo-assign": (
        "@realtime float wrap(float phase, int size) { phase %= size; return phase; }\n"
        "int main() { return wrap(1.5f, 1) > 0.0f ? 0 : 1; }\n",
        "checked '%' operator",
    ),
    "float-modulo": (
        "@realtime float wrap(float phase, float size) { return phase % size; }\n"
        "int main() { return wrap(1.5f, 1.0f) > 0.0f ? 0 : 1; }\n",
        "checked '%' operator",
    ),
}


def _compile_pair(
    semantic_btrcc: Path, tmp_path: Path, source: str
) -> tuple[subprocess.CompletedProcess[str], Path, subprocess.CompletedProcess[str]]:
    program = tmp_path / "program.btrc"
    reference_c = tmp_path / "reference.c"
    reference_plan = tmp_path / "reference.json"
    selfhost_plan = tmp_path / "selfhost.json"
    program.write_text(source)
    environment = {**os.environ, "BTRC_CACHE_DIR": str(tmp_path / "cache")}
    reference = subprocess.run(
        [
            sys.executable,
            "-m",
            "src.compiler.python.main",
            "--no-stdlib",
            "--no-cache",
            "--emit-link-plan",
            str(reference_plan),
            str(program),
            "-o",
            str(reference_c),
        ],
        cwd=REPO,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
        timeout=120,
    )
    selfhost = subprocess.run(
        [str(semantic_btrcc), "--no-stdlib", "--emit-link-plan", str(selfhost_plan), str(program)],
        cwd=REPO,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    if reference.returncode == selfhost.returncode == 0:
        assert reference_plan.read_bytes() == selfhost_plan.read_bytes()
    return reference, reference_c, selfhost


def test_float_division_is_plain_c_and_divides_by_zero_to_inf(semantic_btrcc: Path, tmp_path: Path) -> None:
    reference, reference_c, selfhost = _compile_pair(semantic_btrcc, tmp_path, PROGRAM)
    assert reference.returncode == 0, reference.stderr
    assert selfhost.returncode == 0, selfhost.stderr
    text = reference_c.read_text()
    assert selfhost.stdout == text
    assert "__btrc_div" not in text
    assert "return (a / b);" in text
    assert "return (total / count);" in text
    if not HOST_C_COMPILERS:
        pytest.skip("needs a C compiler")
    for compiler in HOST_C_COMPILERS:
        executable = tmp_path / f"division-{Path(compiler).name}"
        built = subprocess.run(
            [
                compiler,
                "-std=c11",
                "-pedantic-errors",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-O2",
                str(reference_c),
                "-o",
                str(executable),
                "-lm",
            ],
            cwd=REPO,
            check=False,
            capture_output=True,
            text=True,
            timeout=90,
        )
        assert built.returncode == 0, built.stderr
        ran = subprocess.run([str(executable)], check=False, capture_output=True, text=True, timeout=30)
        assert ran.returncode == 0, ran.stderr
        assert ran.stderr == ""


def test_positive_integer_divisors_emit_direct_arithmetic(semantic_btrcc: Path, tmp_path: Path) -> None:
    reference, path, selfhost = _compile_pair(semantic_btrcc, tmp_path, INTEGER_PROGRAM)
    assert reference.returncode == 0, reference.stderr
    assert selfhost.returncode == 0, selfhost.stderr
    text = path.read_text()
    assert selfhost.stdout == text
    assert "__btrc_div" not in text and "__btrc_mod" not in text
    assert "(value / 12)" in text and "(value % 12)" in text and "(value / 7)" in text


@pytest.mark.parametrize("name", sorted(REFUSED))
def test_checked_division_stays_refused_in_realtime_code(semantic_btrcc: Path, tmp_path: Path, name: str) -> None:
    source, operation = REFUSED[name]
    reference, _reference_c, selfhost = _compile_pair(semantic_btrcc, tmp_path, source)
    assert reference.returncode == 1
    assert selfhost.returncode == 1
    reference_identity = diagnostic_identity(reference.stderr)
    assert operation in reference.stderr
    assert diagnostic_identity(selfhost.stderr) == reference_identity
