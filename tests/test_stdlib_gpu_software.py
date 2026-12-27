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
from gpu_software_rules import (
    LOADS, SAMPLES, beside_edge, beyond_edge, blended, compared_share, cube_corner, cube_sample, depth_words, expected, in_triangle,
    numbers_of, on_line, on_point, on_screen, picture, sample, smaller_colors, value_in_perspective, view_mask, volume_sample, words,
)  # fmt: skip
from gpu_software_scenes import (
    BLENDS, CELL, COMPARED, COORDINATES, DEPTHS, DIRECTIONS, HALVES, HUGE, LINES, MIPS, MIP_TEXELS, MODES, PERSPECTIVE, POINTS, RAW, SIZE,
    SPECIAL, STEPS, TEXTURE, TRIANGLES, VALUES, VOLUME_PLACES, WILD, Views, bits, packed, program, views_up_to,
)  # fmt: skip
from gpu_software_shaders import HLSL
from test_stdlib_gpu_faults import vulkan_drivers
from test_stdlib_gpu_rules import find_glslang
from test_stdlib_gpu_xplat import LANGUAGE, build, cross_target_sdkroot, find_vulkan_loader, gpu_app_store, make_gpu_app, run_gpu_app

# A driver without D24_UNORM_S8_UINT, which is 129. Vulkan promises only this format or D32_SFLOAT_S8_UINT.
NO_DEPTH_24 = Changed("Library.GPU.RawVulkan", {
    "raw_vkGetPhysicalDeviceFormatProperties": "if (format == 129) { memset(pFormatProperties, 0, sizeof(VkFormatProperties)); return; }",
    "raw_vkGetPhysicalDeviceImageFormatProperties": 'if (format == 129) { fprintf(stderr, "this device has no D24_UNORM_S8_UINT\\n"); exit(9); }',
}, "#include <stdio.h>\n#include <stdlib.h>\n#include <string.h>")  # fmt: skip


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


def undecided(rule, shape: tuple[int, ...], x: int, y: int, step: int = 1) -> bool:
    """Whether a step of 1/256 pixel, or of more of them, changes what a rule says about a point."""
    steps = range(-step, step + 1, max(1, step // 4))
    return len({rule(shape, x + right, y + down) for right in steps for down in steps}) > 1


def beside_side(shape: tuple[int, ...], x: int, y: int, step: int) -> bool:
    """Whether a point is so near to an edge of a triangle that it can be on the other side if the corners are moved by `step`."""
    return beside_edge(list(batched(shape, 2)), x, y, step)


def hits_within_a_step(shape: tuple[int, ...], x: int, y: int, samples: int, moved: int) -> tuple[int, int]:
    """The least and the most samples of a pixel that a triangle can cover if its edges are moved by 1/256 pixel, or its corners by
    `moved` of them."""
    found = []
    for sx, sy in SAMPLES[samples]:
        at = x * CELL + sx, y * CELL + sy
        either = beside_side(shape, *at, moved) if moved else undecided(in_triangle, shape, *at)
        found.append({True, False} if either else {in_triangle(shape, *at)})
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
    # Whether a direction exactly between two faces takes another one than Vulkan and Direct3D 12 name: z before y, and y before x.
    # Metal names none. SwiftShader takes x for (-1, -1, 1), which is a fault of it.
    cube_ties: bool = False
    # Whether a triangle as large as the largest viewport can be left out where only the last pixels of it are in the
    # target. No rule allows this: it's a fault of lavapipe. The same triangle trimmed to the target has to be right.
    drops_far: bool = False
    # Whether the texels around a cube's edge are undefined where a compute shader filters. No rule allows this: SwiftShader puts them
    # beside each face before a draw, and forgets it before a dispatch.
    cube_edges: bool = False
    # Whether a number that is too large for 16 bits is stored as NaN. No rule allows this either: it's a fault of SwiftShader.
    large_is_nan: bool = False


STRICT = Freedom()
METAL = Freedom(cut=Fraction(1, 2**11), cube_corners=True, cube_ties=True)
# The Vulkan devices that go further than the others, by a part of their name.
DRIVERS = {
    "llvmpipe": Freedom(cut=Fraction(1, 2**13), store=0.99, drops_far=True),
    "SwiftShader": Freedom(cube_ties=True, cube_edges=True, large_is_nan=True),
}


class DeviceTests(unittest.TestCase):
    """The same scenes on this computer's GPUs. Where a device's result isn't the exact one, the rule that allows it is
    named, and is the bound."""

    def assert_near(self, name: str, places: list, exact, bound: float, skip=lambda at: False) -> None:
        """Checks the first number of each four that a compute shader gave."""
        for at, value in zip(places, numbers_of(self.lines[name][0])[::4], strict=True):
            if not skip(at) and not abs(value - (want := float(exact(at)))) <= bound:
                self.fail(f"{name} at {at}: {value}, not {want}")

    def check_shapes(self) -> None:
        """Positions are exact here, so every device with 8 bits below a pixel covers the same ones: the top-left rule leaves nothing
        open. A device with fewer moves the corners, so the pixels beside an edge are."""
        moved = self.moved
        for name, covered, shapes in (("triangles", in_triangle, TRIANGLES), ("points", on_point, POINTS)):
            rows = picture(self.lines[name])
            for n, shape in enumerate(shapes):
                got, want = rows[n * SIZE : (n + 1) * SIZE], expected(covered, shape)
                if moved:
                    for y, x in product(range(SIZE), range(SIZE)):
                        at = x * CELL + 128, y * CELL + 128
                        if beside_side(shape, *at, moved) if covered is in_triangle else undecided(covered, shape, *at, moved):
                            got[y] = got[y][: 2 * x] + want[y][2 * x : 2 * x + 2] + got[y][2 * x + 2 :]
                self.assertEqual(got, want, (name, shape))
        self.assertEqual({word & 255 for line in self.lines["many"] for word in words(line)}, {3})
        self.assertEqual([{row[x : x + 2] for x in range(0, 128, 2)} for row in picture(self.lines["ground"])[40:63]], [{"01"}] * 23)
        self.assertEqual(words(self.lines["bands"][0])[0], 0)

    def check_samples(self) -> None:
        """A sample within 1/256 pixel of an edge can go either way, and the average is rounded up or down."""
        for samples in (2, 4, 8):
            rows = picture(self.lines.get(f"triangles, {samples} samples", []))
            for n, row in enumerate(rows):
                for x in range(SIZE):
                    low, high = hits_within_a_step(TRIANGLES[n // SIZE], x, n % SIZE, samples, self.moved)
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
                    if (rows[n * SIZE + y][2 * x] != "0") != rule(shape, *at) and not undecided(rule, shape, *at, max(1, self.moved)):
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
                    if not cut and not beside_edge(at, *center, Fraction(2 + self.moved, CELL) + size * self.freedom.cut):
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
        """The same pixels, and values within the rounding of a few operations in `f32`, or of a place as far away as a corner is moved."""
        lines, moved = iter(self.lines["perspective"]), self.moved
        for corners in PERSPECTIVE:
            shape = tuple(v for corner in corners for v in corner[:2])
            for y, row in enumerate(numbers_of(next(lines)) for _ in range(SIZE)):
                for x in range(SIZE):
                    at = x * CELL + 128, y * CELL + 128
                    if moved and beside_side(shape, *at, moved):
                        continue
                    covered = in_triangle(shape, *at)
                    self.assertAlmostEqual(row[x * 4 + 1], float(covered), delta=2**-20)
                    around = product({at[0] - moved, at[0] + moved}, {at[1] - moved, at[1] + moved})
                    near = [float(value_in_perspective(corners, *place)) for place in around] if covered else [0.0]
                    self.assertTrue(min(near) - 2**-18 <= row[x * 4] <= max(near) + 2**-18, (corners, x, y, row[x * 4], near))

    def check_stores(self) -> None:
        """A stored color is within the error that `Freedom` names. RG16Float rounds to nearest, or toward zero."""
        stored = [(VALUES + VALUES)[n : n + 4] for n in range(len(VALUES))]
        for name in CHANNELS:
            raw = b"".join(struct.pack("<I", w) for w in words(self.lines[f"store {name}"][0]))
            self.assertLessEqual(steps_off(name, raw, [*stored, SPECIAL, SPECIAL[1:] + SPECIAL[:1]]), self.freedom.store, name)
        got = b"".join(struct.pack("<I", w) for w in words(self.lines["store RG16Float"][0]))
        for (code,), value in zip(struct.iter_unpack("<H", got), (v for color in stored for v in color[:2]), strict=True):
            nearest = struct.unpack("<H", packed("<e", value))[0]
            if not (self.freedom.large_is_nan and nearest & 0x7FFF == 0x7C00 and code & 0x7FFF == 0x7FFF):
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
        left_open = lambda at: (self.freedom.cube_ties and between(at)) or (self.freedom.cube_corners and cube_corner(at))
        self.assert_near("cube Nearest", DIRECTIONS, lambda at: cube_sample(at, False), 0, left_open)
        skip = lambda at: left_open(at) or (self.freedom.cube_edges and beyond_edge(at))
        self.assert_near("cube Linear", DIRECTIONS, lambda at: cube_sample(at, True), 2 / 256, skip)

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
            if name == "R32Float" and not self.filters_floats:
                continue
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

    def check_device(self, output: list[str], freedom: Freedom | None = None) -> None:
        self.lines = by_name(output)
        device = self.lines["device"][0]
        self.freedom = freedom or next((of_driver for name, of_driver in DRIVERS.items() if name in device), STRICT)
        self.views = views_up_to(int(self.lines["views up to"][0]))
        # How far a corner can be moved to a place that the device has, in 1/256 pixel. Vulkan lets a device have 4 bits for them.
        places = int(self.lines["bits below a pixel"][0])
        self.assertGreaterEqual(places, 4)
        self.moved = CELL >> places if places < 8 else 0
        self.filters_floats = {"true": True, "false": False}[self.lines["filters floats"][0]]
        # A device may have no targets of 2 or 8 samples, or no filter for floats of 32 bits. All else has to be drawn.
        may_lack = [r"needs \S+ with [28] samples, which this device doesn't have"]
        if not self.filters_floats:
            may_lack.append("mipmaps need a color format that the device can filter")
        for refusal in self.lines.get("refused", []):
            self.assertRegex(refusal, "|".join(may_lack))
        for check in self.CHECKS:
            with self.subTest(check.__name__):
                check(self)

    @unittest.skipUnless(sys.platform == "darwin", "needs macOS")
    def test_metal_draws_the_scenes_as_the_rules_allow(self):
        self.check_device(run_gpu_app("MetalScenes", program("Metal")), METAL)

    def check_vulkan(self, executable_of):
        """Draws the scenes on each Vulkan driver. `executable_of` gives the program to run, from the built app and its executable."""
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
                res = build.build(app, gpu_app_store(), jobs=4, language=LANGUAGE)
            self.assertEqual(res.diagnostics, [])
            executable = executable_of(app, res.executable)
            for driver in vulkan_drivers():
                with self.subTest(driver=driver or "this computer's"):
                    env = {**os.environ, "SCENES_SPIRV": str(tmp), "LD_LIBRARY_PATH": str(loader), **({"VK_DRIVER_FILES": driver} if driver else {})}
                    proc = subprocess.run([str(executable)], capture_output=True, text=True, timeout=600, env=env)
                    needs_gpu(proc)
                    self.assertEqual((proc.stderr, proc.returncode), ("", 0))
                    self.check_device(proc.stdout.splitlines())

    @unittest.skipUnless(sys.platform.startswith("linux"), "needs Linux with a Vulkan driver")
    def test_vulkan_without_24_bits_of_depth_draws_the_scenes_too(self):
        """A driver that denies the format, as some have none of it."""
        cc = [build.executable_on_path("cc") or "cc", "-D_GNU_SOURCE"]
        self.check_vulkan(lambda app, _executable: rebuild(app, NO_BYTES_C, [NO_DEPTH_24], cc, ["-lm", "-lpthread"]))


if __name__ == "__main__":
    unittest.main()
