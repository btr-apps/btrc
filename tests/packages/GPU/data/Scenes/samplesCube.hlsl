// samplesCube.spv is this file, compiled by Khronos' glslang 16.6:
//     glslang -D -V -S comp -e main --shift-texture-binding 16 --shift-sampler-binding 32 -o samplesCube.spv samplesCube.hlsl
ByteAddressBuffer from : register(t0);
RWByteAddressBuffer to : register(u3);
TextureCube<float4> texels : register(t1);
SamplerState how : register(s2);

[numthreads(1, 1, 1)] void main(uint3 id : SV_DispatchThreadID) {
	float4 at = asfloat(from.Load4(id.x * 16));
	to.Store4(id.x * 16, asuint(texels.SampleLevel(how, at.xyz, at.w)));
}
