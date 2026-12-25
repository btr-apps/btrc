"""Metal and HLSL equivalents of the software device scene shaders."""

MSL = """#include <metal_stdlib>
using namespace metal;
struct Shaded { float4 at [[position]]; float4 value; };
struct Point { float4 at [[position]]; float4 value; float size [[point_size]]; };
vertex Shaded plain(const device float4 *from [[buffer(0)]], uint id [[vertex_id]]) { return { from[id * 2], from[id * 2 + 1] }; }
vertex Point plainPoint(const device float4 *from [[buffer(0)]], uint id [[vertex_id]]) { return { from[id * 2], from[id * 2 + 1], 1.0 }; }
fragment float4 shown(Shaded in [[stage_in]]) { return in.value; }
fragment float4 picked(Shaded in [[stage_in]], const device float4 *values [[buffer(3)]]) { return values[uint(in.at.x)]; }
fragment float4 textured(Shaded in [[stage_in]], texture2d<float> tex [[texture(1)]], sampler how [[sampler(2)]]) { return tex.sample(how, in.value.xy); }
fragment float4 chained(Shaded in [[stage_in]], texture2d<float> tex [[texture(1)]], sampler how [[sampler(2)]]) {
	float more = 1.0 + tex.sample(how, in.value.xy).x;
	return tex.sample(how, in.value.xy * more);
}
kernel void loads(device float4 *to [[buffer(3)]], texture2d<float, access::read> tex [[texture(1)]], uint id [[thread_position_in_grid]]) {
	to[id] = tex.read(uint2(id, 0));
}
kernel void samples(const device float4 *from [[buffer(0)]], device float4 *to [[buffer(3)]], texture2d<float> tex [[texture(1)]], sampler how [[sampler(2)]], uint id [[thread_position_in_grid]]) {
	to[id] = tex.sample(how, from[id].xy, level(from[id].w));
}
kernel void samples3D(const device float4 *from [[buffer(0)]], device float4 *to [[buffer(3)]], texture3d<float> tex [[texture(1)]], sampler how [[sampler(2)]], uint id [[thread_position_in_grid]]) {
	to[id] = tex.sample(how, from[id].xyz, level(from[id].w));
}
kernel void samplesCube(const device float4 *from [[buffer(0)]], device float4 *to [[buffer(3)]], texturecube<float> tex [[texture(1)]], sampler how [[sampler(2)]], uint id [[thread_position_in_grid]]) {
	to[id] = tex.sample(how, from[id].xyz, level(from[id].w));
}
kernel void compares(const device float4 *from [[buffer(0)]], device float4 *to [[buffer(3)]], depth2d<float> tex [[texture(1)]], sampler how [[sampler(2)]], uint id [[thread_position_in_grid]]) {
	to[id] = float4(tex.sample_compare(how, from[id].xy, from[id].z, level(0)), 0.0, 0.0, 0.0);
}
"""

SHADED = "struct Shaded { float4 value : COLOR; float4 at : SV_Position; };\n"
POINT = "struct Point { float4 value : COLOR; float4 at : SV_Position; float size : PSIZE; };\n"
EACH = "ByteAddressBuffer from : register(t0);\nRWByteAddressBuffer to : register(u3);\n"
RUN = "[numthreads(1, 1, 1)] void main(uint3 id : SV_DispatchThreadID) { float4 at = asfloat(from.Load4(id.x * 16)); "
# The stage of each shader for glslang, and its source.
HLSL = {
    "plain": ("vert", SHADED + "ByteAddressBuffer from : register(t0);\nShaded main(uint id : SV_VertexID) { Shaded o; o.at = asfloat(from.Load4(id * 32)); o.value = asfloat(from.Load4(id * 32 + 16)); return o; }"),
    "plainPoint": ("vert", POINT + "ByteAddressBuffer from : register(t0);\nPoint main(uint id : SV_VertexID) { Point o; o.at = asfloat(from.Load4(id * 32)); o.value = asfloat(from.Load4(id * 32 + 16)); o.size = 1.0; return o; }"),
    "shown": ("frag", "float4 main(float4 value : COLOR) : SV_Target { return value; }"),
    "picked": ("frag", SHADED + "ByteAddressBuffer values : register(t3);\nfloat4 main(Shaded i) : SV_Target { return asfloat(values.Load4(uint(i.at.x) * 16)); }"),
    "textured": ("frag", "Texture2D<float4> tex : register(t1);\nSamplerState how : register(s2);\nfloat4 main(float4 value : COLOR) : SV_Target { return tex.Sample(how, value.xy); }"),
    "chained": ("frag", "Texture2D<float4> tex : register(t1);\nSamplerState how : register(s2);\nfloat4 main(float4 value : COLOR) : SV_Target { float more = 1.0 + tex.Sample(how, value.xy).x; return tex.Sample(how, value.xy * more); }"),
    "loads": ("comp", "RWByteAddressBuffer to : register(u3);\nTexture2D<float4> tex : register(t1);\n[numthreads(1, 1, 1)] void main(uint3 id : SV_DispatchThreadID) { to.Store4(id.x * 16, asuint(tex.Load(int3(id.x, 0, 0)))); }"),
    "samples": ("comp", EACH + "Texture2D<float4> tex : register(t1);\nSamplerState how : register(s2);\n" + RUN + "to.Store4(id.x * 16, asuint(tex.SampleLevel(how, at.xy, at.w))); }"),
    "samples3D": ("comp", EACH + "Texture3D<float4> tex : register(t1);\nSamplerState how : register(s2);\n" + RUN + "to.Store4(id.x * 16, asuint(tex.SampleLevel(how, at.xyz, at.w))); }"),
    "samplesCube": ("comp", EACH + "TextureCube<float4> tex : register(t1);\nSamplerState how : register(s2);\n" + RUN + "to.Store4(id.x * 16, asuint(tex.SampleLevel(how, at.xyz, at.w))); }"),
    "compares": ("comp", EACH + "Texture2D<float> tex : register(t1);\nSamplerComparisonState how : register(s2);\n" + RUN + "to.Store4(id.x * 16, asuint(float4(tex.SampleCmpLevelZero(how, at.xy, at.z), 0.0, 0.0, 0.0))); }"),
}
