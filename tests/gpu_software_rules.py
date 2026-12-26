"""What the software device's rules say, worked out in exact fractions from their own words: which pixels and samples a shape
covers, what a format stores and loads, and what blending, a sampler, a cube and a depth give.

test_stdlib_gpu_software.py compares every device with it. Nothing here comes from a device's code.
"""

from __future__ import annotations

import math
import struct
from fractions import Fraction
from itertools import product

from gpu_software_scenes import (
    CELL, CUBE, CUBE_TEXELS, LEVEL_TEXELS, SIZE, SLOPE, TEXTURE, VOLUME, VOLUME_TEXELS, bits, f32, packed,
)  # fmt: skip

# Where a pixel's samples are, in 1/256 pixel from its upper left corner: the standard patterns of both APIs.
SAMPLES = {
    1: [(128, 128)],
    2: [(192, 192), (64, 64)],
    4: [(96, 32), (224, 96), (32, 160), (160, 224)],
    8: [(144, 80), (112, 176), (208, 144), (80, 48), (48, 208), (16, 112), (176, 240), (240, 16)],
}


def in_triangle(shape: tuple[int, ...], x: int, y: int) -> bool:
    """Whether a triangle covers the point: it's inside, or on a top or a left edge."""
    a, b, c = shape[0:2], shape[2:4], shape[4:6]
    area = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
    if area == 0:
        return False
    if area < 0:
        b, c = c, b
    for p, q in ((a, b), (b, c), (c, a)):  # clockwise on a screen whose y grows downwards
        side = (q[0] - p[0]) * (y - p[1]) - (q[1] - p[1]) * (x - p[0])
        top = q[1] == p[1] and q[0] > p[0]
        left = q[1] < p[1]
        if side < 0 or (side == 0 and not (top or left)):
            return False
    return True


def in_diamond(px: Fraction, py: Fraction, cx: int, cy: int, steep: bool) -> bool:
    """Whether a point is in a pixel's diamond, with its lower edges and lower corner, and the right one for steep lines."""
    dx, dy = px - cx, py - cy
    reach = abs(dx) + abs(dy)
    return reach < 128 or (reach == 128 and (dy > 0 or (steep and dx == 128)))


def on_line(shape: tuple[int, ...], cx: int, cy: int) -> bool:
    """Whether the line from the first to the second point leaves the diamond of the pixel with this center."""
    x0, y0, x1, y1 = shape
    dx, dy = x1 - x0, y1 - y0
    steep = abs(dy) > abs(dx)
    if in_diamond(Fraction(x1), Fraction(y1), cx, cy, steep):
        return False
    first, last = Fraction(0), Fraction(1)
    for sx, sy in ((1, 1), (1, -1), (-1, 1), (-1, -1)):  # the diamond is where all four of these are at most 128
        at = sx * (x0 - cx) + sy * (y0 - cy)
        slope = sx * dx + sy * dy
        if slope == 0:
            if at > 128:
                return False
        elif slope > 0:
            last = min(last, Fraction(128 - at, slope))
        else:
            first = max(first, Fraction(128 - at, slope))
    if first > last:
        return False
    return any(in_diamond(x0 + dx * t, y0 + dy * t, cx, cy, steep) for t in (first, (first + last) / 2, last))


def on_point(shape: tuple[int, ...], x: int, y: int) -> bool:
    """Whether a point covers a center: the square around it does, with its top and left edges."""
    inside = all(0 <= v <= SIZE * CELL for v in shape)
    return inside and shape[0] - 128 <= x < shape[0] + 128 and shape[1] - 128 <= y < shape[1] + 128


def expected(covered, shape: tuple[int, ...], samples: int = 1) -> list[str]:
    """The picture of a white shape on black: the part of each pixel's samples that `covered` finds in the shape."""
    hits = lambda x, y: sum(covered(shape, x * CELL + sx, y * CELL + sy) for sx, sy in SAMPLES[samples])
    return ["".join(f"{unorm(hits(x, y) / samples, 255):02x}" for x in range(SIZE)) for y in range(SIZE)]


def picture(lines: list[str]) -> list[str]:
    """The first channel of 8-bit colors: two hexadecimal digits for each pixel."""
    return ["".join(f"{word & 255:02x}" for word in words(line)) for line in lines]


def words(line: str) -> list[int]:
    return [int(word) for word in line.split(" ")]


def numbers_of(line: str) -> list[float]:
    return [struct.unpack("<f", struct.pack("<I", word))[0] for word in words(line)]


def unorm(value: float, most: int) -> int:
    """A color as a whole number from 0 to `most`: NaN is 0, and a half goes up."""
    if math.isnan(value) or value <= 0:
        return 0
    return most if value >= 1 else math.floor(Fraction(value) * most + Fraction(1, 2))


def to_linear(code: float) -> float:
    c = code / 255
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def to_srgb(value: float) -> int:
    if math.isnan(value) or value <= 0:
        return 0
    if value >= 1:
        return 255
    return math.floor((value * 12.92 if value <= 0.0031308 else 1.055 * value ** (1 / 2.4) - 0.055) * 255 + 0.5)


def whole(value: float, low: int, high: int) -> int:
    """The whole number towards zero from a float. NaN is 0, and what doesn't fit the nearest number that does."""
    if math.isnan(value):
        return 0
    return max(low, min(high, math.trunc(max(-1e30, min(1e30, value)))))


# How each format stores four floats.
STORES = {
    "R8Unorm": lambda v: bytes([unorm(v[0], 255)]),
    "RG8Unorm": lambda v: bytes(unorm(c, 255) for c in v[:2]),
    "RGBA8Unorm": lambda v: bytes(unorm(c, 255) for c in v),
    "BGRA8Unorm": lambda v: bytes(unorm(c, 255) for c in (v[2], v[1], v[0], v[3])),
    "RGBA8UnormSRGB": lambda v: bytes([to_srgb(v[0]), to_srgb(v[1]), to_srgb(v[2]), unorm(v[3], 255)]),
    "BGRA8UnormSRGB": lambda v: bytes([to_srgb(v[2]), to_srgb(v[1]), to_srgb(v[0]), unorm(v[3], 255)]),
    "R16Unorm": lambda v: struct.pack("<H", unorm(v[0], 65535)),
    "RGBA16Unorm": lambda v: struct.pack("<4H", *(unorm(c, 65535) for c in v)),
    "RGB10A2Unorm": lambda v: struct.pack("<I", sum(unorm(c, m) << at for c, m, at in zip(v, (1023, 1023, 1023, 3), (0, 10, 20, 30)))),
    "RG16Float": lambda v: packed("<e", v[0]) + packed("<e", v[1]),
    "RGBA32Float": lambda v: struct.pack("<4f", *v),
    "R16Uint": lambda v: struct.pack("<H", whole(v[0], 0, 65535)),
    "RG32Uint": lambda v: struct.pack("<2I", *(whole(c, 0, 2**32 - 1) for c in v[:2])),
    "R32Sint": lambda v: struct.pack("<i", whole(v[0], -(2**31), 2**31 - 1)),
}


LOADS = {
    "R8Unorm": lambda raw: [[f32(c / 255), 0.0, 0.0, 1.0] for c in raw],
    "RGBA8UnormSRGB": lambda raw: [[f32(to_linear(c)) for c in raw[i : i + 3]] + [f32(raw[i + 3] / 255)] for i in range(0, len(raw), 4)],
    "RGB10A2Unorm": lambda raw: [[f32((w >> at & m) / m) for at, m in ((0, 1023), (10, 1023), (20, 1023), (30, 3))] for (w,) in struct.iter_unpack("<I", raw)],
    "RGBA16Unorm": lambda raw: [[f32(c / 65535) for c in w] for w in struct.iter_unpack("<4H", raw)],
    "RG16Float": lambda raw: [[a, b, 0.0, 1.0] for a, b in struct.iter_unpack("<2e", raw)],
}


FACTORS = {
    "Zero": lambda s, d, k: [0.0] * 4,
    "One": lambda s, d, k: [1.0] * 4,
    "SrcColor": lambda s, d, k: s,
    "OneMinusSrcColor": lambda s, d, k: [1 - c for c in s],
    "SrcAlpha": lambda s, d, k: [s[3]] * 4,
    "OneMinusSrcAlpha": lambda s, d, k: [1 - s[3]] * 4,
    "DstColor": lambda s, d, k: d,
    "OneMinusDstColor": lambda s, d, k: [1 - c for c in d],
    "DstAlpha": lambda s, d, k: [d[3]] * 4,
    "OneMinusDstAlpha": lambda s, d, k: [1 - d[3]] * 4,
    "SrcAlphaSaturated": lambda s, d, k: [min(s[3], 1 - d[3])] * 3 + [1.0],
    "ConstantColor": lambda s, d, k: k,
    "OneMinusConstantColor": lambda s, d, k: [1 - c for c in k],
}


BLEND_OPERATIONS = {
    "Add": lambda s, d, sf, df: s * sf + d * df,
    "Subtract": lambda s, d, sf, df: s * sf - d * df,
    "ReverseSubtract": lambda s, d, sf, df: d * df - s * sf,
    "Min": lambda s, d, sf, df: min(s, d),
    "Max": lambda s, d, sf, df: max(s, d),
}


def blended(case: tuple) -> list[float]:
    """The color that a blend gives, before it's stored."""
    form, pick, ops, mask, source, target, constant = case
    raw = STORES[form](target)
    held = list(target) if form == "RGBA32Float" else {
        "RGBA8Unorm": lambda: [c / 255 for c in raw],
        "RGBA8UnormSRGB": lambda: [to_linear(c) for c in raw[:3]] + [raw[3] / 255],
        "RGB10A2Unorm": lambda: LOADS["RGB10A2Unorm"](raw)[0],
    }[form]()
    if form != "RGBA32Float":
        source, constant = ([min(1.0, max(0.0, c)) for c in v] for v in (source, constant))
    factor = [FACTORS[name](source, held, constant) for name in pick]
    rgb = [BLEND_OPERATIONS[ops[0]](source[c], held[c], factor[0][c], factor[1][c]) for c in range(3)]
    alpha = BLEND_OPERATIONS[ops[1]](source[3], held[3], factor[2][3], factor[3][3])
    return [v if mask >> c & 1 else held[c] for c, v in enumerate(rgb + [alpha])]


def wrapped(at: int, size: int, mode: str) -> int | None:
    """The texel for a number outside of a row, by the definitions in Vulkan's chapter on image operations."""
    if mode == "ClampToEdge":
        return max(0, min(size - 1, at))
    if mode == "Repeat":
        return at % size
    if mode == "MirrorRepeat":
        there = at % (2 * size) - size
        return size - 1 - (there if there >= 0 else -(1 + there))
    return at if 0 <= at < size else None


def nearby(coordinate: float, size: int, linear: bool) -> list[tuple[int, Fraction]]:
    """The places in a row of texels that a coordinate takes, which can be outside of it, with their weights in 1/256."""
    scaled = Fraction(0 if math.isnan(coordinate) else max(-(2**40), min(2**40, Fraction(coordinate) * size)))
    if not linear:
        return [(math.floor(scaled), Fraction(1))]
    steps = math.floor((scaled - Fraction(1, 2)) * 256 + Fraction(1, 2))
    first, weight = steps // 256, Fraction(steps % 256, 256)
    return [(first, 1 - weight), (first + 1, weight)]


def filtered(coordinate: float, size: int, mode: str, linear: bool) -> list[tuple[int | None, Fraction]]:
    """The texels that these places stand for in an address mode. None is the border."""
    return [(wrapped(at, size, mode), weight) for at, weight in nearby(coordinate, size, linear)]


def sample(at: tuple[float, ...], mode: str, linear: bool, mip_linear: bool, border: float) -> Fraction:
    """What a sample of the texture with two levels gives."""
    u, v, _, lod = at
    level = Fraction(0 if math.isnan(lod) else max(0.0, min(1000.0, lod)))
    steps = min(256, math.floor(level * 256 + Fraction(1, 2))) if mip_linear else 256 * min(1, math.floor(level + Fraction(1, 2)))
    total = Fraction(0)
    for mip, share in ((steps // 256, 1 - Fraction(steps % 256, 256)), (steps // 256 + 1, Fraction(steps % 256, 256))):
        if share == 0:
            continue
        width, height = max(1, TEXTURE[0] >> mip), max(1, TEXTURE[1] >> mip)
        for x, wx in filtered(u, width, mode, linear):
            for y, wy in filtered(v, height, mode, linear):
                texel = border if x is None or y is None else LEVEL_TEXELS[mip][y * width + x]
                total += share * wx * wy * Fraction(texel)
    return total


# For each face of a cube, the direction to its middle, and those to the right and down on it.
FACES = [
    ((1, 0, 0), (0, 0, -1), (0, -1, 0)),
    ((-1, 0, 0), (0, 0, 1), (0, -1, 0)),
    ((0, 1, 0), (1, 0, 0), (0, 0, 1)),
    ((0, -1, 0), (1, 0, 0), (0, 0, -1)),
    ((0, 0, 1), (1, 0, 0), (0, -1, 0)),
    ((0, 0, -1), (-1, 0, 0), (0, -1, 0)),
]


def on_cube(face: int, out: int, right: int, down: int) -> tuple[int, ...]:
    """A point given by its distances along a face's three directions."""
    return tuple(out * a + right * b + down * c for a, b, c in zip(*FACES[face]))


# The texels of the cube by where their centers are, on a cube with sides of 2 * CUBE.
CUBE_CENTERS = {
    on_cube(face, CUBE, 2 * x + 1 - CUBE, 2 * y + 1 - CUBE): Fraction(CUBE_TEXELS[(face * CUBE + y) * CUBE + x]) for face, y, x in product(range(6), range(CUBE), range(CUBE))
}


def cube_texel(face: int, x: int, y: int) -> Fraction | None:
    """A texel by its place on a face. One step beyond an edge is the texel around that edge, and there is none beyond a
    corner."""
    right, down = 2 * x + 1 - CUBE, 2 * y + 1 - CUBE
    beyond = [max(abs(v) - CUBE, 0) for v in (right, down)]
    if all(beyond):
        return None
    right, down = (max(-CUBE, min(CUBE, v)) for v in (right, down))
    return CUBE_CENTERS[on_cube(face, CUBE - max(beyond), right, down)]


def cube_places(direction: tuple[float, ...], linear: bool) -> list[tuple[tuple[int, int, int], Fraction]]:
    """The places (face, x, y) that a direction into the cube takes, and their weights: z counts before y, and y before x, if two
    are as long."""
    at = [Fraction(c) for c in direction[:3]]
    longest = max(abs(c) for c in at)
    axis = max(n for n in range(3) if abs(at[n]) == longest)
    face = axis * 2 + (at[axis] < 0)
    u, v = ((sum(a * b for a, b in zip(at, FACES[face][k])) / longest + 1) / 2 for k in (1, 2))
    if not linear:
        return [((face, *(min(CUBE - 1, math.floor(c * CUBE)) for c in (u, v))), Fraction(1))]
    return [((face, x, y), wx * wy) for (x, wx), (y, wy) in product(nearby(u, CUBE, True), nearby(v, CUBE, True))]


def cube_texels(direction: tuple[float, ...], linear: bool) -> list[tuple[Fraction | None, Fraction]]:
    """The texels that a direction into the cube takes, and their weights."""
    return [(cube_texel(*place), weight) for place, weight in cube_places(direction, linear)]


def beyond_edge(direction: tuple[float, ...]) -> bool:
    """Whether a filtered sample takes a texel from around an edge of the cube."""
    return any(not 0 <= c < CUBE for (_, *at), _ in cube_places(direction, True) for c in at)


def cube_corner(direction: tuple[float, ...]) -> bool:
    """Whether three faces meet between the texels that a filtered sample takes."""
    return any(value is None for value, _ in cube_texels(direction, True))


def cube_sample(direction: tuple[float, ...], linear: bool) -> Fraction:
    """What a direction into the cube gives. The missing texel where three faces meet is the average of the others."""
    found = cube_texels(direction, linear)
    average = sum(value for value, _ in found if value is not None) / sum(value is not None for value, _ in found)
    return sum((average if value is None else value) * weight for value, weight in found)


def volume_sample(at: tuple[float, ...], mode: str, linear: bool) -> Fraction:
    """What a sample of the 3D texture gives, with a white border."""
    total = Fraction(0)
    for picks in product(*(filtered(c, size, mode, linear) for c, size in zip(at, VOLUME))):
        (x, wx), (y, wy), (z, wz) = picks
        texel = 1.0 if None in (x, y, z) else VOLUME_TEXELS[(z * VOLUME[1] + y) * VOLUME[0] + x]
        total += wx * wy * wz * Fraction(texel)
    return total


def compared_share(at: tuple[float, ...], linear: bool) -> Fraction:
    """The part of the depths around a place in the slope that are at least as great as `at`'s third number."""
    depths = numbers_of(" ".join(map(str, depth_words(("D32Float", (0.0, 0.0, 0.0), 0.0, 1.0, SLOPE)))))
    u, v = (filtered(c, 4, "ClampToEdge", linear) for c in at[:2])
    return sum((wx * wy for (x, wx), (y, wy) in product(u, v) if at[2] <= depths[y * 4 + x]), Fraction(0))


def on_screen(view: tuple[float, ...], corner: tuple[float, ...]) -> tuple[Fraction, Fraction]:
    """Where the viewport puts a corner (x, y, w), in pixels."""
    left, top, width, height = map(Fraction, view)
    x, y, w = map(Fraction, corner)
    return left + (x / w + 1) * width / 2, top + (1 - y / w) * height / 2


def seen(view: tuple[float, ...], scissor: tuple[int, ...], x: int, y: int) -> bool:
    """Whether a pixel is inside the scissor, and its center inside the viewport."""
    inside = all(first <= at < first + count for first, count, at in zip(scissor[:2], scissor[2:], (x, y)))
    return inside and all(first <= at + 0.5 < Fraction(first) + Fraction(count) for first, count, at in zip(view[:2], view[2:], (x, y)))


def view_mask(view: tuple[float, ...], scissor: tuple[int, ...], rounded: tuple[int, ...]) -> list[int]:
    """One bit per pixel center inside both the visible rectangle and the triangle."""
    return [sum(1 << x for x in range(SIZE) if seen(view, scissor, x, y) and in_triangle(rounded, x * CELL + 128, y * CELL + 128)) for y in range(SIZE)]


def beside_edge(corners: list, x: Fraction | int, y: Fraction | int, reach: Fraction | int) -> bool:
    """Whether a point is so near to an edge that moving the edge by `reach` along both axes can change its side."""
    for (px, py), (qx, qy) in zip(corners, corners[1:] + corners[:1]):
        dx, dy = qx - px, qy - py
        if abs(dx * (y - py) - dy * (x - px)) <= reach * (abs(dx) + abs(dy)):
            return True
    return False


def shares(corners: list[tuple[Fraction, Fraction]], x: Fraction, y: Fraction) -> list[Fraction]:
    """How much each corner of a triangle counts at a point of the screen."""
    (ax, ay), (bx, by), (cx, cy) = corners
    area = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)
    second = ((x - ax) * (cy - ay) - (y - ay) * (cx - ax)) / area
    third = ((bx - ax) * (y - ay) - (by - ay) * (x - ax)) / area
    return [1 - second - third, second, third]


def value_in_perspective(corners: list[tuple[int, int, float, float]], x: int, y: int) -> Fraction:
    """What a triangle's corners (x, y, w, value) give at a point. Places are in 1/256 pixel."""
    parts = [s / Fraction(w) for s, (_, _, w, _) in zip(shares([corner[:2] for corner in corners], Fraction(x), Fraction(y)), corners)]
    return sum(p * Fraction(value) for p, (_, _, _, value) in zip(parts, corners)) / sum(parts)


def depth_words(case: tuple) -> list[int]:
    """The 16 depths that a case leaves, as the format stores them."""
    form, (units, slope, clamp), near, far, shape = case
    # The corners' z is an f32 before the viewport's range is applied.
    corners = [(Fraction(x), Fraction(y)) for x, y, _ in shape]
    z = [Fraction(f32(near)) + Fraction(f32(c)) * (Fraction(f32(far)) - Fraction(f32(near))) for _, _, c in shape]
    at = lambda x, y: sum(s * v for s, v in zip(shares(corners, Fraction(x), Fraction(y)), z))
    across, down = abs(at(1, 0) - at(0, 0)), abs(at(0, 1) - at(0, 0))
    unit = Fraction(2) ** (math.frexp(max(abs(v) for v in z))[1] - 1 - 23 if form == "D32Float" else -24)
    offset = Fraction(units) * unit + Fraction(slope) * max(across, down)
    offset = min(offset, Fraction(clamp)) if clamp > 0 else max(offset, Fraction(clamp)) if clamp < 0 else offset
    made = []
    for y in range(4):
        for x in range(4):
            value = at(x + Fraction(1, 2), y + Fraction(1, 2)) + offset
            value = max(Fraction(0), min(Fraction(1), value))
            made.append(bits(float(value)) if form == "D32Float" else unorm(f32(float(value)), 2**24 - 1))
    return made


def smaller_colors(name: str, width: int, height: int, raw: bytes) -> list[list[Fraction]]:
    """The colors of the next level: a linear sample of this one at each new texel's center."""
    channels = 1 if name == "R32Float" else 4
    codes = struct.unpack(f"<{width * height}f", raw) if channels == 1 else raw
    load = {"R32Float": lambda c, k: c, "RGBA8Unorm": lambda c, k: Fraction(c, 255), "RGBA8UnormSRGB": lambda c, k: Fraction(c, 255) if k == 3 else to_linear(c)}[name]
    made = []
    for y in range(max(1, height // 2)):
        for x in range(max(1, width // 2)):
            color = [Fraction(0)] * 4
            for x0, wx in filtered(Fraction(2 * x + 1, 2 * max(1, width // 2)), width, "ClampToEdge", True):
                for y0, wy in filtered(Fraction(2 * y + 1, 2 * max(1, height // 2)), height, "ClampToEdge", True):
                    for k in range(channels):
                        color[k] += wx * wy * Fraction(load(codes[(y0 * width + x0) * channels + k], k))
            made.append(color)
    return made


def smaller(name: str, width: int, height: int, raw: bytes) -> bytes:
    """The texels of the next level."""
    return b"".join(struct.pack("<f", color[0]) if name == "R32Float" else STORES[name](color) for color in smaller_colors(name, width, height, raw))
