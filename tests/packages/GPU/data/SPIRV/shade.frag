#version 450
#extension GL_EXT_samplerless_texture_functions : require
layout(binding = 16) uniform texture2D near;
layout(binding = 17) uniform texture2D heights;
layout(binding = 18) uniform texture2D shadows;
layout(binding = 19) uniform texture2D deep;
layout(binding = 32) uniform sampler smoothly;
layout(binding = 33) uniform samplerShadow compared;
layout(binding = 34) uniform sampler sharp;
layout(location = 0) flat in uint kind;
layout(location = 1) in vec2 at;
layout(location = 0) out vec4 color;
vec4 look(texture2D from, sampler how, vec2 where) { return texture(sampler2D(from, how), where); }
vec4 twice(texture2D from, sampler how) { return look(from, how, at) + look(from, how, at * 2.0); }
void main() {
    color = look(near, smoothly, at) + twice(deep, sharp) + twice(deep, smoothly);
    color += texelFetch(heights, ivec2(at), 0) * texture(sampler2DShadow(shadows, compared), vec3(at, 0.5));
    color.x += float(kind);
}
