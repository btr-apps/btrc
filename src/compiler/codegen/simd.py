"""CPU-only vector operations shared by the two generated compiler catalogs.

Keep the public value ABI unchanged. Vector registers live only in the
selected implementation, never in an exported signature or a record.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class SimdHelper:
    name: str
    source: str
    dependencies: tuple[str, ...] = ("__btrc_gpu_value_types",)
    headers: tuple[str, ...] = ()
    provided_types: tuple[str, ...] = ()


# Only emit instructions guaranteed by the translation unit's target. In
# particular, a generic x86-64 build must not acquire an AVX requirement.
_BASELINE = (
    "(defined(__clang__) || defined(__GNUC__)) && "
    "(defined(__SSE2__) || defined(__ARM_NEON) || defined(__wasm_simd128__))"
)
_ARITHMETIC = {
    "__btrc_gpu_add_Float4": "{a} + {b}",
    "__btrc_gpu_sub_Float4": "{a} - {b}",
    "__btrc_gpu_mul_Float4": "{a} * {b}",
    "__btrc_gpu_neg_Float4": "-{a}",
    "__btrc_gpu_fma_Float4": "__btrc_simd_fma4({a}, {b}, {c})",
}


def _registers() -> str:
    """Use memcpy bit transfers rather than casting pointers to stricter alignment."""
    lines = [
        f"#if {_BASELINE}",
        "#define __BTRC_SIMD4 1",
        "typedef float __btrc_f32x4 __attribute__((__vector_size__(16)));",
        '_Static_assert(sizeof(btrc_Float4) == sizeof(__btrc_f32x4), "Float4 register size");',
    ]
    for name, result, argument in (
        ("read4", "__btrc_f32x4", "btrc_Float4"),
        ("write4", "btrc_Float4", "__btrc_f32x4"),
    ):
        lines.extend(
            (
                f"static inline __attribute__((__unused__)) {result} __btrc_simd_{name}({argument} value) {{",
                f"    {result} result;",
                "    __builtin_memcpy(&result, &value, sizeof(result));",
                "    return result;",
                "}",
            )
        )
    # fma has one rounding. A multiply followed by an add is not equivalent.
    lines.extend(
        (
            "#ifdef __has_builtin",
            "#if defined(__ARM_FEATURE_FMA) || defined(__FMA__)",
            "#if __has_builtin(__builtin_elementwise_fma)",
            "#define __btrc_simd_fma4 __builtin_elementwise_fma",
            "#elif defined(__aarch64__) && __has_builtin(__builtin_aarch64_fmav4sf)",
            "#define __btrc_simd_fma4 __builtin_aarch64_fmav4sf",
            "#elif defined(__FMA__) && __has_builtin(__builtin_ia32_vfmaddps)",
            "#define __btrc_simd_fma4 __builtin_ia32_vfmaddps",
            "#endif",
            "#endif",
            "#if __has_builtin(__builtin_shufflevector)",
            "#define __BTRC_SHUFFLE4 1",
            "#endif",
            "#endif",
            "#endif",
        )
    )
    return "\n".join(lines)


def specialize(name: str, source: str) -> str:
    """Retain the scalar helper verbatim as the portable branch."""
    if name == "__btrc_gpu_value_types":
        return source + "\n" + _registers()
    operation = _ARITHMETIC.get(name)
    if operation is None:
        return source
    signature, separator, body = source.partition("{")
    if not separator or not body.rstrip().endswith("}"):
        raise ValueError(f"invalid Float4 helper definition for {name}")
    guard = "__btrc_simd_fma4" if name == "__btrc_gpu_fma_Float4" else "__BTRC_SIMD4"
    operation = operation.format(**{arg: f"__btrc_simd_read4({arg})" for arg in "abc"})
    contraction = _contraction_barrier(name == "__btrc_gpu_mul_Float4")
    return (
        f"{_product_attributes(name == '__btrc_gpu_mul_Float4')}{signature}{{\n{contraction}#ifdef {guard}\n"
        f"    return __btrc_simd_write4({operation});\n"
        f"#else{body.rstrip()[:-1]}#endif\n}}"
    )


def _contraction_barrier(product: bool) -> str:
    """An explicit fma request owns the rounding choice."""
    return "#ifdef __clang__\n#pragma clang fp contract(off)\n#endif\n" if product else ""


def _product_attributes(product: bool) -> str:
    """GCC takes the contraction option on a function rather than a compound statement."""
    if not product:
        return ""
    return '#if defined(__GNUC__) && !defined(__clang__)\n__attribute__((__optimize__("fp-contract=off")))\n#endif\n'


def _four_lane_helpers() -> tuple[SimdHelper, ...]:
    """Only a caller of a CPU intrinsic pulls in its memory or shuffle helper."""
    load = "__btrc_simd_load4"
    store = "__btrc_simd_store4"
    shuffle = "__btrc_simd_shuffle4"
    inputs = ", ".join(f"data[{index}]" for index in range(4))
    stores = "\n".join(f"    data[{index}] = value.{field};" for index, field in enumerate("xyzw"))
    values = ", ".join(f"{operand}.{field}" for operand in ("a", "b") for field in "xyzw")
    selected = ", ".join(f"lanes[{selector}]" for selector in "ijkl")
    return (
        SimdHelper(
            load,
            f"static inline btrc_Float4 {load}(const float* data) {{\n"
            "#ifdef __BTRC_SIMD4\n"
            "    __btrc_f32x4 value;\n"
            "    __builtin_memcpy(&value, data, sizeof(value));\n"
            "    return __btrc_simd_write4(value);\n"
            "#else\n"
            f"    return (btrc_Float4){{{inputs}}};\n"
            "#endif\n}",
        ),
        SimdHelper(
            store,
            f"static inline void {store}(float* data, btrc_Float4 value) {{\n"
            "#ifdef __BTRC_SIMD4\n"
            "    __btrc_f32x4 lanes = __btrc_simd_read4(value);\n"
            "    __builtin_memcpy(data, &lanes, sizeof(lanes));\n"
            "#else\n"
            f"{stores}\n"
            "#endif\n}",
        ),
        SimdHelper(
            shuffle,
            "#ifdef __BTRC_SHUFFLE4\n"
            f"#define {shuffle}(a,b,i,j,k,l) __btrc_simd_write4(__builtin_shufflevector("
            "__btrc_simd_read4(a), __btrc_simd_read4(b), i, j, k, l))\n"
            "#else\n"
            f"static inline btrc_Float4 {shuffle}(btrc_Float4 a, btrc_Float4 b, int i, int j, int k, int l) {{\n"
            f"    const float lanes[] = {{{values}}};\n"
            f"    return (btrc_Float4){{{selected}}};\n"
            "}\n#endif",
        ),
    )


_WIDE_TYPES = "__btrc_simd8_types"
_WIDE = "btrc_Float8"
_AVX = "__BTRC_TARGET_AVX2"


def _wide_types() -> SimdHelper:
    # A pair of ordinary Float4 records is the calling convention on all
    # targets. The host compiler's cached CPU support includes OS vector state.
    # Sample it at image initialization, never from inside the audio kernel.
    rows = [
        "typedef struct btrc_Float8 { btrc_Float4 low; btrc_Float4 high; } btrc_Float8;",
        "#if defined(__x86_64__) && defined(__BTRC_SHUFFLE4)",
        "#if __has_builtin(__builtin_cpu_supports)",
        "#if __has_builtin(__builtin_elementwise_fma)",
        "#define __btrc_simd_fma8 __builtin_elementwise_fma",
        "#elif defined(__GNUC__) && !defined(__clang__)",
        "#define __btrc_simd_fma8 __builtin_ia32_vfmaddps256",
        "#endif",
        "#endif",
        "#endif",
        "#ifdef __btrc_simd_fma8",
        f'#define {_AVX} __attribute__((__target__("avx2,fma")))',
        "typedef float __btrc_f32x8 __attribute__((__vector_size__(32)));",
        '_Static_assert(sizeof(btrc_Float8) == sizeof(__btrc_f32x8), "Float8 register size");',
        "static int __btrc_avx2_ready;",
        "static void __attribute__((__constructor__)) __btrc_detect_avx2(void) {",
        '    __btrc_avx2_ready = __builtin_cpu_supports("avx2") && __builtin_cpu_supports("fma");',
        "}",
    ]
    for name, result, argument in (
        ("read8", "__btrc_f32x8", _WIDE),
        ("write8", _WIDE, "__btrc_f32x8"),
    ):
        rows.extend(
            (
                f"static inline {_AVX} __attribute__((__unused__)) {result} __btrc_simd_{name}({argument} value) {{",
                f"    {result} result;",
                "    __builtin_memcpy(&result, &value, sizeof(result));",
                "    return result;",
                "}",
            )
        )
    rows.append("#endif")
    return SimdHelper(_WIDE_TYPES, "\n".join(rows), provided_types=(_WIDE,))


def _capabilities() -> tuple[SimdHelper, ...]:
    arch = "__btrc_simd_arch"
    result = [
        SimdHelper(
            arch,
            f"static inline int {arch}(void) {{\n"
            "#if defined(__BTRC_SIMD4) && defined(__SSE2__)\n"
            "    return 1;\n"
            "#elif defined(__BTRC_SIMD4) && defined(__ARM_NEON)\n"
            "    return 2;\n"
            "#elif defined(__BTRC_SIMD4) && defined(__wasm_simd128__)\n"
            "    return 3;\n"
            "#else\n"
            "    return 0;\n"
            "#endif\n}",
        )
    ]
    for name, four_lane in (("__btrc_simd_width", "__BTRC_SIMD4"), ("__btrc_simd_fused_width", "__btrc_simd_fma4")):
        result.append(
            SimdHelper(
                name,
                f"static inline int {name}(void) {{\n"
                f"#ifdef {_AVX}\n"
                "    if (__btrc_avx2_ready) { return 8; }\n"
                "#endif\n"
                f"#ifdef {four_lane}\n"
                "    return 4;\n"
                "#else\n"
                "    return 1;\n"
                "#endif\n}",
                (_WIDE_TYPES,),
            )
        )
    return tuple(result)


def _wide_operation(
    op: str,
    params: str,
    portable: str,
    native: str | None,
    *dependencies: str,
    result: str = _WIDE,
) -> SimdHelper:
    """The generic entry is always safe. Only the guarded kernel names its accelerated twin."""
    name = f"__btrc_simd8_{op}"
    fast = f"__btrc_avx2_{op}"
    barrier = _contraction_barrier(op == "mul")
    attributes = _product_attributes(op == "mul")
    body = f"{attributes}static inline {result} {name}({params}) {{\n{barrier}    {portable}\n}}\n"
    if native is None:
        body += f"#define {fast} {name}"
    else:
        body += (
            f"#ifdef {_AVX}\n{attributes}"
            f"static inline {_AVX} __attribute__((__unused__)) {result} {fast}({params}) {{\n"
            f"{barrier}    {native}\n"
            "}\n#endif"
        )
    return SimdHelper(name, body, (_WIDE_TYPES, *dependencies))


def _wide_helpers() -> tuple[SimdHelper, ...]:
    helpers = [
        _wide_operation(
            "load",
            "const float* p",
            "return (btrc_Float8){__btrc_simd_load4(p), __btrc_simd_load4(p + 4)};",
            "__btrc_f32x8 lanes;\n    __builtin_memcpy(&lanes, p, sizeof(lanes));\n    return __btrc_simd_write8(lanes);",
            "__btrc_simd_load4",
        ),
        _wide_operation(
            "store",
            "float* p, btrc_Float8 v",
            "__btrc_simd_store4(p, v.low);\n    __btrc_simd_store4(p + 4, v.high);",
            "__btrc_f32x8 lanes = __btrc_simd_read8(v);\n    __builtin_memcpy(p, &lanes, sizeof(lanes));",
            "__btrc_simd_store4",
            result="void",
        ),
        _wide_operation(
            "concat44", "btrc_Float4 a, btrc_Float4 b", "return (btrc_Float8){a, b};", None
        ),
        _wide_operation(
            "splat",
            "float value",
            "btrc_Float4 half = __btrc_gpu_splat_Float4(value);\n    return (btrc_Float8){half, half};",
            "return __btrc_simd_write8((__btrc_f32x8){" + ", ".join(["value"] * 8) + "});",
            "__btrc_gpu_splat_Float4",
        ),
        _wide_operation(
            "eq",
            "btrc_Float8 a, btrc_Float8 b",
            "return __btrc_gpu_eq_Float4(a.low, b.low) && __btrc_gpu_eq_Float4(a.high, b.high);",
            None,
            "__btrc_gpu_eq_Float4",
            result="bool",
        ),
    ]
    scalars = [f"a{i}" for i in range(8)]
    halves = [", ".join(scalars[start : start + 4]) for start in (0, 4)]
    helpers.append(
        _wide_operation(
            "make",
            ", ".join(f"float {arg}" for arg in scalars),
            "return (btrc_Float8){" + ", ".join("{" + half + "}" for half in halves) + "};",
            None,
        )
    )
    for op, expression in (*_ARITHMETIC.items(), ("__btrc_gpu_div_Float4", "{a} / {b}")):
        tag = op.removeprefix("__btrc_gpu_").removesuffix("_Float4")
        operands = [arg for arg in "abc" if "{" + arg + "}" in expression]
        args = ", ".join(f"btrc_Float8 {arg}" for arg in operands)
        parts = [op + "(" + ", ".join(f"{arg}.{half}" for arg in operands) + ")" for half in ("low", "high")]
        operation = expression.replace("__btrc_simd_fma4", "__btrc_simd_fma8").format(
            **{arg: f"__btrc_simd_read8({arg})" for arg in operands}
        )
        helpers.append(
            _wide_operation(
                tag,
                args,
                "return (btrc_Float8){" + ", ".join(parts) + "};",
                f"return __btrc_simd_write8({operation});",
                op,
            )
        )
    for operation, result, pointer in (("get", "float", ""), ("at", "float*", "*")):
        helper = f"__btrc_gpu_{operation}_Float4"
        field = "&v->" if pointer else "v."
        helpers.append(
            _wide_operation(
                operation,
                f"btrc_Float8{pointer} v, int64_t index",
                f"return index < 4 ? {helper}({field}low, index) : {helper}({field}high, index - 4);",
                None,
                helper,
                result=result,
            )
        )
    selectors = [f"i{i}" for i in range(8)]
    params = ", ".join("int " + selector for selector in selectors)
    values = ", ".join(f"{operand}.{half}.{field}" for operand in "ab" for half in ("low", "high") for field in "xyzw")
    groups = [", ".join(f"lanes[{lane}]" for lane in selectors[start : start + 4]) for start in (0, 4)]
    mask = ", ".join(selectors)
    helpers.append(
        SimdHelper(
            "__btrc_simd8_shuffle",
            f"static inline btrc_Float8 __btrc_simd8_shuffle(btrc_Float8 a, btrc_Float8 b, {params}) {{\n"
            f"    const float lanes[] = {{{values}}};\n"
            "    return (btrc_Float8){" + ", ".join("{" + group + "}" for group in groups) + "};\n"
            "}\n"
            f"#ifdef {_AVX}\n"
            f"#define __btrc_avx2_shuffle(a, b, {mask}) __btrc_simd_write8(__builtin_shufflevector("
            f"__btrc_simd_read8(a), __btrc_simd_read8(b), {mask}))\n"
            "#endif",
            (_WIDE_TYPES,),
        )
    )
    return tuple(helpers)


def helpers() -> tuple[SimdHelper, ...]:
    return (*_four_lane_helpers(), _wide_types(), *_capabilities(), *_wide_helpers())
