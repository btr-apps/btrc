"""Which model files Library.ML reads and which it refuses: each type's size, what the formats forbid, and the cost of a header.

Safetensors: https://github.com/huggingface/safetensors, README and `Dtype::bitsize`. GGUF: ggml's docs/gguf.md, with the block
sizes that `type_traits` in ggml.c has.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_model_files
"""

from __future__ import annotations

import json
import struct
import unittest
from pathlib import Path

from btrc.build import build
from test_ml_formats import (
    ALIGNMENT,
    ARRAY,
    GGML_F32,
    STRING,
    U32,
    _FormatTestCase,
    gguf,
    header,
    info,
    pad,
    safetensors,
    text,
)
from manifests import manifest

# How many bits a value of each Safetensors type takes.
SAFETENSORS_BITS = {
    "F4": 4, "F6_E2M3": 6, "F6_E3M2": 6, "BOOL": 8, "U8": 8, "I8": 8, "F8_E5M2": 8, "F8_E4M3": 8, "F8_E8M0": 8,
    "F8_E4M3FNUZ": 8, "F8_E5M2FNUZ": 8, "I16": 16, "U16": 16, "F16": 16, "BF16": 16, "I32": 32, "U32": 32, "F32": 32,
    "C64": 64, "F64": 64, "I64": 64, "U64": 64}

# The number of each ggml type: how many values a block of it has, and how many bytes.
GGML_BLOCKS = {
    0: (1, 4), 1: (1, 2), 2: (32, 18), 3: (32, 20), 6: (32, 22), 7: (32, 24), 8: (32, 34), 9: (32, 36), 10: (256, 84),
    11: (256, 110), 12: (256, 144), 13: (256, 176), 14: (256, 210), 15: (256, 292), 16: (256, 66), 17: (256, 74),
    18: (256, 98), 19: (256, 50), 20: (32, 18), 21: (256, 110), 22: (256, 82), 23: (256, 136), 24: (1, 1), 25: (1, 2),
    26: (1, 4), 27: (1, 8), 28: (1, 8), 29: (256, 56), 30: (1, 2), 34: (256, 54), 35: (256, 66), 39: (32, 17),
    40: (64, 36), 41: (128, 18), 42: (64, 18), 43: (1, 1), 143: (128, 28)}


class _ModelFileTestCase(_FormatTestCase):
    def read(self, files: dict[str, bytes]) -> dict[str, str]:
        """What reading each file says: `read` and the bytes of its tensors, or why it is refused."""
        for name, content in (files | {"names": " ".join(files).encode()}).items():
            self.write(name, content)
        lines = self._run(["Library.Core", "Library.ML", "Library.System"], """
import Library.ML.{GGUF, Safetensors};
import Library.System.File;

string sizes(string path) {
	StringBuilder out = StringBuilder();
	if (path.endsWith(".gguf")) {
		GGUFFile file = GGUFCodec.decode(File.readBytes(path));
		for t in file.tensors { out.append(f" {t.name} {file.tensorBytes(t.name).length}"); }
	} else {
		SafetensorsFile file = SafetensorsCodec.decode(File.readBytes(path));
		for t in file.tensors { out.append(f" {t.name} {file.tensorBytes(t.name).length}"); }
	}
	return out.toString();
}

void main() {
	for name in string.fromBytes(File.readBytes("DIR/names")).split(" ") {
		try { Console.print(f"read{sizes(f"DIR/{name}")}"); } catch (FormatError e) { Console.print(e.message()); }
	}
}
""".replace("DIR", self._tmp.name))
        self.assertEqual(len(lines), len(files), lines)
        return dict(zip(files, lines))

    def time_header(self, name: str, others: list[str]) -> list[str]:
        """Reads file `name`, and looks for its tensors by name, in at most 200 times the time that going over its bytes once
        takes. Then why each of the others is refused."""
        return self._run(["Library.Core", "Library.ML", "Library.System"], """
import Library.Core.Bytes.Hash;
import Library.ML.{GGUF, Safetensors};
import Library.System.{File, ProcessMetrics};

i64 read(MemoryRange<u8> bytes, bool gguf) {
	if (gguf) {
		GGUFFile file = GGUFCodec.decode(bytes);
		for (i64 i = 0; i < file.length; i += 1) { if (file.findTensor(f"layers.{i}.weight") == null) { return -1; } }
		return file.length;
	}
	SafetensorsFile file = SafetensorsCodec.decode(bytes);
	for (i64 i = 0; i < file.length; i += 1) { if (file.findTensor(f"layers.{i}.weight") == null) { return -1; } }
	return file.length;
}

void main() {
	MemoryRange<u8> bytes = File.readBytes("DIR/NAME");
	i64 start = ProcessMetrics.sample().cpuNanos;
	u64 hash = Hash.ofBytes(bytes);
	i64 once = ProcessMetrics.sample().cpuNanos - start;
	i64 count = read(bytes, "NAME".endsWith(".gguf"));
	i64 taken = ProcessMetrics.sample().cpuNanos - start - once;
	Console.print(taken <= once * 200 ? f"{count} tensors in time" : f"{count} tensors in {taken} ns, and {once} ns to go over the bytes, {hash}");
	for name in "OTHERS".split(" ") {
		if (!name.isEmpty) { try { read(File.readBytes(f"DIR/{name}"), false); } catch (FormatError e) { Console.print(e.message()); } }
	}
}
""".replace("DIR", self._tmp.name).replace("NAME", name).replace("OTHERS", " ".join(others)))

    def diagnostics(self, deps: list[str], code: str) -> str:
        package = Path(self._tmp.name) / f"{type(self).__name__}Broken"
        package.mkdir()
        (package / "btrc.toml").write_text(manifest(package.name, *deps))
        (package / "Main.btrc").write_text(code)
        return "\n".join(build(package, self._store, jobs=4).diagnostics)


class SafetensorsRules(_ModelFileTestCase):

    def test_the_size_of_every_type_is_checked_against_the_shape(self):
        files, expected = {}, {}
        for name, bits in SAFETENSORS_BITS.items():
            size = 12 * bits // 8
            for label, length in (("right", size), ("short", size - 1), ("long", size + 1)):
                entry = {"dtype": name, "shape": [3, 4], "data_offsets": [0, length]}
                files[f"{name}-{label}.safetensors"] = safetensors({"t": entry}, bytes(length))
                expected[f"{name}-{label}.safetensors"] = f"read t {size}" if label == "right" else (
                    f"Safetensors: tensor 't' has {length} bytes, and its shape and type {name} take {size}")
        files["odd.safetensors"] = safetensors({"t": {"dtype": "F4", "shape": [3], "data_offsets": [0, 2]}}, bytes(2))
        expected["odd.safetensors"] = "Safetensors: tensor 't' has 3 values, which F4 can't store in whole bytes"
        files["other.safetensors"] = safetensors({"t": {"dtype": "F8", "shape": [3], "data_offsets": [0, 3]}}, bytes(3))
        expected["other.safetensors"] = "Safetensors: tensor 't' has type F8, which the format doesn't have"
        for name, extent, error in (
                ("large", 1_000_000, "tensor 't' has 4 bytes, and its shape and type F32 take 4000000000000"),
                ("overflow", 1 << 32, "tensor element count overflow")):
            entry = {"dtype": "F32", "shape": [extent, extent], "data_offsets": [0, 4]}
            files[f"{name}.safetensors"] = safetensors({"t": entry}, bytes(4))
            expected[f"{name}.safetensors"] = f"Safetensors: {error}"
        self.assertEqual(self.read(files), expected)

    def test_what_the_format_forbids_is_refused(self):
        def file(head: str, size: int = 4) -> bytes:
            return struct.pack("<Q", len(head)) + head.encode() + bytes(size)

        fields = '"dtype":"F32","shape":[1],"data_offsets":[0,4]'
        cases = {
            "space": (' {"t":{' + fields + "}}", "the header doesn't start with '{'"),
            "metadata": ('{"__metadata__":{"a":"1"},"t":{' + fields + '},"__metadata__":{"b":"2"}}', "duplicate __metadata__"),
            "key": ('{"__metadata__":{"a":"1","a":"2"},"t":{' + fields + "}}", "duplicate metadata key 'a'"),
            "tensor": ('{"t":{' + fields + '},"t":{' + fields + "}}", "duplicate tensor name 't'"),
        }
        for name, again in (("dtype", '"F32"'), ("shape", "[1]"), ("data_offsets", "[0,4]"), ("note", "1")):
            head = '{"t":{"note":0,' + fields + f',"{name}":{again}' + "}}"
            cases[name] = (head, f"tensor 't' has two fields '{name}'")
        files = {f"{name}.safetensors": file(head) for name, (head, _) in cases.items()}
        expected = {f"{name}.safetensors": f"Safetensors: {reason}" for name, (_, reason) in cases.items()}
        files["padded.safetensors"] = file('{"t":{"note":0,' + fields + "}}   ")
        expected["padded.safetensors"] = "read t 4"
        # Duplicate names are also invalid when both ranges would fit without overlap.
        second = fields.replace("[0,4]", "[4,8]")
        files["disjoint.safetensors"] = file('{"t":{' + fields + '},"t":{' + second + "}}", 8)
        expected["disjoint.safetensors"] = "Safetensors: duplicate tensor name 't'"
        entry = {"dtype": "F32", "shape": [2], "data_offsets": [0, 8]}
        files["past.safetensors"] = safetensors({"a": entry}, bytes(4))
        expected["past.safetensors"] = "Safetensors: tensor data_offsets out of bounds"
        files["overlap.safetensors"] = safetensors({"a": entry, "b": entry | {"data_offsets": [4, 12]}}, bytes(12))
        expected["overlap.safetensors"] = "Safetensors: overlapping tensor data_offsets"
        self.assertEqual(self.read(files), expected)

    def test_a_header_of_very_many_tensors(self):
        """As many as the reader takes at all, and then one more, which can also be a key of the metadata."""
        many = 262144
        entries = {f"layers.{i}.weight": {"dtype": "F32", "shape": [1], "data_offsets": [4 * i, 4 * i + 4]} for i in range(many + 1)}
        self.write("one.safetensors", safetensors(entries, bytes(4 * (many + 1))))
        del entries[f"layers.{many}.weight"]
        self.write("many.safetensors", safetensors(entries, bytes(4 * many)))
        self.write("key.safetensors", safetensors(entries | {"__metadata__": {"a": "b"}}, bytes(4 * many)))
        self.assertEqual(self.time_header("many.safetensors", ["one.safetensors", "key.safetensors"]), [
            "262144 tensors in time", *["Safetensors: the header has more than 262144 tensors and metadata keys"] * 2])


class GgufRules(_ModelFileTestCase):

    def test_the_size_of_every_type_is_checked_against_the_shape(self):
        files, expected = {}, {}
        for kind, (values, size) in GGML_BLOCKS.items():
            tensors = [("t", [values, 3], kind, bytes(3 * size)), ("next", [1], GGML_F32, bytes(4))]
            files[f"{kind}-right.gguf"] = gguf([], tensors)
            expected[f"{kind}-right.gguf"] = f"read t {3 * size} next 4"
            end = 3 * size + pad(3 * size) - 32
            infos = info("t", [values, 3], kind, 0) + info("next", [1], GGML_F32, end)
            files[f"{kind}-short.gguf"] = header([], 2, infos) + bytes(end + 32)
            expected[f"{kind}-short.gguf"] = "GGUF: overlapping tensor data offsets"
        for kind in (4, 31, 44):
            files[f"{kind}.gguf"] = gguf([], [("t", [256], kind, bytes(1024))])
            expected[f"{kind}.gguf"] = f"GGUF: tensor 't' has type {kind}, which the format doesn't have"
        self.assertEqual(self.read(files), expected)

    def test_what_the_format_forbids_is_refused(self):
        def key(name: bytes, kind: int, value: bytes) -> bytes:
            return struct.pack("<Q", len(name)) + name + struct.pack("<I", kind) + value

        def named(name: bytes) -> bytes:
            return struct.pack("<Q", len(name)) + name + info("", [1], GGML_F32, 0)[8:]

        broken, bools = struct.pack("<Q", 2) + b"\xc3\x28", 7
        tensor = ("t", [1], GGML_F32, bytes(4))
        cases = {
            "magic": (b"\0" + gguf([], [tensor])[1:], "the file doesn't start with GGUF"),
            "duplicate": (gguf([], [tensor, tensor]), "duplicate tensor name 't'"),
            "unaligned": (header([], 1, info("t", [1], GGML_F32, 4)) + bytes(32),
                          "tensor offset is not aligned to general.alignment"),
            "bool": (gguf([key(b"b", bools, b"\2")], []), "metadata key 'b' has a bool of 2, which is neither 0 nor 1"),
            "bools": (gguf([key(b"b", ARRAY, struct.pack("<IQ", bools, 3) + b"\1\0\xff")], []),
                      "metadata key 'b' has a bool of 255, which is neither 0 nor 1"),
            "text": (gguf([key(b"a", STRING, broken)], []), "metadata key 'a' has a text that isn't UTF-8"),
            "texts": (gguf([key(b"a", ARRAY, struct.pack("<IQ", STRING, 2) + text("b") + broken)], []),
                      "metadata key 'a' has a text that isn't UTF-8"),
            "nested": (gguf([key(b"a", ARRAY, struct.pack("<IQIQ", ARRAY, 1, STRING, 1) + broken)], []),
                       "metadata key 'a' has a text that isn't UTF-8"),
            "key": (gguf([key("ü".encode(), U32, bytes(4))], []), "a metadata key isn't ASCII"),
            "empty": (gguf([key(b"", U32, bytes(4))], []), "a metadata key is empty"),
            "long": (gguf([key(b"k" * 65536, U32, bytes(4))], []), "a metadata key has 65536 bytes, and the format has at most 65535"),
            "alignment": (gguf([key(b"general.alignment", U32, struct.pack("<I", 4))], []),
                          "general.alignment must be a power of two in 8..65536"),
            "not-power": (gguf([key(b"general.alignment", U32, struct.pack("<I", 30))], []),
                          "general.alignment must be a power of two in 8..65536"),
            "name": (header([], 1, named(b"\xc3\x28")) + bytes(32), "a tensor name isn't UTF-8"),
            "names": (header([], 1, named(b"n" * 65)) + bytes(32), f"tensor name '{'n' * 65}' is longer than 64 bytes"),
            "dimensions": (gguf([], [("t", [1] * 5, GGML_F32, bytes(4))]), "tensor 't' has 5 dimensions, and the format has at most 4"),
        }
        files = {f"{name}.gguf": content for name, (content, _) in cases.items()}
        self.assertEqual(self.read(files), {f"{name}.gguf": f"GGUF: {reason}" for name, (_, reason) in cases.items()})

    def test_the_last_tensor_needs_no_padding(self):
        content = gguf([], [("a", [3], GGML_F32, bytes(12)), ("b", [3], GGML_F32, bytes(12))])
        files = {"padded.gguf": content, "bare.gguf": content[:-20], "partly.gguf": content[:-1], "cut.gguf": content[:-21]}
        self.assertEqual(self.read(files), {
            "padded.gguf": "read a 12 b 12", "bare.gguf": "read a 12 b 12",
            "partly.gguf": "GGUF: the file ends inside the padding of tensor 'b'",
            "cut.gguf": "GGUF: tensor byte range exceeds file length"})

    def test_a_header_of_very_many_tensors_and_keys(self):
        """As many as the reader takes at all."""
        many = 131072
        infos = b"".join(info(f"layers.{i}.weight", [1], GGML_F32, ALIGNMENT * i) for i in range(many))
        keys = [text(f"note.{i}") + struct.pack("<I", STRING) + text(f"value {i}") for i in range(many)]
        self.write("many.gguf", header(keys, many, infos) + bytes(ALIGNMENT * many))
        self.assertEqual(self.time_header("many.gguf", []), [f"{many} tensors in time"])

    def test_the_numbers_of_an_array_cannot_be_changed(self):
        source = """
import Library.ML.GGUF;

void change(GGUFNumbers numbers) {
	numbers.length = 100;
}

void main() {}
"""
        self.assertIn("Main.btrc:5", self.diagnostics(["Library.Core", "Library.ML"], source))


if __name__ == "__main__":
    unittest.main()
