"""GPU IR validation and the canonical dump used by both compilers."""

from pathlib import Path

import pytest

from src.compiler.python import Compiler, CompilerOptions
from src.compiler.python.application.results import CompilerOutput
from src.compiler.python.ir.nodes import (
    IRGpuEntry,
    IRGpuField,
    IRGpuFunction,
    IRGpuInstruction,
    IRGpuModule,
    IRGpuOp,
    IRGpuResource,
    IRGpuScalar,
    IRGpuSlot,
    IRGpuStruct,
    IRGpuType,
    IRGpuTypeKind,
)
from src.compiler.python.ir.verifier import GpuModuleVerifier

CORPUS = Path(__file__).resolve().parents[2] / "corpus/gpu"
SOURCES = tuple(sorted(path.name for path in CORPUS.glob("*.btrc")))
I32 = IRGpuType(IRGpuTypeKind.SCALAR, IRGpuScalar.INT)
BOOL = IRGpuType(IRGpuTypeKind.SCALAR, IRGpuScalar.BOOL)


def dump_source(path):
    result = Compiler().compile(
        path.read_text(), str(path), CompilerOptions(output=CompilerOutput.GPU_IR, dce=False, use_cache=False)
    )
    assert result.successful, result.diagnostics
    return "\n".join(result.gpu_ir_dump_lines()) + "\n"


@pytest.mark.parametrize("filename", SOURCES)
def test_canonical_shader_dump(filename):
    text = dump_source(CORPUS / filename)
    assert text.startswith("gpu-module\n")
    assert "object at 0x" not in text


def instruction(op, result=0, type=None, args=(), **rest):
    return IRGpuInstruction(op, result, type, list(args), **rest)


def probe_module(body, **kwargs):
    function = IRGpuFunction(
        "probe", IRGpuType(), locals=[IRGpuSlot("local", I32)], instructions=body, value_count=4, label_count=3
    )
    return IRGpuModule(functions=[function], **kwargs)


def validate(body, **kwargs):
    GpuModuleVerifier(probe_module(body, **kwargs)).validate()


CONST = instruction(IRGpuOp.CONST, 1, I32, text="42")
CONDITION = instruction(IRGpuOp.CONST, 1, BOOL, text="true")
IF = instruction(IRGpuOp.IF, args=[1], index=1, labels=[1, 2, 3])
THEN = instruction(IRGpuOp.CONST, 2, I32, text="1")
END = instruction(IRGpuOp.END_IF)


INVALID_INSTRUCTIONS = [
    ([instruction(IRGpuOp.CONST, 1, text="0")], "untyped result"),
    ([CONST, CONST], "invalid value definition"),
    ([instruction(IRGpuOp.ADD, 1, I32, [2, 2])], "value outside its region"),
    (
        [CONDITION, IF, THEN, instruction(IRGpuOp.ELSE), instruction(IRGpuOp.NEG, 3, I32, [2]), END],
        "value outside its region",
    ),
    (
        [instruction(IRGpuOp.REF_LOCAL, 1, I32, index=0), instruction(IRGpuOp.NEG, 2, I32, [1])],
        "invalid reference use",
    ),
    ([END], "mismatched region end"),
    ([instruction(IRGpuOp.RETURN), CONST], "instruction after terminator"),
    ([instruction(IRGpuOp.CONTINUE)], "continue outside loop"),
    ([CONDITION, instruction(IRGpuOp.IF, args=[1], index=1, labels=[1, 1, 2])], "invalid block label"),
    ([instruction(IRGpuOp.CALL, index=0)], "call does not target an earlier function"),
    ([instruction(IRGpuOp.CONST, 1, I32, text="042")], "invalid constant"),
]


@pytest.mark.parametrize(("instructions", "reason"), INVALID_INSTRUCTIONS)
def test_invalid_instruction_sequence(instructions, reason):
    with pytest.raises(ValueError, match=reason):
        validate(instructions)


def test_closed_entry_and_complete_layout():
    with pytest.raises(ValueError, match="entry omits a reachable struct"):
        validate(
            [],
            entries=[
                IRGpuEntry(resources=[IRGpuResource(element=IRGpuType(IRGpuTypeKind.STRUCT, struct_name="Missing"))])
            ],
        )
    with pytest.raises(ValueError, match="invalid field layout"):
        validate([], structs=[IRGpuStruct("S", [IRGpuField("x", I32, 1, 4, 4)], 8, 4)])
    with pytest.raises(ValueError, match="entry omits a required feature"):
        validate(
            [],
            entries=[
                IRGpuEntry(resources=[IRGpuResource(element=IRGpuType(IRGpuTypeKind.SCALAR, IRGpuScalar.FLOAT16))])
            ],
        )


def test_precise_math_expands_float_division_and_sqrt_only_where_asked():
    """`math = precise` replaces each f32 `/` and `sqrt` with the correctly rounded sequence; fast keeps one op."""
    source = (
        "float halve(float x) { return x / 2.0f; }\n"
        "@gpu(compute, math = precise) void exact(ElementIndex e, ReadWriteBuffer<float> v) {"
        " v[e.index] = sqrt(v[e.index]) / halve(v[e.index]); }\n"
        "@gpu(compute, math = fast) void quick(ElementIndex e, ReadWriteBuffer<float> v) {"
        " v[e.index] = sqrt(v[e.index]) / 3.0f; }\n"
        "@gpu(compute) void plain(ElementIndex e, ReadWriteBuffer<int> v) { v[e.index] = v[e.index] / 3; }\n"
        "int main() { return 0; }\n"
    )
    result = Compiler().compile(
        source, "precise.btrc", CompilerOptions(output=CompilerOutput.GPU_IR, dce=False, use_cache=False)
    )
    assert result.successful, result.diagnostics
    named: dict[str, list[str]] = {}
    current: list[str] = []
    for line in result.gpu_ir_dump_lines():
        if line.startswith("function "):
            current = named.setdefault(line.split()[2].split("(")[0], [])
        elif not line.startswith("  "):
            current = []
        current.append(line)

    def count(function: str, needle: str) -> int:
        return sum(needle in line for line in named[function])

    # A precise quotient divides natively three times (the fallback, the
    # significands' estimate and the Newton step); a precise root takes two
    # native roots and one division.
    assert (count("exact", "= div f32 "), count("exact", '"sqrt"')) == (4, 2)
    assert count("halve", "= div f32 ") == 3
    assert (count("quick", "= div f32 "), count("quick", '"sqrt"')) == (1, 1)
    assert count("plain", "= div ") == 1


def test_precise_nan_stores_only_canonicalize_buffer_floats():
    source = (
        "struct Pair { Float2 xy; uint bits; float value; }\n"
        "@gpu(compute, math = precise) void exact(ElementIndex e, ReadWriteBuffer<Pair> v) {"
        " Pair p = v[e.index]; p.value = p.xy.x; v[e.index] = p; }\n"
        "@gpu(compute, math = fast) void quick(ElementIndex e, ReadWriteBuffer<Pair> v) {"
        " v[e.index] = v[e.index]; }\n"
        "int main() { return 0; }\n"
    )
    result = Compiler().compile(
        source, "stores.btrc", CompilerOptions(output=CompilerOutput.GPU_IR, dce=False, use_cache=False)
    )
    assert result.successful, result.diagnostics
    # One per f32 leaf in the precise store. No checks on integer fields,
    # local assignments, or the fast entry.
    dump = "\n".join(result.gpu_ir_dump_lines())
    assert dump.count(f"{0x7FC00000}u") == 3


@pytest.mark.parametrize("mode", ["precise", "fast"])
@pytest.mark.parametrize("builtin", ["exp", "log", "sin", "cos", "tanh"])
def test_precise_math_replaces_the_native_builtin(mode, builtin):
    source = (
        f"Float2 apply(Float2 x) {{ return {builtin}(x); }}\n"
        f"@gpu(compute, math = {mode}) void transform(ElementIndex e, ReadWriteBuffer<Float2> v) {{"
        " v[e.index] = apply(v[e.index]); }\n"
        "int main() { return 0; }\n"
    )
    result = Compiler().compile(
        source, "precise.btrc", CompilerOptions(output=CompilerOutput.GPU_IR, dce=False, use_cache=False)
    )
    assert result.successful, result.diagnostics
    dump = "\n".join(result.gpu_ir_dump_lines())
    assert dump.count(f'"{builtin}"') == (0 if mode == "precise" else 1)
    assert dump.count('"floor"') == (2 if mode == "precise" and builtin in ("exp", "tanh") else 0)
    assert dump.count(f"{0x3F200000}u") == (2 if mode == "precise" and builtin == "tanh" else 0)
    assert dump.count(f"{0x2AAAAB}u") == (2 if mode == "precise" and builtin == "log" else 0)
    assert dump.count(f"{0xA2F9836E}u") == (2 if mode == "precise" and builtin in ("sin", "cos") else 0)
