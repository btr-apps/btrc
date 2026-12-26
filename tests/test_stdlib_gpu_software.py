"""The software device's rules: which pixels a shape covers, and what is stored for them.

What a scene should give is worked out here in exact fractions, from the rules' own words and not from the device's
code. The scenes are in gpu_software_scenes.py. All of them are one program, so that it is built once.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests/test_stdlib_gpu_software.py
"""

from __future__ import annotations

import functools
import math
import os
import struct
import subprocess
import sys
import tempfile
import unittest
from fractions import Fraction
from itertools import batched, product
from pathlib import Path
from typing import NamedTuple

from gpu_expected import needs_gpu, no_gpu
from gpu_failing_driver import NO_BYTES_C, Changed, rebuild
from gpu_software_scenes import (
    BLEND_FACTORS, BLEND_OPS, BLENDS, CELL, COMPARED, COORDINATES, CUBE, CUBE_TEXELS, DEPTHS, DIRECTIONS, EXACT, HALVES, HUGE, LARGEST, LEVEL_TEXELS, LINES,
    MIP_TEXELS, MIPS, MODES, PERSPECTIVE, POINTS, RAW, SIZE, SLOPE, SPECIAL, STEPS, STORED, TEXTURE, TRIANGLES, VALUES, VOLUME, VOLUME_PLACES, VOLUME_TEXELS,
    WILD, Views, bits, f32, packed, program, views_up_to,
)  # fmt: skip
from gpu_software_shaders import HLSL
from test_stdlib_gpu_faults import vulkan_drivers
from test_stdlib_gpu_rules import find_glslang
from test_stdlib_gpu_xplat import LANGUAGE, build, cross_target_sdkroot, find_vulkan_loader, make_gpu_app, run_gpu_app

# A driver without D24_UNORM_S8_UINT, which is 129. Vulkan promises only this format or D32_SFLOAT_S8_UINT.
NO_DEPTH_24 = Changed("Library.GPU.RawVulkan", {
    "raw_vkGetPhysicalDeviceFormatProperties": "if (format == 129) { memset(pFormatProperties, 0, sizeof(VkFormatProperties)); return; }",
    "raw_vkGetPhysicalDeviceImageFormatProperties": 'if (format == 129) { fprintf(stderr, "this device has no D24_UNORM_S8_UINT\\n"); exit(9); }',
}, "#include <stdio.h>\n#include <stdlib.h>\n#include <string.h>")  # fmt: skip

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


def cube_texels(direction: tuple[float, ...], linear: bool) -> list[tuple[Fraction | None, Fraction]]:
    """The texels that a direction into the cube takes, and their weights: z counts before y, and y before x, if two are
    as long."""
    at = [Fraction(c) for c in direction[:3]]
    longest = max(abs(c) for c in at)
    axis = max(n for n in range(3) if abs(at[n]) == longest)
    face = axis * 2 + (at[axis] < 0)
    u, v = ((sum(a * b for a, b in zip(at, FACES[face][k])) / longest + 1) / 2 for k in (1, 2))
    if not linear:
        return [(cube_texel(face, *(min(CUBE - 1, math.floor(c * CUBE)) for c in (u, v))), Fraction(1))]
    return [(cube_texel(face, x, y), wx * wy) for (x, wx), (y, wy) in product(nearby(u, CUBE, True), nearby(v, CUBE, True))]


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


def check_view_pairs(test: unittest.TestCase, lines: list[str], views: Views, drops_far: bool = False) -> None:
    """Both halves cover each visible pixel exactly once, even on the diagonal, before and after trimming."""
    for view, rows in views.pairs.items():
        left, top, width, height = view
        across = sum(1 << x for x in range(SIZE) if left <= x < left + width)
        square = [across if top <= y < top + height else 0 for y in range(SIZE)]
        masks = [words(line) for line in lines[rows]]
        test.assertEqual(len(masks), 4 if any(square) else 2, view)
        for n, (one, other) in enumerate(batched(masks, 2)):
            if drops_far and n == 0 and not any(one + other):
                continue
            with test.subTest(view=view, trimmed=bool(n)):
                test.assertEqual([a & b for a, b in zip(one, other, strict=True)], [0] * SIZE)
                test.assertEqual([a | b for a, b in zip(one, other, strict=True)], square)


def beside_edge(corners: list[tuple[Fraction, Fraction]], x: Fraction, y: Fraction, reach: Fraction) -> bool:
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


def value_in_perspective(corners: list[tuple[int, int, float, float]], x: int, y: int) -> Fraction | None:
    """What a triangle's corners (x, y, w, value) give at the center of a pixel. None if it doesn't cover it."""
    if not in_triangle(tuple(v for corner in corners for v in corner[:2]), x * CELL + 128, y * CELL + 128):
        return None
    places = [(Fraction(px, CELL), Fraction(py, CELL)) for px, py, _, _ in corners]
    parts = [s / Fraction(w) for s, (_, _, w, _) in zip(shares(places, x + Fraction(1, 2), y + Fraction(1, 2)), corners)]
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


def by_name(printed: list[str]) -> dict[str, list[str]]:
    """Lines by the name that each of them begins with."""
    lines: dict[str, list[str]] = {}
    for line in printed:
        name, _, rest = line.partition(": ")
        lines.setdefault(name, []).append(rest)
    return lines


@functools.cache
def printed() -> dict[str, list[str]]:
    """What the scenes print on the software device."""
    return by_name(run_gpu_app("SoftwareScenes", program("Software")))


class SoftwareDeviceTests(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        # Builds and runs the program here, so that a mistake in it is one error and not one for each test.
        printed()

    def assert_pictures(self, name: str, covered, shapes: list[tuple[int, ...]], samples: int = 1) -> None:
        rows = picture(printed()[name])
        self.assertEqual(len(rows), len(shapes) * SIZE)
        for n, shape in enumerate(shapes):
            with self.subTest(shape):
                self.assertEqual(rows[n * SIZE : (n + 1) * SIZE], expected(covered, shape, samples))

    def test_a_write_partly_past_the_end_changes_nothing(self):
        self.assertEqual(printed()["past the end"], ["IndexError", " ".join("0" * 16)])

    def test_integers_keep_their_bits(self):
        self.assertEqual(printed()["integers"], [" ".join(map(str, EXACT[:4]))] * 2 + [str(EXACT[4])] * 2)

    def test_whole_numbers_are_refused_where_floats_belong(self):
        self.assertEqual(printed()["refused"], [
            "varying 0 holds whole numbers, which can't be interpolated: name it in flatVaryingMask",
            "color target 0 doesn't hold whole numbers: give it a color with emitAt",
        ])  # fmt: skip

    def test_each_format_stores_colors_by_its_rule(self):
        self.assertEqual(tuple(STORES), STORED)
        stored = [(VALUES + VALUES)[n : n + 4] for n in range(len(VALUES))]
        for name, store in STORES.items():
            cases = stored + ([] if "Float" in name else [SPECIAL, SPECIAL[1:] + SPECIAL[:1]])
            raw = b"".join(store(v) for v in cases)
            expected = list(struct.unpack(f"<{(len(raw) + 3) // 4}I", raw.ljust((len(raw) + 3) // 4 * 4, b"\0")))
            with self.subTest(name):
                self.assertEqual(words(printed()[f"store {name}"][0]), expected)

    def test_each_format_loads_what_a_store_gives_back(self):
        for name, raw in RAW.items():
            with self.subTest(name):
                self.assertEqual(numbers_of(printed()[f"load {name}"][0]), [c for texel in LOADS[name](raw) for c in texel])
                self.assertEqual(struct.pack(f"<{len(raw) // 4}I", *words(printed()[f"load and store {name}"][0])), raw)

    def test_blending_uses_the_factors_and_the_range_of_the_format(self):
        self.assertEqual((tuple(FACTORS), tuple(BLEND_OPERATIONS)), (BLEND_FACTORS, BLEND_OPS))
        lines = {name: iter(printed()[f"blend {name}"]) for name in {case[0] for case in BLENDS}}
        for case in BLENDS:
            line = next(lines[case[0]])
            with self.subTest(case):
                if case[0] == "RGBA32Float":
                    # Two products and a sum of numbers up to 1.5 squared, each rounded to f32.
                    for got, want in zip(numbers_of(line), blended(case)):
                        self.assertAlmostEqual(got, want, delta=2**-20)
                else:
                    self.assertEqual(struct.pack("<I", words(line)[0]), STORES[case[0]](blended(case)))

    def test_a_sample_takes_the_texels_that_the_address_mode_names(self):
        for mode in MODES:
            for how in ("Nearest", "Linear"):
                got = numbers_of(printed()[f"sample {mode} {how}"][0])[::4]
                for at, value in zip(COORDINATES, got, strict=True):
                    with self.subTest((mode, how, at)):
                        want = float(sample(at, mode, how == "Linear", how == "Linear", 1.0))
                        # With one level every step is exact. Mixing two levels rounds to f32.
                        self.assertAlmostEqual(value, want, delta=2**-22 if at[3] > 0 else 0)

    def test_a_sampler_filters_by_whether_the_texture_gets_smaller(self):
        got = numbers_of(printed()["sample by level"][0])[::4]
        for at, value in zip(COORDINATES, got, strict=True):
            with self.subTest(at):
                self.assertEqual(value, float(sample(at, "Repeat", at[3] > 0, False, 1.0)))

    def test_a_sample_of_a_3d_texture_filters_along_all_three_axes(self):
        for mode, how in product(("Repeat", "ClampToBorder"), ("Nearest", "Linear")):
            for at, value in zip(VOLUME_PLACES, numbers_of(printed()[f"volume {mode} {how}"][0])[::4], strict=True):
                with self.subTest((mode, how, at)):
                    # Seven mixes of two numbers from 0 to 1, of which each can round to f32.
                    self.assertAlmostEqual(value, float(volume_sample(at, mode, how == "Linear")), delta=2**-22)

    def test_a_sample_of_a_cube_goes_on_around_edges_and_corners(self):
        for how in ("Nearest", "Linear"):
            for at, value in zip(DIRECTIONS, numbers_of(printed()[f"cube {how}"][0])[::4], strict=True):
                with self.subTest((how, at)):
                    self.assertAlmostEqual(value, float(cube_sample(at, how == "Linear")), delta=2**-22)

    def test_a_comparison_filters_the_answers_and_not_the_depths(self):
        for how in ("Nearest", "Linear"):
            for at, value in zip(COMPARED, numbers_of(printed()[f"slope {how}, compared"][0])[::4], strict=True):
                with self.subTest((how, at)):
                    self.assertEqual(value, float(compared_share(at, how == "Linear")))

    def test_viewports_up_to_the_limits_place_every_corner_exactly(self):
        lines, views = printed()["view"], views_up_to(LARGEST)
        self.assertEqual((printed()["views up to"], len(lines)), ([str(LARGEST)], len(views.cases) + len(WILD) + len(HUGE)))
        for (view, scissor, corners), line in zip(views.cases, lines):
            at = [on_screen(view, corner) for corner in corners]
            rounded = tuple(round(c * CELL) for place in at for c in place)
            with self.subTest((view, scissor, corners)):
                self.assertEqual(words(line), view_mask(view, scissor, rounded))

    def test_the_largest_viewport_shows_each_pixel_once_wherever_it_starts(self):
        """The two triangles over it share its diagonal: together they cover what is inside, and no pixel twice."""
        check_view_pairs(self, printed()["view"], views_up_to(LARGEST))

    def test_a_position_that_is_not_finite_draws_nothing(self):
        for corner, line in zip(WILD, printed()["view"][len(views_up_to(LARGEST).cases) :]):
            with self.subTest(corner):
                self.assertEqual(words(line), [0] * SIZE)

    def test_a_corner_far_outside_is_cut_off_within_a_step(self):
        view = (-LARGEST / 2, -LARGEST / 2, LARGEST, LARGEST)
        for (x, y, _, w), line in zip(HUGE, printed()["view"][len(views_up_to(LARGEST).cases) + len(WILD) :], strict=True):
            corners = [on_screen(view, corner) for corner in ((x, y, w), (3.0, -1.0, 1.0), (-1.0, 3.0, 1.0))]
            exact = tuple(c * CELL for place in corners for c in place)
            for n, row in enumerate(words(line)):
                for column in range(SIZE):
                    center = Fraction(2 * column + 1, 2), Fraction(2 * n + 1, 2)
                    if not beside_edge(corners, *center, Fraction(1, CELL)):
                        with self.subTest((x, y, w, column, n)):
                            self.assertEqual(bool(row >> column & 1), in_triangle(exact, *(c * CELL for c in center)))

    def test_a_long_draw_goes_on_after_its_memory_is_full(self):
        self.assertEqual({word & 255 for line in printed()["many"] for word in words(line)}, {3})

    def test_a_picture_is_the_same_whole_and_in_bands(self):
        """A large draw goes to several cores, in bands of rows. A band alone is too small for that."""
        differ, drawn = words(printed()["bands"][0])
        self.assertEqual(differ, 0)
        self.assertGreater(drawn, 1024 * 512)

    def test_the_level_of_detail_follows_the_coordinates(self):
        lines = printed()["levels textured"]
        for n, (right, down) in enumerate(STEPS):
            level = min(6.0, max(0.0, math.log2(max(right, down))))
            with self.subTest((right, down)):
                got = {number for line in lines[n * 16 : n * 16 + 16] for number in numbers_of(line)[::4]}
                self.assertEqual(got, {math.floor(level * 256 + 0.5) / 256})
        # The first sample is of level 1, so the second one's coordinates move by 4 texels, which is level 2.
        self.assertEqual({number for line in printed()["levels chained"] for number in numbers_of(line)[::4]}, {2.0})

    def test_values_between_the_corners_are_right_in_perspective(self):
        lines = iter(printed()["perspective"])
        for corners in PERSPECTIVE:
            for y in range(SIZE):
                row = numbers_of(next(lines))
                for x in range(SIZE):
                    want = value_in_perspective(corners, x, y)
                    self.assertEqual(row[x * 4 + 1], 0.0 if want is None else 1.0)
                    # Two shares, two products and two sums, each rounded to f32, of values up to 8.
                    self.assertAlmostEqual(row[x * 4], float(want or 0), delta=2**-18)

    def test_a_net_that_is_cut_by_the_near_plane_covers_each_pixel_once(self):
        rows = picture(printed()["ground"])
        self.assertEqual({row for row in rows[:32]}, {"00" * 64})
        self.assertEqual({row for row in rows[40:63]}, {"01" * 64})
        self.assertLessEqual({row[x : x + 2] for row in rows for x in range(0, 128, 2)}, {"00", "01"})

    def test_a_depth_is_biased_and_rounded_by_its_format(self):
        pictures = {name: batched(printed()[f"depth {name}"], 4) for name in ("D32Float", "D24PlusStencil8")}
        for case in DEPTHS:
            got = [w for line in next(pictures[case[0]]) for w in words(line)]
            with self.subTest(case):
                self.assertEqual([w & 0xFFFFFF for w in got] if case[0] != "D32Float" else got, depth_words(case))

    def test_a_smaller_level_is_a_linear_sample_of_the_one_above(self):
        for name, (width, height) in MIPS.items():
            raw = MIP_TEXELS[name]
            lines = iter(printed()[f"mips {name}"])
            while width > 1 or height > 1:
                raw = smaller(name, width, height, raw)
                width, height = max(1, width // 2), max(1, height // 2)
                got = b"".join(struct.pack(f"<{width}I", *words(next(lines))) for _ in range(height))
                with self.subTest((name, width)):
                    if name == "R32Float":
                        for a, b in zip(struct.iter_unpack("<f", got), struct.iter_unpack("<f", raw), strict=True):
                            self.assertAlmostEqual(a[0], b[0], delta=2**-22)
                    else:
                        self.assertEqual(got, raw)

    def test_a_point_covers_the_square_around_it(self):
        self.assert_pictures("points", on_point, POINTS)

    def test_a_draw_allocates_nothing_once_it_ran(self):
        self.assertEqual(printed()["allocations"], ["0"])

    def test_a_triangle_covers_the_centers_inside_and_on_top_and_left_edges(self):
        self.assert_pictures("triangles", in_triangle, TRIANGLES)

    def test_each_sample_is_covered_by_itself(self):
        for samples in (2, 4, 8):
            self.assert_pictures(f"triangles, {samples} samples", in_triangle, TRIANGLES[:20], samples)

    def test_samples_are_averaged_as_light_and_not_as_codes(self):
        rows = picture(printed()["triangles, sRGB"])
        codes = {f"{unorm(hits / 4, 255):02x}": f"{to_srgb(hits / 4):02x}" for hits in range(5)}
        for n, shape in enumerate(TRIANGLES[:20]):
            want = ["".join(codes["".join(pair)] for pair in batched(row, 2)) for row in expected(in_triangle, shape, 4)]
            with self.subTest(shape):
                self.assertEqual(rows[n * SIZE : (n + 1) * SIZE], want)

    def test_a_line_covers_the_diamonds_that_it_leaves(self):
        self.assert_pictures("lines", on_line, LINES)


# The channels of each normalized format from the lowest bits up: how many bits each has, and which color is in it.
CHANNELS = {
    "R8Unorm": ((8, 0),),
    "RG8Unorm": ((8, 0), (8, 1)),
    "RGBA8Unorm": ((8, 0), (8, 1), (8, 2), (8, 3)),
    "BGRA8Unorm": ((8, 2), (8, 1), (8, 0), (8, 3)),
    "RGBA8UnormSRGB": ((8, 0), (8, 1), (8, 2), (8, 3)),
    "BGRA8UnormSRGB": ((8, 2), (8, 1), (8, 0), (8, 3)),
    "R16Unorm": ((16, 0),),
    "RGBA16Unorm": ((16, 0), (16, 1), (16, 2), (16, 3)),
    "RGB10A2Unorm": ((10, 0), (10, 1), (10, 2), (2, 3)),
}


def steps_off(name: str, raw: bytes, colors: list) -> float:
    """How far the greatest error of stored colors is, in steps of the format."""
    texel = sum(width for width, _ in CHANNELS[name]) // 8
    worst = 0.0
    for n, color in enumerate(colors):
        packed_texel = int.from_bytes(raw[n * texel : n * texel + texel], "little")
        for width, k in CHANNELS[name]:
            code, packed_texel = packed_texel & (1 << width) - 1, packed_texel >> width
            value = 0.0 if math.isnan(color[k]) else min(1.0, max(0.0, float(color[k])))
            if name.endswith("SRGB") and k < 3:
                value = value * 12.92 if value <= 0.0031308 else 1.055 * value ** (1 / 2.4) - 0.055
            worst = max(worst, abs(code - value * ((1 << width) - 1)))
    return worst


def in_rectangle(shape: tuple[int, ...], x: int, y: int) -> bool:
    """Whether a point is in the rectangle that is 1 pixel wide around a line, with its top and left edges."""
    x0, y0, x1, y1 = shape
    dx, dy = x1 - x0, y1 - y0
    long = dx * dx + dy * dy
    top_left = lambda ex, ey: ey < 0 or (ey == 0 and ex > 0)
    beside = lambda v, *edge: v > 0 or v * v < 128**2 * long or (v * v == 128**2 * long and top_left(*edge))
    along = lambda v, *edge: v > 0 or (v == 0 and top_left(*edge))
    across = dx * (y - y0) - dy * (x - x0)
    if not (beside(across, dx, dy) and beside(-across, -dx, -dy)) or long == 0:
        return False
    return along(-(x - x1) * dx - (y - y1) * dy, -dy, dx) and along((x - x0) * dx + (y - y0) * dy, dy, -dx)


def undecided(rule, shape: tuple[int, ...], x: int, y: int) -> bool:
    """Whether a step of 1/256 pixel changes what a rule says about a point."""
    return len({rule(shape, x + right, y + down) for right in (-1, 0, 1) for down in (-1, 0, 1)}) > 1


def hits_within_a_step(shape: tuple[int, ...], x: int, y: int, samples: int) -> tuple[int, int]:
    """The least and the most samples of a pixel that a triangle can cover if its edges are moved by 1/256 pixel."""
    found = [{in_triangle(shape, x * CELL + sx + right, y * CELL + sy + down) for right in (-1, 0, 1) for down in (-1, 0, 1)} for sx, sy in SAMPLES[samples]]
    return sum(False not in answers for answers in found), sum(True in answers for answers in found)


def near_boundary(at: tuple[float, ...], sizes: tuple[int, ...]) -> bool:
    """Whether a coordinate is within 1/512 texel of the boundary between two texels."""
    return any(abs(Fraction(c) * size - round(Fraction(c) * size)) <= Fraction(1, 512) for c, size in zip(at, sizes))


class Freedom(NamedTuple):
    """How far a driver goes where the rules leave something open."""

    # How far an edge moves when a triangle that is much larger than the target is cut, as a share of its size.
    cut: Fraction = Fraction(0)
    # The error of a stored color in steps. Direct3D 12 allows 0.6. Vulkan only says that a color should be rounded to
    # the nearest step, so it can be the other one of the two around it.
    store: float = 0.6
    # Whether the fourth texel where three faces of a cube meet is another one than the average of the three.
    cube_corners: bool = False
    # Whether a triangle as large as the largest viewport can be left out where only the last pixels of it are in the
    # target. No rule allows this: it's a fault of lavapipe. The same triangle trimmed to the target has to be right.
    drops_far: bool = False


STRICT = Freedom()
METAL = Freedom(cut=Fraction(1, 2**11), cube_corners=True)
LAVAPIPE = Freedom(cut=Fraction(1, 2**13), store=0.99, drops_far=True)


class DeviceTests(unittest.TestCase):
    """The same scenes on this computer's GPUs. Where a device's result isn't the exact one, the rule that allows it is
    named, and is the bound."""

    def assert_near(self, name: str, places: list, exact, bound: float, skip=lambda at: False) -> None:
        """Checks the first number of each four that a compute shader gave."""
        for at, value in zip(places, numbers_of(self.lines[name][0])[::4], strict=True):
            if not skip(at) and not abs(value - (want := float(exact(at)))) <= bound:
                self.fail(f"{name} at {at}: {value}, not {want}")

    def check_shapes(self) -> None:
        """Positions are exact here, so every device covers the same pixels: the top-left rule leaves nothing open."""
        for name, covered, shapes in (("triangles", in_triangle, TRIANGLES), ("points", on_point, POINTS)):
            rows = picture(self.lines[name])
            for n, shape in enumerate(shapes):
                self.assertEqual(rows[n * SIZE : (n + 1) * SIZE], expected(covered, shape), (name, shape))
        self.assertEqual({word & 255 for line in self.lines["many"] for word in words(line)}, {3})
        self.assertEqual([{row[x : x + 2] for x in range(0, 128, 2)} for row in picture(self.lines["ground"])[40:63]], [{"01"}] * 23)
        self.assertEqual(words(self.lines["bands"][0])[0], 0)

    def check_samples(self) -> None:
        """A sample within 1/256 pixel of an edge can go either way, and the average is rounded up or down."""
        for samples in (2, 4, 8):
            rows = picture(self.lines.get(f"triangles, {samples} samples", []))
            for n, row in enumerate(rows):
                for x in range(SIZE):
                    low, high = hits_within_a_step(TRIANGLES[n // SIZE], x, n % SIZE, samples)
                    code = int(row[2 * x : 2 * x + 2], 16)
                    self.assertTrue(low * 255 // samples <= code <= -(-high * 255 // samples), (samples, TRIANGLES[n // SIZE], x, n % SIZE, code))

    def check_lines(self) -> None:
        """A line covers the diamonds that it leaves, or, for Vulkan with `strictLines`, the rectangle around it. A pixel
        that is exactly on the border can go either way."""
        rows = picture(self.lines["lines"])
        found = {}
        for rule in (on_line, in_rectangle):
            found[rule] = wrong = []
            for n, shape in enumerate(LINES):
                for y, x in product(range(SIZE), range(SIZE)):
                    at = x * CELL + 128, y * CELL + 128
                    if (rows[n * SIZE + y][2 * x] != "0") != rule(shape, *at) and not undecided(rule, shape, *at):
                        wrong.append((shape, x, y))
        self.assertEqual(min(found.values(), key=len), [])

    def check_views(self) -> None:
        """The viewport is applied in `f32`, which moves a corner by up to 2 steps of 1/256 pixel here. Pixels that a side
        of the viewport cuts can be drawn or not: Vulkan cuts the triangle there, Metal rounds the side outwards, and
        Direct3D 12 rounds it down. When a triangle is much larger than the target, devices cut it with less precision:
        see `Freedom`. The RTX 4090 keeps to the 2 steps."""
        lines, views = self.lines["view"], self.views
        self.assertEqual(len(lines), len(views.cases) + len(WILD) + len(HUGE))
        for (view, scissor, corners), line in zip(views.cases, lines):
            at = [on_screen(view, corner) for corner in corners]
            rounded = tuple(round(c * CELL) for place in at for c in place)
            size = max(max(c) - min(c) for c in zip(*at))
            sides = [(Fraction(first), Fraction(first) + Fraction(count)) for first, count in zip(view[:2], view[2:])]
            drawn, want = words(line), view_mask(view, scissor, rounded)
            if self.freedom.drops_far and view in views.pairs and corners in HALVES and not any(drawn):
                continue
            for y, (row, expected) in enumerate(zip(drawn, want, strict=True)):
                for x in range(SIZE):
                    if not (row ^ expected) & (1 << x):
                        continue
                    center = Fraction(2 * x + 1, 2), Fraction(2 * y + 1, 2)
                    cut = any(abs(c - side) < 1 for c, both in zip(center, sides) for side in both)
                    if not cut and not beside_edge(at, *center, Fraction(2, CELL) + size * self.freedom.cut):
                        masks = [words(s) for s in lines[views.pairs[view]]] if view in views.pairs else [drawn]
                        labels = ["drawn"] if len(masks) == 1 else ["first", "second", "trimmed first", "trimmed second"]
                        rows = [label + " " + " ".join(f"{bits:04x}" for bits in mask)
                                for label, mask in zip(["expected", *labels], [want, *masks])]
                        self.fail(f"{view}, {scissor}, {corners} at ({x}, {y})\n" + "\n".join(rows))

    def check_largest_views(self) -> None:
        check_view_pairs(self, self.lines["view"], self.views, self.freedom.drops_far)

    def check_wild_positions(self) -> None:
        """NaN draws nothing anywhere. What infinity does is left open."""
        for corner, line in zip(WILD, self.lines["view"][len(self.views.cases) :]):
            if any(math.isnan(c) for c in corner):
                self.assertEqual(words(line), [0] * SIZE, corner)

    def check_perspective(self) -> None:
        """The same pixels, and values within the rounding of a few operations in `f32`."""
        lines = iter(self.lines["perspective"])
        for corners in PERSPECTIVE:
            for y, row in enumerate(numbers_of(next(lines)) for _ in range(SIZE)):
                for x in range(SIZE):
                    want = value_in_perspective(corners, x, y)
                    self.assertAlmostEqual(row[x * 4 + 1], 0.0 if want is None else 1.0, delta=2**-20)
                    self.assertAlmostEqual(row[x * 4], float(want or 0), delta=2**-18)

    def check_stores(self) -> None:
        """A stored color is within the error that `Freedom` names. RG16Float rounds to nearest, or toward zero."""
        stored = [(VALUES + VALUES)[n : n + 4] for n in range(len(VALUES))]
        for name in CHANNELS:
            raw = b"".join(struct.pack("<I", w) for w in words(self.lines[f"store {name}"][0]))
            self.assertLessEqual(steps_off(name, raw, [*stored, SPECIAL, SPECIAL[1:] + SPECIAL[:1]]), self.freedom.store, name)
        got = b"".join(struct.pack("<I", w) for w in words(self.lines["store RG16Float"][0]))
        for (code,), value in zip(struct.iter_unpack("<H", got), (v for color in stored for v in color[:2]), strict=True):
            nearest = struct.unpack("<H", packed("<e", value))[0]
            self.assertIn(code, (nearest, nearest - 1), value)
        self.assertEqual(numbers_of(self.lines["store RGBA32Float"][0]), [v for color in stored for v in color])

    def check_loads(self) -> None:
        """Direct3D allows an error of half a step when sRGB is loaded. The others are exact but for the last bit."""
        for name, raw in RAW.items():
            got = numbers_of(self.lines[f"load {name}"][0])
            if name == "RGBA8UnormSRGB":
                self.assertLessEqual(steps_off(name, raw, list(batched(got, 4))), 0.5 + 2**-16)
            else:
                for value, want in zip(got, (c for texel in LOADS[name](raw) for c in texel), strict=True):
                    self.assertAlmostEqual(value, want, delta=abs(want) * 2**-23, msg=name)
            self.assertEqual(struct.pack(f"<{len(raw) // 4}I", *words(self.lines[f"load and store {name}"][0])), raw)

    def check_blending(self) -> None:
        """What a blend reads has an error of half a step in sRGB, and what it stores has the error of a store."""
        lines = {name: iter(self.lines[f"blend {name}"]) for name in {case[0] for case in BLENDS}}
        for case in BLENDS:
            line = next(lines[case[0]])
            if case[0] == "RGBA32Float":
                for got, want in zip(numbers_of(line), blended(case)):
                    self.assertAlmostEqual(got, want, delta=2**-20, msg=case)
            else:
                self.assertLessEqual(steps_off(case[0], struct.pack("<I", words(line)[0]), [blended(case)]), 0.5 + self.freedom.store, case)

    def check_sampling(self) -> None:
        """A coordinate has 8 bits below the texel, so one within 1/512 texel of a boundary can take either side, and a
        weight can be off by 1/256 for each axis and for the two levels. A level halfway between two can be rounded up,
        as in Direct3D 12, or down, as Vulkan prefers. NaN and numbers beyond 2^20 are left open."""
        odd = lambda at: any(math.isnan(c) or abs(c) > 2**20 for c in at)
        for mode, how in product(MODES, ("Nearest", "Linear")):
            linear = how == "Linear"
            skip = lambda at: odd(at) or (not linear and (near_boundary(at[:2], TEXTURE) or at[3] == 0.5))
            self.assert_near(f"sample {mode} {how}", COORDINATES, lambda at: sample(at, mode, linear, linear, 1.0), 3 / 256 if linear else 0, skip)
        skip = lambda at: odd(at) or at[3] == 0.5 or (at[3] <= 0 and near_boundary(at[:2], TEXTURE))
        self.assert_near("sample by level", COORDINATES, lambda at: sample(at, "Repeat", at[3] > 0, False, 1.0), 2 / 256, skip)
        for mode, how in product(("Repeat", "ClampToBorder"), ("Nearest", "Linear")):
            self.assert_near(f"volume {mode} {how}", VOLUME_PLACES, lambda at: volume_sample(at, mode, how == "Linear"), 3 / 256 if how == "Linear" else 0)
        for how in ("Nearest", "Linear"):
            self.assert_near(f"slope {how}, compared", COMPARED, lambda at: compared_share(at, how == "Linear"), 2 / 256 if how == "Linear" else 0)

    def check_cubes(self) -> None:
        """Edges are filtered across. Where three faces meet, Vulkan and Direct3D 12 take the average of the three texels
        for the fourth. Metal's documents don't say what it does there, nor which face a direction between two has."""
        between = lambda at: sorted(map(abs, at[:3]))[1] == max(map(abs, at[:3]))
        skip = (lambda at: between(at) or cube_corner(at)) if self.freedom.cube_corners else (lambda at: False)
        for how in ("Nearest", "Linear"):
            self.assert_near(f"cube {how}", DIRECTIONS, lambda at: cube_sample(at, how == "Linear"), 2 / 256 if how == "Linear" else 0, skip)

    def check_levels(self) -> None:
        """The formula for the level of detail can be approximated: by up to 1/32 of a level here."""
        for n, (right, down) in enumerate(STEPS):
            level = min(6.0, max(0.0, math.log2(max(right, down))))
            for line in self.lines["levels textured"][n * SIZE : (n + 1) * SIZE]:
                for value in numbers_of(line)[::4]:
                    self.assertAlmostEqual(value, level, delta=1 / 32)
        self.assertEqual({number for line in self.lines["levels chained"] for number in numbers_of(line)[::4]}, {2.0})

    def check_mipmaps(self) -> None:
        """A level is a filtered sample of the one above it, whose weights can be off by 1/512 for each axis, or whose sRGB
        texels by half a step, and is stored with the error of a store."""
        for name, (width, height) in MIPS.items():
            raw = MIP_TEXELS[name]
            lines = iter(self.lines[f"mips {name}"])
            while width > 1 or height > 1:
                want = smaller_colors(name, width, height, raw)
                width, height = max(1, width // 2), max(1, height // 2)
                raw = b"".join(struct.pack(f"<{width}I", *words(next(lines))) for _ in range(height))
                if name == "R32Float":
                    for (got,), color in zip(struct.iter_unpack("<f", raw), want, strict=True):
                        self.assertAlmostEqual(got, float(color[0]), delta=2 / 256)
                else:
                    self.assertLessEqual(steps_off(name, raw, want), (0.5 if name.endswith("SRGB") else 255 * 2 / 512) + self.freedom.store, name)

    def check_depths(self) -> None:
        """Depths of 32 bits are equal. For 24 bits, Vulkan lets a unit of the bias be up to 2 steps, and a depth be
        rounded up or down. Metal has no such format, and not every Vulkan device has it, so btrc takes one of 32 bits
        there, whose unit is half a step."""
        for form in ("D32Float", "D24PlusStencil8"):
            pictures = batched(self.lines[f"depth {form}"], 4)
            for case in (case for case in DEPTHS if case[0] == form):
                got = [w for line in next(pictures) for w in words(line)]
                if form == "D32Float":
                    self.assertEqual(got, depth_words(case), case)
                    continue
                both = [depth_words((form, (case[1][0] * scale, *case[1][1:]), *case[2:])) for scale in (0.5, 2.0)]
                for word, *ends in zip(got, *both, strict=True):
                    self.assertTrue(min(ends) - 1 <= word & 0xFFFFFF <= max(ends) + 1, (case, word, ends))

    CHECKS = (
        check_shapes, check_samples, check_lines, check_views, check_largest_views, check_wild_positions, check_perspective,
        check_stores, check_loads, check_blending, check_sampling, check_cubes, check_levels, check_mipmaps, check_depths,
    )  # fmt: skip

    def check_device(self, output: list[str], freedom: Freedom) -> None:
        self.lines, self.freedom = by_name(output), freedom
        self.views = views_up_to(int(self.lines["views up to"][0]))
        # A device may have no targets of 2 or 8 samples. All else has to be drawn.
        for refusal in self.lines.get("refused", []):
            self.assertRegex(refusal, "ample")
        for check in self.CHECKS:
            with self.subTest(check.__name__):
                check(self)

    @unittest.skipUnless(sys.platform == "darwin", "needs macOS")
    def test_metal_draws_the_scenes_as_the_rules_allow(self):
        self.check_device(run_gpu_app("MetalScenes", program("Metal")), METAL)

    @unittest.skipUnless(sys.platform.startswith("linux"), "needs Linux with a Vulkan driver")
    def test_vulkan_draws_the_scenes_as_the_rules_allow(self):
        loader, glslang = find_vulkan_loader(), find_glslang()
        if loader is None or glslang is None:
            no_gpu("vulkan", "found no Vulkan loader or no glslang")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            shifts = [part for kind, first in (("texture", "16"), ("image", "16"), ("sampler", "32")) for part in (f"--shift-{kind}-binding", first)]
            for name, (stage, source) in HLSL.items():
                (tmp / f"{name}.hlsl").write_text(source)
                subprocess.run([glslang, "-D", "-V", "-S", stage, "-e", "main", *shifts, "-o", f"{name}.spv", f"{name}.hlsl"], cwd=tmp, check=True, stdout=subprocess.DEVNULL)
            app = make_gpu_app(tmp, "VulkanScenes", program("Vulkan"))
            with cross_target_sdkroot("linux", tmp):
                res = build.build(app, tmp / "store", jobs=4, language=LANGUAGE)
            self.assertEqual(res.diagnostics, [])
            cc = [build.executable_on_path("cc") or "cc", "-D_GNU_SOURCE"]
            without = rebuild(app, NO_BYTES_C, [NO_DEPTH_24], cc, ["-lm", "-lpthread"])
            for driver, (name, executable) in product(vulkan_drivers(), {"as it is": res.executable, "without 24 bits of depth": without}.items()):
                with self.subTest(name, driver=driver or "this computer's"):
                    env = {**os.environ, "SCENES_SPIRV": str(tmp), "LD_LIBRARY_PATH": str(loader), **({"VK_DRIVER_FILES": driver} if driver else {})}
                    proc = subprocess.run([str(executable)], capture_output=True, text=True, timeout=600, env=env)
                    needs_gpu(proc)
                    self.assertEqual((proc.stderr, proc.returncode), ("", 0))
                    self.check_device(proc.stdout.splitlines(), LAVAPIPE if driver else STRICT)


if __name__ == "__main__":
    unittest.main()
