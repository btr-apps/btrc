#include <metal_stdlib>

using namespace metal;

struct Pair {
    float weights[2];
    bool on;
    uchar code;
};

struct everything_GpuUniforms {
    uint btrc_dispatch[4];
    uint btrc_length_values;
    float4x4 camera;
};

static void bump(float amount) {
    return;
}

kernel void btrc_everything(
    constant everything_GpuUniforms& uniforms [[buffer(0)]],
    device Pair* values [[buffer(1)]],
    texture2d_array<float> layers [[texture(2)]],
    sampler __layers_sampler [[sampler(3)]],
    texture3d<float> volume [[texture(4)]],
    sampler __volume_sampler [[sampler(5)]],
    texture2d<float> plain [[texture(6)]],
    sampler nearest [[sampler(7)]],
    texture2d<uint, access::read_write> counts [[texture(8)]],
    device atomic_uint* cells [[buffer(9)]],
    texture2d<int> labels [[texture(10)]],
    uint3 __global_id [[thread_position_in_grid]],
    uint3 __group_id [[threadgroup_position_in_grid]]) {
    threadgroup atomic_int counters[64];
    float grid[2];
    Pair packed;
    const uint __v3 = __global_id.x;
    const int __v4 = int(__v3);
    const float __v5 = float(__v3);
    const float3 __v6 = float3(__v5);
    const int3 __v7 = int3(__v4);
    const bool __v8 = false;
    const uchar __v9 = 200u;
    const int __v10 = (-2147483647 - 1);
    const long __v11 = (-9223372036854775807L - 1L);
    const long __v12 = 5000000000L;
    const ulong __v13 = 18446744073709551615ul;
    const float __v14 = INFINITY;
    const float __v15 = -INFINITY;
    const float __v16 = NAN;
    const float __v17 = -0x0p+0f;
    const half __v18 = half(0x1.8p+0f);
    const bfloat __v19 = bfloat(0x1p-2f);
    const float __v20 = -__v5;
    const int __v21 = int(-uint(__v4));
    const int3 __v22 = int3(-uint3(__v7));
    const bool __v23 = true;
    const bool __v24 = !__v23;
    const uint __v25 = ~__v3;
    const int __v26 = 7;
    const int __v27 = int(uint(__v4) - uint(__v26));
    const int3 __v28 = int3(uint3(__v7) + uint3(__v7));
    const long __v29 = long(ulong(__v12) * ulong(__v12));
    const float __v30 = 0x1p+1f;
    const float __v31 = __v5 / __v30;
    const float __v32 = 0x1.8p+1f;
    const float __v33 = fmod(__v5, __v32);
    const int __v34 = 3;
    const int __v35 = __v4 % __v34;
    const uint __v36 = 4294967295u;
    const uint __v37 = simd_broadcast_first(__v36) / __v3;
    const int __v38 = -7;
    const int __v39 = simd_broadcast_first(__v38) % __v4;
    const uint __v40 = 1u;
    const uint __v41 = __v3 | __v40;
    const uint __v42 = 1u;
    const uint __v43 = __v3 ^ __v42;
    const uint __v44 = 3u;
    const uint __v45 = __v3 << __v44;
    const int __v46 = 1;
    const int __v47 = __v4 >> __v46;
    const bool __v48 = __v24 && __v24;
    const bool __v49 = all(__v6 == __v6);
    const bool __v50 = any(__v7 != __v7);
    const bool __v51 = __v5 != __v5;
    const bool __v52 = __v5 < __v5;
    const bool __v53 = __v4 > __v4;
    const float3 __v54 = __v24 ? __v6 : __v6;
    const uint __v55 = as_type<uint>(__v5);
    const float __v56 = as_type<float>(__v55);
    const bool __v57 = bool(__v3);
    const int3 __v58 = int3(__v6);
    const ulong __v59 = ulong(__v3);
    const float4x4 __v61 = uniforms.camera;
    const float3x3 __v62 = float3x3(__v61[0].xyz, __v61[1].xyz, __v61[2].xyz);
    const float3x3 __v63 = __v62 * __v62;
    const float3 __v64 = __v62 * __v6;
    const float3 __v65 = __v6 * __v62;
    const float3x3 __v66 = __v62 + __v62;
    const float3x3 __v67 = float3x3(__v6, __v6, __v6);
    const float3 __v68 = __v62[1];
    const float3x3 __v69 = transpose(__v62);
    const float __v70 = determinant(__v62);
    const float __v71[2] = {__v5, __v5};
    grid[0] = __v71[0];
    grid[1] = __v71[1];
    const float __v74[2] = {grid[0], grid[1]};
    const float __v75 = __v71[1];
    const uchar __v76 = 3u;
    const Pair __v77 = Pair{{__v71[0], __v71[1]}, __v24, __v76};
    packed = __v77;
    const float __v79[2] = {__v77.weights[0], __v77.weights[1]};
    const bool __v80 = __v77.on;
    const float2 __v81 = __v6.zx;
    const float4 __v82 = __v6.xxzz;
    const int __v84 = 1;
    const float __v86 = grid[__v84];
    const float __v90 = packed.weights[__v4];
    values[__v3] = __v77;
    bump(__v5);
    const float __v92 = abs(__v5);
    const float __v93 = sign(__v5);
    const float __v94 = floor(__v5);
    const float __v95 = ceil(__v5);
    const float __v96 = round(__v5);
    const float __v97 = trunc(__v5);
    const float __v98 = fract(__v5);
    const float __v99 = sqrt(__v5);
    const float __v100 = rsqrt(__v5);
    const float __v101 = exp(__v5);
    const float __v102 = exp2(__v5);
    const float3 __v103 = log(__v6);
    const float3 __v104 = log2(__v6);
    const float3 __v105 = sin(__v6);
    const float3 __v106 = cos(__v6);
    const float3 __v107 = tan(__v6);
    const float3 __v108 = asin(__v6);
    const float3 __v109 = acos(__v6);
    const float3 __v110 = atan(__v6);
    const float3 __v111 = sinh(__v6);
    const float3 __v112 = cosh(__v6);
    const float3 __v113 = tanh(__v6);
    const float3 __v114 = saturate(__v6);
    const float __v115 = pow(__v5, __v5);
    const float __v116 = atan2(__v5, __v5);
    const float __v117 = step(__v5, __v5);
    const float __v118 = min(__v5, __v5);
    const float __v119 = max(__v5, __v5);
    const float __v120 = fabs(__v5 - __v5);
    const float __v121 = __v5 * __v5;
    const float __v122 = __v5 - 2.0f * (__v5 * __v5) * __v5;
    const float __v123 = fabs(__v5);
    const float __v124 = __v5 / fabs(__v5);
    const float __v125 = clamp(__v5, __v5, __v5);
    const float3 __v126 = mix(__v6, __v6, __v6);
    const float3 __v127 = mix(__v6, __v6, __v5);
    const float3 __v128 = smoothstep(__v6, __v6, __v6);
    const float3 __v129 = fma(__v6, __v6, __v6);
    const float __v130 = dot(__v6, __v6);
    const float3 __v131 = cross(__v6, __v6);
    const float __v132 = length(__v6);
    const float __v133 = distance(__v6, __v6);
    const float3 __v134 = normalize(__v6);
    const float3 __v135 = reflect(__v6, __v6);
    const bool __v136 = isnan(__v5);
    const bool __v137 = isinf(__v5);
    const uint __v138 = popcount(__v3);
    const uint __v139 = reverse_bits(__v3);
    const int __v140 = abs(__v4);
    const int __v141 = clamp(__v4, -1, 1);
    const int3 __v142 = clamp(__v7, -1, 1);
    const int3 __v143 = min(__v7, __v7);
    const uint __v144 = clamp(__v3, __v3, __v3);
    const int3 __v145 = int3(layers.get_width(), layers.get_height(), layers.get_array_size());
    const int3 __v146 = int3(volume.get_width(), volume.get_height(), volume.get_depth());
    const float4 __v147 = layers.read(uint2(__v4, __v4), uint(__v4));
    const float4 __v148 = volume.read(uint3(__v4, __v4, __v4));
    const float2 __v149 = float2(__v5);
    const float4 __v150 = layers.sample(__layers_sampler, __v149, uint(__v4), level(__v5));
    const float4 __v151 = volume.sample(__volume_sampler, __v6, level(__v5));
    const float4 __v152 = plain.sample(nearest, __v149, level(__v5));
    const uint4 __v153 = counts.read(uint2(__v4, __v4));
    const int4 __v154 = labels.read(uint2(__v4, __v4));
    atomic_store_explicit(&counters[__v3], __v4, memory_order_relaxed);
    const int __v156 = atomic_load_explicit(&counters[__v3], memory_order_relaxed);
    const uint __v158 = atomic_fetch_add_explicit(&cells[__v3], __v3, memory_order_relaxed);
    const uint __v159 = atomic_fetch_sub_explicit(&cells[__v3], __v3, memory_order_relaxed);
    const uint __v160 = atomic_fetch_and_explicit(&cells[__v3], __v3, memory_order_relaxed);
    const uint __v161 = atomic_fetch_or_explicit(&cells[__v3], __v3, memory_order_relaxed);
    const uint __v162 = atomic_fetch_xor_explicit(&cells[__v3], __v3, memory_order_relaxed);
    const uint __v163 = atomic_fetch_min_explicit(&cells[__v3], __v3, memory_order_relaxed);
    const uint __v164 = atomic_fetch_max_explicit(&cells[__v3], __v3, memory_order_relaxed);
    const uint __v165 = atomic_exchange_explicit(&cells[__v3], __v3, memory_order_relaxed);
    threadgroup_barrier(mem_flags::mem_threadgroup);
    switch (__v4) {
        default: {
            const int __v167 = 0;
            grid[__v167] = __v5;
            break;
        }
    }
    switch (__v3) {
        case 4u: {
            return;
        }
        default: {
            break;
        }
    }
    return;
}
