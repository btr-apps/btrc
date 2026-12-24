"""The numbers of EXIF's tags and of the color spaces, against the standards that they come from.

A tag's number is written twice, once for each way, and the compiler can't see that they agree. The matrices of a color
space follow from the chromaticities of its primaries and its white, so they are worked out here once more.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests/test_image_codes.py
"""

from __future__ import annotations

import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402
from test_build import run_program  # noqa: E402
from manifests import manifest  # noqa: E402

IMAGE = ROOT / "stdlib" / "Image"
D65, D50 = (0.3127, 0.3290), (0.3457, 0.3585)
# Red, green, blue and white: IEC 61966-2-1, SMPTE EG 432-1, ITU-R BT.2020, Adobe RGB (1998) and ISO 22028-2.
SRGB = ((0.64, 0.33), (0.30, 0.60), (0.15, 0.06), D65)
P3 = ((0.680, 0.320), (0.265, 0.690), (0.150, 0.060), D65)
REC2020 = ((0.708, 0.292), (0.170, 0.797), (0.131, 0.046), D65)
SPACES = {"SRGB": SRGB, "LinearSRGB": SRGB, "Oklab": SRGB, "DisplayP3": P3, "LinearDisplayP3": P3, "Rec2020": REC2020,
          "Rec2020PQ": REC2020, "Rec2020HLG": REC2020, "AdobeRGB": ((0.64, 0.33), (0.21, 0.71), (0.15, 0.06), D65),
          "ProPhotoRGB": ((0.7347, 0.2653), (0.1596, 0.8404), (0.0366, 0.0001), D50), "XYZ_D65": None}
BRADFORD = [[0.8951, 0.2664, -0.1614], [-0.7502, 1.7135, 0.0367], [0.0389, -0.0685, 1.0296]]


def _values(file: str, enum: str) -> list[str]:
    found = re.search(rf"enum {enum} : \w+ \{{(.*?)\}}", (IMAGE / file).read_text(), re.S)
    return re.findall(r"(\w+) = \w+", found[1])


def _times(a: list, b: list) -> list:
    return [[sum(a[r][k] * b[k][c] for k in range(3)) for c in range(len(b[0]))] for r in range(3)]


def _inverse(m: list) -> list:
    def minor(r: int, c: int) -> float:
        r1, r2, c1, c2 = (r + 1) % 3, (r + 2) % 3, (c + 1) % 3, (c + 2) % 3
        return m[r1][c1] * m[r2][c2] - m[r1][c2] * m[r2][c1]
    whole = sum(m[0][c] * minor(0, c) for c in range(3))
    return [[minor(c, r) / whole for c in range(3)] for r in range(3)]


def _xyz(point: tuple) -> list:
    x, y = point
    return [[x / y], [1.0], [(1 - x - y) / y]]


def _to_xyz(space: tuple | None) -> list:
    """Linear light to XYZ for D65, with Bradford's adaptation from another white."""
    if space is None:
        return [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]
    *primaries, white = space
    columns = [[_xyz(p)[r][0] for p in primaries] for r in range(3)]
    amounts = _times(_inverse(columns), _xyz(white))
    matrix = [[columns[r][c] * amounts[c][0] for c in range(3)] for r in range(3)]
    if white == D65:
        return matrix
    seen, wanted = _times(BRADFORD, _xyz(white)), _times(BRADFORD, _xyz(D65))
    scaled = [[BRADFORD[r][c] * wanted[r][0] / seen[r][0] for c in range(3)] for r in range(3)]
    return _times(_times(_inverse(BRADFORD), scaled), matrix)


class TestMediaCodes(unittest.TestCase):
    def _run(self, code: str) -> list[str]:
        with tempfile.TemporaryDirectory(prefix="btrc-media-codes-") as raw:
            app = Path(raw) / "Codes"
            app.mkdir()
            (app / "btrc.toml").write_text(manifest("Codes", "Library.Core", "Library.Image"))
            (app / "Main.btrc").write_text(code)
            result = build(app, Path(raw) / "store", jobs=2)
            self.assertEqual(result.diagnostics, [])
            done = run_program(result.executable, seconds=60)
            self.assertEqual(done.returncode, 0, done.stderr)
            return done.stdout.splitlines()

    def test_every_number_of_exif_comes_back(self):
        tags, types = _values("ExifTables.btrc", "ExifTag"), _values("ExifTables.btrc", "ExifFieldType")
        self.assertEqual((len(tags), len(types)), (42, 12))
        checks = [(v, f"exifTagFromCode(u16(ExifTag.{v})) == ExifTag.{v}") for v in tags]
        checks += [(f"{v} name", f'exifTagNameFromCode(u16(ExifTag.{v})) == "{v}"') for v in tags]
        checks += [(v, f"exifFieldTypeFromCode(u16(u8(ExifFieldType.{v}))) == ExifFieldType.{v}") for v in types]
        checks += [("no tag", 'exifTagFromCode(0) == null && exifTagNameFromCode(0) == "Unknown"'),
                   ("no type", "exifFieldTypeFromCode(0) == null && exifFieldTypeFromCode(13) == null")]
        body = "".join(f'\tConsole.print(f"{what} {{{test}}}");\n' for what, test in checks)
        lines = self._run(f"import Library.Image.ExifTables;\n\nvoid main() {{\n{body}}}\n")
        self.assertEqual(lines, [f"{what} true" for what, _ in checks])

    def test_each_matrix_follows_from_the_primaries(self):
        names = re.findall(r"public static const ColorSpace (\w+) =", (IMAGE / "ColorSpace.btrc").read_text())
        self.assertEqual(set(names), set(SPACES))
        body = "".join(f"\tshow(ColorSpace.{v}.gamut.toXyz);\n\tshow(ColorSpace.{v}.gamut.fromXyz);\n"
                       for v in SPACES)
        lines = self._run(f"""import Library.Image.ColorSpace;

/// Row by row. `m[c]` is a column.
void show(f32x3x3 m) {{
	for row in [f32x3(m[0].x, m[1].x, m[2].x), f32x3(m[0].y, m[1].y, m[2].y), f32x3(m[0].z, m[1].z, m[2].z)] {{
		Console.print(f"{{row.x}} {{row.y}} {{row.z}}");
	}}
}}

void main() {{
{body}}}
""")
        rows = [[float(word) for word in line.split()] for line in lines]
        self.assertEqual(len(rows), 6 * len(SPACES))
        for at, (name, space) in enumerate(SPACES.items()):
            to_xyz = _to_xyz(space)
            for way, want in enumerate((to_xyz, _inverse(to_xyz))):
                for r in range(3):
                    for have, number in zip(rows[6 * at + 3 * way + r], want[r]):
                        self.assertAlmostEqual(have, number, delta=5e-7, msg=f"{name}, row {r}")


if __name__ == "__main__":
    unittest.main()
