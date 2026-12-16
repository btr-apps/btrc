/* btrc-runtime-helper:begin __btrc_gpu_index_check */
static inline int __btrc_gpu_index_check(int index, int length) {
    if (index < 0 || index >= length) {
        fputs("GPU array index out of bounds\n", stderr); exit(1);
    }
    return index;
}
/* btrc-runtime-helper:end __btrc_gpu_index_check */
/* btrc-runtime-helper:begin __btrc_gpu_value_types */
/* Preserve the public C spellings for the aligned provider records. */
typedef BtrcGpuFloat2 btrc_Float2;
typedef BtrcGpuFloat3 btrc_Float3;
typedef BtrcGpuFloat4 btrc_Float4;
typedef BtrcGpuInt2 btrc_Int2;
typedef BtrcGpuInt3 btrc_Int3;
typedef BtrcGpuInt4 btrc_Int4;
typedef BtrcGpuUInt2 btrc_UInt2;
typedef BtrcGpuUInt3 btrc_UInt3;
typedef BtrcGpuUInt4 btrc_UInt4;
typedef BtrcGpuMatrix3x3 btrc_Matrix3x3;
typedef BtrcGpuMatrix4x4 btrc_Matrix4x4;
typedef struct btrc_Float16 { uint16_t bits; } btrc_Float16;
typedef struct btrc_BFloat16 { uint16_t bits; } btrc_BFloat16;
/* btrc-runtime-helper:end __btrc_gpu_value_types */
/* btrc-runtime-helper:begin __btrc_gpu_to_float_Float16 */
static inline float __btrc_gpu_to_float_Float16(btrc_Float16 value) {
    return __btrc_gpu_uintBitsToFloat_uint(__btrc_binary16_to_float_bits(value.bits));
}
/* btrc-runtime-helper:end __btrc_gpu_to_float_Float16 */
/* btrc-runtime-helper:begin __btrc_gpu_from_float_Float16 */
static inline btrc_Float16 __btrc_gpu_from_float_Float16(float value) {
    return (btrc_Float16){ __btrc_binary16_from_float_bits(__btrc_gpu_floatBitsToUint_float(value)) };
}
/* btrc-runtime-helper:end __btrc_gpu_from_float_Float16 */
/* btrc-runtime-helper:begin __btrc_gpu_to_float_BFloat16 */
static inline float __btrc_gpu_to_float_BFloat16(btrc_BFloat16 value) {
    return __btrc_gpu_uintBitsToFloat_uint(__btrc_bfloat16_to_float_bits(value.bits));
}
/* btrc-runtime-helper:end __btrc_gpu_to_float_BFloat16 */
/* btrc-runtime-helper:begin __btrc_gpu_from_float_BFloat16 */
static inline btrc_BFloat16 __btrc_gpu_from_float_BFloat16(float value) {
    return (btrc_BFloat16){ __btrc_bfloat16_from_float_bits(__btrc_gpu_floatBitsToUint_float(value)) };
}
/* btrc-runtime-helper:end __btrc_gpu_from_float_BFloat16 */
/* btrc-runtime-helper:begin __btrc_gpu_at_Float2 */
/* Component i as storage; outside the vector a write is discarded and a read is zero. */
static inline float* __btrc_gpu_at_Float2(btrc_Float2* v, int64_t i) {
    static _Thread_local float discarded;
    switch (i) {
    case 0: return &v->x;
    case 1: return &v->y;
    default:
        discarded = 0.0f;
        return &discarded;
    }
}
/* btrc-runtime-helper:end __btrc_gpu_at_Float2 */
/* btrc-runtime-helper:begin __btrc_gpu_at_Float3 */
/* Component i as storage; outside the vector a write is discarded and a read is zero. */
static inline float* __btrc_gpu_at_Float3(btrc_Float3* v, int64_t i) {
    static _Thread_local float discarded;
    switch (i) {
    case 0: return &v->x;
    case 1: return &v->y;
    case 2: return &v->z;
    default:
        discarded = 0.0f;
        return &discarded;
    }
}
/* btrc-runtime-helper:end __btrc_gpu_at_Float3 */
/* btrc-runtime-helper:begin __btrc_gpu_at_Float4 */
/* Component i as storage; outside the vector a write is discarded and a read is zero. */
static inline float* __btrc_gpu_at_Float4(btrc_Float4* v, int64_t i) {
    static _Thread_local float discarded;
    switch (i) {
    case 0: return &v->x;
    case 1: return &v->y;
    case 2: return &v->z;
    case 3: return &v->w;
    default:
        discarded = 0.0f;
        return &discarded;
    }
}
/* btrc-runtime-helper:end __btrc_gpu_at_Float4 */
/* btrc-runtime-helper:begin __btrc_gpu_at_Int2 */
/* Component i as storage; outside the vector a write is discarded and a read is zero. */
static inline int32_t* __btrc_gpu_at_Int2(btrc_Int2* v, int64_t i) {
    static _Thread_local int32_t discarded;
    switch (i) {
    case 0: return &v->x;
    case 1: return &v->y;
    default:
        discarded = 0;
        return &discarded;
    }
}
/* btrc-runtime-helper:end __btrc_gpu_at_Int2 */
/* btrc-runtime-helper:begin __btrc_gpu_at_Int3 */
/* Component i as storage; outside the vector a write is discarded and a read is zero. */
static inline int32_t* __btrc_gpu_at_Int3(btrc_Int3* v, int64_t i) {
    static _Thread_local int32_t discarded;
    switch (i) {
    case 0: return &v->x;
    case 1: return &v->y;
    case 2: return &v->z;
    default:
        discarded = 0;
        return &discarded;
    }
}
/* btrc-runtime-helper:end __btrc_gpu_at_Int3 */
/* btrc-runtime-helper:begin __btrc_gpu_at_Int4 */
/* Component i as storage; outside the vector a write is discarded and a read is zero. */
static inline int32_t* __btrc_gpu_at_Int4(btrc_Int4* v, int64_t i) {
    static _Thread_local int32_t discarded;
    switch (i) {
    case 0: return &v->x;
    case 1: return &v->y;
    case 2: return &v->z;
    case 3: return &v->w;
    default:
        discarded = 0;
        return &discarded;
    }
}
/* btrc-runtime-helper:end __btrc_gpu_at_Int4 */
/* btrc-runtime-helper:begin __btrc_gpu_at_UInt2 */
/* Component i as storage; outside the vector a write is discarded and a read is zero. */
static inline uint32_t* __btrc_gpu_at_UInt2(btrc_UInt2* v, int64_t i) {
    static _Thread_local uint32_t discarded;
    switch (i) {
    case 0: return &v->x;
    case 1: return &v->y;
    default:
        discarded = 0u;
        return &discarded;
    }
}
/* btrc-runtime-helper:end __btrc_gpu_at_UInt2 */
/* btrc-runtime-helper:begin __btrc_gpu_at_UInt3 */
/* Component i as storage; outside the vector a write is discarded and a read is zero. */
static inline uint32_t* __btrc_gpu_at_UInt3(btrc_UInt3* v, int64_t i) {
    static _Thread_local uint32_t discarded;
    switch (i) {
    case 0: return &v->x;
    case 1: return &v->y;
    case 2: return &v->z;
    default:
        discarded = 0u;
        return &discarded;
    }
}
/* btrc-runtime-helper:end __btrc_gpu_at_UInt3 */
/* btrc-runtime-helper:begin __btrc_gpu_at_UInt4 */
/* Component i as storage; outside the vector a write is discarded and a read is zero. */
static inline uint32_t* __btrc_gpu_at_UInt4(btrc_UInt4* v, int64_t i) {
    static _Thread_local uint32_t discarded;
    switch (i) {
    case 0: return &v->x;
    case 1: return &v->y;
    case 2: return &v->z;
    case 3: return &v->w;
    default:
        discarded = 0u;
        return &discarded;
    }
}
/* btrc-runtime-helper:end __btrc_gpu_at_UInt4 */
/* btrc-runtime-helper:begin __btrc_gpu_at_Matrix3x3 */
/* Column c as storage; outside the matrix a write is discarded and a read is zero. */
static inline btrc_Float3* __btrc_gpu_at_Matrix3x3(btrc_Matrix3x3* m, int64_t c) {
    static _Thread_local btrc_Float3 discarded;
    if (c >= 0 && c < 3) {
        return &m->columns[c];
    }
    discarded.x = 0.0f;
    discarded.y = 0.0f;
    discarded.z = 0.0f;
    return &discarded;
}
/* btrc-runtime-helper:end __btrc_gpu_at_Matrix3x3 */
/* btrc-runtime-helper:begin __btrc_gpu_at_Matrix4x4 */
/* Column c as storage; outside the matrix a write is discarded and a read is zero. */
static inline btrc_Float4* __btrc_gpu_at_Matrix4x4(btrc_Matrix4x4* m, int64_t c) {
    static _Thread_local btrc_Float4 discarded;
    if (c >= 0 && c < 4) {
        return &m->columns[c];
    }
    discarded.x = 0.0f;
    discarded.y = 0.0f;
    discarded.z = 0.0f;
    discarded.w = 0.0f;
    return &discarded;
}
/* btrc-runtime-helper:end __btrc_gpu_at_Matrix4x4 */
/* btrc-runtime-helper:begin __btrc_gpu_abs_float */
static inline float __btrc_gpu_abs_float(float a) {
    float result;
    result = fabsf(a);
    return result;
}
/* btrc-runtime-helper:end __btrc_gpu_abs_float */
/* btrc-runtime-helper:begin __btrc_gpu_min_float */
static inline float __btrc_gpu_min_float(float a, float b) {
    float result;
    result = fminf(a, b);
    return result;
}
/* btrc-runtime-helper:end __btrc_gpu_min_float */
/* btrc-runtime-helper:begin __btrc_gpu_max_float */
static inline float __btrc_gpu_max_float(float a, float b) {
    float result;
    result = fmaxf(a, b);
    return result;
}
/* btrc-runtime-helper:end __btrc_gpu_max_float */
/* btrc-runtime-helper:begin __btrc_gpu_floor_float */
static inline float __btrc_gpu_floor_float(float a) {
    float result;
    result = floorf(a);
    return result;
}
/* btrc-runtime-helper:end __btrc_gpu_floor_float */
/* btrc-runtime-helper:begin __btrc_gpu_ceil_float */
static inline float __btrc_gpu_ceil_float(float a) {
    float result;
    result = ceilf(a);
    return result;
}
/* btrc-runtime-helper:end __btrc_gpu_ceil_float */
/* btrc-runtime-helper:begin __btrc_gpu_round_float */
static inline float __btrc_gpu_round_float(float a) {
    float result;
    result = roundf(a);
    return result;
}
/* btrc-runtime-helper:end __btrc_gpu_round_float */
/* btrc-runtime-helper:begin __btrc_gpu_trunc_float */
static inline float __btrc_gpu_trunc_float(float a) {
    float result;
    result = truncf(a);
    return result;
}
/* btrc-runtime-helper:end __btrc_gpu_trunc_float */
/* btrc-runtime-helper:begin __btrc_gpu_sqrt_float */
static inline float __btrc_gpu_sqrt_float(float a) {
    float result;
    result = sqrtf(a);
    return result;
}
/* btrc-runtime-helper:end __btrc_gpu_sqrt_float */
/* btrc-runtime-helper:begin __btrc_gpu_exp_float */
static inline float __btrc_gpu_exp_float(float a) {
    float result;
    result = expf(a);
    return result;
}
/* btrc-runtime-helper:end __btrc_gpu_exp_float */
/* btrc-runtime-helper:begin __btrc_gpu_exp2_float */
static inline float __btrc_gpu_exp2_float(float a) {
    float result;
    result = exp2f(a);
    return result;
}
/* btrc-runtime-helper:end __btrc_gpu_exp2_float */
/* btrc-runtime-helper:begin __btrc_gpu_log_float */
static inline float __btrc_gpu_log_float(float a) {
    float result;
    result = logf(a);
    return result;
}
/* btrc-runtime-helper:end __btrc_gpu_log_float */
/* btrc-runtime-helper:begin __btrc_gpu_log2_float */
static inline float __btrc_gpu_log2_float(float a) {
    float result;
    result = log2f(a);
    return result;
}
/* btrc-runtime-helper:end __btrc_gpu_log2_float */
/* btrc-runtime-helper:begin __btrc_gpu_pow_float */
static inline float __btrc_gpu_pow_float(float a, float b) {
    float result;
    result = powf(a, b);
    return result;
}
/* btrc-runtime-helper:end __btrc_gpu_pow_float */
/* btrc-runtime-helper:begin __btrc_gpu_sin_float */
static inline float __btrc_gpu_sin_float(float a) {
    float result;
    result = sinf(a);
    return result;
}
/* btrc-runtime-helper:end __btrc_gpu_sin_float */
/* btrc-runtime-helper:begin __btrc_gpu_cos_float */
static inline float __btrc_gpu_cos_float(float a) {
    float result;
    result = cosf(a);
    return result;
}
/* btrc-runtime-helper:end __btrc_gpu_cos_float */
/* btrc-runtime-helper:begin __btrc_gpu_tan_float */
static inline float __btrc_gpu_tan_float(float a) {
    float result;
    result = tanf(a);
    return result;
}
/* btrc-runtime-helper:end __btrc_gpu_tan_float */
/* btrc-runtime-helper:begin __btrc_gpu_asin_float */
static inline float __btrc_gpu_asin_float(float a) {
    float result;
    result = asinf(a);
    return result;
}
/* btrc-runtime-helper:end __btrc_gpu_asin_float */
/* btrc-runtime-helper:begin __btrc_gpu_acos_float */
static inline float __btrc_gpu_acos_float(float a) {
    float result;
    result = acosf(a);
    return result;
}
/* btrc-runtime-helper:end __btrc_gpu_acos_float */
/* btrc-runtime-helper:begin __btrc_gpu_atan_float */
static inline float __btrc_gpu_atan_float(float a) {
    float result;
    result = atanf(a);
    return result;
}
/* btrc-runtime-helper:end __btrc_gpu_atan_float */
/* btrc-runtime-helper:begin __btrc_gpu_atan2_float */
static inline float __btrc_gpu_atan2_float(float a, float b) {
    float result;
    result = atan2f(a, b);
    return result;
}
/* btrc-runtime-helper:end __btrc_gpu_atan2_float */
/* btrc-runtime-helper:begin __btrc_gpu_sinh_float */
static inline float __btrc_gpu_sinh_float(float a) {
    float result;
    result = sinhf(a);
    return result;
}
/* btrc-runtime-helper:end __btrc_gpu_sinh_float */
/* btrc-runtime-helper:begin __btrc_gpu_cosh_float */
static inline float __btrc_gpu_cosh_float(float a) {
    float result;
    result = coshf(a);
    return result;
}
/* btrc-runtime-helper:end __btrc_gpu_cosh_float */
/* btrc-runtime-helper:begin __btrc_gpu_tanh_float */
static inline float __btrc_gpu_tanh_float(float a) {
    float result;
    result = tanhf(a);
    return result;
}
/* btrc-runtime-helper:end __btrc_gpu_tanh_float */
/* btrc-runtime-helper:begin __btrc_gpu_fma_float */
static inline float __btrc_gpu_fma_float(float a, float b, float c) {
    float result;
    result = fmaf(a, b, c);
    return result;
}
/* btrc-runtime-helper:end __btrc_gpu_fma_float */
/* btrc-runtime-helper:begin __btrc_gpu_isInf_float */
static inline bool __btrc_gpu_isInf_float(float a) {
    return fabsf(a) > FLT_MAX;
}
/* btrc-runtime-helper:end __btrc_gpu_isInf_float */

/* btrc-runtime-helper:begin __btrc_gpu_uintBitsToFloat_uint */
static inline float __btrc_gpu_uintBitsToFloat_uint(uint32_t value) {
    float result;
    _Static_assert(sizeof(result) == sizeof(value), "bit reinterpretation requires a 32-bit float");
    memcpy(&result, &value, sizeof(result));
    return result;
}
/* btrc-runtime-helper:end __btrc_gpu_uintBitsToFloat_uint */

/* btrc-runtime-helper:begin __btrc_gpu_floatBitsToUint_float */
static inline uint32_t __btrc_gpu_floatBitsToUint_float(float value) {
    uint32_t result;
    _Static_assert(sizeof(result) == sizeof(value), "bit reinterpretation requires a 32-bit float");
    memcpy(&result, &value, sizeof(result));
    return result;
}
/* btrc-runtime-helper:end __btrc_gpu_floatBitsToUint_float */

/* btrc-runtime-helper:begin __btrc_gpu_require_element_size */
/* A typed GPU call binds an erased IGPUBuffer only when its elements have the
 * shader's size; on a mismatch the call raises its message. */
static inline void __btrc_gpu_require_element_size(int actual, int expected, const char* message) {
    if (actual != expected) __btrc_error_raise(message);
}
/* btrc-runtime-helper:end __btrc_gpu_require_element_size */

/* btrc-runtime-helper:begin __btrc_gpu_pack4x8unorm_Float4 */
static inline uint32_t __btrc_gpu_pack4x8unorm_Float4(btrc_Float4 value) {
    return __btrc_pack_unorm8_channels(value.x, value.y, value.z, value.w);
}
/* btrc-runtime-helper:end __btrc_gpu_pack4x8unorm_Float4 */

/* btrc-runtime-helper:begin __btrc_gpu_unpack4x8unorm_uint */
static inline btrc_Float4 __btrc_gpu_unpack4x8unorm_uint(uint32_t value) {
    return __btrc_gpu_make_Float4(
        __btrc_decode_unorm8(value, 0U), __btrc_decode_unorm8(value, 1U),
        __btrc_decode_unorm8(value, 2U), __btrc_decode_unorm8(value, 3U));
}
/* btrc-runtime-helper:end __btrc_gpu_unpack4x8unorm_uint */
