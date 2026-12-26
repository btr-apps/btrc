"""Direct3D 12's shaders (`dxil`): what a container says, and what Windows makes of it.

The structure of every container is checked everywhere. `OnWindows` also sends them to a Windows 11 guest: Microsoft's
validator checks them, the software device of Direct3D 12 runs them, and each result has to have the bytes that the CPU
computes with the same functions. It needs BTRC_WINDOWS_LIVE, the path of the script that starts a guest, and is
skipped without it.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest test_dxil
"""

import array
import dataclasses
import math
import os
import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

import direct3d
import dxil_llvm
import dxil_shaders as shaders
import test_gpu_math as shared
from dxil_container import Element, digest, verify_dxil, word
from test_build import ROOT
from test_gpu import build, find_oracle, in_sandbox, verify_dxil_files
from manifests import manifest

PIXELS = 256  # of a picture of 16 by 16
ROW = struct.Struct("<4f 2f2i 2f2i 3HxxI4x")
TABLES = {"products": shared.PRODUCTS, "small": {**shared.SMALL, **shared.WHOLE}, "functions": shared.SHARED}
UNITS = {"sqrt": 1, "quotient": 2, "length": 2, "smoothstep": 8}  # in the last place, where Direct3D 12 doesn't promise the bits


def compiled(folder: Path, source: str, target: str = "dxil"):
    """Builds one module of shaders, `Shaders.Kernels`."""
    package = folder / "Shaders"
    package.mkdir(exist_ok=True)
    if not (folder / "Core").exists():
        shutil.copytree(ROOT / "stdlib" / "Core", folder / "Core", ignore=shutil.ignore_patterns("build"))
    (package / "btrc.toml").write_text(manifest("Shaders", folders={"Library.Core": "../Core"}))
    (package / "Kernels.btrc").write_text(source)
    return build(package, folder / "store", target=target)


def on_the_cpu(folder: Path) -> dict[str, bytes]:
    """The bytes of every input, and of every output that the CPU computes."""
    program = folder / "Hello"
    program.mkdir()
    (program / "btrc.toml").write_text(manifest("Hello", folders={"Library.Core": "../Core", "Shaders": "../Shaders"}))
    (program / "Program.btrc").write_text(shaders.driver())
    result = build(program, folder / "store")
    assert not result.diagnostics, result.diagnostics
    done = subprocess.run([str(result.executable)], capture_output=True, text=True, timeout=120, check=True)
    lines = done.stdout.split()
    return {name: bytes.fromhex(data) for name, data in zip(lines[::2], lines[1::2], strict=True)}


class Work:
    """The jobs for the guest, the files that they read, and the bytes that each result has to have."""

    def __init__(self, folder: Path, cpu: dict[str, bytes]):
        self.folder, self.cpu, self.jobs, self.expected, self.tables = folder, cpu, [], {}, {}
        for name, kernel in shaders.KERNELS.items():
            self.kernel(name, kernel)
        for name, picture in shaders.PICTURES.items():
            values = [self.bound("b", i, f"{name}.{word}") for i, word in zip(range(len(picture.values)), "kl")]
            self.picture(name, "plainVert", name, picture.format, cpu[f"{name}.output"], *values)
        self.others()

    def bound(self, kind: str, slot: int, name: str, data: bytes = b"") -> str:
        """A binding of these bytes, or of those that the CPU has under the name."""
        file = f"{name}.out" if kind == "u" else name
        (self.folder / file).write_bytes(data or self.cpu[name])
        return f"{kind}{slot}.0={file}"

    def dispatch(self, name: str, groups: int, result: bytes, start: bytes, slot: int, *bindings: str) -> None:
        self.jobs.append(" ".join([f"dispatch {name}.dxil {groups}", *bindings, self.bound("u", slot, name, start)]))
        self.expected[self.jobs[-1]] = f"{name}.out", result

    def kernel(self, name: str, kernel: shaders.Kernel) -> None:
        slot, result = len(kernel.inputs), self.cpu[f"{name}.output"]
        if kernel.output == "Row":
            # Struct assignment on the CPU leaves padding unspecified. The shader writes the fields
            # into a zeroed buffer, so expect zero in both gaps and still check every output byte.
            result = b"".join(ROW.pack(*row) for row in ROW.iter_unpack(result))
        bindings = [self.bound("t", i, f"{name}.{word}") for i, word in zip(range(slot), "abc")]
        bindings += [self.bound("b", slot + 1 + i, f"{name}.{word}") for i, word in zip(range(len(kernel.values)), "kl")]
        self.dispatch(name, kernel.count // 64, result, bytes(len(result)), slot, *bindings)

    def picture(self, name: str, vertex: str, pixel: str, form: int, result: bytes, *bindings: str,
                first: tuple[int, int] = (0, 0)) -> None:
        """Draws three vertices, which cover the picture. The draw's first vertex and instance are in b0 of space 1."""
        self.jobs.append(" ".join([f"draw {vertex}.dxil {pixel}.dxil {form} {len(result) // PIXELS} {first[0]} {first[1]}",
                                   f"{name}.out c0.1={first[0]},{first[1]}", *bindings]))
        self.expected[self.jobs[-1]] = f"{name}.out", result

    def others(self) -> None:
        """The shaders in `MORE`, whose results are easier to write down than to compute with btrc."""
        self.jobs.append("dispatch empty.dxil 1")
        self.dispatch("ids", 4, b"".join(struct.pack("<4I", i % 64, i // 64, 0, i) for i in range(256)), bytes(4096), 0)
        twisted = lambda x: x * 3 - 7 if x * 3 > 40 else x * 3 + 1
        twice = [twisted(twisted(i)) for i in range(256)]
        late = struct.pack("<256I", *(x + 5 if i % 2 else twisted(x) + 14 for i, x in enumerate(twice)))
        self.dispatch("late", 4, late, bytes(1024), 0, self.bound("b", 1, "late.k", struct.pack("<I", 5)),
                      self.bound("b", 2, "late.tint", struct.pack("<8f", 1, 2, 3, 4, 9, 0, 0, 0)))
        row = lambda i, weights, counts: ROW.pack(*weights, 1, 2, counts[0], 4, 5, 6, counts[1], 8, 9, 10, 11, i)
        given, placed = [.5, 1.5, 2.5, 3.5], []
        for i in range(256):
            weights, counts = [1, 2, 3, 4], [3, 7]
            weights[i & 3], counts[i & 1] = given[i >> 2 & 3], counts[i & 1] + 11
            placed.append(row(i, weights, counts))
        self.dispatch("placed", 4, b"".join(placed), b"".join(row(i, [1, 2, 3, 4], [3, 7]) for i in range(256)), 0,
                      self.bound("b", 1, "placed.given", row(0, given, [0, 0])))
        self.dispatch("nine", 4, struct.pack("<256I", *range(0, 256 * 9, 9)), bytes(1024), 8,
                      *(self.bound("u", i, f"nine.{i}", bytes(1024)) for i in range(8)))
        inner = struct.Struct("<ffiI")
        before = b"".join(inner.pack(1.0, i, i, i + 1) for i in range(256))
        after = b"".join(inner.pack(1.0, i + (255 - i) / 2, i + 1, 2 * i + 2) for i in range(200)) + before[200 * 16:]
        halves = self.bound("t", 0, "buffers.a", struct.pack("<256f", *(i / 2 for i in range(256))))
        self.dispatch("buffers", 4, after, before, 1, halves)
        self.dispatch("bytes", 4, bytes(2 * i % 256 for i in range(256)), bytes(range(256)), 0)
        color, white, none = struct.pack("<4f", .25, .5, .75, 1), struct.pack("<4f", 1, 1, 1, 1), bytes(16)
        self.picture("plain", "plainVert", "plainFrag", 2, color * PIXELS)
        self.picture("holed", "plainVert", "holedFrag", 2, (none * 8 + white * 8) * 16)
        self.picture("marked", "markedVert", "plainFrag", 2, color * PIXELS, self.bound("u", 0, "marked.seen", bytes(12)))
        # The second triangle covers the right half, and the third instance moves it a quarter of the picture to the left.
        places = [(-1, -1), (3, -1), (-1, 3), (0, 10), (0, -10), (20, 0)]
        pulled = [self.bound("t", 0, "places", b"".join(struct.pack("<4f", *each, 0, 1) for each in places)),
                  self.bound("t", 1, "moves", struct.pack("<6f", .5, 0, 0, 0, -.5, 0))]
        self.picture("pulled", "pulledVert", "plainFrag", 2, (none * 4 + color * 12) * 16, *pulled, first=(3, 2))

        self.textures()

    def texture(self, slot: int, form: int, levels: list["Level"]) -> str:
        """A binding of a texture whose layers all have the same levels, one layer after the other."""
        first = levels[0]
        name = f"{first.seed}.{form}.texels"
        (self.folder / name).write_bytes(b"".join(each.texels(layer) for layer in range(first.layers) for each in levels))
        return f"i{slot}.0={name}:{form},{first.width},{first.height},{first.depth},{first.layers},{len(levels)}"

    def textures(self) -> None:
        """What shaders read from textures: the texels hold small numbers, so that a filter's results are exact."""
        flat, small, pages, solid = Level(1, 8, 8), Level(2, 4, 4), Level(3, 8, 8, layers=3), Level(4, 8, 8, depth=4)
        out = []
        for i in range(64):
            x, y, layer = i % 8, i // 8, i % 3
            u, v = (x + 1) / 8, (y + 1) / 8
            between = [(a + b) / 2 for a, b in zip(flat.filtered(u, v), small.filtered(u, v))]
            out += [flat.at(x, y), small.at(x // 2, y // 2), pages.at(x, y, layer), solid.at(x, y, i % 4), flat.filtered(u, v),
                    pages.filtered(u, v, layer), [(a + b) / 2 for a, b in zip(solid.filtered(u, v, 0), solid.filtered(u, v, 1))], between]
        result = b"".join(struct.pack("<4f", *each) for each in out)
        self.dispatch("pictures", 1, result, bytes(len(result)), 4, self.texture(0, 2, [flat, small]), self.texture(1, 2, [pages]),
                      self.texture(2, 2, [solid]), "s3.0=linear")
        flat, small, pages, solid = Level(5, 8, 4), Level(6, 4, 2), Level(7, 6, 3, layers=5), Level(8, 4, 2, depth=3)
        result = struct.pack("<16I", 4, 2, 6, 3, 4, 2, 3, 5, *flat.at(1, 2), *pages.at(3, 1, 2))
        self.dispatch("sizes", 1, result, bytes(64), 3, self.texture(0, 3, [flat, small]), self.texture(1, 4, [pages]), self.texture(2, 2, [solid]))
        for name, size in (("halved", 32), ("halvedOdd", 31), ("smooth", 32)):
            large, last = Level(9 + size, size, size), size - 1
            mean = [[sum(four) / 4 for four in zip(*(large.at(min(2 * x + right, last), min(2 * y + below, last)) for right in (0, 1) for below in (0, 1)))]
                    for y in range(16) for x in range(16)]
            self.picture(name, "plainVert", "smoothFrag" if name == "smooth" else "halvedFrag", 2, b"".join(struct.pack("<4f", *each) for each in mean),
                         self.texture(0, 2, [large]), *(["s1.0=linear"] if name == "smooth" else []))


@dataclasses.dataclass(frozen=True)
class Level:
    """The texels of a level: whole numbers up to 251, four in each."""
    seed: int
    width: int
    height: int
    depth: int = 1
    layers: int = 1

    def at(self, x: int, y: int, z: int = 0) -> list[int]:
        return [(self.seed * 31 + x * 7 + y * 53 + z * 101 + lane * 17) % 251 for lane in range(4)]

    def texels(self, layer: int) -> bytes:
        kind = "4I" if self.seed in (5, 6, 7) else "4f"
        return b"".join(struct.pack(f"<{kind}", *self.at(x, y, z + layer)) for z in range(self.depth) for y in range(self.height) for x in range(self.width))

    def filtered(self, u: float, v: float, z: int = 0) -> list[float]:
        """What a linear filter gives at a place from 0 to 1, with the nearest texel outside the edges."""
        x, y = u * self.width - .5, v * self.height - .5
        near = lambda at, size: max(0, min(size - 1, at))
        a, b = math.floor(x), math.floor(y)
        four = [(self.at(near(a + i, self.width), near(b + j, self.height), z), (x - a if i else 1 - x + a) * (y - b if j else 1 - y + b))
                for i in (0, 1) for j in (0, 1)]
        return [sum(texel[lane] * weight for texel, weight in four) for lane in range(4)]


def prepared(root: Path) -> tuple[Work, dict[str, dict]]:
    """The jobs in a folder with the containers and every file, and what the containers say."""
    result = compiled(root, shaders.source())
    assert not result.diagnostics, result.diagnostics
    folder = root / "guest"
    folder.mkdir()
    for path in map(Path, result.outputs):
        shutil.copy(path, folder / f"{path.stem.rpartition('.')[2]}.dxil")
    return Work(folder, on_the_cpu(root)), verify_dxil_files(result.outputs)


class Containers(unittest.TestCase):
    """What a container says, on every machine."""

    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory(prefix="btrc-dxil-")
        cls.addClassCleanup(directory.cleanup)
        cls.folder = Path(directory.name)
        result = compiled(cls.folder, shaders.source())
        assert not result.diagnostics, result.diagnostics
        cls.paths = result.outputs
        cls.found = verify_dxil_files(result.outputs)

    def test_each_entry_point_has_a_container_of_its_own(self):
        names = {*shaders.KERNELS, *shaders.PICTURES, "empty", "ids", "late", "placed", "nine", "markedVert", "buffers", "bytes", "plainVert", "pulledVert",
                 "plainFrag", "holedFrag", "pictures", "sizes", "stored", "halvedFrag", "smoothFrag"}
        self.assertEqual(set(self.found), names)

    def test_an_empty_shader_says_nothing_but_its_name_and_its_threads(self):
        empty = self.found["empty"]
        self.assertEqual((empty["stage"], empty["features"], empty["resources"], empty["calls"]), (0x00050060, 0, [], set()))
        self.assertEqual(sum(len(operands) >= 0 for block, code, operands in empty["records"] if block == 12 and code == 10), 1)

    def test_a_parameter_is_in_the_register_of_its_slot(self):
        self.assertEqual(self.found["mix"]["resources"], [(2, 0, 3, 3), (2, 0, 4, 4), (4, 0, 0, 0), (4, 0, 1, 1), (7, 0, 2, 2)])

    def test_a_texture_that_a_shader_writes_has_a_type(self):
        self.assertEqual(self.found["stored"]["resources"], [(6, 0, 2, 2), (6, 0, 0, 0), (7, 0, 1, 1)],
                         "the parameters are in the order in which the shader uses them")

    def test_a_shader_that_reads_an_index_has_the_first_vertex_and_instance_in_a_space_of_its_own(self):
        self.assertEqual(self.found["pulledVert"]["resources"], [(2, 1, 0, 0), (4, 0, 0, 0), (4, 0, 1, 1)])
        self.assertEqual(self.found["pulledVert"]["inputs"],
                         [Element("SV_VertexID", 6, 1, 0, 1), Element("SV_InstanceID", 8, 1, 1, 1)])
        self.assertEqual(self.found["pulledVert"]["outputs"], [Element("SV_Position", 1, 3, 0, 15)])

    def test_the_output_of_a_pixel_shader_has_the_lanes_and_the_type_of_its_result(self):
        expected = {"positionFrag": (3, 15), "tintedFrag": (3, 15), "oneFrag": (3, 1), "twoFrag": (2, 3),
                    "threeFrag": (1, 7), "halfFrag": (6, 15), "shortFrag": (4, 15)}
        self.assertEqual({name: self.found[name]["outputs"] for name in shaders.PICTURES},
                         {name: [Element("SV_Target", 64, kind, 0, lanes)] for name, (kind, lanes) in expected.items()})

    def test_numbers_of_16_and_64_bits_ask_for_their_feature_and_model(self):
        asked = {name: (self.found[name]["features"], self.found[name]["minor"])
                 for name in ("u32Element", "u8Element", "i16Element", "f16Element", "u64Element", "packed")}
        self.assertEqual(asked, {"u32Element": (0, 0), "u8Element": (0, 0), "i16Element": (0x40000, 2),
                                 "f16Element": (0x40000, 2), "u64Element": (0x8000, 3), "packed": (0x48000, 3)})

    def test_no_operation_may_be_fused_or_reordered(self):
        """A binary operation with a fourth operand has fast-math flags."""
        for name, info in self.found.items():
            with self.subTest(name):
                flagged = [operands for block, code, operands in info["records"] if (block, code) == (12, 2) and len(operands) > 3]
                self.assertEqual(flagged, [])

    def test_calls_that_follow_one_another_share_their_variables(self):
        twice, often = (sum((block, code) == (12, 19) for block, code, _ in self.found[name]["records"]) for name in ("twice", "often"))
        self.assertEqual(twice, often)

    def test_a_function_that_calls_itself_is_reported_where_the_shader_is(self):
        source = ("u32 down(u32 n) { if (n == 0) { return 0; } return down(n - 1); }\n\n"
                  "@gpu(compute) public void fine(WriteBuffer<u32> output) { output[0] = 1; }\n\n"
                  "@gpu(compute) public void deep(WriteBuffer<u32> output) { output[0] = down(3); }\n")
        with tempfile.TemporaryDirectory(prefix="btrc-dxil-") as folder:
            result = compiled(Path(folder), source)
        self.assertEqual(result.outputs, ())
        self.assertEqual([each.partition(": ")[2] for each in result.diagnostics], [
            "error E0143: target 'dxil' doesn't support a function that calls itself, which 'Shaders_qKernels_qdown' does"])
        self.assertTrue(result.diagnostics[0].startswith("Kernels.btrc:5:"), result.diagnostics)

    def test_a_container_whose_parts_disagree_is_refused(self):
        """One bit in each part, with the digest that then belongs to it."""
        parts = [("pulledVert", "SFI0", 1), ("pulledVert", "ISG1", 24), ("pulledVert", "OSG1", 24), ("pulledVert", "PSV0", 28), ("pulledVert", "DXIL", 0),
                 ("pictures", "PRIV", 4)]
        for part, (shader, tag, at) in enumerate(parts):
            with self.subTest(tag):
                data = Path(next(path for path in self.paths if path.endswith(f"{shader}.dxil"))).read_bytes()
                verify_dxil(data)
                changed = bytearray(data)
                changed[word(data, 32 + 4 * part) + 8 + at] ^= 1 if tag != "SFI0" else 0x80
                changed[4:20] = digest(bytes(changed[20:]))
                with self.assertRaises(AssertionError):
                    verify_dxil(bytes(changed))


class OnLlvm(unittest.TestCase):
    """What the shaders without a texture compute, on every machine that has LLVM."""

    def test_every_compute_shader_gives_the_bytes_of_the_cpu(self):
        lli = find_oracle("/nix/store/*llvm-22*/bin/lli")
        if not lli or in_sandbox():
            self.skipTest("NOT TESTED: no LLVM 22 here, which runs a shader without Windows")
        with tempfile.TemporaryDirectory(prefix="btrc-dxil-") as directory:
            work, found = prepared(Path(directory))
            for job in (job for job in work.jobs if job in work.expected and job.startswith("dispatch ") and " i" not in job):
                file, expected = work.expected[job]
                info = found[job.split()[1].removesuffix(".dxil")]
                for optimized in (False, True):
                    with self.subTest(job, optimized=optimized):
                        made = dxil_llvm.run(Path(lli).parent, info["ir"], info["entry"], work.folder, job, optimized)[file]
                        wrong = [at for at in range(0, len(expected), 4) if expected[at:at + 4] != made[at:at + 4]]
                        self.assertEqual(wrong[:8], [], "these bytes differ")


class OnWindows(unittest.TestCase):
    """The validator and the software device of Direct3D 12."""

    @classmethod
    def setUpClass(cls):
        script = os.environ.get("BTRC_WINDOWS_LIVE", "")
        if not script:
            raise unittest.SkipTest("NOT TESTED on Direct3D 12: BTRC_WINDOWS_LIVE has no script that starts a Windows guest")
        directory = tempfile.TemporaryDirectory(prefix="btrc-dxil-")
        cls.addClassCleanup(directory.cleanup)
        cls.work, _ = prepared(Path(directory.name))
        cls.folder = cls.work.folder
        shared.GpuCase.setUpClass()
        cls.addClassCleanup(shared.GpuCase.doClassCleanups)
        for name, cases in TABLES.items():
            maker = shared.GpuCase()
            cls.addClassCleanup(maker.doCleanups)
            file = f"table-{name}"  # a kernel can have the table's name
            shutil.copy(maker.shader("dxil", cases, shared.INPUTS), cls.folder / f"{file}.dxil")
            wanted = memoryview(array.array("I", maker.on_the_cpu(cases, shared.INPUTS))).tobytes()
            cls.work.jobs.append(f"dispatch {file}.dxil {len(wanted) // 256} u0.0={file}.out")
            (cls.folder / f"{file}.out").write_bytes(bytes(len(wanted)))
            cls.work.tables[name] = wanted
        checks = [f"check {path.name}" for path in sorted(cls.folder.glob("*.dxil"))]
        cls.printed = direct3d.run(script, cls.folder, [*checks, *cls.work.jobs])

    def test_the_validator_accepts_every_container(self):
        for job, printed in self.printed.items():
            if job.startswith("check "):
                with self.subTest(job):
                    self.assertEqual(printed, "valid")

    def test_every_shader_runs_and_gives_the_bytes_of_the_cpu(self):
        for job in self.work.jobs:
            with self.subTest(job):
                self.assertEqual(self.printed[job], "ran")
                if job in self.work.expected:
                    file, expected = self.work.expected[job]
                    result = (self.folder / file).read_bytes()
                    wrong = [at for at in range(0, len(expected), 4) if expected[at:at + 4] != result[at:at + 4]]
                    self.assertEqual((len(result), wrong[:8]), (len(expected), []), "these bytes differ")

    def test_shared_math_has_the_bits_of_the_cpu(self):
        for table, cases in TABLES.items():
            made, wanted = (memoryview(data).cast("I") for data in ((self.folder / f"table-{table}.out").read_bytes(), self.work.tables[table]))
            for n, name in enumerate(cases):
                with self.subTest(name):
                    got, want = (all[n * shared.COUNT:(n + 1) * shared.COUNT] for all in (made, wanted))
                    twice = wanted[:shared.COUNT] if name == "fma" else want  # "scalar", the first case, has the same numbers
                    wrong = [(i, hex(a), hex(b)) for i, (a, b, c) in enumerate(zip(got, want, twice))
                             if a != c and abs(shared.place(a) - shared.place(b)) > UNITS.get(name, 0)]
                    other = sum(a != b for a, b in zip(got, want))
                    print(f"{table} {name}: {other} of {shared.COUNT} have other bits than on the CPU")
                    self.assertEqual((len(wrong), wrong[:4]), (0, []))


if __name__ == "__main__":
    unittest.main()
