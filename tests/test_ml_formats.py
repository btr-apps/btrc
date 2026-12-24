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

    def test_shapes_and_values_of_a_file_built_by_hand(self):
        content = gguf([text("general.architecture") + struct.pack("<I", STRING) + text("test")], [
            ("matrix", [3, 2], GGML_F32, struct.pack("<6f", 1, 2, 3, 4, 5, 6)),
            ("cube", [2, 1, 3], GGML_F32, struct.pack("<6f", 10, 11, 12, 13, 14, 15)),
        ])
        path = self.write("hand.gguf", content)
        lines = self._run(["Library.Core", "Library.ML", "Library.System"], """
import Library.ML.{Gguf, Tensor};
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

    def test_the_encoder_writes_the_bytes_that_the_format_asks_for(self):
        lines = self._run(["Library.Core", "Library.ML"], """
import Library.Core.Bytes.ByteWriter;
import Library.ML.{Gguf, Tensor};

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

    def test_an_unknown_type_refuses_only_its_own_tensor(self):
        content = gguf([], [
            ("blocks", [256, 2], GGML_Q4_K, bytes(288)),
            ("half", [2, 2], GGML_F16, struct.pack("<4e", 1.5, -2.0, 0.25, 65504.0)),
            ("brain", [2], GGML_BF16, struct.pack("<2H", 0x3F80, 0xC040)),
            ("plain", [1], GGML_F32, struct.pack("<f", 7.0)),
        ])
        path = self.write("types.gguf", content)
        lines = self._run(["Library.Core", "Library.ML", "Library.System"], """
import Library.ML.{Gguf, Tensor};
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
import Library.ML.{Gguf, Tensor};
import Library.System.MappedFile;

void main() {
	MappedFile map = MappedFile.openReadOnly("PATH");
	try {
		GgufFile file = GgufCodec.decodeMapped(map);
		GgufValue? tokens = file.metadataValue("tokenizer.ggml.tokens");
		if (tokens != null) {
			switch (tokens) {
				case GgufValue.Texts(items): Console.print(items.length);
				default: Console.print("no texts");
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

    def test_quantized_rows_are_loaded_from_a_mapped_file(self):
        """Two rows of one Q4_0 block each: a scale, then 16 bytes with value i in the low and i + 16 in the high bits."""
        rows = [struct.pack("<e", scale) + bytes(16 * (i % 16) + (15 - i % 16) for i in range(16)) for scale in (0.5, 2)]
        path = self.write("quantized.gguf", gguf([], [("w", [32, 2], GGML_Q4_0, b"".join(rows))]))
        lines = self._run(["Library.Core", "Library.ML", "Library.System"], """
import Library.ML.{Gguf, Tensor};
import Library.System.MappedFile;

void main() {
	MappedFile map = MappedFile.openReadOnly("PATH");
	try {
		Tensor w = GgufCodec.decodeMapped(map).tensorF32("w");
		Console.print(f"{w.shape[0]}x{w.shape[1]}: {w.at2D(0, 0)} {w.at2D(0, 31)} {w.at2D(1, 1)} {w.at2D(1, 16)}");
	} finally {
		map.close();
	}
}
""".replace("PATH", str(path)))
        self.assertEqual(lines, ["2x32: 3.5 3.5 12 -16"])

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
import Library.ML.{Gguf, Tensor};
import Library.System.File;

void main() {
	for name in ["twice", "count", "row", "past", "ends", "cut"] {
		try { GgufCodec.decode(File.readBytes(f"DIR/{name}.gguf")); } catch (FormatError e) { Console.print(e.message()); }
	}
	try { GgufCodec.decode(File.readBytes("DIR/twice.gguf"), 32); } catch (FormatError e) { Console.print(e.message()); }
	Vector<i64> ranks = [5, 1];
	for rank in ranks {
		Vector<i64> shape = Vector<i64>();
		shape.resize(rank, 1);
		Map<string, Tensor> tensors = Map<string, Tensor>();
		tensors["n".repeat(rank == 1 ? 64 : 1)] = Tensor.zeros(shape);
		try { GgufCodec.encode(tensors); } catch (InvalidArgumentError e) { Console.print(e.message()); }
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
import Library.ML.Gguf;
import Library.System.File;

string show(GgufValue value) {
	switch (value) {
		case GgufValue.UInt8(v): return f"{v}";
		case GgufValue.Int8(v): return f"{v}";
		case GgufValue.UInt16(v): return f"{v}";
		case GgufValue.Int16(v): return f"{v}";
		case GgufValue.UInt32(v): return f"{v}";
		case GgufValue.Int32(v): return f"{v}";
		case GgufValue.UInt64(v): return f"{v}";
		case GgufValue.Int64(v): return f"{v}";
		case GgufValue.Float32(v): return f"{v}";
		case GgufValue.Float64(v): return f"{v}";
		case GgufValue.Bool(v): return f"{v}";
		case GgufValue.String(v): return v;
		case GgufValue.Numbers(numbers):
			StringBuilder out = StringBuilder();
			for (i64 i = Math.max(numbers.length - 3, 0); i < numbers.length; i += 1) { out.append(f"{show(numbers[i])} "); }
			return f"{numbers.length} numbers: {out.toString()}";
		case GgufValue.Texts(texts): return f"{texts.length} texts: {texts[0]} {texts[texts.length - 1]}";
		case GgufValue.Array(items):
			StringBuilder out = StringBuilder();
			for item in items { out.append(f"{show(item)} "); }
			return f"{items.length} items: {out.toString()}";
	}
}

void main() {
	GgufFile file = GgufCodec.decode(File.readBytes("PATH"));
	for name in ["large", "u8", "i8", "u16", "i16", "u32", "i32", "f32", "bool", "u64", "i64", "f64", "none", "words", "nested"] {
		GgufValue? value = file.metadataValue(name);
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
import Library.ML.Gguf;
import Library.System.File;

void main() {
	for name in ["nested", "keys", "tensors"] {
		try { GgufCodec.decode(File.readBytes(f"DIR/{name}.gguf")); } catch (FormatError e) { Console.print(e.message()); }
	}
}
""".replace("DIR", self._tmp.name))
        self.assertEqual(lines, ["GGUF: the header has more than 262144 keys, tensors and arrays in arrays"] * 3)

    def test_no_choice_of_names_makes_a_header_slow_to_read(self):
        lines = self._run(["Library.Core", "Library.ML", "Library.System"], """
import Library.Core.Bytes.ByteWriter;
import Library.Core.Time.Duration;
import Library.ML.Gguf;
import Library.Core.Time.Clock;

const i64 COUNT = 16384;

/// A file with a key and an empty tensor of each name.
MemoryRange<u8> fileOf(Vector<string> names) {
	ByteWriter file = ByteWriter();
	file.writeU32LE(0x46554747);
	file.writeU32LE(3);
	file.writeU64LE(u64(names.length));
	file.writeU64LE(u64(names.length));
	for name in names {
		file.writeU64LE(u64(name.length));
		file.writeBytes(name.toBytes());
		file.writeU32LE(4);
		file.writeU32LE(1);
	}
	for name in names {
		file.writeU64LE(u64(name.length));
		file.writeBytes(name.toBytes());
		file.writeU32LE(1);
		file.writeU64LE(0);
		file.writeU32LE(0);
		file.writeU64LE(0);
	}
	while (file.length % 32 != 0) { file.writeU8(0); }
	return file.toMemoryRange();
}

/// The least time of three.
i64 nanos(MemoryRange<u8> file) {
	i64 least = I64_MAX;
	for (i64 i = 0; i < 3; i += 1) {
		i64 start = Clock.monotonicNanos();
		GgufCodec.decode(file);
		least = Math.min(least, Clock.monotonicNanos() - start);
	}
	return least;
}

void main() {
	Vector<string> plain = [];
	Vector<string> chosen = [];
	// Names whose hash belongs into the first 128th of a table, whatever its size.
	for (i64 i = 0; chosen.length < COUNT; i += 1) {
		string name = f"n{i}";
		u64 hash = name.hashCode();
		if ((((hash ^ (hash >> 32)) * 0x9E3779B97F4A7C15) >> 32) & 0xFFFF < 512) { chosen.push(name); }
		if (i < COUNT) { plain.push(f"m{i}"); }
	}
	GgufFile file = GgufCodec.decode(fileOf(chosen));
	Console.print(f"{file.length} {file.findTensor(chosen[77]) != null} {file.findTensor("n") == null} {file.metadataValue(chosen[COUNT - 1]) != null}");
	i64 ordinary = nanos(fileOf(plain));
	i64 slow = nanos(fileOf(chosen));
	Console.print(slow < ordinary * 8 ? "alike" : f"{ordinary} and {slow} ns");
}
""")
        self.assertEqual(lines, ["16384 true true true", "alike"])


class SafetensorsFiles(_FormatTestCase):
    def test_types_and_shapes_that_a_tensor_cannot_hold_refuse_only_themselves(self):
        path = self.write("types.safetensors", safetensors({
            "mask": {"dtype": "BOOL", "shape": [2], "data_offsets": [0, 2]},
            "half": {"dtype": "BF16", "shape": [1, 3], "data_offsets": [2, 8]},
            "steps": {"dtype": "I64", "shape": [], "data_offsets": [8, 16]},
            "none": {"dtype": "F32", "shape": [0, 4], "data_offsets": [16, 16]},
            "plain": {"dtype": "F32", "shape": [1], "data_offsets": [16, 20]},
        }, b"\x01\x00" + struct.pack("<3H", 0x3F80, 0xC040, 0x4049) + struct.pack("<qf", 9, 7.0)))
        lines = self._run(["Library.Core", "Library.ML", "Library.System"], """
import Library.ML.{Safetensors, Tensor};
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

    def test_a_name_that_is_there_twice_is_refused(self):
        entry = '{"dtype":"U8","shape":[0],"data_offsets":[0,0]EXTRA}'
        heads = [
            '{"z":%s,"b":%s,"m":%s,"b":%s,"z":%s}' % ((entry.replace("EXTRA", ""),) * 5),
            '{"__metadata__":{"k":"1","a":"2","k":"3"},"t":%s}' % entry.replace("EXTRA", ""),
            '{"t":%s}' % entry.replace("EXTRA", ',"y":1,"x":[2],"y":{}'),
            '{"t":%s}' % entry.replace("EXTRA", ',"shape":[0]'),
            '{"z":%s,"b":%s,"":%s}' % ((entry.replace("EXTRA", ',"y":1,"x":2'),) * 3)]
        for number, head in enumerate(heads):
            self.write(f"{number}.safetensors", struct.pack("<Q", len(head)) + head.encode())
        lines = self._run(["Library.Core", "Library.ML", "Library.System"], """
import Library.ML.Safetensors;
import Library.System.File;

void main() {
	for (i64 i = 0; i < 5; i += 1) {
		try {
			SafetensorsFile file = SafetensorsCodec.decode(File.readBytes(f"DIR/{i}.safetensors"));
			Console.print(f"{file.length} {file.findTensor("") != null} {file.findTensor("b") != null} {file.findTensor("a") == null}");
		} catch (FormatError e) {
			Console.print(e.message());
		}
	}
}
""".replace("DIR", self._tmp.name))
        self.assertEqual(lines, [
            "Safetensors: duplicate tensor name 'b'", "Safetensors: duplicate metadata key 'k'",
            "Safetensors: tensor 't' has two fields 'y'", "Safetensors: tensor 't' has two fields 'shape'", "3 true true true"])

    def test_bytes_that_belong_to_no_tensor_are_refused(self):
        entry = {"dtype": "F32", "shape": [1], "data_offsets": [4, 8]}
        hole = self.write("hole.safetensors", safetensors({"a": entry}, bytes(8)))
        tail = self.write("tail.safetensors", safetensors({"a": entry | {"data_offsets": [0, 4]}}, bytes(8)))
        lines = self._run(["Library.Core", "Library.ML", "Library.System"], """
import Library.ML.Safetensors;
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
