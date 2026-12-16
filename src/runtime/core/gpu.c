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
typedef BtrcGpuFloat16 btrc_Float16;
typedef BtrcGpuBFloat16 btrc_BFloat16;
/* btrc-runtime-helper:end __btrc_gpu_value_types */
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
/* Bind the platform float ABI directly. A vector intrinsic can remove
 * every scalar call from a translation unit. */
#define __btrc_gpu_abs_float fabsf
/* btrc-runtime-helper:end __btrc_gpu_abs_float */
/* btrc-runtime-helper:begin __btrc_gpu_min_float */
#define __btrc_gpu_min_float fminf
/* btrc-runtime-helper:end __btrc_gpu_min_float */
/* btrc-runtime-helper:begin __btrc_gpu_max_float */
#define __btrc_gpu_max_float fmaxf
/* btrc-runtime-helper:end __btrc_gpu_max_float */
/* btrc-runtime-helper:begin __btrc_gpu_floor_float */
#define __btrc_gpu_floor_float floorf
/* btrc-runtime-helper:end __btrc_gpu_floor_float */
/* btrc-runtime-helper:begin __btrc_gpu_ceil_float */
#define __btrc_gpu_ceil_float ceilf
/* btrc-runtime-helper:end __btrc_gpu_ceil_float */
/* btrc-runtime-helper:begin __btrc_gpu_round_float */
#define __btrc_gpu_round_float roundf
/* btrc-runtime-helper:end __btrc_gpu_round_float */
/* btrc-runtime-helper:begin __btrc_gpu_trunc_float */
#define __btrc_gpu_trunc_float truncf
/* btrc-runtime-helper:end __btrc_gpu_trunc_float */
/* btrc-runtime-helper:begin __btrc_gpu_sqrt_float */
#define __btrc_gpu_sqrt_float sqrtf
/* btrc-runtime-helper:end __btrc_gpu_sqrt_float */
/* btrc-runtime-helper:begin __btrc_gpu_exp_float */
#define __btrc_gpu_exp_float expf
/* btrc-runtime-helper:end __btrc_gpu_exp_float */
/* btrc-runtime-helper:begin __btrc_gpu_exp2_float */
#define __btrc_gpu_exp2_float exp2f
/* btrc-runtime-helper:end __btrc_gpu_exp2_float */
/* btrc-runtime-helper:begin __btrc_gpu_log_float */
#define __btrc_gpu_log_float logf
/* btrc-runtime-helper:end __btrc_gpu_log_float */
/* btrc-runtime-helper:begin __btrc_gpu_log2_float */
#define __btrc_gpu_log2_float log2f
/* btrc-runtime-helper:end __btrc_gpu_log2_float */
/* btrc-runtime-helper:begin __btrc_gpu_pow_float */
#define __btrc_gpu_pow_float powf
/* btrc-runtime-helper:end __btrc_gpu_pow_float */
/* btrc-runtime-helper:begin __btrc_gpu_sin_float */
#define __btrc_gpu_sin_float sinf
/* btrc-runtime-helper:end __btrc_gpu_sin_float */
/* btrc-runtime-helper:begin __btrc_gpu_cos_float */
#define __btrc_gpu_cos_float cosf
/* btrc-runtime-helper:end __btrc_gpu_cos_float */
/* btrc-runtime-helper:begin __btrc_gpu_tan_float */
#define __btrc_gpu_tan_float tanf
/* btrc-runtime-helper:end __btrc_gpu_tan_float */
/* btrc-runtime-helper:begin __btrc_gpu_asin_float */
#define __btrc_gpu_asin_float asinf
/* btrc-runtime-helper:end __btrc_gpu_asin_float */
/* btrc-runtime-helper:begin __btrc_gpu_acos_float */
#define __btrc_gpu_acos_float acosf
/* btrc-runtime-helper:end __btrc_gpu_acos_float */
/* btrc-runtime-helper:begin __btrc_gpu_atan_float */
#define __btrc_gpu_atan_float atanf
/* btrc-runtime-helper:end __btrc_gpu_atan_float */
/* btrc-runtime-helper:begin __btrc_gpu_atan2_float */
#define __btrc_gpu_atan2_float atan2f
/* btrc-runtime-helper:end __btrc_gpu_atan2_float */
/* btrc-runtime-helper:begin __btrc_gpu_sinh_float */
#define __btrc_gpu_sinh_float sinhf
/* btrc-runtime-helper:end __btrc_gpu_sinh_float */
/* btrc-runtime-helper:begin __btrc_gpu_cosh_float */
#define __btrc_gpu_cosh_float coshf
/* btrc-runtime-helper:end __btrc_gpu_cosh_float */
/* btrc-runtime-helper:begin __btrc_gpu_tanh_float */
#define __btrc_gpu_tanh_float tanhf
/* btrc-runtime-helper:end __btrc_gpu_tanh_float */
/* btrc-runtime-helper:begin __btrc_gpu_fma_float */
#define __btrc_gpu_fma_float fmaf
/* btrc-runtime-helper:end __btrc_gpu_fma_float */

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
