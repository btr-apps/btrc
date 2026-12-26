// vs_5_0
struct Corner { float2 at : TEXCOORD0; float column : TEXCOORD1; float shade : TEXCOORD2; };
struct Shaded { float shade : SHADE; float4 at : SV_Position; };
Shaded main(Corner c) {
    Shaded o = { c.shade, float4((c.at.x + c.column) / 4 - 1, c.at.y, 0.5, 1) };
    return o;
}
