// vs_5_0
struct Shaded { float shade : SHADE; float4 at : SV_Position; };
Shaded main(uint id : SV_VertexID, uint copy : SV_InstanceID) {
    uint corner = id % 6;
    float x = corner == 1 || corner == 4 || corner == 5 ? 1 : 0;
    float y = corner == 2 || corner == 3 || corner == 5 ? 1 : -1;
    Shaded o = { float(id / 6 + 1) * 0.4, float4((x + float(copy)) / 4 - 1, y, 0.5, 1) };
    return o;
}
