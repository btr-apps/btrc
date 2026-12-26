// vs_5_0
#if defined(VULKAN) && !defined(UNIFORM_BUFFERS)
[[vk::push_constant]] cbuffer Place { float column; };
#else
cbuffer Place : register(b0) { float column; };
#endif
float4 main(uint id : SV_VertexID) : SV_Position {
    float x = id == 1 || id == 4 || id == 5 ? 1 : 0;
    return float4((x + column) / 4 - 1, id == 2 || id == 3 || id == 5 ? 1 : -1, 0.5, 1);
}
