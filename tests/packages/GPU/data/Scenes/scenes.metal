// What an `@gpu` function can't say: the size of a point, a sample of a cube, and a comparison. The .hlsl files have the same for Vulkan.
#include <metal_stdlib>
using namespace metal;
struct Point { float4 at [[position]]; float4 value; float size [[point_size]]; };
vertex Point plainPoint(const device float4 *from [[buffer(0)]], uint id [[vertex_id]]) { return { from[id * 2], from[id * 2 + 1], 1.0 }; }
kernel void samplesCube(const device float4 *from [[buffer(0)]], device float4 *to [[buffer(3)]], texturecube<float> texels [[texture(1)]], sampler how [[sampler(2)]], uint id [[thread_position_in_grid]]) {
	to[id] = texels.sample(how, from[id].xyz, level(from[id].w));
}
kernel void compares(const device float4 *from [[buffer(0)]], device float4 *to [[buffer(3)]], depth2d<float> texels [[texture(1)]], sampler how [[sampler(2)]], uint id [[thread_position_in_grid]]) {
	to[id] = float4(texels.sample_compare(how, from[id].xy, from[id].z, level(0)), 0.0, 0.0, 0.0);
}
