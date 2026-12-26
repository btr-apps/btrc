// ps_5_0
#if defined(VULKAN) && !defined(UNIFORM_BUFFERS)
[[vk::push_constant]] cbuffer Tint { float shade; };
#else
cbuffer Tint : register(b0) { float shade; };
#endif
float4 main() : SV_Target { return float4(shade, 0, 0, 1); }
