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
typedef struct btrc_Matrix3x3 { btrc_Float3 columns[3]; } btrc_Matrix3x3;
typedef struct btrc_Matrix4x4 { btrc_Float4 columns[4]; } btrc_Matrix4x4;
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
/* btrc-runtime-helper:begin __btrc_gpu_add_Matrix3x3 */
static inline btrc_Matrix3x3 __btrc_gpu_add_Matrix3x3(btrc_Matrix3x3 a, btrc_Matrix3x3 b) {
    btrc_Matrix3x3 result;
    result.columns[0].x = a.columns[0].x + b.columns[0].x;
    result.columns[0].y = a.columns[0].y + b.columns[0].y;
    result.columns[0].z = a.columns[0].z + b.columns[0].z;
    result.columns[1].x = a.columns[1].x + b.columns[1].x;
    result.columns[1].y = a.columns[1].y + b.columns[1].y;
    result.columns[1].z = a.columns[1].z + b.columns[1].z;
    result.columns[2].x = a.columns[2].x + b.columns[2].x;
    result.columns[2].y = a.columns[2].y + b.columns[2].y;
    result.columns[2].z = a.columns[2].z + b.columns[2].z;
    return result;
}
/* btrc-runtime-helper:end __btrc_gpu_add_Matrix3x3 */
/* btrc-runtime-helper:begin __btrc_gpu_sub_Matrix3x3 */
static inline btrc_Matrix3x3 __btrc_gpu_sub_Matrix3x3(btrc_Matrix3x3 a, btrc_Matrix3x3 b) {
    btrc_Matrix3x3 result;
    result.columns[0].x = a.columns[0].x - b.columns[0].x;
    result.columns[0].y = a.columns[0].y - b.columns[0].y;
    result.columns[0].z = a.columns[0].z - b.columns[0].z;
    result.columns[1].x = a.columns[1].x - b.columns[1].x;
    result.columns[1].y = a.columns[1].y - b.columns[1].y;
    result.columns[1].z = a.columns[1].z - b.columns[1].z;
    result.columns[2].x = a.columns[2].x - b.columns[2].x;
    result.columns[2].y = a.columns[2].y - b.columns[2].y;
    result.columns[2].z = a.columns[2].z - b.columns[2].z;
    return result;
}
/* btrc-runtime-helper:end __btrc_gpu_sub_Matrix3x3 */
/* btrc-runtime-helper:begin __btrc_gpu_mul_Matrix3x3 */
/* The linear-algebra product; each element sums its products in column order. */
static inline btrc_Matrix3x3 __btrc_gpu_mul_Matrix3x3(btrc_Matrix3x3 a, btrc_Matrix3x3 b) {
    btrc_Matrix3x3 result;
    {
        float sum = a.columns[0].x * b.columns[0].x;
        float product1 = a.columns[1].x * b.columns[0].y;
        sum = sum + product1;
        float product2 = a.columns[2].x * b.columns[0].z;
        sum = sum + product2;
        result.columns[0].x = sum;
    }
    {
        float sum = a.columns[0].y * b.columns[0].x;
        float product1 = a.columns[1].y * b.columns[0].y;
        sum = sum + product1;
        float product2 = a.columns[2].y * b.columns[0].z;
        sum = sum + product2;
        result.columns[0].y = sum;
    }
    {
        float sum = a.columns[0].z * b.columns[0].x;
        float product1 = a.columns[1].z * b.columns[0].y;
        sum = sum + product1;
        float product2 = a.columns[2].z * b.columns[0].z;
        sum = sum + product2;
        result.columns[0].z = sum;
    }
    {
        float sum = a.columns[0].x * b.columns[1].x;
        float product1 = a.columns[1].x * b.columns[1].y;
        sum = sum + product1;
        float product2 = a.columns[2].x * b.columns[1].z;
        sum = sum + product2;
        result.columns[1].x = sum;
    }
    {
        float sum = a.columns[0].y * b.columns[1].x;
        float product1 = a.columns[1].y * b.columns[1].y;
        sum = sum + product1;
        float product2 = a.columns[2].y * b.columns[1].z;
        sum = sum + product2;
        result.columns[1].y = sum;
    }
    {
        float sum = a.columns[0].z * b.columns[1].x;
        float product1 = a.columns[1].z * b.columns[1].y;
        sum = sum + product1;
        float product2 = a.columns[2].z * b.columns[1].z;
        sum = sum + product2;
        result.columns[1].z = sum;
    }
    {
        float sum = a.columns[0].x * b.columns[2].x;
        float product1 = a.columns[1].x * b.columns[2].y;
        sum = sum + product1;
        float product2 = a.columns[2].x * b.columns[2].z;
        sum = sum + product2;
        result.columns[2].x = sum;
    }
    {
        float sum = a.columns[0].y * b.columns[2].x;
        float product1 = a.columns[1].y * b.columns[2].y;
        sum = sum + product1;
        float product2 = a.columns[2].y * b.columns[2].z;
        sum = sum + product2;
        result.columns[2].y = sum;
    }
    {
        float sum = a.columns[0].z * b.columns[2].x;
        float product1 = a.columns[1].z * b.columns[2].y;
        sum = sum + product1;
        float product2 = a.columns[2].z * b.columns[2].z;
        sum = sum + product2;
        result.columns[2].z = sum;
    }
    return result;
}
/* btrc-runtime-helper:end __btrc_gpu_mul_Matrix3x3 */
/* btrc-runtime-helper:begin __btrc_gpu_mulvec_Matrix3x3 */
/* Matrix times column vector. */
static inline btrc_Float3 __btrc_gpu_mulvec_Matrix3x3(btrc_Matrix3x3 m, btrc_Float3 v) {
    btrc_Float3 result;
    {
        float sum = m.columns[0].x * v.x;
        float product1 = m.columns[1].x * v.y;
        sum = sum + product1;
        float product2 = m.columns[2].x * v.z;
        sum = sum + product2;
        result.x = sum;
    }
    {
        float sum = m.columns[0].y * v.x;
        float product1 = m.columns[1].y * v.y;
        sum = sum + product1;
        float product2 = m.columns[2].y * v.z;
        sum = sum + product2;
        result.y = sum;
    }
    {
        float sum = m.columns[0].z * v.x;
        float product1 = m.columns[1].z * v.y;
        sum = sum + product1;
        float product2 = m.columns[2].z * v.z;
        sum = sum + product2;
        result.z = sum;
    }
    return result;
}
/* btrc-runtime-helper:end __btrc_gpu_mulvec_Matrix3x3 */
/* btrc-runtime-helper:begin __btrc_gpu_vecmul_Matrix3x3 */
/* Row vector times matrix. */
static inline btrc_Float3 __btrc_gpu_vecmul_Matrix3x3(btrc_Float3 v, btrc_Matrix3x3 m) {
    btrc_Float3 result;
    {
        float sum = v.x * m.columns[0].x;
        float product1 = v.y * m.columns[0].y;
        sum = sum + product1;
        float product2 = v.z * m.columns[0].z;
        sum = sum + product2;
        result.x = sum;
    }
    {
        float sum = v.x * m.columns[1].x;
        float product1 = v.y * m.columns[1].y;
        sum = sum + product1;
        float product2 = v.z * m.columns[1].z;
        sum = sum + product2;
        result.y = sum;
    }
    {
        float sum = v.x * m.columns[2].x;
        float product1 = v.y * m.columns[2].y;
        sum = sum + product1;
        float product2 = v.z * m.columns[2].z;
        sum = sum + product2;
        result.z = sum;
    }
    return result;
}
/* btrc-runtime-helper:end __btrc_gpu_vecmul_Matrix3x3 */
/* btrc-runtime-helper:begin __btrc_gpu_scale_Matrix3x3 */
static inline btrc_Matrix3x3 __btrc_gpu_scale_Matrix3x3(btrc_Matrix3x3 m, float s) {
    btrc_Matrix3x3 result;
    result.columns[0].x = m.columns[0].x * s;
    result.columns[0].y = m.columns[0].y * s;
    result.columns[0].z = m.columns[0].z * s;
    result.columns[1].x = m.columns[1].x * s;
    result.columns[1].y = m.columns[1].y * s;
    result.columns[1].z = m.columns[1].z * s;
    result.columns[2].x = m.columns[2].x * s;
    result.columns[2].y = m.columns[2].y * s;
    result.columns[2].z = m.columns[2].z * s;
    return result;
}
/* btrc-runtime-helper:end __btrc_gpu_scale_Matrix3x3 */
/* btrc-runtime-helper:begin __btrc_gpu_make_Matrix3x3 */
static inline btrc_Matrix3x3 __btrc_gpu_make_Matrix3x3(btrc_Float3 c0, btrc_Float3 c1, btrc_Float3 c2) {
    btrc_Matrix3x3 result;
    result.columns[0] = c0;
    result.columns[1] = c1;
    result.columns[2] = c2;
    return result;
}
/* btrc-runtime-helper:end __btrc_gpu_make_Matrix3x3 */
/* btrc-runtime-helper:begin __btrc_gpu_splat_Matrix3x3 */
/* s on the diagonal, zero elsewhere. */
static inline btrc_Matrix3x3 __btrc_gpu_splat_Matrix3x3(float s) {
    btrc_Matrix3x3 result;
    result.columns[0].x = s;
    result.columns[0].y = 0.0f;
    result.columns[0].z = 0.0f;
    result.columns[1].x = 0.0f;
    result.columns[1].y = s;
    result.columns[1].z = 0.0f;
    result.columns[2].x = 0.0f;
    result.columns[2].y = 0.0f;
    result.columns[2].z = s;
    return result;
}
/* btrc-runtime-helper:end __btrc_gpu_splat_Matrix3x3 */
/* btrc-runtime-helper:begin __btrc_gpu_get_Matrix3x3 */
/* Column c; zero outside the matrix. */
static inline btrc_Float3 __btrc_gpu_get_Matrix3x3(btrc_Matrix3x3 m, int64_t c) {
    btrc_Float3 zero;
    if (c >= 0 && c < 3) {
        return m.columns[c];
    }
    zero.x = 0.0f;
    zero.y = 0.0f;
    zero.z = 0.0f;
    return zero;
}
/* btrc-runtime-helper:end __btrc_gpu_get_Matrix3x3 */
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
/* btrc-runtime-helper:begin __btrc_gpu_transpose_Matrix3x3 */
static inline btrc_Matrix3x3 __btrc_gpu_transpose_Matrix3x3(btrc_Matrix3x3 m) {
    btrc_Matrix3x3 result;
    result.columns[0].x = m.columns[0].x;
    result.columns[0].y = m.columns[1].x;
    result.columns[0].z = m.columns[2].x;
    result.columns[1].x = m.columns[0].y;
    result.columns[1].y = m.columns[1].y;
    result.columns[1].z = m.columns[2].y;
    result.columns[2].x = m.columns[0].z;
    result.columns[2].y = m.columns[1].z;
    result.columns[2].z = m.columns[2].z;
    return result;
}
/* btrc-runtime-helper:end __btrc_gpu_transpose_Matrix3x3 */
/* btrc-runtime-helper:begin __btrc_gpu_add_Matrix4x4 */
static inline btrc_Matrix4x4 __btrc_gpu_add_Matrix4x4(btrc_Matrix4x4 a, btrc_Matrix4x4 b) {
    btrc_Matrix4x4 result;
    result.columns[0].x = a.columns[0].x + b.columns[0].x;
    result.columns[0].y = a.columns[0].y + b.columns[0].y;
    result.columns[0].z = a.columns[0].z + b.columns[0].z;
    result.columns[0].w = a.columns[0].w + b.columns[0].w;
    result.columns[1].x = a.columns[1].x + b.columns[1].x;
    result.columns[1].y = a.columns[1].y + b.columns[1].y;
    result.columns[1].z = a.columns[1].z + b.columns[1].z;
    result.columns[1].w = a.columns[1].w + b.columns[1].w;
    result.columns[2].x = a.columns[2].x + b.columns[2].x;
    result.columns[2].y = a.columns[2].y + b.columns[2].y;
    result.columns[2].z = a.columns[2].z + b.columns[2].z;
    result.columns[2].w = a.columns[2].w + b.columns[2].w;
    result.columns[3].x = a.columns[3].x + b.columns[3].x;
    result.columns[3].y = a.columns[3].y + b.columns[3].y;
    result.columns[3].z = a.columns[3].z + b.columns[3].z;
    result.columns[3].w = a.columns[3].w + b.columns[3].w;
    return result;
}
/* btrc-runtime-helper:end __btrc_gpu_add_Matrix4x4 */
/* btrc-runtime-helper:begin __btrc_gpu_sub_Matrix4x4 */
static inline btrc_Matrix4x4 __btrc_gpu_sub_Matrix4x4(btrc_Matrix4x4 a, btrc_Matrix4x4 b) {
    btrc_Matrix4x4 result;
    result.columns[0].x = a.columns[0].x - b.columns[0].x;
    result.columns[0].y = a.columns[0].y - b.columns[0].y;
    result.columns[0].z = a.columns[0].z - b.columns[0].z;
    result.columns[0].w = a.columns[0].w - b.columns[0].w;
    result.columns[1].x = a.columns[1].x - b.columns[1].x;
    result.columns[1].y = a.columns[1].y - b.columns[1].y;
    result.columns[1].z = a.columns[1].z - b.columns[1].z;
    result.columns[1].w = a.columns[1].w - b.columns[1].w;
    result.columns[2].x = a.columns[2].x - b.columns[2].x;
    result.columns[2].y = a.columns[2].y - b.columns[2].y;
    result.columns[2].z = a.columns[2].z - b.columns[2].z;
    result.columns[2].w = a.columns[2].w - b.columns[2].w;
    result.columns[3].x = a.columns[3].x - b.columns[3].x;
    result.columns[3].y = a.columns[3].y - b.columns[3].y;
    result.columns[3].z = a.columns[3].z - b.columns[3].z;
    result.columns[3].w = a.columns[3].w - b.columns[3].w;
    return result;
}
/* btrc-runtime-helper:end __btrc_gpu_sub_Matrix4x4 */
/* btrc-runtime-helper:begin __btrc_gpu_mul_Matrix4x4 */
/* The linear-algebra product; each element sums its products in column order. */
static inline btrc_Matrix4x4 __btrc_gpu_mul_Matrix4x4(btrc_Matrix4x4 a, btrc_Matrix4x4 b) {
    btrc_Matrix4x4 result;
    {
        float sum = a.columns[0].x * b.columns[0].x;
        float product1 = a.columns[1].x * b.columns[0].y;
        sum = sum + product1;
        float product2 = a.columns[2].x * b.columns[0].z;
        sum = sum + product2;
        float product3 = a.columns[3].x * b.columns[0].w;
        sum = sum + product3;
        result.columns[0].x = sum;
    }
    {
        float sum = a.columns[0].y * b.columns[0].x;
        float product1 = a.columns[1].y * b.columns[0].y;
        sum = sum + product1;
        float product2 = a.columns[2].y * b.columns[0].z;
        sum = sum + product2;
        float product3 = a.columns[3].y * b.columns[0].w;
        sum = sum + product3;
        result.columns[0].y = sum;
    }
    {
        float sum = a.columns[0].z * b.columns[0].x;
        float product1 = a.columns[1].z * b.columns[0].y;
        sum = sum + product1;
        float product2 = a.columns[2].z * b.columns[0].z;
        sum = sum + product2;
        float product3 = a.columns[3].z * b.columns[0].w;
        sum = sum + product3;
        result.columns[0].z = sum;
    }
    {
        float sum = a.columns[0].w * b.columns[0].x;
        float product1 = a.columns[1].w * b.columns[0].y;
        sum = sum + product1;
        float product2 = a.columns[2].w * b.columns[0].z;
        sum = sum + product2;
        float product3 = a.columns[3].w * b.columns[0].w;
        sum = sum + product3;
        result.columns[0].w = sum;
    }
    {
        float sum = a.columns[0].x * b.columns[1].x;
        float product1 = a.columns[1].x * b.columns[1].y;
        sum = sum + product1;
        float product2 = a.columns[2].x * b.columns[1].z;
        sum = sum + product2;
        float product3 = a.columns[3].x * b.columns[1].w;
        sum = sum + product3;
        result.columns[1].x = sum;
    }
    {
        float sum = a.columns[0].y * b.columns[1].x;
        float product1 = a.columns[1].y * b.columns[1].y;
        sum = sum + product1;
        float product2 = a.columns[2].y * b.columns[1].z;
        sum = sum + product2;
        float product3 = a.columns[3].y * b.columns[1].w;
        sum = sum + product3;
        result.columns[1].y = sum;
    }
    {
        float sum = a.columns[0].z * b.columns[1].x;
        float product1 = a.columns[1].z * b.columns[1].y;
        sum = sum + product1;
        float product2 = a.columns[2].z * b.columns[1].z;
        sum = sum + product2;
        float product3 = a.columns[3].z * b.columns[1].w;
        sum = sum + product3;
        result.columns[1].z = sum;
    }
    {
        float sum = a.columns[0].w * b.columns[1].x;
        float product1 = a.columns[1].w * b.columns[1].y;
        sum = sum + product1;
        float product2 = a.columns[2].w * b.columns[1].z;
        sum = sum + product2;
        float product3 = a.columns[3].w * b.columns[1].w;
        sum = sum + product3;
        result.columns[1].w = sum;
    }
    {
        float sum = a.columns[0].x * b.columns[2].x;
        float product1 = a.columns[1].x * b.columns[2].y;
        sum = sum + product1;
        float product2 = a.columns[2].x * b.columns[2].z;
        sum = sum + product2;
        float product3 = a.columns[3].x * b.columns[2].w;
        sum = sum + product3;
        result.columns[2].x = sum;
    }
    {
        float sum = a.columns[0].y * b.columns[2].x;
        float product1 = a.columns[1].y * b.columns[2].y;
        sum = sum + product1;
        float product2 = a.columns[2].y * b.columns[2].z;
        sum = sum + product2;
        float product3 = a.columns[3].y * b.columns[2].w;
        sum = sum + product3;
        result.columns[2].y = sum;
    }
    {
        float sum = a.columns[0].z * b.columns[2].x;
        float product1 = a.columns[1].z * b.columns[2].y;
        sum = sum + product1;
        float product2 = a.columns[2].z * b.columns[2].z;
        sum = sum + product2;
        float product3 = a.columns[3].z * b.columns[2].w;
        sum = sum + product3;
        result.columns[2].z = sum;
    }
    {
        float sum = a.columns[0].w * b.columns[2].x;
        float product1 = a.columns[1].w * b.columns[2].y;
        sum = sum + product1;
        float product2 = a.columns[2].w * b.columns[2].z;
        sum = sum + product2;
        float product3 = a.columns[3].w * b.columns[2].w;
        sum = sum + product3;
        result.columns[2].w = sum;
    }
    {
        float sum = a.columns[0].x * b.columns[3].x;
        float product1 = a.columns[1].x * b.columns[3].y;
        sum = sum + product1;
        float product2 = a.columns[2].x * b.columns[3].z;
        sum = sum + product2;
        float product3 = a.columns[3].x * b.columns[3].w;
        sum = sum + product3;
        result.columns[3].x = sum;
    }
    {
        float sum = a.columns[0].y * b.columns[3].x;
        float product1 = a.columns[1].y * b.columns[3].y;
        sum = sum + product1;
        float product2 = a.columns[2].y * b.columns[3].z;
        sum = sum + product2;
        float product3 = a.columns[3].y * b.columns[3].w;
        sum = sum + product3;
        result.columns[3].y = sum;
    }
    {
        float sum = a.columns[0].z * b.columns[3].x;
        float product1 = a.columns[1].z * b.columns[3].y;
        sum = sum + product1;
        float product2 = a.columns[2].z * b.columns[3].z;
        sum = sum + product2;
        float product3 = a.columns[3].z * b.columns[3].w;
        sum = sum + product3;
        result.columns[3].z = sum;
    }
    {
        float sum = a.columns[0].w * b.columns[3].x;
        float product1 = a.columns[1].w * b.columns[3].y;
        sum = sum + product1;
        float product2 = a.columns[2].w * b.columns[3].z;
        sum = sum + product2;
        float product3 = a.columns[3].w * b.columns[3].w;
        sum = sum + product3;
        result.columns[3].w = sum;
    }
    return result;
}
/* btrc-runtime-helper:end __btrc_gpu_mul_Matrix4x4 */
/* btrc-runtime-helper:begin __btrc_gpu_mulvec_Matrix4x4 */
/* Matrix times column vector. */
static inline btrc_Float4 __btrc_gpu_mulvec_Matrix4x4(btrc_Matrix4x4 m, btrc_Float4 v) {
    btrc_Float4 result;
    {
        float sum = m.columns[0].x * v.x;
        float product1 = m.columns[1].x * v.y;
        sum = sum + product1;
        float product2 = m.columns[2].x * v.z;
        sum = sum + product2;
        float product3 = m.columns[3].x * v.w;
        sum = sum + product3;
        result.x = sum;
    }
    {
        float sum = m.columns[0].y * v.x;
        float product1 = m.columns[1].y * v.y;
        sum = sum + product1;
        float product2 = m.columns[2].y * v.z;
        sum = sum + product2;
        float product3 = m.columns[3].y * v.w;
        sum = sum + product3;
        result.y = sum;
    }
    {
        float sum = m.columns[0].z * v.x;
        float product1 = m.columns[1].z * v.y;
        sum = sum + product1;
        float product2 = m.columns[2].z * v.z;
        sum = sum + product2;
        float product3 = m.columns[3].z * v.w;
        sum = sum + product3;
        result.z = sum;
    }
    {
        float sum = m.columns[0].w * v.x;
        float product1 = m.columns[1].w * v.y;
        sum = sum + product1;
        float product2 = m.columns[2].w * v.z;
        sum = sum + product2;
        float product3 = m.columns[3].w * v.w;
        sum = sum + product3;
        result.w = sum;
    }
    return result;
}
/* btrc-runtime-helper:end __btrc_gpu_mulvec_Matrix4x4 */
/* btrc-runtime-helper:begin __btrc_gpu_vecmul_Matrix4x4 */
/* Row vector times matrix. */
static inline btrc_Float4 __btrc_gpu_vecmul_Matrix4x4(btrc_Float4 v, btrc_Matrix4x4 m) {
    btrc_Float4 result;
    {
        float sum = v.x * m.columns[0].x;
        float product1 = v.y * m.columns[0].y;
        sum = sum + product1;
        float product2 = v.z * m.columns[0].z;
        sum = sum + product2;
        float product3 = v.w * m.columns[0].w;
        sum = sum + product3;
        result.x = sum;
    }
    {
        float sum = v.x * m.columns[1].x;
        float product1 = v.y * m.columns[1].y;
        sum = sum + product1;
        float product2 = v.z * m.columns[1].z;
        sum = sum + product2;
        float product3 = v.w * m.columns[1].w;
        sum = sum + product3;
        result.y = sum;
    }
    {
        float sum = v.x * m.columns[2].x;
        float product1 = v.y * m.columns[2].y;
        sum = sum + product1;
        float product2 = v.z * m.columns[2].z;
        sum = sum + product2;
        float product3 = v.w * m.columns[2].w;
        sum = sum + product3;
        result.z = sum;
    }
    {
        float sum = v.x * m.columns[3].x;
        float product1 = v.y * m.columns[3].y;
        sum = sum + product1;
        float product2 = v.z * m.columns[3].z;
        sum = sum + product2;
        float product3 = v.w * m.columns[3].w;
        sum = sum + product3;
        result.w = sum;
    }
    return result;
}
/* btrc-runtime-helper:end __btrc_gpu_vecmul_Matrix4x4 */
/* btrc-runtime-helper:begin __btrc_gpu_scale_Matrix4x4 */
static inline btrc_Matrix4x4 __btrc_gpu_scale_Matrix4x4(btrc_Matrix4x4 m, float s) {
    btrc_Matrix4x4 result;
    result.columns[0].x = m.columns[0].x * s;
    result.columns[0].y = m.columns[0].y * s;
    result.columns[0].z = m.columns[0].z * s;
    result.columns[0].w = m.columns[0].w * s;
    result.columns[1].x = m.columns[1].x * s;
    result.columns[1].y = m.columns[1].y * s;
    result.columns[1].z = m.columns[1].z * s;
    result.columns[1].w = m.columns[1].w * s;
    result.columns[2].x = m.columns[2].x * s;
    result.columns[2].y = m.columns[2].y * s;
    result.columns[2].z = m.columns[2].z * s;
    result.columns[2].w = m.columns[2].w * s;
    result.columns[3].x = m.columns[3].x * s;
    result.columns[3].y = m.columns[3].y * s;
    result.columns[3].z = m.columns[3].z * s;
    result.columns[3].w = m.columns[3].w * s;
    return result;
}
/* btrc-runtime-helper:end __btrc_gpu_scale_Matrix4x4 */
/* btrc-runtime-helper:begin __btrc_gpu_make_Matrix4x4 */
static inline btrc_Matrix4x4 __btrc_gpu_make_Matrix4x4(btrc_Float4 c0, btrc_Float4 c1, btrc_Float4 c2, btrc_Float4 c3) {
    btrc_Matrix4x4 result;
    result.columns[0] = c0;
    result.columns[1] = c1;
    result.columns[2] = c2;
    result.columns[3] = c3;
    return result;
}
/* btrc-runtime-helper:end __btrc_gpu_make_Matrix4x4 */
/* btrc-runtime-helper:begin __btrc_gpu_splat_Matrix4x4 */
/* s on the diagonal, zero elsewhere. */
static inline btrc_Matrix4x4 __btrc_gpu_splat_Matrix4x4(float s) {
    btrc_Matrix4x4 result;
    result.columns[0].x = s;
    result.columns[0].y = 0.0f;
    result.columns[0].z = 0.0f;
    result.columns[0].w = 0.0f;
    result.columns[1].x = 0.0f;
    result.columns[1].y = s;
    result.columns[1].z = 0.0f;
    result.columns[1].w = 0.0f;
    result.columns[2].x = 0.0f;
    result.columns[2].y = 0.0f;
    result.columns[2].z = s;
    result.columns[2].w = 0.0f;
    result.columns[3].x = 0.0f;
    result.columns[3].y = 0.0f;
    result.columns[3].z = 0.0f;
    result.columns[3].w = s;
    return result;
}
/* btrc-runtime-helper:end __btrc_gpu_splat_Matrix4x4 */
/* btrc-runtime-helper:begin __btrc_gpu_get_Matrix4x4 */
/* Column c; zero outside the matrix. */
static inline btrc_Float4 __btrc_gpu_get_Matrix4x4(btrc_Matrix4x4 m, int64_t c) {
    btrc_Float4 zero;
    if (c >= 0 && c < 4) {
        return m.columns[c];
    }
    zero.x = 0.0f;
    zero.y = 0.0f;
    zero.z = 0.0f;
    zero.w = 0.0f;
    return zero;
}
/* btrc-runtime-helper:end __btrc_gpu_get_Matrix4x4 */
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
/* btrc-runtime-helper:begin __btrc_gpu_transpose_Matrix4x4 */
static inline btrc_Matrix4x4 __btrc_gpu_transpose_Matrix4x4(btrc_Matrix4x4 m) {
    btrc_Matrix4x4 result;
    result.columns[0].x = m.columns[0].x;
    result.columns[0].y = m.columns[1].x;
    result.columns[0].z = m.columns[2].x;
    result.columns[0].w = m.columns[3].x;
    result.columns[1].x = m.columns[0].y;
    result.columns[1].y = m.columns[1].y;
    result.columns[1].z = m.columns[2].y;
    result.columns[1].w = m.columns[3].y;
    result.columns[2].x = m.columns[0].z;
    result.columns[2].y = m.columns[1].z;
    result.columns[2].z = m.columns[2].z;
    result.columns[2].w = m.columns[3].z;
    result.columns[3].x = m.columns[0].w;
    result.columns[3].y = m.columns[1].w;
    result.columns[3].z = m.columns[2].w;
    result.columns[3].w = m.columns[3].w;
    return result;
}
/* btrc-runtime-helper:end __btrc_gpu_transpose_Matrix4x4 */
/* btrc-runtime-helper:begin __btrc_gpu_resize_Matrix3x3 */
/* The upper-left 3x3 of a 4x4 matrix. */
static inline btrc_Matrix3x3 __btrc_gpu_resize_Matrix3x3(btrc_Matrix4x4 m) {
    btrc_Matrix3x3 result;
    result.columns[0].x = m.columns[0].x;
    result.columns[0].y = m.columns[0].y;
    result.columns[0].z = m.columns[0].z;
    result.columns[1].x = m.columns[1].x;
    result.columns[1].y = m.columns[1].y;
    result.columns[1].z = m.columns[1].z;
    result.columns[2].x = m.columns[2].x;
    result.columns[2].y = m.columns[2].y;
    result.columns[2].z = m.columns[2].z;
    return result;
}
/* btrc-runtime-helper:end __btrc_gpu_resize_Matrix3x3 */
/* btrc-runtime-helper:begin __btrc_gpu_determinant_Matrix3x3 */
/* Laplace expansion along row 0, element m[c][r] = m.columns[c] component r. */
static inline float __btrc_gpu_determinant_Matrix3x3(btrc_Matrix3x3 m) {
    float t1 = m.columns[1].y * m.columns[2].z;
    float t2 = m.columns[2].y * m.columns[1].z;
    float t3 = t1 - t2;
    float t4 = m.columns[0].x * t3;
    float t5 = m.columns[0].y * m.columns[2].z;
    float t6 = m.columns[2].y * m.columns[0].z;
    float t7 = t5 - t6;
    float t8 = m.columns[1].x * t7;
    float t9 = t4 - t8;
    float t10 = m.columns[0].y * m.columns[1].z;
    float t11 = m.columns[1].y * m.columns[0].z;
    float t12 = t10 - t11;
    float t13 = m.columns[2].x * t12;
    float t14 = t9 + t13;
    return t14;
}
/* btrc-runtime-helper:end __btrc_gpu_determinant_Matrix3x3 */
/* btrc-runtime-helper:begin __btrc_gpu_determinant_Matrix4x4 */
/* Laplace expansion along row 0, element m[c][r] = m.columns[c] component r. */
static inline float __btrc_gpu_determinant_Matrix4x4(btrc_Matrix4x4 m) {
    float t1 = m.columns[2].z * m.columns[3].w;
    float t2 = m.columns[3].z * m.columns[2].w;
    float t3 = t1 - t2;
    float t4 = m.columns[1].y * t3;
    float t5 = m.columns[1].z * m.columns[3].w;
    float t6 = m.columns[3].z * m.columns[1].w;
    float t7 = t5 - t6;
    float t8 = m.columns[2].y * t7;
    float t9 = t4 - t8;
    float t10 = m.columns[1].z * m.columns[2].w;
    float t11 = m.columns[2].z * m.columns[1].w;
    float t12 = t10 - t11;
    float t13 = m.columns[3].y * t12;
    float t14 = t9 + t13;
    float t15 = m.columns[0].x * t14;
    float t16 = m.columns[2].z * m.columns[3].w;
    float t17 = m.columns[3].z * m.columns[2].w;
    float t18 = t16 - t17;
    float t19 = m.columns[0].y * t18;
    float t20 = m.columns[0].z * m.columns[3].w;
    float t21 = m.columns[3].z * m.columns[0].w;
    float t22 = t20 - t21;
    float t23 = m.columns[2].y * t22;
    float t24 = t19 - t23;
    float t25 = m.columns[0].z * m.columns[2].w;
    float t26 = m.columns[2].z * m.columns[0].w;
    float t27 = t25 - t26;
    float t28 = m.columns[3].y * t27;
    float t29 = t24 + t28;
    float t30 = m.columns[1].x * t29;
    float t31 = t15 - t30;
    float t32 = m.columns[1].z * m.columns[3].w;
    float t33 = m.columns[3].z * m.columns[1].w;
    float t34 = t32 - t33;
    float t35 = m.columns[0].y * t34;
    float t36 = m.columns[0].z * m.columns[3].w;
    float t37 = m.columns[3].z * m.columns[0].w;
    float t38 = t36 - t37;
    float t39 = m.columns[1].y * t38;
    float t40 = t35 - t39;
    float t41 = m.columns[0].z * m.columns[1].w;
    float t42 = m.columns[1].z * m.columns[0].w;
    float t43 = t41 - t42;
    float t44 = m.columns[3].y * t43;
    float t45 = t40 + t44;
    float t46 = m.columns[2].x * t45;
    float t47 = t31 + t46;
    float t48 = m.columns[1].z * m.columns[2].w;
    float t49 = m.columns[2].z * m.columns[1].w;
    float t50 = t48 - t49;
    float t51 = m.columns[0].y * t50;
    float t52 = m.columns[0].z * m.columns[2].w;
    float t53 = m.columns[2].z * m.columns[0].w;
    float t54 = t52 - t53;
    float t55 = m.columns[1].y * t54;
    float t56 = t51 - t55;
    float t57 = m.columns[0].z * m.columns[1].w;
    float t58 = m.columns[1].z * m.columns[0].w;
    float t59 = t57 - t58;
    float t60 = m.columns[2].y * t59;
    float t61 = t56 + t60;
    float t62 = m.columns[3].x * t61;
    float t63 = t47 - t62;
    return t63;
}
/* btrc-runtime-helper:end __btrc_gpu_determinant_Matrix4x4 */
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
