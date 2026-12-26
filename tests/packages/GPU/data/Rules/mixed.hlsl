// ps_5_0
#ifdef VULKAN
[[vk::push_constant]] cbuffer Mix { float4 first; float4 second; };
#else
cbuffer Mix : register(b0) { float4 first; float4 second; };
#endif
float4 main() : SV_Target { return first + second; }
