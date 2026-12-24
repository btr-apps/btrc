"""Which model files Library.ML reads and which it refuses: each type's size, what the formats forbid, and the cost of a header.

Safetensors: https://github.com/huggingface/safetensors, README and `Dtype::bitsize`. GGUF: ggml's docs/gguf.md, with the block
sizes that `type_traits` in ggml.c has.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_model_files
"""

from __future__ import annotations

import unittest

from test_ml_formats import GGML_F32, _FormatTestCase, gguf, header, info, pad, safetensors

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
import Library.ML.{Gguf, Safetensors};
import Library.System.File;

string sizes(string path) {
	StringBuilder out = StringBuilder();
	if (path.endsWith(".gguf")) {
		GgufFile file = GgufCodec.decode(File.readBytes(path));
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
        self.assertEqual(self.read(files), expected)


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


if __name__ == "__main__":
    unittest.main()
