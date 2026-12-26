// cs_5_0
ByteAddressBuffer src : register(t0);
RWByteAddressBuffer dst : register(u1);
[numthreads(1, 1, 1)] void main(uint3 id : SV_DispatchThreadID) { dst.Store(id.x * 4, src.Load(id.x * 4)); }
