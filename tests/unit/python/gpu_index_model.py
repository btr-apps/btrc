"""Check ML kernel outputs against an independent CPU model.

``reduceSum``, ``embeddingForward``, ``ropeApply`` and ``broadcastBinary``
(src/stdlib/ML/Kernels.btrc) derive buffer indices with signed ``/`` and
``%`` of values the kernel runner fills at random, negative ones included.
The model recomputes each kernel on the CPU from the same inputs the runner
writes (tests/native/gpu/vulkan/KernelRunner.c: ``mix`` and ``fill_scalar``),
with the rules of docs/design/gpu-native.md section 2.9: division truncates
toward zero, ``x / 0`` and ``x % 0`` are 0, ``INT_MIN / -1`` is ``INT_MIN``, a
read outside a buffer is zero and a write outside is dropped.

    python3 -m tests.unit.python.gpu_index_model [--trace-precise] <RunnerKernels.h> <output.txt>...

Each output file is a runner's stdout on one backend. A result element two
invocations write is left out of the check: which write lands is not defined.
RMSNorm, LayerNorm and Adam compare all output bits, including signed zeros
and the canonical quiet NaN required at a precise buffer store.

SiLU, GELU, softmax and cross-entropy must meet the float ML tolerance
against the host model. Activations and probabilities must also match the
rounded exponential replay bit for bit. The loss uses the independent
host logarithm. --trace-precise prints details without changing any gate.
"""

from __future__ import annotations

import math
import re
import struct
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from tests.harness.gpu import KernelRunner

MASK = 0xFFFFFFFF
INT_MIN = -(1 << 31)


def mix(seed: int, slot: int, index: int) -> int:
    value = (seed * 2654435761 & MASK) ^ ((slot + 1) * 40503 & MASK) ^ ((index + 7) * 2246822519 & MASK)
    value ^= value >> 15
    value = value * 2246822519 & MASK
    return value ^ (value >> 13)


def scalar(kind: str, hash: int) -> float | int:
    if kind == "RUNNER_F32":
        return ((hash % 2049) - 1024) / 256.0
    if kind == "RUNNER_I32":
        return (hash % 33) - 16
    if kind == "RUNNER_U32":
        return hash % 17
    raise ValueError(f"the model reads no {kind} leaf")


def f32(value: float) -> float:
    if math.isnan(value) or math.isinf(value):
        return value
    try:
        return struct.unpack("<f", struct.pack("<f", value))[0]
    except OverflowError:
        return math.copysign(math.inf, value)


def wrap(value: int) -> int:
    value &= MASK
    return value - (1 << 32) if value >= 1 << 31 else value


def divide(a: int, b: int) -> int:
    if b == 0:
        return 0
    if a == INT_MIN and b == -1:
        return INT_MIN
    quotient = abs(a) // abs(b)
    return wrap(quotient if (a < 0) == (b < 0) else -quotient)


def remainder(a: int, b: int) -> int:
    if b == 0 or b == -1:
        return 0
    rest = abs(a) % abs(b)
    return rest if a >= 0 else -rest


@dataclass
class Launch:
    """One kernel's inputs as the runner made them."""

    count: int
    uniforms: list[float | int]
    buffers: dict[int, list[float | int]]
    outputs: set[int]


class Results:
    """The expected result buffer: None where nothing or several invocations wrote."""

    def __init__(self, initial: list[float | int]) -> None:
        self.values: list[float | int | None] = list(initial)
        self.writers = [0] * len(initial)

    def store(self, index: int, value: float | int) -> None:
        if 0 <= index < len(self.values):
            self.writers[index] += 1
            self.values[index] = value if self.writers[index] == 1 else None

    def load(self, index: int) -> float | int:
        value = self.values[index] if 0 <= index < len(self.values) else 0
        return 0 if value is None else value


def read(buffer: list[float | int], index: int) -> float | int:
    return buffer[index] if 0 <= index < len(buffer) else 0


def reduce_sum(launch: Launch) -> dict[int, Results]:
    _, axis_length, inner, input_offset, result_offset, scale = launch.uniforms
    source = launch.buffers[1]
    result = Results(launch.buffers[2])
    for index in range(launch.count):
        outer_index = divide(index, inner)
        inner_index = remainder(index, inner)
        base = wrap(input_offset + wrap(wrap(outer_index * axis_length) * inner) + inner_index)
        total = 0.0
        compensation = 0.0
        for position in range(max(axis_length, 0)):
            corrected = f32(read(source, wrap(base + wrap(position * inner))) - compensation)
            following = f32(total + corrected)
            compensation = f32(f32(following - total) - corrected)
            total = following
        result.store(wrap(result_offset + index), f32(total * scale))
    return {2: result}


def embedding_forward(launch: Launch) -> dict[int, Results]:
    _, width, vocabulary = launch.uniforms
    table = launch.buffers[1]
    tokens = launch.buffers[2]
    result = Results(launch.buffers[3])
    for index in range(launch.count):
        token = read(tokens, divide(index, width))
        column = remainder(index, width)
        value = 0.0
        if 0 <= token < vocabulary:
            value = read(table, wrap(wrap(token * width) + column))
        result.store(index, value)
    return {3: result}


def rope_apply(launch: Launch) -> dict[int, Results]:
    width, positions, position_offset, base, direction = launch.uniforms
    values = launch.buffers[1]
    result = Results(values)
    half = divide(width, 2)
    for pair in range(launch.count):
        row = divide(pair, half)
        i = remainder(pair, half)
        exponent = f32(-f32(f32(float(2 * i)) / f32(float(width))) if width != 0 else math.nan)
        logarithm = math.log(base) if base > 0 else (-math.inf if base == 0 else math.nan)
        frequency = f32(math.exp(exponent * logarithm)) if not math.isnan(exponent * logarithm) else math.nan
        angle = f32(float(wrap(remainder(row, positions) + position_offset)) * frequency)
        c = math.cos(angle) if math.isfinite(angle) else math.nan
        s = f32((math.sin(angle) if math.isfinite(angle) else math.nan) * direction)
        index = wrap(wrap(row * width) + 2 * i)
        x0 = read(values, index)
        x1 = read(values, wrap(index + 1))
        result.store(index, f32(x0 * c - x1 * s))
        result.store(wrap(index + 1), f32(x0 * s + x1 * c))
    return {1: result}


def broadcast_binary(launch: Launch) -> dict[int, Results]:
    fields = launch.uniforms
    rank, operation = fields[0], fields[1]
    shape, result_strides, left_strides, right_strides = (fields[2 + 6 * k : 8 + 6 * k] for k in range(4))
    result_offset, left_offset, right_offset = fields[26:29]
    left = launch.buffers[1]
    right = launch.buffers[2]
    result = Results(launch.buffers[3])
    for element in range(launch.count):
        remaining = element
        result_index, left_index, right_index = result_offset, left_offset, right_offset
        for axis in range(rank - 1, -1, -1):
            extent = read(shape, axis)
            coordinate = remainder(remaining, extent)
            remaining = divide(remaining, extent)
            result_index = wrap(result_index + wrap(coordinate * read(result_strides, axis)))
            left_index = wrap(left_index + wrap(coordinate * read(left_strides, axis)))
            right_index = wrap(right_index + wrap(coordinate * read(right_strides, axis)))
        a = read(left, left_index)
        b = read(right, right_index)
        if operation == 1:
            value = a - b
        elif operation == 2:
            value = a * b
        elif operation == 3:
            value = a / b if b != 0 else math.copysign(math.inf, a) * math.copysign(1.0, b) if a != 0 else math.nan
        elif operation == 4:
            value = max(a, b)
        elif operation == 5:
            value = min(a, b)
        else:
            value = a + b
        result.store(result_index, f32(value))
    return {3: result}


def kahan(values: list[float]) -> float:
    total = 0.0
    compensation = 0.0
    for value in values:
        corrected = f32(value - compensation)
        following = f32(total + corrected)
        compensation = f32(f32(following - total) - corrected)
        total = following
    return total


def quotient(a: float, b: float) -> float:
    """a / b correctly rounded to f32, with IEEE results for zero and non-finite operands."""
    if math.isnan(a) or math.isnan(b) or (a == 0 and b == 0) or (math.isinf(a) and math.isinf(b)):
        return math.nan
    if b == 0:
        return math.copysign(math.inf, a) * math.copysign(1.0, b)
    return f32(a / b)


def root(a: float) -> float:
    return math.nan if math.isnan(a) or a < 0 else f32(math.sqrt(a))


def rms_norm_forward(launch: Launch) -> dict[int, Results]:
    row_length, _, epsilon = launch.uniforms
    source, weight = launch.buffers[1], launch.buffers[2]
    result, inverse = Results(launch.buffers[3]), Results(launch.buffers[4])
    for row in range(launch.count):
        base = wrap(row * row_length)
        squares = kahan([f32(read(source, wrap(base + j)) ** 2) for j in range(max(row_length, 0))])
        r = quotient(1.0, root(f32(quotient(squares, float(row_length)) + epsilon)))
        for j in range(max(row_length, 0)):
            result.store(
                wrap(base + j),
                f32(f32(read(source, wrap(base + j)) * r) * read(weight, j)),
            )
        inverse.store(row, r)
    return {3: result, 4: inverse}


def layer_norm_forward(launch: Launch) -> dict[int, Results]:
    row_length, _, epsilon = launch.uniforms
    source, weight, bias = launch.buffers[1], launch.buffers[2], launch.buffers[3]
    result, statistics = Results(launch.buffers[4]), Results(launch.buffers[5])
    for row in range(launch.count):
        base = wrap(row * row_length)
        width = float(row_length)
        mean = quotient(
            kahan([read(source, wrap(base + j)) for j in range(max(row_length, 0))]),
            width,
        )
        squares = kahan([f32(f32(read(source, wrap(base + j)) - mean) ** 2) for j in range(max(row_length, 0))])
        r = quotient(1.0, root(f32(quotient(squares, width) + epsilon)))
        for j in range(max(row_length, 0)):
            centered = f32(read(source, wrap(base + j)) - mean)
            result.store(
                wrap(base + j),
                f32(f32(f32(centered * r) * read(weight, j)) + read(bias, j)),
            )
        statistics.store(wrap(2 * row), mean)
        statistics.store(wrap(2 * row + 1), r)
    return {4: result, 5: statistics}


def adam_step(launch: Launch) -> dict[int, Results]:
    rate, beta1, beta2, epsilon, decay, correction1, correction2 = launch.uniforms
    gradients, weights, first, second = (launch.buffers[slot] for slot in (1, 2, 3, 4))
    new_weights, new_first, new_second = (
        Results(weights),
        Results(first),
        Results(second),
    )
    for i in range(launch.count):
        g = read(gradients, i)
        m = f32(f32(beta1 * read(first, i)) + f32(f32(1.0 - beta1) * g))
        v = f32(f32(beta2 * read(second, i)) + f32(f32(f32(1.0 - beta2) * g) * g))
        new_first.store(i, m)
        new_second.store(i, v)
        w = read(weights, i)
        update = f32(quotient(quotient(m, correction1), f32(root(quotient(v, correction2)) + epsilon)) + f32(decay * w))
        new_weights.store(i, f32(w - f32(rate * update)))
    return {2: new_weights, 3: new_first, 4: new_second}


def exponential(x: float) -> float:
    try:
        return f32(math.exp(x))
    except OverflowError:
        return math.inf


def sigmoid(x: float, exp: Callable[[float], float] = exponential) -> float:
    if x >= 0:
        return quotient(1.0, f32(1.0 + exp(-x)))
    e = exp(x)
    return quotient(e, f32(1.0 + e))


GELU_SCALE = f32(0.7978845608028654)
GELU_CUBIC = f32(0.044715)


def gelu_inner(x: float) -> float:
    cubic = f32(f32(f32(GELU_CUBIC * x) * x) * x)
    return f32(GELU_SCALE * f32(x + cubic))


def elementwise(rule: Callable[[float], float], inputs: int) -> Callable[[Launch], dict[int, Results]]:
    """A kernel that writes rule(input[i]), times upstream[i] when it has two inputs."""

    def model(launch: Launch) -> dict[int, Results]:
        source = launch.buffers[1]
        result = Results(launch.buffers[inputs + 1])
        for i in range(launch.count):
            value = rule(read(source, i))
            if inputs == 2:
                value = f32(read(launch.buffers[2], i) * value)
            result.store(i, value)
        return {inputs + 1: result}

    return model


def silu_derivative(x: float, exp: Callable[[float], float] = exponential) -> float:
    s = sigmoid(x, exp)
    return f32(s * f32(1.0 + f32(x * f32(1.0 - s))))


def silu(x: float, exp: Callable[[float], float] = exponential) -> float:
    return f32(x * sigmoid(x, exp))


def gelu(x: float, exp: Callable[[float], float] = exponential) -> float:
    """x sigmoid(2u), as Library.ML.KernelMath writes 0.5 x (1 + tanh(u))."""
    return f32(x * sigmoid(f32(2.0 * gelu_inner(x)), exp))


def gelu_derivative(x: float, exp: Callable[[float], float] = exponential) -> float:
    """s + 2 x s (1 - s) u' with s = sigmoid(2u)."""
    s = sigmoid(f32(2.0 * gelu_inner(x)), exp)
    inner = f32(GELU_SCALE * f32(1.0 + f32(f32(f32(f32(3.0 * GELU_CUBIC) * x) * x))))
    right = f32(f32(f32(f32(f32(2.0 * x) * s) * f32(1.0 - s))) * inner)
    return f32(s + right)


def _softmax_rows(launch: Launch, exp: Callable[[float], float], probabilities: Results):
    row_length, _, _ = launch.uniforms
    logits = launch.buffers[1]
    for row in range(launch.count):
        base = wrap(row * row_length)
        largest = read(logits, base)
        for j in range(1, max(row_length, 0)):
            largest = max(largest, read(logits, wrap(base + j)))
        terms = [exp(f32(read(logits, wrap(base + j)) - largest)) for j in range(max(row_length, 0))]
        total = kahan(terms)
        for j, term in enumerate(terms):
            probabilities.store(wrap(base + j), quotient(term, total))
        yield row, base, largest, total


def softmax_forward(launch: Launch, exp: Callable[[float], float] = exponential) -> dict[int, Results]:
    probabilities = Results(launch.buffers[2])
    for _ in _softmax_rows(launch, exp, probabilities):
        pass
    return {2: probabilities}


def cross_entropy_forward(launch: Launch, exp: Callable[[float], float] = exponential) -> dict[int, Results]:
    logits, targets = launch.buffers[1], launch.buffers[2]
    loss, probabilities = Results(launch.buffers[3]), Results(launch.buffers[4])
    for row, base, largest, total in _softmax_rows(launch, exp, probabilities):
        logarithm = f32(math.log(total)) if total > 0 else -math.inf
        selected = read(logits, wrap(base + int(read(targets, row))))
        loss.store(row, f32(f32(largest - selected) + logarithm))
    return {3: loss, 4: probabilities}


EXACT_F32 = {"rmsNormForward", "layerNormForward", "adamStep"}


MODELS: dict[str, tuple[Callable[[Launch], dict[int, Results]], int | None, float]] = {
    # The model, and how far a floating-point result may be from it: ULP, or
    # an absolute bound for ropeApply, whose sin and cos of angles up to a few
    # hundred radians differ between GPUs by more than any ULP count says.
    "reduceSum": (reduce_sum, 2, 0.0),
    "embeddingForward": (embedding_forward, 0, 0.0),
    "ropeApply": (rope_apply, 0, 1e-3),
    "broadcastBinary": (broadcast_binary, 0, 0.0),
    "rmsNormForward": (rms_norm_forward, 0, 0.0),
    "layerNormForward": (layer_norm_forward, 0, 0.0),
    "adamStep": (adam_step, 0, 0.0),
    # A one-ulp difference in exp can become many ulps after cancellation.
    # None selects the same relative bound and absolute floor as MLChecks.
    "siluForward": (elementwise(silu, 1), None, 1e-6),
    "siluBackward": (elementwise(silu_derivative, 2), None, 1e-6),
    "geluForward": (elementwise(gelu, 1), None, 1e-6),
    "geluBackward": (elementwise(gelu_derivative, 2), None, 1e-6),
    "softmaxForward": (softmax_forward, None, 1e-6),
    "crossEntropyForward": (cross_entropy_forward, None, 1e-6),
}


class RunnerTable:
    """The kernels, seeds and inputs of one RunnerKernels.h."""

    def __init__(self, header: str) -> None:
        self.text = header
        table = header[header.index("static const RunnerKernel runner_kernels[]") :]
        self.rows = re.findall(
            r'\{"([^"]+)", &\w+, \{(\d+)u, (\d+)u, (\d+)u\}, (\w+), (\d+)u, (\w+), (\d+)u\}',
            table,
        )

    def leaves(self, name: str) -> list[tuple[int, str, int]]:
        body = re.search(r"static const RunnerLeaf " + name + r"\[\] = \{(.*?)\};", self.text, re.S)
        if body is None:
            raise ValueError(f"no leaves named {name}")
        return [
            (int(offset), kind, int(count))
            for offset, kind, count in re.findall(r"\{(\d+)u, (\w+), (\d+)u\}", body.group(1))
        ]

    def launch(self, position: int) -> Launch:
        _, x, y, z, uniforms, _, bindings, _ = self.rows[position]
        seed = position + 1
        values: list[float | int] = []
        if uniforms != "NULL":
            index = 0
            for _, kind, count in self.leaves(uniforms):
                for _ in range(count):
                    values.append(scalar(kind, mix(seed, 99, index)))
                    index += 1
        body = re.search(
            r"static const RunnerBinding " + bindings + r"\[\] = \{(.*?)\};",
            self.text,
            re.S,
        )
        if body is None:
            raise ValueError(f"no bindings named {bindings}")
        buffers: dict[int, list[float | int]] = {}
        outputs: set[int] = set()
        for row in re.findall(r"\{(\d+)u, (\d+)u, (true|false), (\d+)u, (\d+)u, (\w+), ", body.group(1)):
            slot, _, output, _, count, leaves = (
                int(row[0]),
                row[1],
                row[2] == "true",
                row[3],
                int(row[4]),
                row[5],
            )
            if leaves == "NULL":
                continue
            ((_, kind, _),) = self.leaves(leaves)
            buffers[slot] = [scalar(kind, mix(seed, slot, element * 64)) for element in range(count)]
            if output:
                outputs.add(slot)
        return Launch(int(x) * int(y) * int(z), values, buffers, outputs)


def ulps(a: float, b: float) -> int:
    def ordered(value: float) -> int:
        bits = struct.unpack("<i", struct.pack("<f", value))[0]
        return bits if bits >= 0 else INT_MIN - bits

    return abs(ordered(a) - ordered(b))


def replay_exp(x: float) -> float:
    """Round every operation as in GpuFunctionBuilder.precise_exponential."""
    if math.isnan(x):
        return math.nan
    bounded = min(89.0, max(-104.0, f32(x)))
    n = math.floor(f32(f32(bounded * f32(1.4426950408889634)) + 0.5))
    high = f32(bounded - f32(n * f32(0.693145751953125)))
    r = f32(high - f32(n * f32(1.4286068203094172e-6)))
    polynomial = f32(1.0 / 40320)
    for factorial in (5040, 720, 120, 24, 6, 2, 1, 1):
        polynomial = f32(f32(polynomial * r) + f32(1.0 / factorial))
    # ldexp scales the f32 significand exactly in double over this exponent
    # range. The final f32 conversion rounds subnormals and handles overflow.
    return f32(math.ldexp(polynomial, n))


REPLAYS = {
    "siluForward": elementwise(lambda x: silu(x, replay_exp), 1),
    "siluBackward": elementwise(lambda x: silu_derivative(x, replay_exp), 2),
    "geluForward": elementwise(lambda x: gelu(x, replay_exp), 1),
    "geluBackward": elementwise(lambda x: gelu_derivative(x, replay_exp), 2),
    "softmaxForward": lambda launch: softmax_forward(launch, replay_exp),
    "crossEntropyForward": lambda launch: cross_entropy_forward(launch, replay_exp),
}


def _loss_detail(launch: Launch, row: int, actual: float) -> str:
    """Show whether a neighboring f32 logarithm could yield the observed loss."""
    width = int(launch.uniforms[0])
    base = wrap(row * width)
    logits, targets = launch.buffers[1], launch.buffers[2]
    target = int(read(targets, row))
    valid = 0 <= target < width and base >= 0 and base + width <= len(logits) and row < len(targets)
    values = [read(logits, wrap(base + j)) for j in range(width)]
    if not values:
        return f"LOSS row {row} has width {width}"
    largest = max(values)
    selected = read(logits, wrap(base + target))
    shifted = [f32(value - largest) for value in values]
    reference = kahan([exponential(value) for value in shifted])
    replay = kahan([replay_exp(value) for value in shifted])
    # The maximum contributes exactly 1, so log is nonnegative. The GPU
    # subtracts the target first. Several log values can map to the same loss.
    logarithm = f32(math.log(replay))
    bits = struct.unpack("<I", struct.pack("<f", logarithm))[0]
    matches = []
    for offset in range(-4, 5):
        if bits + offset < 0:
            continue
        candidate = struct.unpack("<f", struct.pack("<I", bits + offset))[0]
        if f32(f32(largest - selected) + candidate) == actual:
            matches.append(offset)
    double = (largest - selected) + math.log(math.fsum(math.exp(value - largest) for value in values))
    return (
        f"LOSS row {row} width={width} target={target} valid_row={valid} max={largest} selected={selected} "
        f"host_sum={reference} replay_sum={replay} host_log_of_replay={logarithm} "
        f"matching_log_offsets_within_4_ulp={matches} double={double} abs_error={abs(actual - double):.9g}"
    )


def _trace_slot(
    name: str, slot: int, launch: Launch, actual: list[float], reference: Results, replay: Results
) -> list[str]:
    """Compare only single-writer elements, excluding untouched buffer contents."""
    if len(actual) != len(reference.values) or reference.writers != replay.writers:
        raise ValueError(f"{name} slot {slot} has inconsistent trace data")
    written = [i for i, count in enumerate(reference.writers) if count == 1]
    finite = [i for i in written if all(math.isfinite(x) for x in (actual[i], reference.values[i], replay.values[i]))]
    prefix = f"TRACE {name} slot {slot} written={len(written)} nonfinite={len(written) - len(finite)}"
    if not finite:
        return [prefix]
    host = max(finite, key=lambda i: ulps(actual[i], reference.values[i]))
    residual = max(finite, key=lambda i: ulps(actual[i], replay.values[i]))
    lines = [
        f"{prefix} max_host_ulp={ulps(actual[host], reference.values[host])} "
        f"max_replay_ulp={ulps(actual[residual], replay.values[residual])} "
        f"max_host_abs={max(abs(actual[i] - reference.values[i]) for i in finite):.9g}"
    ]
    for index in dict.fromkeys((host, residual)):
        lines.append(f"  [{index}] gpu={actual[index]} host={reference.values[index]} replay={replay.values[index]}")
        if slot == 3 and name.endswith("_crossEntropyForward__gpu"):
            lines.append(_loss_detail(launch, index, actual[index]))
    return lines


def _word(value: float) -> int:
    return 0x7FC00000 if math.isnan(value) else struct.unpack("<I", struct.pack("<f", value))[0]


def check(table: RunnerTable, outputs: dict[str, dict[int, bytes]], *, trace_precise: bool = False) -> list[str]:
    """Compare results against the independent model, optionally tracing the exponential."""
    lines = []
    for position, row in enumerate(table.rows):
        name = row[0]
        base = name.removesuffix("__gpu").split("_", 1)[-1]
        if base not in MODELS or name not in outputs:
            continue
        model, tolerance, absolute = MODELS[base]
        launch = table.launch(position)
        expected = model(launch)
        replay = REPLAYS[base](launch) if base in REPLAYS else {}
        for slot, results in expected.items():
            if slot not in outputs[name]:
                lines.append(f"DIFF {name} slot {slot}: missing output")
                continue
            raw = outputs[name][slot]
            size = 4 * len(results.values)
            if len(raw) != size:
                lines.append(f"DIFF {name} slot {slot}: got {len(raw)} bytes, expected {size}")
                continue
            actual = [struct.unpack_from("<f", raw, 4 * k)[0] for k in range(len(raw) // 4)]
            checked = wrong = worst = 0
            first = ""
            for index, value in enumerate(results.values):
                if value is None:
                    continue
                checked += 1
                if base in EXACT_F32:
                    word = struct.unpack_from("<I", raw, 4 * index)[0]
                    want = _word(value)
                    if word != want:
                        wrong += 1
                        first = first or f"; first [{index}] got 0x{word:08x}, model 0x{want:08x}"
                    continue
                got = actual[index]
                if tolerance is None:
                    if math.isfinite(got) and math.isfinite(value):
                        worst = max(worst, ulps(got, float(value)))
                        close = abs(got - value) <= 1e-5 * abs(value) + absolute
                    else:
                        close = struct.unpack_from("<I", raw, 4 * index)[0] == _word(value)
                    if not close:
                        wrong += 1
                        first = first or f"; first [{index}] got {got!r}, host {value!r}"
                    elif base != "crossEntropyForward" or slot != 3:
                        # The loss also uses log, which the exp replay does not model.
                        word = struct.unpack_from("<I", raw, 4 * index)[0]
                        want = _word(replay[slot].values[index])
                        if word != want:
                            wrong += 1
                            first = first or f"; first [{index}] got 0x{word:08x}, replay 0x{want:08x}"
                    continue
                same = (math.isnan(got) and math.isnan(value)) or (
                    not math.isnan(got)
                    and not math.isnan(value)
                    and (ulps(got, float(value)) <= tolerance or abs(got - float(value)) <= absolute)
                )
                if not math.isnan(got) and not math.isnan(value) and not math.isinf(got) and not math.isinf(value):
                    worst = max(worst, ulps(got, float(value)))
                if not same:
                    wrong += 1
                    first = first or f"; first [{index}] got {got!r}, model {value!r}"
            lines.append(
                f"{'OK  ' if wrong == 0 else 'DIFF'} {name} slot {slot}: {checked - wrong}/{checked} match{first}"
            )
            if tolerance is None:
                lines.append(f"ULP  {name} slot {slot}: {checked} values, at most {worst} ULP from the host model")
                if trace_precise:
                    lines.extend(_trace_slot(name, slot, launch, actual, results, replay[slot]))
    return lines


def main(argv: list[str]) -> int:
    trace = argv[:1] == ["--trace-precise"]
    if trace:
        argv = argv[1:]
    if len(argv) < 2:
        print(__doc__.split("\n\n")[2].strip())
        return 2
    table = RunnerTable(Path(argv[0]).read_text())
    failed = False
    for path in argv[1:]:
        print(f"== {path}")
        data = Path(path).read_bytes()
        encoding = "utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
        text = data.decode(encoding)
        if trace:
            # The runner seeds its inputs from this order, including skipped kernels.
            lines = text.rstrip().splitlines()
            names = [line.removeprefix("KERNEL ") for line in lines if line.startswith("KERNEL ")]
            if not lines or lines[-1] != "DONE" or names != [row[0] for row in table.rows]:
                raise ValueError(f"{path} does not contain the complete run in header order")
        lines = check(table, KernelRunner.parse(text), trace_precise=trace)
        for line in lines:
            print(line)
        failed = failed or any(line.startswith("DIFF") for line in lines) or not lines
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
