// plainPoint.spv is this file, compiled by Khronos' glslang 16.6:
//     glslang -D -V -S vert -e main -o plainPoint.spv plainPoint.hlsl
// Vulkan leaves the size of a point open that a shader doesn't give, and `@gpu` functions have no way to give it.
struct Point {
	float4 value : COLOR;
	float4 at : SV_Position;
	float size : PSIZE;
};
ByteAddressBuffer from : register(t0);

Point main(uint id : SV_VertexID) {
	Point made;
	made.at = asfloat(from.Load4(id * 32));
	made.value = asfloat(from.Load4(id * 32 + 16));
	made.size = 1.0;
	return made;
}
