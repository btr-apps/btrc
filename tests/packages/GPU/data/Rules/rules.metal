#include <metal_stdlib>
using namespace metal;
struct Corner { float2 at [[attribute(0)]]; float column [[attribute(1)]]; float shade [[attribute(2)]]; };
struct Shaded { float4 at [[position]]; float shade; };
vertex Shaded pulled(Corner c [[stage_in]]) {
    return { float4((c.at.x + c.column) / 4 - 1, c.at.y, 0.5, 1), c.shade };
}
vertex Shaded numbered(uint id [[vertex_id]], uint copy [[instance_id]]) {
    uint corner = id % 6;
    float x = corner == 1 || corner == 4 || corner == 5 ? 1 : 0;
    float y = corner == 2 || corner == 3 || corner == 5 ? 1 : -1;
    return { float4((x + float(copy)) / 4 - 1, y, 0.5, 1), float(id / 6 + 1) * 0.4f };
}
fragment float4 shaded(Shaded in [[stage_in]]) { return float4(in.shade, 0, 0, 0.6); }
vertex float4 placed(uint id [[vertex_id]], constant float &column [[buffer(0)]]) {
    float x = id == 1 || id == 4 || id == 5 ? 1 : 0;
    return float4((x + column) / 4 - 1, id == 2 || id == 3 || id == 5 ? 1 : -1, 0.5, 1);
}
fragment float4 mixed(constant float4 *colors [[buffer(0)]]) { return colors[0] + colors[1]; }
fragment float4 tinted(constant float &shade [[buffer(0)]]) { return float4(shade, 0, 0, 1); }
kernel void copyWords(const device uint *src [[buffer(0)]], device uint *dst [[buffer(1)]], uint id [[thread_position_in_grid]]) { dst[id] = src[id]; }
kernel void paint(texture2d<float, access::write> to [[texture(0)]], texture2d<float, access::read> from [[texture(1)]], uint id [[thread_position_in_grid]]) {
    to.write(from.read(uint2(id, 0)), uint2(id, 0));
}
