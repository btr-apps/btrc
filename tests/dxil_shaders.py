"""The shaders of test_dxil.py. Each does its work in a function that the CPU can call too, so that one program
computes the bytes which Direct3D 12 has to give."""

from __future__ import annotations

from typing import NamedTuple


class Kernel(NamedTuple):
    """`output[i] = work(inputs[i]..., values...)`. An input and a value are a type and how to make one from `i`."""
    output: str
    work: str  # the body of the work function, in which the inputs are a, b, c and the values k, l
    inputs: tuple[tuple[str, str], ...] = ()
    values: tuple[tuple[str, str], ...] = ()
    count: int = 256


class Picture(NamedTuple):
    """What a pixel shader draws over a square target of 16 pixels a side, from its position and values."""
    output: str
    work: str  # the body of the work function, in which the position is `at` and the values are k, l
    format: int  # of DXGI
    texel: str  # the type of a pixel in memory
    pack: str  # makes one from `pixel`, what the work function gives
    values: tuple[tuple[str, str], ...] = ()


TYPES = """
struct Inner {
	f32x2 uv;
	i32 count;
	u32 tag;

	public f32 area() { return self.uv.x * self.uv.y; }

	@mut public void grow(f32 by) { self.uv = self.uv * by; self.count += 1; }

	public static Inner square(f32 side) { return Inner(f32x2(side, side), 1, 7); }
}

struct Outer {
	f32x4 color;
	Inner inner;
	f32x3 normal;
	f32x4x4 turn;
	f32x3x3 basis;
}

struct Small {
	u8 a;
	i8 b;
	i16 c;
	f16 d;
	u16 e;
	i64 f;
}

struct Nothing {}

struct Row {
	f32[4] weights;
	Inner[2] shapes;
	u16[3] small;
	u32 last;
}

struct Span {
	public u32 low;
	u32 high = 9;

	public u32 size { get => self.high - self.low; set { self.high = self.low + value; } }

	public Span operator +(Span other) { return Span(self.low + other.low); }
}
"""

HELPERS = """
const f32 GAIN = 1.5;
const f32x4 BIAS = f32x4(0.25 * GAIN, 0.5 * GAIN, 0.75 * GAIN, GAIN);
const f32 PART = GAIN * 0.25;
const f32 CHOSEN = GAIN > 1.0 ? PART : 3.0;
const f32 OTHER = GAIN < 1.0 ? 4.0 : PART * 2.0;
const f32 BOTH = OTHER > 100.0 ? CHOSEN : OTHER + (PART > 0.0 ? 0.5 : GAIN);

const i32[6] ZIGZAG = [0, 1, 8, 16, 9, 2];
const f32[2][3] GRID = [[1.0, 2.0, 3.0], [4.0, 5.0, 6.0]];
const f32[4] HALVES = [0.5; 4];
const Inner[2] SHAPES = [Inner(f32x2(1.5, 2.0), 3, 4), Inner(f32x2(0.5, -2.0), 5, 6)];

f32 total(f32[4] weights) { f32 made = 0.0; for each in weights { made += each; } return made; }

f32 pick(bool first, f32 a, f32 b) { return first ? a : b; }

T larger<T : number>(T a, T b) { if (a > b) { return a; } return b; }

f32x4 scaled(f32x4 v, f32 by = 2.0) { return v * by + BIAS; }

f32 sumTo(f32 x, u32 n) {
	f32 total = 0.0;
	for (u32 j = 0; j < n; j += 1) {
		if (j == 5) { continue; }
		if (total > 1000.0) { return total; }
		total += x * f32(j);
	}
	return total;
}

"""

REAL = "real(i, {0})"


def reals(kind: str, n: int, seed: int = 0) -> tuple[str, str]:
    """A vector or matrix type of f32, and how to make one with numbers from -8 to 8."""
    parts = [f"real(i, {seed + k})" for k in range(n)]
    if "x3x3" in kind or "x4x4" in kind:
        side = 3 if "x3x3" in kind else 4
        parts = [f"f32x{side}({', '.join(parts[k:k + side])})" for k in range(0, n, side)]
    return kind, f"{kind}({', '.join(parts)})" if n > 1 else parts[0]


def whole(kind: str, seed: int = 0) -> tuple[str, str]:
    return kind, f"{kind}(noise(i, {seed}))"


NARROW = ("i8", "u8", "i16", "u16", "i32", "u32", "i64", "u64")
KERNELS = {
    # Constants, loops, and 32-bit buffers.
    "linear": Kernel("u32", "return a * 3 + 1;", (whole("u32"),)),
    "spin": Kernel("u32", "u32 x = a; for (u32 j = 0; j < 40; j += 1) { x = (x ^ (x << 5)) + j; "
                          "if ((x & 63) == 0) { break; } } return x;", (whole("u32"),)),
    "signs": Kernel("i32", "i32 x = a; u32 n = 0; while (n < 8 && x != b) { x = x > b ? x - (b >> 2) : (x << 1) + b; "
                           "n += 1; } do { x = ~x; n += 1; } while (n < 10 || x == 0); return -x;",
                    (whole("i32"), whole("i32", 1))),
    "divided": Kernel("i32", "return a / 7 + a % 5 - i32(u32(a) / 9 + u32(a) % 11);", (whole("i32"),)),
    "bits": Kernel("u32", "return Math.f32ToBits(a * 3.0) ^ Math.f32ToBits(Math.f32FromBits(b >> 2) + 1.0);",
                   (reals("f32", 1), whole("u32"))),
    # Calls that follow one another, which are written in place and share their variables.
    **{name: Kernel("f32", f"f32 x = a; {'x = sumTo(x, 3) * 0.25; ' * calls}return x;", (reals("f32", 1),))
       for name, calls in {"twice": 2, "often": 40}.items()},
    # Constants that need others, some of them first inside of a branch, and that are first read between calls.
    "chosen": Kernel("f32", "return a > 0.0 ? CHOSEN * a : PART - a;", (reals("f32", 1),)),
    "early": Kernel("f32", "f32 x = sumTo(a, 4); x = larger(x, a) + sumTo(x, 2); f32 y = OTHER; x = sumTo(x, 3); return x + y * BOTH + OTHER;",
                    (reals("f32", 1),)),
    # Fixed arrays: constants, copies, elements that only the shader knows, and an array of structs.
    "arrays": Kernel("f32x2", "f32[4] w = [a, a * 2.0, 0.5, GRID[b & 1][2]]; w[b & 3] += 1.0; f32[4] copy = w; "
                              "copy[(b >> 2) & 3] = f32(ZIGZAG[b & 3]); Inner[2] s = SHAPES; s[b & 1].grow(w[1]); "
                              "s[(b >> 4) & 1].uv.y -= 1.0; if (copy == w) { copy = HALVES; } if (s == SHAPES) { w[0] = 9.0; } "
                              "return f32x2(total(copy) + s[0].area(), total(w) + s[1].area());", (reals("f32", 1), whole("u32"))),
    "rows": Kernel("Row", "Row r = a; r.weights[a.last & 3] += 1.0; r.small[0] = u16(a.last); r.shapes[a.last & 1].count = 9; return r;",
                   (("Row", "Row([real(i, 0), real(i, 1), 1.0, 2.0], [Inner(f32x2(real(i, 2), 1.0), 1, 2), "
                            "Inner(f32x2(1.0, real(i, 3)), 3, 4)], [1, 2, u16(i)], noise(i, 4))"),)),
    # Every kind of f32 as an integer: it stops at the type's lowest and highest value, and NaN gives 0.
    "stopped": Kernel("i64x4", "f32 x = Math.f32FromBits(a); return i64x4(i64(i32(x)) ^ i64(u32(x)) << 1, i64(x), i64(u64(x)), "
                               "i64(i8(x)) * 7 + i64(u8(x)) * 77777 + i64(i16(x)) * 777777777 + i64(u16(x)) * 7777777777777);",
                      (("u32", "noise(i, 0) ^ (i % 4 == 0 ? 0x40000000 : 0)"),), count=4096),
    "stoppedHalf": Kernel("i64x3", "f16 x = f16(Math.f32FromBits(a)); return i64x3(i64(x), i64(u32(x)) + i64(u64(x)) * 3, "
                                   "i64(i8(x)) * 7 + i64(u8(x)) * 77777 + i64(i16(x)) * 777777777 + i64(u16(x)) * 7777777777777);",
                          (("u32", "(noise(i, 0) & 0x8FFFFFFF) + 0x30000000 + (i % 256 << 20)"),), count=4096),
    "rounded": Kernel("f32x4", "return f32x4(f32(a), f32(b), f32(i32(a)), f32(u32(b)));",
                      (("i64", "i64(noise(i, 0)) * i64(noise(i, 1)) >> (i % 40)"), ("u64", "u64(noise(i, 2)) << 32 >> (i % 40) | u64(noise(i, 3)) >> (i % 32)")),
                      count=4096),
    "hashed": Kernel("u64", "u64 x = 14695981039346656037; x = (x ^ u64(a)) * 1099511628211; return x ^ 18446744073709551615;",
                     (whole("u32"),)),
    # Numbers. In every other one of the inputs of `fused` the product is rounded away: a sum that rounds once has
    # what it lost, and one that rounds twice is 0.
    "math": Kernel("f32", "return (a - b) / (a * a + 1.0) + sqrt(b * b) - -a;", (reals("f32", 1), reals("f32", 1, 1))),
    "fused": Kernel("f32", "return a * b + c;", (("f32", "factor(i, 0)"), ("f32", "factor(i, 1)"),
                    ("f32", "i % 2 == 0 ? -(factor(i, 0) * factor(i, 1)) : real(i, 2)")), count=65536),
    "fusedLess": Kernel("f32", "return a * b - c;", (("f32", "factor(i, 0)"), ("f32", "factor(i, 1)"),
                        ("f32", "i % 2 == 0 ? factor(i, 0) * factor(i, 1) : real(i, 2)")), count=65536),
    # Vectors, matrices, structs and calls.
    "mix": Kernel("f32x4", "f32x4 v = scaled(a, k); if (v == a || a.x < b.x) { v.y = pick(a.w > 0.0, v.z, dot(a, b)); } "
                           "v.x = v.z; return matmul(l, scaled(v)) - a / 3.0;",
                  (reals("f32x4", 4), reals("f32x4", 4, 4)), (("f32", "1.25"), reals("f32x4x4", 16))),
    "vectors": Kernel("f32x3", "f32x3 n = cross(a, b); f32x2 p = n.zx + a.xy; "
                               "return f32x3(p.x, p.y, dot(a, b)) * length(b) + normalize(a);",
                      (reals("f32x3", 3), reals("f32x3", 3, 3))),
    "matrices": Kernel("f32x4x4", "f32x4x4 m = matmul(a, transpose(b)); m = m == a ? b : m; u32 at = u32(b[1].x * 0.0) + 2; "
                                  "return f32x4x4(m[at], m[0], matmul(a, m[3]), m[1]);",
                       (reals("f32x4x4", 16), reals("f32x4x4", 16, 16))),
    "small": Kernel("f32x3x3", "return matmul(transpose(a), f32x3x3(a[2], b, matmul(a, b)));",
                    (reals("f32x3x3", 9), reals("f32x3", 3, 9))),
    "lanes": Kernel("i32x4", "i32x4 v = a * b - -a; v.w = v.x; return v == a ? v : v.wzyx;", (("i32x4", "i32x4(i32(noise(i, 0)), 3, i32(noise(i, 1)), -9)"),
                                          ("i32x4", "i32x4(i32(noise(i, 2)), 5, 6, i32(noise(i, 3)))"))),
    "nothing": Kernel("u32", "Nothing x = Nothing(); return x == Nothing() ? a : 0;", (whole("u32"),)),
    "objects": Kernel("Inner", "Inner x = a; x.grow(2.0); if (x == a) { return Inner.square(3.0); } "
                               "x.tag = u32(x.area()); return x;",
                      (("Inner", "Inner(f32x2(real(i, 0), 2.0), i32(i), i)"),)),
    "nested": Kernel("Outer", "Outer o = a; o.inner.grow(k); o.inner.uv.x = larger(o.normal.y, o.color.z); "
                              "o.normal = matmul(o.basis, o.normal); o.color = matmul(o.turn, scaled(o.color)); "
                              "o.turn = transpose(o.turn); return o;",
                     (("Outer", f"Outer({reals('f32x4', 4)[1]}, Inner(f32x2(real(i, 4), 2.0), i32(i), i), "
                                f"{reals('f32x3', 3, 5)[1]}, {reals('f32x4x4', 16, 8)[1]}, {reals('f32x3x3', 9, 24)[1]})"),),
                     (("f32", "0.5"),)),
    "members": Kernel("Span", "Span s = a + a; s.size = s.size + 4; if (s == a) { s.low = 0; } return s;",
                      (("Span", "Span(noise(i, 0))"),)),
    "calls": Kernel("f32", "return sumTo(a, 9) + sumTo(a, 3) + larger(a, 2.0);", (reals("f32", 1),)),
    # Elements of 8, 16 and 64 bits, alone and in vectors and structs.
    **{f"{kind}Element": Kernel(kind, "return (a * b + a - b) ^ (a >> 3) ^ (b << 2) ^ (a > b ? a : ~b);",
                                (whole(kind), whole(kind, 1))) for kind in NARROW},
    **{f"{kind}Vector": Kernel(f"{kind}x3", f"return {kind}x3(b, a.z, a.x) * a;",
                               ((f"{kind}x3", f"{kind}x3({kind}(noise(i, 0)), 3, {kind}(noise(i, 1)))"), whole(kind, 2)))
       for kind in NARROW},
    "f16Element": Kernel("f16", "return a * b + a;", (("f16", "f16(real(i, 0))"), ("f16", "f16(real(i, 1))"))),
    "f16Vector": Kernel("f16x4", "return a * a - a.wzyx;",
                        (("f16x4", "f16x4(f16(real(i, 0)), f16(real(i, 1)), 1.5, f16(real(i, 2)))"),)),
    "packed": Kernel("Small", "Small s = a; s.a += 1; s.b = i8(s.c); s.c = i16(s.f); s.d = s.d + 1.0; s.e = k.e; "
                              "s.f = s.f * k.f; return s;",
                     (("Small", "Small(u8(noise(i, 0)), i8(noise(i, 1)), i16(noise(i, 2)), f16(real(i, 3)), "
                                "u16(noise(i, 4)), i64(noise(i, 5)))"),),
                     (("Small", "Small(1, -2, -3, 4.5, 60000, -7000000000)"),)),
    "halves": Kernel("f16x4", "return f16x4(f16(a), f16(b), f16(i16(b)), f16(a * 0.0000001));", (("f32", "f32(i32(noise(i, 0))) / f32(1 << (i % 31))"), whole("i32", 1)), count=4096),
    "convert": Kernel("i64", "f32 r = f32(a) + f32(u8(a)) + f32(i8(a)) + f32(u16(a)) + f32(i16(a)); f16 h = f16(b); "
                             "return i64(r) + i64(i32(b)) + i64(h) + i64(u8(i64(a) * 5)) + i64(u32(a));",
                      (whole("i32"), reals("f32", 1))),
}

# Shaders whose work isn't one value from others.
MORE = """
public struct Tint { f32x4 color; f32 gain; }

@gpu(compute) public void empty() {}

@gpu(compute) public void ids(WriteBuffer<u32x4> output) {
	u32 i = GPU.globalId().x;
	output[i] = u32x4(GPU.localId().x, GPU.workgroupId().x, GPU.globalId().y, i);
}

u32 twisted(u32 x) {
	u32 y = x * 3;
	if (y > 40) { return y - 7; }
	return y + 1;
}

/// Reads its values after calls, whose variables other calls use again.
@gpu(compute) public void late(WriteBuffer<u32> output, u32 k, Tint tint) {
	u32 i = GPU.globalId().x;
	u32 a = twisted(i);
	u32 b = twisted(a);
	output[i] = b + k;
	if (i % 2 == 0) { output[i] = twisted(b) + k + u32(tint.gain); }
}

/// Changes elements of arrays where they are in a buffer, and reads them from constants.
@gpu(compute) public void placed(ReadWriteBuffer<Row> to, Row given) {
	u32 i = GPU.globalId().x;
	to[i].weights[i & 3] = given.weights[(i >> 2) & 3];
	to[i].shapes[i & 1].count += i32(given.small[2]);
}

/// Has more buffers to write to than a shader may have without saying so.
@gpu(compute) public void nine(WriteBuffer<u32> a, WriteBuffer<u32> b, WriteBuffer<u32> c, WriteBuffer<u32> d,
		WriteBuffer<u32> e, WriteBuffer<u32> f, WriteBuffer<u32> g, WriteBuffer<u32> h, WriteBuffer<u32> output) {
	u32 i = GPU.globalId().x;
	a[i] = i; b[i] = i; c[i] = i; d[i] = i; e[i] = i; f[i] = i; g[i] = i; h[i] = i;
	output[i] = i * 9;
}

/// Writes to a buffer before there are pixels.
@gpu(vertex) public f32x4 markedVert(ReadWriteBuffer<u32> seen) {
	u32 i = GPU.vertexIndex();
	seen[i] += 1;
	return f32x4(i == 1 ? 3.0 : -1.0, i == 2 ? 3.0 : -1.0, 0.0, 1.0);
}

f32 readAt(ReadBuffer<f32> from, u32 i) { return from[i]; }

void addTo(ReadWriteBuffer<Inner> to, u32 i, f32 by) { to[i].uv.y += by; to[i].count += 1; }

@gpu(compute) public void buffers(ReadBuffer<f32> from, ReadWriteBuffer<Inner> to) {
	u32 i = GPU.globalId().x;
	if (i < 200) { addTo(to, i, readAt(from, 255 - i)); }
	GPU.waitForWorkgroup();
	if (i < 200) { to[i].tag = to[i].tag * 2; }
}

/// Two threads write the bytes of one word, at once.
@gpu(compute) public void bytes(ReadWriteBuffer<u8> to) {
	u32 i = GPU.globalId().x;
	to[i] = u8(to[i] + u8(i));
}

@gpu(vertex) public f32x4 plainVert() {
	u32 i = GPU.vertexIndex();
	return f32x4(i == 1 ? 3.0 : -1.0, i == 2 ? 3.0 : -1.0, 0.0, 1.0);
}

/// Pulls its place from one buffer and what moves it from another, by the draw's first vertex and instance.
@gpu(vertex) public f32x4 pulledVert(ReadBuffer<f32x4> places, ReadBuffer<f32x2> moves) {
	f32x4 at = places[GPU.vertexIndex()];
	f32x2 by = moves[GPU.instanceIndex()];
	return f32x4(at.x + by.x, at.y + by.y, at.z, at.w);
}

@gpu(pixel) public f32x4 plainFrag() { return f32x4(0.25, 0.5, 0.75, 1.0); }

@gpu(pixel) public f32x4 holedFrag() {
	if (GPU.pixelPosition().x < 8.0) { discardPixel(); }
	return f32x4(1.0);
}
"""

# Shaders that read textures, which the CPU has none of.
TEXTURES = """
/// Every kind of texture, through a function that takes it.
f32x4 texel(Texture2D<f32> from, u32x2 at, u32 level) { return load(from, at, level); }

@gpu(compute) public void pictures(Texture2D<f32> flat, Texture2DArray<f32> pages, Texture3D<f32> solid, Sampler smooth, WriteBuffer<f32x4> output) {
	u32 i = GPU.globalId().x;
	u32x2 at = u32x2(i % 8, i / 8);
	f32x2 middle = f32x2((f32(at.x) + 1.0) / 8.0, (f32(at.y) + 1.0) / 8.0);
	output[i * 8] = texel(flat, at, 0);
	output[i * 8 + 1] = texel(flat, u32x2(at.x / 2, at.y / 2), 1);
	output[i * 8 + 2] = load(pages, at, i % 3, 0);
	output[i * 8 + 3] = load(solid, u32x3(at.x, at.y, i % 4), 0);
	output[i * 8 + 4] = sampleLevel(flat, smooth, middle, 0.0);
	output[i * 8 + 5] = sampleLevel(pages, smooth, middle, i % 3, 0.0);
	output[i * 8 + 6] = sampleLevel(solid, smooth, f32x3(middle.x, middle.y, 0.25), 0.0);
	output[i * 8 + 7] = sampleLevel(flat, smooth, middle, 0.5);
}

@gpu(compute) public void stored(WriteTexture2D<rgba8unorm> bytes, WriteBuffer<u32> seen, WriteTexture2D<rgba32float> floats) {
	u32 i = GPU.globalId().x;
	u32x2 all = size(floats);
	store(bytes, u32x2(i, 0), f32x4(0.25));
	store(floats, u32x2(i % 8, i / 8), f32x4(f32(i)));
	seen[i] = all.y;
}

@gpu(compute) public void sizes(Texture2D<u32> flat, Texture2DArray<i32> pages, Texture3D<f32> solid, WriteBuffer<u32x4> output) {
	u32 i = GPU.globalId().x;
	if (i > 0) { return; }
	u32x2 a = size(flat, 1);
	u32x2 b = size(pages, 0);
	u32x3 c = size(solid, 0);
	output[0] = u32x4(a.x, a.y, b.x, b.y);
	output[1] = u32x4(c.x, c.y, c.z, layers(pages));
	output[2] = load(flat, u32x2(1, 2), 0);
	i32x4 d = load(pages, u32x2(3, 1), 2, 0);
	output[3] = u32x4(u32(d.x), u32(d.y), u32(d.z), u32(d.w));
}

/// Halves a picture: each pixel is the mean of the four texels that it covers. One draw for each level of a texture.
@gpu(pixel) public f32x4 halvedFrag(Texture2D<f32> picture) {
	f32x4 place = GPU.pixelPosition();
	u32x2 last = size(picture, 0);
	u32 x = u32(place.x) * 2;
	u32 y = u32(place.y) * 2;
	u32 right = min(x + 1, last.x - 1);
	u32 below = min(y + 1, last.y - 1);
	f32x4 above = load(picture, u32x2(x, y), 0) + load(picture, u32x2(right, y), 0);
	return (above + load(picture, u32x2(x, below), 0) + load(picture, u32x2(right, below), 0)) * 0.25;
}

/// The same with a filter, which takes the mean between four texels.
@gpu(pixel) public f32x4 smoothFrag(Texture2D<f32> picture, Sampler smooth) {
	f32x4 place = GPU.pixelPosition();
	return sample(picture, smooth, f32x2(place.x / 16.0, place.y / 16.0));
}
"""

PICTURES = {
    "positionFrag": Picture("f32x4", "return at * f32x4(0.5, 0.25, 1.0, 2.0);", 2, "f32x4", "pixel"),
    "tintedFrag": Picture("f32x4", "return k.color * (at.x * l + k.gain);", 2, "f32x4", "pixel",
                          (("Tint", "Tint(f32x4(0.1, 0.2, 0.3, 0.4), 0.5)"), ("f32", "0.125"))),
    "oneFrag": Picture("f32", "return at.x * at.y;", 41, "f32", "pixel"),
    "twoFrag": Picture("i32x2", "return i32x2(i32(at.x) - 9, i32(at.y));", 18, "i32x2", "pixel"),
    "threeFrag": Picture("u32x3", "return u32x3(u32(at.x), u32(at.y), 7);", 3, "u32x4", "u32x4(pixel.x, pixel.y, pixel.z, 0)"),
    "halfFrag": Picture("f16x4", "return f16x4(f16(at.x), f16(at.y), 0.5, 1.0);", 10, "f16x4", "pixel"),
    "shortFrag": Picture("u16x4", "return u16x4(u16(at.x), u16(at.y), 60000, 1);", 12, "u16x4", "pixel"),
}


def source() -> str:
    """The module `Shaders.Kernels`."""
    text = ["import Library.Core.Math;\n", TYPES.replace("\nstruct ", "\npublic struct "), HELPERS, MORE, TEXTURES]
    for name, kernel in KERNELS.items():
        inputs = [kind for kind, _ in kernel.inputs]
        values = [kind for kind, _ in kernel.values]
        takes = ", ".join(f"{kind} {word}" for kind, word in [*zip(inputs, "abc"), *zip(values, "kl")])
        bound = "".join(f"ReadBuffer<{kind}> {word}, " for kind, word in zip(inputs, "abc"))
        given = "".join(f", {kind} {word}" for kind, word in zip(values, "kl"))
        passed = ", ".join([*(f"{word}[i]" for word in "abc"[:len(inputs)]), *"kl"[:len(values)]])
        text.append(f"public {kernel.output} {name}Work({takes}) {{ {kernel.work} }}\n\n"
                    f"@gpu(compute) public void {name}({bound}WriteBuffer<{kernel.output}> output{given}) {{\n"
                    f"\tu32 i = GPU.globalId().x;\n\toutput[i] = {name}Work({passed});\n}}\n")
    for name, picture in PICTURES.items():
        given = [f"{kind} {word}" for (kind, _), word in zip(picture.values, "kl")]
        text.append(f"public {picture.output} {name}Work({', '.join(['f32x4 at', *given])}) {{ {picture.work} }}\n\n"
                    f"@gpu(pixel) public {picture.output} {name}({', '.join(given)}) {{\n"
                    f"\treturn {name}Work({', '.join(['GPU.pixelPosition()', *'kl'[:len(given)]])});\n}}\n")
    return "\n".join(text)


DRIVER = """import Library.Core.MemoryRange;
import Library.Core.StringBuilder;
import Shaders.Kernels;

/// A well spread number for each index and seed.
u32 noise(u32 i, u32 seed) {
	u32 x = (i + 1) * 2654435761 ^ (seed + 1) * 2246822519;
	x = (x ^ (x >> 15)) * 3266489917;
	return x ^ (x >> 13);
}

/// From -8 to 8 in steps that an f32 has.
f32 real(u32 i, u32 seed) { return f32(i32(noise(i, seed) >> 12) - 524288) / 65536.0; }

/// From 1 to 2, with all 24 bits in use, so that a product of two needs rounding.
f32 factor(u32 i, u32 seed) { return 1.0 + f32(noise(i, seed) >> 9) / 8388608.0; }

/// Prints a name and the bytes of what it is, as hexadecimal digits.
void show<T : bitwise>(string name, MemoryRange<T> data) {
	StringBuilder text = StringBuilder();
	string digits = "0123456789abcdef";
	MemoryRange<u8> bytes = data.asBytes();
	for (i64 i = 0; i < bytes.length; i += 1) {
		text.appendByte(digits.byteAt(i64(bytes[i] >> 4)));
		text.appendByte(digits.byteAt(i64(bytes[i] & 15)));
	}
	Console.print(name);
	Console.print(text.toString());
}
"""


def driver() -> str:
    """The program that makes every input and computes every output on the CPU."""
    text, cases = [DRIVER], [*KERNELS, *PICTURES]
    for name, case in (KERNELS | PICTURES).items():
        words = [*zip(case.values, "kl")]
        lines = [f"MemoryRange<{kind}> {word}Data = MemoryRange.allocate<{kind}>(1);" for (kind, _), word in words]
        lines += ["u32 i = 0;", *(f"{word}Data[0] = {make};" for (_, make), word in words)] if words else []
        if isinstance(case, Kernel):
            inputs, count, kind = [*zip(case.inputs, "abc")], case.count, case.output
            fill = [f"{word}Data[j] = {make};" for (_, make), word in inputs]
            fill += [f"outputs[j] = {name}Work({', '.join([*(f'{w}Data[j]' for _, w in inputs), *(f'{w}Data[0]' for _, w in words)])});"]
        else:
            inputs, count, kind = [], 256, case.texel
            passed = ["f32x4(f32(i % 16) + 0.5, f32(i / 16) + 0.5, 0.0, 1.0)", *(f"{word}Data[0]" for _, word in words)]
            fill = [f"{case.output} pixel = {name}Work({', '.join(passed)});", f"outputs[j] = {case.pack};"]
        lines += [f"MemoryRange<{one}> {word}Data = MemoryRange.allocate<{one}>({count});" for (one, _), word in inputs]
        lines += [f"MemoryRange<{kind}> outputs = MemoryRange.allocate<{kind}>({count});",
                  f"for (i64 j = 0; j < {count}; j += 1) {{", "\tu32 i = u32(j);", *(f"\t{line}" for line in fill), "}",
                  *(f'show("{name}.{word}", {word}Data);' for _, word in [*inputs, *words]), f'show("{name}.output", outputs);']
        if words:
            lines = [line.replace("\tu32 i = u32(j);", "\ti = u32(j);") for line in lines]
        text.append(f"void {name}Case() {{\n" + "".join(f"\t{line}\n" for line in lines) + "}\n")
    return "\n".join(text) + "\nvoid main() {\n" + "".join(f"\t{name}Case();\n" for name in cases) + "}\n"
