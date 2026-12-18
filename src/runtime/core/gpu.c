/* btrc-native-justification: abi — the GPU value records, float bit transfers and libm calls must match the C layouts and functions the GPU lowering emits until GpuValues.btrc owns them. */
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
/* btrc-runtime-helper:begin __btrc_gpu_discarded */
static inline BtrcGpuDiscarded* __btrc_gpu_discarded(void) {
    static _Thread_local BtrcGpuDiscarded storage;
    return &storage;
}
/* btrc-runtime-helper:end __btrc_gpu_discarded */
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
