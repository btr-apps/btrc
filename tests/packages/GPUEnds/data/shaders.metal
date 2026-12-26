#include <metal_stdlib>
using namespace metal;

// One column of eight, and what fills it.
vertex float4 column(uint id [[vertex_id]], constant float &at [[buffer(0)]]) {
    float2 corner = float2(id == 1 || id == 4 || id == 5, id == 2 || id == 3 || id == 5);
    return float4((at + corner.x) / 4 - 1, corner.y * 2 - 1, 0, 1);
}
fragment float4 white() { return float4(1); }
fragment float4 filled(constant float4 &color [[buffer(1)]]) { return color; }
fragment float4 sampled(texture2d<float> picture [[texture(1)]], sampler s [[sampler(2)]]) { return picture.sample(s, float2(0.5)); }
kernel void add(device float *to [[buffer(0)]], constant float &more [[buffer(1)]]) { to[0] += more; }

// A corner from three vertex buffers, and its shade.
struct Corner { float2 at [[attribute(0)]]; float column [[attribute(1)]]; float shade [[attribute(2)]]; };
struct Shaded { float4 at [[position]]; float shade; };
vertex Shaded pulled(Corner c [[stage_in]]) {
    return { float4((c.at.x + c.column) / 4 - 1, c.at.y, 0.5, 1), c.shade };
}
fragment float4 shaded(Shaded in [[stage_in]]) { return float4(in.shade, 0, 0, 0.6); }

// Each of these reads one kind of texture.
kernel void read_line(texture1d<float> from [[texture(0)]], device float4 &to [[buffer(0)]]) { to = float4(from.read(uint(0))); }
kernel void read_plain(texture2d<float> from [[texture(0)]], device float4 &to [[buffer(0)]]) { to = float4(from.read(uint2(0))); }
kernel void read_halves(texture2d<half> from [[texture(0)]], device float4 &to [[buffer(0)]]) { to = float4(from.read(uint2(0))); }
kernel void read_ints(texture2d<int> from [[texture(0)]], device float4 &to [[buffer(0)]]) { to = float4(from.read(uint2(0))); }
kernel void read_uints(texture2d<uint> from [[texture(0)]], device float4 &to [[buffer(0)]]) { to = float4(from.read(uint2(0))); }
kernel void read_depth(depth2d<float> from [[texture(0)]], device float4 &to [[buffer(0)]]) { to = float4(from.read(uint2(0))); }
kernel void read_layers(texture2d_array<float> from [[texture(0)]], device float4 &to [[buffer(0)]]) { to = float4(from.read(uint2(0), 0)); }
kernel void read_cube(texturecube<float> from [[texture(0)]], device float4 &to [[buffer(0)]]) { to = float4(from.read(uint2(0), 0)); }
kernel void read_volume(texture3d<float> from [[texture(0)]], device float4 &to [[buffer(0)]]) { to = float4(from.read(uint3(0))); }
kernel void read_samples(texture2d_ms<float> from [[texture(0)]], device float4 &to [[buffer(0)]]) { to = float4(from.read(uint2(0), 0)); }
kernel void read_layered_samples(texture2d_ms_array<float> from [[texture(0)]], device float4 &to [[buffer(0)]]) { to = float4(from.read(uint2(0), 0, 0)); }
kernel void read_depth_samples(depth2d_ms<float> from [[texture(0)]], device float4 &to [[buffer(0)]]) { to = float4(from.read(uint2(0), 0)); }
kernel void read_shorts(texture2d<short> from [[texture(0)]], device float4 &to [[buffer(0)]]) { to = float4(from.read(uint2(0))); }
kernel void read_two(array<texture2d<float>, 2> from [[texture(0)]], device float4 &to [[buffer(0)]]) { to = from[1].read(uint2(0)); }
