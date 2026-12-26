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

    def test_the_encoder_writes_the_bytes_that_the_format_asks_for(self):
        lines = self._run(["Library.Core", "Library.ML"], """
import Library.Core.Bytes.ByteWriter;
import Library.ML.{GGUF, Tensor};

void main() {
	Tensor m = Tensor.zeros([2, 3]);
	for (i64 i = 0; i < 6; i += 1) { m[i] = f32(i + 1); }
	Map<string, Tensor> tensors = Map<string, Tensor>();
	tensors["matrix"] = m;
	tensors["bias"] = Tensor.full([3], 0.5);
	Map<string, string> keys = Map<string, string>();
	keys["general.architecture"] = "test";
	Vector<string> out = Vector<string>();
	for b in GGUFCodec.encode(tensors, keys) { out.push(f"{b}"); }
	Console.print(string.join(out, " "));
}
""")
        content = gguf([text("general.architecture") + struct.pack("<I", STRING) + text("test")], [
            ("bias", [3], GGML_F32, struct.pack("<3f", 0.5, 0.5, 0.5)),
            ("matrix", [3, 2], GGML_F32, struct.pack("<6f", 1, 2, 3, 4, 5, 6)),
        ])
        self.assertEqual(bytes(int(b) for b in lines[0].split()), content)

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
import Library.ML.{GGUF, Tensor};
import Library.System.MappedFile;

void main() {
	MappedFile map = MappedFile.openRead("PATH");
	try {
		GGUFFile file = GGUFCodec.decodeMapped(map);
		GGUFValue? tokens = file.metadataValue("tokenizer.ggml.tokens");
		if (tokens != null) {
			switch (tokens) {
				case GGUFValue.Texts(items): Console.print(items.length);
				default: Console.print("no texts");
			}
		}
		GGUFTensorInfo? e = file.findTensor("embeddings");
		if (e != null) { Console.print(f"{e.shape[0]}x{e.shape[1]}, {e.byteSize} bytes"); }
		Console.print(file.tensorF32("norm")[2]);
	} finally {
		map.close();
	}
}
""".replace("PATH", str(path)))
        self.assertEqual(lines, ["128256", "128256x4096, 1050673152 bytes", "3"])

    def test_malformed_headers_are_refused_with_the_reason(self):
        key = text("a") + struct.pack("<II", U32, 1)
        huge = text("a") + struct.pack("<IIQ", ARRAY, U32, 1 << 62)
        files = {
            "twice": gguf([key, key], []),
            "count": header([huge], 0, b""),
            "row": gguf([], [("w", [16, 2], GGML_Q4_0, bytes(18))]),
            "past": header([], 1, info("w", [256], GGML_Q4_K, 1 << 40)),
            "ends": gguf([key], [])[:30],
            "cut": gguf([], [("w", [1], GGML_F32, bytes(4))])[:-1],
        }
        directory = Path(self._tmp.name)
        for name, content in files.items():
            (directory / f"{name}.gguf").write_bytes(content)
        lines = self._run(["Library.Core", "Library.ML", "Library.System"], """
import Library.ML.{GGUF, Tensor};
import Library.System.File;

void main() {
	for name in ["twice", "count", "row", "past", "ends", "cut"] {
		try { GGUFCodec.decode(File.readBytes(f"DIR/{name}.gguf")); } catch (FormatError e) { Console.print(e.message()); }
	}
	try { GGUFCodec.decode(File.readBytes("DIR/twice.gguf"), 32); } catch (FormatError e) { Console.print(e.message()); }
	Vector<i64> ranks = [5, 1];
	for rank in ranks {
		Vector<i64> shape = Vector<i64>();
		shape.resize(rank, 1);
		Map<string, Tensor> tensors = Map<string, Tensor>();
		tensors["n".repeat(rank == 1 ? 64 : 1)] = Tensor.zeros(shape);
		try { GGUFCodec.encode(tensors); } catch (InvalidArgumentError e) { Console.print(e.message()); }
	}
}
""".replace("DIR", str(directory)))
        self.assertEqual(lines, [
            "GGUF: duplicate metadata key 'a'",
            "GGUF: the file ends inside its header",
            "GGUF: tensor 'w' has rows of 16 values, which Q4_0 can't store",
            "GGUF: tensor offset exceeds data section",
            "GGUF: the file ends inside its header",
            "GGUF: the file ends inside the padding of tensor 'w'",
            "GGUF: the header has more than 32 bytes, the maxHeaderBytes it was read with",
            "GGUF: tensor 'n' has 5 dimensions, and the format has at most 4",
            f"GGUF: tensor name '{'n' * 64}' is longer than 63 bytes",
        ])

    def test_arrays_stay_as_they_are_in_the_file(self):
        def array(name, kind, count, content):
            return text(name) + struct.pack("<IIQ", ARRAY, kind, count) + content

        keys = [array("large", 0, 60000000, bytes(59999999) + b"\x07"), array("u8", 0, 2, b"\x01\xff"), array("i8", 1, 2, b"\x01\xff"),
                array("u16", 2, 1, b"\xfe\xff"), array("i16", 3, 1, b"\xfe\xff"), array("u32", 4, 1, b"\xfe\xff\xff\xff"),
                array("i32", 5, 1, b"\xfe\xff\xff\xff"), array("f32", 6, 2, struct.pack("<2f", 1.5, -2)), array("bool", 7, 2, b"\x01\0"),
                array("u64", 10, 1, struct.pack("<Q", 2**64 - 1)), array("i64", 11, 1, struct.pack("<q", -5)),
                array("f64", 12, 1, struct.pack("<d", 0.1)), array("none", 4, 0, b""), array("words", STRING, 2, text("a") + text("bc")),
                array("nested", ARRAY, 2, struct.pack("<IQI", 4, 1, 9) + struct.pack("<IQ", STRING, 1) + text("in"))]
        path = self.write("arrays.gguf", gguf(keys, []))
        lines = self._run(["Library.Core", "Library.ML", "Library.System"], """
import Library.ML.GGUF;
import Library.System.File;

string show(GGUFValue value) {
	switch (value) {
		case GGUFValue.UInt8(v): return f"{v}";
		case GGUFValue.Int8(v): return f"{v}";
		case GGUFValue.UInt16(v): return f"{v}";
		case GGUFValue.Int16(v): return f"{v}";
		case GGUFValue.UInt32(v): return f"{v}";
		case GGUFValue.Int32(v): return f"{v}";
		case GGUFValue.UInt64(v): return f"{v}";
		case GGUFValue.Int64(v): return f"{v}";
		case GGUFValue.Float32(v): return f"{v}";
		case GGUFValue.Float64(v): return f"{v}";
		case GGUFValue.Bool(v): return f"{v}";
		case GGUFValue.String(v): return v;
		case GGUFValue.Numbers(numbers):
			StringBuilder out = StringBuilder();
			for (i64 i = Math.max(numbers.length - 3, 0); i < numbers.length; i += 1) { out.append(f"{show(numbers[i])} "); }
			return f"{numbers.length} numbers: {out.toString()}";
		case GGUFValue.Texts(texts): return f"{texts.length} texts: {texts[0]} {texts[texts.length - 1]}";
		case GGUFValue.Array(items):
			StringBuilder out = StringBuilder();
			for item in items { out.append(f"{show(item)} "); }
			return f"{items.length} items: {out.toString()}";
	}
}

void main() {
	GGUFFile file = GGUFCodec.decode(File.readBytes("PATH"));
	for name in ["large", "u8", "i8", "u16", "i16", "u32", "i32", "f32", "bool", "u64", "i64", "f64", "none", "words", "nested"] {
		GGUFValue? value = file.metadataValue(name);
		if (value != null) { Console.print(show(value).trimEnd()); }
	}
}
""".replace("PATH", str(path)))
        self.assertEqual(lines, [
            "60000000 numbers: 0 0 7", "2 numbers: 1 255", "2 numbers: 1 -1", "1 numbers: 65534", "1 numbers: -2", "1 numbers: 4294967294",
            "1 numbers: -2", "2 numbers: 1.5 -2", "2 numbers: true false", "1 numbers: 18446744073709551615", "1 numbers: -5", "1 numbers: 0.1",
            "0 numbers:", "2 texts: a bc", "2 items: 1 numbers: 9  1 texts: in in"])

    def test_a_header_of_very_many_values_is_refused(self):
        many = 262145
        self.write("nested.gguf", header([text("a") + struct.pack("<IIQ", ARRAY, ARRAY, many) + bytes(12 * many)], 0, b""))
        self.write("keys.gguf", b"GGUF" + struct.pack("<IQQ", 3, 0, many) + bytes(13 * many))
        self.write("tensors.gguf", b"GGUF" + struct.pack("<IQQ", 3, many, 0) + bytes(24 * many))
        lines = self._run(["Library.Core", "Library.ML", "Library.System"], """
import Library.ML.GGUF;
import Library.System.File;

void main() {
	for name in ["nested", "keys", "tensors"] {
		try { GGUFCodec.decode(File.readBytes(f"DIR/{name}.gguf")); } catch (FormatError e) { Console.print(e.message()); }
	}
}
""".replace("DIR", self._tmp.name))
        self.assertEqual(lines, ["GGUF: the header has more than 262144 keys, tensors and arrays in arrays"] * 3)


if __name__ == "__main__":
    unittest.main()
