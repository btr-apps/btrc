#include <metal_stdlib>

using namespace metal;

struct divide_GpuUniforms {
    uint btrc_dispatch[4];
    uint btrc_length_dividends;
    uint btrc_length_divisors;
    uint btrc_length_results;
};

struct FullscreenOut { float4 position [[position]]; };
vertex FullscreenOut btrc_fullscreen(uint vid [[vertex_id]]) {
    float2 xy = float2(float((vid << 1) & 2), float(vid & 2));
    FullscreenOut out;
    out.position = float4(xy * 2.0f - 1.0f, 0.0f, 1.0f);
    return out;
}

vertex void btrc_vdivide(
    constant divide_GpuUniforms& uniforms [[buffer(0)]],
    const device int* dividends [[buffer(1)]],
    const device int* divisors [[buffer(2)]],
    device int* results [[buffer(3)]],
    uint __vid [[vertex_id]]) {
    int i;
    int a;
    int b;
    int slots[2];
    int btrc_t1;
    int btrc_t2;
    const uint __v9 = __vid;
    const int __v10 = int(__v9);
    i = __v10;
    const int __v13 = i;
    const uint __v15 = uniforms.btrc_length_dividends;
    const uint __v16 = as_type<uint>(__v13);
    const bool __v17 = __v16 < __v15;
    if (__v17) {
        const int __v19 = dividends[__v13];
        btrc_t1 = __v19;
    } else {
        const int __v21 = 0;
        btrc_t1 = __v21;
    }
    const int __v24 = btrc_t1;
    a = __v24;
    const int __v27 = i;
    const uint __v29 = uniforms.btrc_length_divisors;
    const uint __v30 = as_type<uint>(__v27);
    const bool __v31 = __v30 < __v29;
    if (__v31) {
        const int __v33 = divisors[__v27];
        btrc_t2 = __v33;
    } else {
        const int __v35 = 0;
        btrc_t2 = __v35;
    }
    const int __v38 = btrc_t2;
    b = __v38;
    const int __v40 = 0;
    const int __v41 = 0;
    slots[__v40] = __v41;
    const int __v44 = 1;
    const int __v45 = 0;
    slots[__v44] = __v45;
    const int __v49 = a;
    const int __v50 = 0;
    const bool __v51 = __v49 < __v50;
    const int __v52 = int(__v51);
    const uint __v53 = 2u;
    const uint __v54 = as_type<uint>(__v52);
    const bool __v55 = __v54 < __v53;
    const int __v56 = 1;
    if (__v55) {
        slots[__v52] = __v56;
    }
    const int __v59 = 6;
    const int __v61 = i;
    const int __v62 = int(uint(__v59) * uint(__v61));
    const uint __v64 = uniforms.btrc_length_results;
    const uint __v65 = as_type<uint>(__v62);
    const bool __v66 = __v65 < __v64;
    const int __v68 = a;
    const int __v70 = b;
    const int __v71 = 0;
    const bool __v72 = __v70 == __v71;
    const int __v73 = (-2147483647 - 1);
    const bool __v74 = __v68 == __v73;
    const int __v75 = -1;
    const bool __v76 = __v70 == __v75;
    const bool __v77 = __v74 && __v76;
    const bool __v78 = __v72 || __v77;
    const int __v79 = 1;
    const int __v80 = __v78 ? __v79 : __v70;
    const int __v81 = __v68 / __v80;
    const int __v82 = __v72 ? __v71 : __v81;
    if (__v66) {
        results[__v62] = __v82;
    }
    const int __v84 = 6;
    const int __v86 = i;
    const int __v87 = int(uint(__v84) * uint(__v86));
    const int __v88 = 1;
    const int __v89 = int(uint(__v87) + uint(__v88));
    const uint __v91 = uniforms.btrc_length_results;
    const uint __v92 = as_type<uint>(__v89);
    const bool __v93 = __v92 < __v91;
    const int __v95 = a;
    const int __v97 = b;
    const int __v98 = 0;
    const bool __v99 = __v97 == __v98;
    const int __v100 = (-2147483647 - 1);
    const bool __v101 = __v95 == __v100;
    const int __v102 = -1;
    const bool __v103 = __v97 == __v102;
    const bool __v104 = __v101 && __v103;
    const bool __v105 = __v99 || __v104;
    const int __v106 = 1;
    const int __v107 = __v105 ? __v106 : __v97;
    const int __v108 = __v95 % __v107;
    if (__v93) {
        results[__v89] = __v108;
    }
    const int __v110 = 6;
    const int __v112 = i;
    const int __v113 = int(uint(__v110) * uint(__v112));
    const int __v114 = 2;
    const int __v115 = int(uint(__v113) + uint(__v114));
    const uint __v117 = uniforms.btrc_length_results;
    const uint __v118 = as_type<uint>(__v115);
    const bool __v119 = __v118 < __v117;
    const int __v120 = 7;
    const int __v121 = int(-uint(__v120));
    const int __v123 = b;
    const int __v124 = 0;
    const bool __v125 = __v123 == __v124;
    const int __v126 = (-2147483647 - 1);
    const bool __v127 = __v121 == __v126;
    const int __v128 = -1;
    const bool __v129 = __v123 == __v128;
    const bool __v130 = __v127 && __v129;
    const bool __v131 = __v125 || __v130;
    const int __v132 = 1;
    const int __v133 = __v131 ? __v132 : __v123;
    const int __v134 = __v121 / __v133;
    const int __v135 = __v125 ? __v124 : __v134;
    if (__v119) {
        results[__v115] = __v135;
    }
    const int __v137 = 6;
    const int __v139 = i;
    const int __v140 = int(uint(__v137) * uint(__v139));
    const int __v141 = 3;
    const int __v142 = int(uint(__v140) + uint(__v141));
    const uint __v144 = uniforms.btrc_length_results;
    const uint __v145 = as_type<uint>(__v142);
    const bool __v146 = __v145 < __v144;
    const uint __v147 = 4294967295u;
    const int __v149 = b;
    const uint __v150 = uint(__v149);
    const uint __v151 = 0u;
    const bool __v152 = __v150 == __v151;
    const uint __v153 = 1u;
    const uint __v154 = __v152 ? __v153 : __v150;
    const uint __v155 = __v147 / __v154;
    const uint __v156 = __v152 ? __v151 : __v155;
    const int __v157 = int(__v156);
    if (__v146) {
        results[__v142] = __v157;
    }
    const int __v159 = 6;
    const int __v161 = i;
    const int __v162 = int(uint(__v159) * uint(__v161));
    const int __v163 = 4;
    const int __v164 = int(uint(__v162) + uint(__v163));
    const uint __v166 = uniforms.btrc_length_results;
    const uint __v167 = as_type<uint>(__v164);
    const bool __v168 = __v167 < __v166;
    const uint __v169 = 4294967295u;
    const int __v171 = b;
    const uint __v172 = uint(__v171);
    const uint __v173 = 0u;
    const bool __v174 = __v172 == __v173;
    const uint __v175 = 1u;
    const uint __v176 = __v174 ? __v175 : __v172;
    const uint __v177 = __v169 % __v176;
    const int __v178 = int(__v177);
    if (__v168) {
        results[__v164] = __v178;
    }
    const int __v180 = 6;
    const int __v182 = i;
    const int __v183 = int(uint(__v180) * uint(__v182));
    const int __v184 = 5;
    const int __v185 = int(uint(__v183) + uint(__v184));
    const uint __v187 = uniforms.btrc_length_results;
    const uint __v188 = as_type<uint>(__v185);
    const bool __v189 = __v188 < __v187;
    const int __v190 = 0;
    const int __v193 = slots[__v190];
    const int __v194 = 10;
    const int __v195 = int(uint(__v193) * uint(__v194));
    const int __v196 = 1;
    const int __v199 = slots[__v196];
    const int __v200 = int(uint(__v195) + uint(__v199));
    if (__v189) {
        results[__v185] = __v200;
    }
}

fragment float4 btrc_fdivide(
    constant divide_GpuUniforms& uniforms [[buffer(0)]],
    const device int* dividends [[buffer(1)]],
    const device int* divisors [[buffer(2)]],
    device int* results [[buffer(3)]],
    float4 __pos [[position]]) {
    int i;
    int a;
    int b;
    int slots[2];
    int btrc_t1;
    int btrc_t2;
    const uint __v9 = uint(__pos.x);
    const int __v10 = int(__v9);
    i = __v10;
    const int __v13 = i;
    const uint __v15 = uniforms.btrc_length_dividends;
    const uint __v16 = as_type<uint>(__v13);
    const bool __v17 = __v16 < __v15;
    if (__v17) {
        const int __v19 = dividends[__v13];
        btrc_t1 = __v19;
    } else {
        const int __v21 = 0;
        btrc_t1 = __v21;
    }
    const int __v24 = btrc_t1;
    a = __v24;
    const int __v27 = i;
    const uint __v29 = uniforms.btrc_length_divisors;
    const uint __v30 = as_type<uint>(__v27);
    const bool __v31 = __v30 < __v29;
    if (__v31) {
        const int __v33 = divisors[__v27];
        btrc_t2 = __v33;
    } else {
        const int __v35 = 0;
        btrc_t2 = __v35;
    }
    const int __v38 = btrc_t2;
    b = __v38;
    const int __v40 = 0;
    const int __v41 = 0;
    slots[__v40] = __v41;
    const int __v44 = 1;
    const int __v45 = 0;
    slots[__v44] = __v45;
    const int __v49 = a;
    const int __v50 = 0;
    const bool __v51 = __v49 < __v50;
    const int __v52 = int(__v51);
    const uint __v53 = 2u;
    const uint __v54 = as_type<uint>(__v52);
    const bool __v55 = __v54 < __v53;
    const int __v56 = 1;
    if (__v55) {
        slots[__v52] = __v56;
    }
    const int __v59 = 6;
    const int __v61 = i;
    const int __v62 = int(uint(__v59) * uint(__v61));
    const uint __v64 = uniforms.btrc_length_results;
    const uint __v65 = as_type<uint>(__v62);
    const bool __v66 = __v65 < __v64;
    const int __v68 = a;
    const int __v70 = b;
    const int __v71 = 0;
    const bool __v72 = __v70 == __v71;
    const int __v73 = (-2147483647 - 1);
    const bool __v74 = __v68 == __v73;
    const int __v75 = -1;
    const bool __v76 = __v70 == __v75;
    const bool __v77 = __v74 && __v76;
    const bool __v78 = __v72 || __v77;
    const int __v79 = 1;
    const int __v80 = __v78 ? __v79 : __v70;
    const int __v81 = __v68 / __v80;
    const int __v82 = __v72 ? __v71 : __v81;
    if (__v66) {
        results[__v62] = __v82;
    }
    const int __v84 = 6;
    const int __v86 = i;
    const int __v87 = int(uint(__v84) * uint(__v86));
    const int __v88 = 1;
    const int __v89 = int(uint(__v87) + uint(__v88));
    const uint __v91 = uniforms.btrc_length_results;
    const uint __v92 = as_type<uint>(__v89);
    const bool __v93 = __v92 < __v91;
    const int __v95 = a;
    const int __v97 = b;
    const int __v98 = 0;
    const bool __v99 = __v97 == __v98;
    const int __v100 = (-2147483647 - 1);
    const bool __v101 = __v95 == __v100;
    const int __v102 = -1;
    const bool __v103 = __v97 == __v102;
    const bool __v104 = __v101 && __v103;
    const bool __v105 = __v99 || __v104;
    const int __v106 = 1;
    const int __v107 = __v105 ? __v106 : __v97;
    const int __v108 = __v95 % __v107;
    if (__v93) {
        results[__v89] = __v108;
    }
    const int __v110 = 6;
    const int __v112 = i;
    const int __v113 = int(uint(__v110) * uint(__v112));
    const int __v114 = 2;
    const int __v115 = int(uint(__v113) + uint(__v114));
    const uint __v117 = uniforms.btrc_length_results;
    const uint __v118 = as_type<uint>(__v115);
    const bool __v119 = __v118 < __v117;
    const int __v120 = 7;
    const int __v121 = int(-uint(__v120));
    const int __v123 = b;
    const int __v124 = 0;
    const bool __v125 = __v123 == __v124;
    const int __v126 = (-2147483647 - 1);
    const bool __v127 = __v121 == __v126;
    const int __v128 = -1;
    const bool __v129 = __v123 == __v128;
    const bool __v130 = __v127 && __v129;
    const bool __v131 = __v125 || __v130;
    const int __v132 = 1;
    const int __v133 = __v131 ? __v132 : __v123;
    const int __v134 = __v121 / __v133;
    const int __v135 = __v125 ? __v124 : __v134;
    if (__v119) {
        results[__v115] = __v135;
    }
    const int __v137 = 6;
    const int __v139 = i;
    const int __v140 = int(uint(__v137) * uint(__v139));
    const int __v141 = 3;
    const int __v142 = int(uint(__v140) + uint(__v141));
    const uint __v144 = uniforms.btrc_length_results;
    const uint __v145 = as_type<uint>(__v142);
    const bool __v146 = __v145 < __v144;
    const uint __v147 = 4294967295u;
    const int __v149 = b;
    const uint __v150 = uint(__v149);
    const uint __v151 = 0u;
    const bool __v152 = __v150 == __v151;
    const uint __v153 = 1u;
    const uint __v154 = __v152 ? __v153 : __v150;
    const uint __v155 = __v147 / __v154;
    const uint __v156 = __v152 ? __v151 : __v155;
    const int __v157 = int(__v156);
    if (__v146) {
        results[__v142] = __v157;
    }
    const int __v159 = 6;
    const int __v161 = i;
    const int __v162 = int(uint(__v159) * uint(__v161));
    const int __v163 = 4;
    const int __v164 = int(uint(__v162) + uint(__v163));
    const uint __v166 = uniforms.btrc_length_results;
    const uint __v167 = as_type<uint>(__v164);
    const bool __v168 = __v167 < __v166;
    const uint __v169 = 4294967295u;
    const int __v171 = b;
    const uint __v172 = uint(__v171);
    const uint __v173 = 0u;
    const bool __v174 = __v172 == __v173;
    const uint __v175 = 1u;
    const uint __v176 = __v174 ? __v175 : __v172;
    const uint __v177 = __v169 % __v176;
    const int __v178 = int(__v177);
    if (__v168) {
        results[__v164] = __v178;
    }
    const int __v180 = 6;
    const int __v182 = i;
    const int __v183 = int(uint(__v180) * uint(__v182));
    const int __v184 = 5;
    const int __v185 = int(uint(__v183) + uint(__v184));
    const uint __v187 = uniforms.btrc_length_results;
    const uint __v188 = as_type<uint>(__v185);
    const bool __v189 = __v188 < __v187;
    const int __v190 = 0;
    const int __v193 = slots[__v190];
    const int __v194 = 10;
    const int __v195 = int(uint(__v193) * uint(__v194));
    const int __v196 = 1;
    const int __v199 = slots[__v196];
    const int __v200 = int(uint(__v195) + uint(__v199));
    if (__v189) {
        results[__v185] = __v200;
    }
    return float4(0.0f);
}
