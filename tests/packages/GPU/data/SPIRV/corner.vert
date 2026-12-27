#version 450
layout(location = 0) out uint kind;
layout(location = 1) out vec2 at;
void main() { kind = 1; at = vec2(gl_VertexIndex); gl_Position = vec4(at, 0.0, 1.0); }
