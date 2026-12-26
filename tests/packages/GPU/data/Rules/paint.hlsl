// cs_5_0
#ifdef VULKAN
[[spv::format_rgba8]]
#endif
RWTexture2D<float4> to : register(u0);
Texture2D<float4> from : register(t1);
[numthreads(1, 1, 1)] void main(uint3 id : SV_DispatchThreadID) { to[uint2(id.x, 0)] = from.Load(int3(id.x, 0, 0)); }
