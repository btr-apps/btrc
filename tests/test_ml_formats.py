"""GGUF and Safetensors against files built here by hand, byte by byte, from the two formats' own rules.

GGUF (ggml's docs/gguf.md): "GGUF", u32 version, u64 tensor count, u64 key count, then the keys, then for each tensor
its name, u32 dimension count, u64 dimensions, u32 type and u64 offset. The first dimension is the innermost one, the
length of a row. Data starts at the next multiple of the alignment, and so does each tensor, the end included.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_ml_formats
"""

from __future__ import annotations

import json
import struct
import unittest
from pathlib import Path

from test_stdlib_media_ml import _SharedStoreTestCase

U32, F32, STRING, ARRAY = 4, 6, 8, 9
GGML_F32, GGML_F16, GGML_Q4_0, GGML_Q4_K, GGML_BF16 = 0, 1, 2, 12, 30
ALIGNMENT = 32


def text(value: str) -> bytes:
    raw = value.encode()
    return struct.pack("<Q", len(raw)) + raw


def pad(size: int) -> int:
    return -size % ALIGNMENT


def gguf(keys: list[bytes], tensors: list[tuple[str, list[int], int, bytes | int]]) -> tuple[bytes, int]:
    """The header and the data of a version 3 file, and its full size. An int is a tensor of that many zero bytes,
    which has to be the last one: only a hole in the file stands for it."""
    infos, data, size = b"", b"", 0
    for name, dimensions, kind, content in tensors:
        infos += text(name) + struct.pack("<I", len(dimensions)) + struct.pack(f"<{len(dimensions)}Q", *dimensions)
        infos += struct.pack("<IQ", kind, size)
        length = content if isinstance(content, int) else len(content)
        if not isinstance(content, int):
            data += content + bytes(pad(length))
        size += length + pad(length)
    head = b"GGUF" + struct.pack("<IQQ", 3, len(tensors), len(keys)) + b"".join(keys) + infos
    head += bytes(pad(len(head)))
    return head + data, len(head) + size


class GgufFiles(_SharedStoreTestCase):
    def write(self, name: str, content: bytes, size: int | None = None) -> Path:
        path = Path(self._tmp.name) / name
        with path.open("wb") as file:
            file.write(content)
            if size is not None:
                file.truncate(size)
        return path

    # Today: shapes keep ggml's order, so a matrix of 2 rows and 3 columns reads as 3 x 2.
    @unittest.expectedFailure
    def test_shapes_and_values_of_a_file_built_by_hand(self):
        content, _ = gguf([text("general.architecture") + struct.pack("<I", STRING) + text("test")], [
            ("matrix", [3, 2], GGML_F32, struct.pack("<6f", 1, 2, 3, 4, 5, 6)),
            ("cube", [2, 1, 3], GGML_F32, struct.pack("<6f", 10, 11, 12, 13, 14, 15)),
        ])
        path = self.write("hand.gguf", content)
        lines = self._run(["Library.Core", "Library.ML", "Library.System"], """
import Library.ML.{ModelFormats, Tensor};
import Library.System.File;

void main() {
	GgufFile file = GgufCodec.decode(File.readBytes("PATH"));
	Tensor m = file.tensorF32("matrix");
	Console.print(f"{m.shape[0]}x{m.shape[1]}: {m.at2D(0, 0)} {m.at2D(0, 2)} {m.at2D(1, 0)} {m.at2D(1, 2)}");
	Tensor c = file.tensorF32("cube");
	Console.print(f"{c.shape[0]}x{c.shape[1]}x{c.shape[2]}: {c.data[c.strides[0] * 2 + 1]}");
}
""".replace("PATH", str(path)))
        self.assertEqual(lines, ["2x3: 1 3 4 6", "3x1x2: 15"])

    # Today: the encoder writes the dimensions in btrc's order and doesn't pad the last tensor.
    @unittest.expectedFailure
    def test_the_encoder_writes_the_bytes_that_the_format_asks_for(self):
        lines = self._run(["Library.Core", "Library.ML"], """
import Library.Core.Bytes.Bytes;
import Library.ML.{ModelFormats, Tensor};

void main() {
	Tensor m = Tensor.zeros([2, 3]);
	for (i64 i = 0; i < 6; i += 1) { m[i] = f32(i + 1); }
	Map<string, Tensor> tensors = Map<string, Tensor>();
	tensors["matrix"] = m;
	tensors["bias"] = Tensor.full([3], 0.5);
	Map<string, string> keys = Map<string, string>();
	keys["general.architecture"] = "test";
	Vector<string> out = Vector<string>();
	for b in GgufCodec.encode(tensors, keys) { out.push(f"{b}"); }
	Console.print(string.join(out, " "));
}
""")
        content, _ = gguf([text("general.architecture") + struct.pack("<I", STRING) + text("test")], [
            ("bias", [3], GGML_F32, struct.pack("<3f", 0.5, 0.5, 0.5)),
            ("matrix", [3, 2], GGML_F32, struct.pack("<6f", 1, 2, 3, 4, 5, 6)),
        ])
        self.assertEqual(bytes(int(b) for b in lines[0].split()), content)

    # Today: a type that btrc doesn't decode refuses the whole file, and half precision can't be loaded.
    @unittest.expectedFailure
    def test_an_unknown_type_refuses_only_its_own_tensor(self):
        content, _ = gguf([], [
            ("blocks", [256, 2], GGML_Q4_K, bytes(288)),
            ("half", [2, 2], GGML_F16, struct.pack("<4e", 1.5, -2.0, 0.25, 65504.0)),
            ("brain", [2], GGML_BF16, struct.pack("<2H", 0x3F80, 0xC040)),
            ("plain", [1], GGML_F32, struct.pack("<f", 7.0)),
        ])
        path = self.write("types.gguf", content)
        lines = self._run(["Library.Core", "Library.ML", "Library.System"], """
import Library.ML.{ModelFormats, Tensor};
import Library.System.File;

void main() {
	GgufFile file = GgufCodec.decode(File.readBytes("PATH"));
	Console.print(f"{file.length} tensors, plain {file.tensorF32("plain")[0]}");
	Tensor half = file.tensorF32("half");
	Console.print(f"half {half[0]} {half[1]} {half[2]} {half[3]}");
	Tensor brain = file.tensorF32("brain");
	Console.print(f"brain {brain[0]} {brain[1]}");
	GgufTensorInfo? blocks = file.findTensor("blocks");
	if (blocks != null) { Console.print(f"blocks {blocks.shape[0]}x{blocks.shape[1]} type {blocks.ggufType}"); }
	try { file.tensorF32("blocks"); } catch (FormatError e) { Console.print(e.message()); }
}
""".replace("PATH", str(path)))
        self.assertEqual(lines, [
            "4 tensors, plain 7", "half 1.5 -2 0.25 65504", "brain 1 -3", "blocks 2x256 type 12",
            "GGUF: tensor 'blocks' has ggml type 12, which btrc can't decode",
        ])


if __name__ == "__main__":
    unittest.main()
