"""Builds a release program and prints how long pictures and data take in it: PNG and JPEG written and read, AES-256-GCM and SHA-256.

From the repository root, with nothing else running; the options are those of benchmark_runtime.py:
    nix develop -c env PYTHONPATH=tests python3 tests/benchmark_bytes.py --items 1024 --rounds 20 --against ../other-worktree

An item is 1 KiB: a row of 256 RGBA pixels, or as much of the data. So 1,000 nanoseconds for an item are about 1 GB a second.
The picture has soft colors with a little noise, as photos do.
"""

import benchmark_runtime

benchmark_runtime.PROGRAM = """import Library.Core.Memory.Runtime;
import Library.Crypto.AESGCM;
import Library.Crypto.SHA256;
import Library.Image.Image;
import Library.Image.JPEGCodec;
import Library.Image.PNGCodec;

const i64 WIDTH = 256;

Image picture(i64 rows) {
	Image image = Image.allocate(WIDTH, rows);
	MemoryRange<u8> bytes = image.bytes;
	u32 noise = 1;
	for (i64 y = 0; y < rows; y += 1) {
		for (i64 x = 0; x < WIDTH; x += 1) {
			noise = noise * 1664525 + 1013904223;
			i64 soft = (x + y) / 4 + i64(noise >> 30);
			i64 at = (y * WIDTH + x) * 4;
			bytes[at] = u8(soft & 255);
			bytes[at + 1] = u8((soft + x / 2) & 255);
			bytes[at + 2] = u8((255 - soft) & 255);
			bytes[at + 3] = 255;
		}
	}
	return image;
}

i64 run(string name, i64 items, i64 rounds) {
	Image image = picture(items);
	AESGCMKey key = AESGCMKey(MemoryRange.allocate<u8>(32));
	MemoryRange<u8> nonce = MemoryRange.allocate<u8>(12);
	MemoryRange<u8> none = MemoryRange.allocate<u8>(0);
	MemoryRange<u8> file = none;
	if (name == "PNG read") {
		file = PNGCodec.encode(image);
	} else if (name == "JPEG read") {
		file = JPEGCodec.encode(image);
	}
	i64 sum = 0;
	for (i64 round = 0; round < rounds; round += 1) {
		if (name == "PNG write") {
			sum += PNGCodec.encode(image).length;
		} else if (name == "PNG read") {
			sum += i64(PNGCodec.decode(file).bytes[round]);
		} else if (name == "JPEG write") {
			sum += JPEGCodec.encode(image).length;
		} else if (name == "JPEG read") {
			sum += i64(JPEGCodec.decode(file).bytes[round]);
		} else if (name == "AES-256-GCM") {
			nonce[0] = u8(round & 255);
			sum += i64(key.seal(nonce, image.bytes, none)[round]);
		} else if (name == "SHA-256") {
			sum += i64(SHA256.hash(image.bytes)[0]);
		}
	}
	return sum;
}

void main() {
	Vector<string> args = Runtime.args();
	Console.print(run(args[1], args[2].parseI64() || 1, args[3].parseI64() || 1));
}
"""
benchmark_runtime.CASES = ("PNG write", "PNG read", "JPEG write", "JPEG read", "AES-256-GCM", "SHA-256")
benchmark_runtime.PACKAGES = ("Library.Core", "Library.Crypto", "Library.Image")

if __name__ == "__main__":
    benchmark_runtime.main()
