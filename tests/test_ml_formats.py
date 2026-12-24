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


def gguf(keys: list[bytes], tensors: list[tuple[str, list[int], int, bytes]]) -> bytes:
    """A version 3 file."""
    infos, data = b"", b""
    for name, dimensions, kind, content in tensors:
        infos += info(name, dimensions, kind, len(data))
        data += content + bytes(pad(len(content)))
    return header(keys, len(tensors), infos) + data


def info(name: str, dimensions: list[int], kind: int, offset: int) -> bytes:
    return (text(name) + struct.pack("<I", len(dimensions)) + struct.pack(f"<{len(dimensions)}Q", *dimensions)
            + struct.pack("<IQ", kind, offset))


def header(keys: list[bytes], tensors: int, infos: bytes) -> bytes:
    head = b"GGUF" + struct.pack("<IQQ", 3, tensors, len(keys)) + b"".join(keys) + infos
    return head + bytes(pad(len(head)))


def safetensors(entries: dict, data: bytes) -> bytes:
    head = json.dumps(entries).encode()
    return struct.pack("<Q", len(head)) + head + data


class _FormatTestCase(_SharedStoreTestCase):
    def write(self, name: str, content: bytes) -> Path:
        path = Path(self._tmp.name) / name
        path.write_bytes(content)
        return path


class GgufFiles(_FormatTestCase):

    # Today: shapes keep ggml's order, so a matrix of 2 rows and 3 columns reads as 3 x 2.
    @unittest.expectedFailure
    def test_shapes_and_values_of_a_file_built_by_hand(self):
        content = gguf([text("general.architecture") + struct.pack("<I", STRING) + text("test")], [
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
        content = gguf([text("general.architecture") + struct.pack("<I", STRING) + text("test")], [
            ("bias", [3], GGML_F32, struct.pack("<3f", 0.5, 0.5, 0.5)),
            ("matrix", [3, 2], GGML_F32, struct.pack("<6f", 1, 2, 3, 4, 5, 6)),
        ])
        self.assertEqual(bytes(int(b) for b in lines[0].split()), content)

    # Today: a type that btrc doesn't decode refuses the whole file, and half precision can't be loaded.
    @unittest.expectedFailure
    def test_an_unknown_type_refuses_only_its_own_tensor(self):
        content = gguf([], [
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
            "GGUF: tensor 'blocks' has type 12, which can't be loaded as f32",
        ])

    # Today: a vocabulary stops at 65,536 entries and a tensor at 268,435,456 elements.
    @unittest.expectedFailure
    def test_the_sizes_of_a_large_model_are_read_from_a_mapped_file(self):
        """128,256 tokens and their embeddings of 4,096 values, in a file with a hole in place of the embeddings."""
        tokens = [f"token{i}" for i in range(128256)]
        vocabulary = (text("tokenizer.ggml.tokens") + struct.pack("<IIQ", ARRAY, STRING, len(tokens))
                      + b"".join(text(token) for token in tokens))
        half = 128256 * 4096 * 2
        infos = info("embeddings", [4096, 128256], GGML_F16, 0) + info("norm", [3], GGML_F32, half)
        head = header([vocabulary], 2, infos)
        path = Path(self._tmp.name) / "large.gguf"
        with path.open("wb") as file:
            file.write(head)
            file.seek(len(head) + half)
            file.write(struct.pack("<3f", 1, 2, 3) + bytes(20))
        lines = self._run(["Library.Core", "Library.ML", "Library.System"], """
import Library.ML.{ModelFormats, Tensor};
import Library.System.MappedFile;

void main() {
	MappedFile map = MappedFile.openReadOnly("PATH");
	try {
		GgufFile file = GgufCodec.decodeMapped(map);
		GgufValue? tokens = file.metadataValue("tokenizer.ggml.tokens");
		if (tokens != null) {
			switch (tokens) {
				case GgufValue.Array(items): Console.print(items.length);
				default: Console.print("not an array");
			}
		}
		GgufTensorInfo? e = file.findTensor("embeddings");
		if (e != null) { Console.print(f"{e.shape[0]}x{e.shape[1]}, {e.byteSize} bytes"); }
		Console.print(file.tensorF32("norm")[2]);
	} finally {
		map.close();
	}
}
""".replace("PATH", str(path)))
        self.assertEqual(lines, ["128256", "128256x4096, 1050673152 bytes", "3"])


class SafetensorsFiles(_FormatTestCase):
    # Today: one tensor of another type, a scalar or an empty tensor refuses the whole file.
    @unittest.expectedFailure
    def test_types_and_shapes_that_a_tensor_cannot_hold_refuse_only_themselves(self):
        path = self.write("types.safetensors", safetensors({
            "mask": {"dtype": "BOOL", "shape": [2], "data_offsets": [0, 2]},
            "half": {"dtype": "BF16", "shape": [1, 3], "data_offsets": [2, 8]},
            "steps": {"dtype": "I64", "shape": [], "data_offsets": [8, 16]},
            "none": {"dtype": "F32", "shape": [0, 4], "data_offsets": [16, 16]},
            "plain": {"dtype": "F32", "shape": [1], "data_offsets": [16, 20]},
        }, b"\x01\x00" + struct.pack("<3H", 0x3F80, 0xC040, 0x4049) + struct.pack("<qf", 9, 7.0)))
        lines = self._run(["Library.Core", "Library.ML", "Library.System"], """
import Library.ML.{ModelFormats, Tensor};
import Library.System.{File, MappedFile};

void show(SafetensorsFile file) {
	Tensor half = file.tensorF32("half");
	Console.print(f"{file.length} tensors, plain {file.tensorF32("plain")[0]}, half {half[0]} {half[1]} {half[2]}");
	for name in ["mask", "steps", "none"] {
		SafetensorsEntry? e = file.findTensor(name);
		if (e != null) { Console.print(f"{name} {e.dtypeName} rank {e.shape.length}, {file.tensorBytes(name).length} bytes"); }
		try { file.tensorF32(name); } catch (FormatError error) { Console.print(error.message()); }
	}
}

void main() {
	show(SafetensorsCodec.decode(File.readBytes("PATH")));
	MappedFile map = MappedFile.openReadOnly("PATH");
	try { show(SafetensorsCodec.decodeMapped(map)); } finally { map.close(); }
}
""".replace("PATH", str(path)))
        self.assertEqual(lines, [
            "5 tensors, plain 7, half 1 -3 3.140625",
            "mask BOOL rank 1, 2 bytes", "Safetensors: tensor 'mask' has type BOOL, which can't be loaded as f32",
            "steps I64 rank 0, 8 bytes", "Safetensors: tensor 'steps' has type I64, which can't be loaded as f32",
            "none F32 rank 2, 0 bytes", "Safetensors: tensor 'none' has no elements, which a Tensor can't hold",
        ] * 2)

    # Today: accepted, though the format says that every byte belongs to a tensor.
    @unittest.expectedFailure
    def test_bytes_that_belong_to_no_tensor_are_refused(self):
        entry = {"dtype": "F32", "shape": [1], "data_offsets": [4, 8]}
        hole = self.write("hole.safetensors", safetensors({"a": entry}, bytes(8)))
        tail = self.write("tail.safetensors", safetensors({"a": entry | {"data_offsets": [0, 4]}}, bytes(8)))
        lines = self._run(["Library.Core", "Library.ML", "Library.System"], """
import Library.ML.ModelFormats;
import Library.System.File;

void main() {
	for path in ["HOLE", "TAIL"] {
		try { Console.print(SafetensorsCodec.decode(File.readBytes(path)).length); } catch (FormatError e) { Console.print(e.message()); }
	}
}
""".replace("HOLE", str(hole)).replace("TAIL", str(tail)))
        self.assertEqual(lines, ["Safetensors: 4 bytes of data before tensor 'a' belong to no tensor",
                                 "Safetensors: 4 bytes of data after the last tensor belong to no tensor"])


if __name__ == "__main__":
    unittest.main()
