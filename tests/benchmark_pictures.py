"""Builds a release program and prints how long pictures take in it: PNG and JPEG written and read, and a picture made smaller.

From the repository root, with nothing else running:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B tests/benchmark_pictures.py --width 4000 --height 3000 --rounds 10

--device chrome-one-thread runs it in Chrome without threads, and --device chrome with them. --against builds the same program
with another tree's library too and runs the two in turn. --system measures this computer's own libraries with the same files:
ImageIO on a Mac, and elsewhere libjpeg-turbo and libpng, whose files --turbojpeg and --libpng can name. Every number is
milliseconds: how long a person waits in the first round, in the fastest and in the middle one, and the time on all processors
together, which other programs change less. A page can't ask for that one. In a browser the first round is slower, since the browser
compiles what runs often once more and better. The sizes are inputs, never constants here.

The picture is computed: soft shapes of five sizes with grain, about as many bytes in a file as a photo has.
"""

import argparse
import ctypes
import ctypes.util
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from manifests import manifest

ROOT = Path(__file__).resolve().parents[1]
PROGRAM = """import Library.Core.Memory.Runtime;
import Library.Core.Time.Clock;
import Library.Image.{Image, JPEGCodec, PNGCodec};
import Library.System.{File, ProcessMetrics};

/// A number from 0 to 255 for a corner of a grid, always the same one.
@inline @noThrow i32 corner(i64 x, i64 y, i64 kind) {
	u32 mixed = u32(x) * 374761393 + u32(y) * 668265263 + u32(kind) * 2147483647;
	mixed = (mixed ^ (mixed >> 13)) * 1274126177;
	return i32((mixed ^ (mixed >> 16)) & 255);
}

/// A row of soft shapes whose size is 2 to the power of `bits`, added to `sums`.
void addShapes(MemoryRange<i32> sums, i64 y, i64 bits, i64 kind, i32 share) {
	i64 side = 1 << bits;
	i64 gridY = y >> bits;
	i32 down = i32(y & (side - 1));
	i32 whole = i32(side);
	for (i64 from = 0; from < sums.length; from += side) {
		i64 gridX = from >> bits;
		i32 left = corner(gridX, gridY, kind) * (whole - down) + corner(gridX, gridY + 1, kind) * down;
		i32 right = corner(gridX + 1, gridY, kind) * (whole - down) + corner(gridX + 1, gridY + 1, kind) * down;
		for (i64 x = from; x < Math.min(from + side, sums.length); x += 1) {
			i32 across = i32(x - from);
			sums[x] += ((left >> i32(bits)) * (whole - across) + (right >> i32(bits)) * across) / whole * share;
		}
	}
}

Image photo(i64 width, i64 height) {
	Image image = Image.allocate(width, height);
	MemoryRange<u8> bytes = image.bytes;
	Vector<MemoryRange<i32>> sums = [];
	for (i64 channel = 0; channel < 3; channel += 1) { sums.push(MemoryRange.allocate<i32>(width)); }
	for (i64 y = 0; y < height; y += 1) {
		for (i64 channel = 0; channel < 3; channel += 1) {
			sums[channel].fill(0);
			addShapes(sums[channel], y, 9, channel, 26);
			addShapes(sums[channel], y, 7, 3, 16);
			addShapes(sums[channel], y, 5, 4, 12);
			addShapes(sums[channel], y, 3, 5, 7);
			addShapes(sums[channel], y, 1, 6, 3);
		}
		for (i64 x = 0; x < width; x += 1) {
			i32 grain = (corner(x, y, 7) >> 5) - 4;
			for (i64 channel = 0; channel < 3; channel += 1) {
				bytes[(y * width + x) * 4 + channel] = u8(Math.clamp((sums[channel][x] >> 6) + grain, 0, 255));
			}
			bytes[(y * width + x) * 4 + 3] = 255;
		}
	}
	return image;
}

/// Prints how many milliseconds each round of a case took, then how many on all processors together, and a number that depends on its work.
/// If the program's second argument names a case, only that one runs, for a profiler.
void measure(string name, i64 rounds, Function<i64()> work) {
	Vector<string> args = Runtime.args();
	if (args.length > 2 && args[2] != name) { return; }
	i64 sum = 0;
	string line = "";
	string busy = "";
	for (i64 round = 0; round < rounds; round += 1) {
		i64 used = ProcessMetrics.sample().cpuNanos;
		i64 began = Clock.monotonicNanos();
		sum += work();
		line += f" {f64(Clock.monotonicNanos() - began) / 1e6}";
		busy += f" {f64(ProcessMetrics.sample().cpuNanos - used) / 1e6}";
	}
	Console.print(f"{name}:{line} |{busy} = {sum}");
}

void main() {
	Image image = photo(@WIDTH@, @HEIGHT@);
	i64 rounds = @ROUNDS@;
	const MemoryRange<u8> png = PNGCodec.encode(image);
	const MemoryRange<u8> jpeg = JPEGCodec.encode(image);
	Vector<string> args = Runtime.args();
	if (args.length > 1) {
		File.writeBytes(f"{args[1]}/picture.png", png);
		File.writeBytes(f"{args[1]}/picture.jpg", jpeg);
		File.writeBytes(f"{args[1]}/picture.rgba", image.bytes);
	}
	Console.print(f"bytes: {png.length} {jpeg.length}");
	measure("PNG write", rounds, () => PNGCodec.encode(image).length);
	measure("PNG read", rounds, () => i64(PNGCodec.decode(png).bytes[17]));
	measure("JPEG write", rounds, () => JPEGCodec.encode(image).length);
	measure("JPEG read", rounds, () => i64(JPEGCodec.decode(jpeg).bytes[17]));
	measure("JPEG read small", rounds, () => i64(JPEGCodec.decodeScaled(jpeg, @SMALL_WIDTH@, @SMALL_HEIGHT@).bytes[17]));
	measure("make smaller", rounds, () => i64(image.resized(@SMALL_WIDTH@, @SMALL_HEIGHT@).bytes[17]));
}
"""
PACKAGES = ("Library.Core", "Library.Image", "Library.System")
BUILD = """import json, sys
from btrc.build import build
made = build(sys.argv[1], sys.argv[2], jobs=int(sys.argv[3]), profile="release", target=sys.argv[4], processor=sys.argv[5])
print(json.dumps([str(made.executable), [str(each) for each in made.diagnostics] or [made.why] * (made.executable is None)]))
"""


def built(tree: Path, folder: Path, options: argparse.Namespace) -> Path:
    """The program, built by a tree's own compiler with its own library, for this computer or a device."""
    package = folder / "Benchmark"
    package.mkdir(parents=True)
    (package / "btrc.toml").write_text(manifest("Benchmark", folders={each: tree / "stdlib" / each.removeprefix("Library.") for each in PACKAGES}))
    text = PROGRAM
    small = options.small_width, round(options.height * options.small_width / options.width)
    for name, value in (("SMALL_WIDTH", small[0]), ("SMALL_HEIGHT", small[1]), ("WIDTH", options.width), ("HEIGHT", options.height), ("ROUNDS", options.rounds)):
        text = text.replace(f"@{name}@", str(value))
    (package / "Main.btrc").write_text(text)
    variables, target, processor = {**os.environ, "PYTHONPATH": "engine/python"}, "", ""
    if options.device:
        from tests import devices
        device = devices.device(options.device)
        if why := device.missing():
            sys.exit(why)
        (command, headers), target, processor = device.compiler(), device.target, device.processor
        variables |= {"BTRC_CC": devices.script(folder / "cc", command), "SDKROOT": str(headers),
                      "ZIG_GLOBAL_CACHE_DIR": str(devices.HOME / "zig"), "ZIG_LOCAL_CACHE_DIR": str(devices.HOME / "zig")}
    ran = subprocess.run([sys.executable, "-B", "-c", BUILD, package, options.store or folder / "store", str(options.jobs), target, processor],
                         capture_output=True, text=True, cwd=tree, env=variables)
    program, wrong = json.loads(ran.stdout) if ran.returncode == 0 else (None, [ran.stderr])
    if any(wrong):
        sys.exit("\n".join(wrong))
    return Path(program)


def run(program: Path, options: argparse.Namespace, files: Path | None) -> str:
    if not options.device:
        return subprocess.run([program, *([files] if files else [])], check=True, capture_output=True, text=True).stdout
    from tests import devices
    with tempfile.TemporaryDirectory(prefix="btrc-pictures-") as folder:
        output = Path(folder, "output")
        with output.open("wb", buffering=0) as file:
            status = devices.device(options.device).run(program, [], 3600, Path(folder), devices.Streams(subprocess.DEVNULL, file, subprocess.STDOUT), {})
        text = output.read_text()
    if status:
        sys.exit(f"the program ended with {status}:\n{text}")
    return text


Times = tuple[list[float], list[float]]
"""How many milliseconds each round took, and how many on all processors together, which other programs change less."""


def times(output: str) -> dict[str, Times]:
    lines = (line.split(":", 1) for line in output.splitlines())
    return {name: tuple([float(each) for each in part.split()] for part in rest.split("=")[0].split("|")) for name, rest in lines}


def timed(rounds: int, work) -> Times:
    found = [], []
    for _ in range(rounds):
        began, used = time.perf_counter(), time.process_time()
        work()
        found[0].append((time.perf_counter() - began) * 1e3)
        found[1].append((time.process_time() - used) * 1e3)
    return found


def image_io(folder: Path, options: argparse.Namespace) -> dict[str, Times]:
    """What macOS takes for the same files. Core Graphics decodes only when somebody draws, so each picture is drawn into memory."""
    cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
    io = ctypes.CDLL("/System/Library/Frameworks/ImageIO.framework/ImageIO")
    cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    pointer, size, number, real = ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint32, ctypes.c_double

    class Rect(ctypes.Structure):
        _fields_ = [(name, real) for name in ("x", "y", "width", "height")]

    def function(library, name, result, *arguments):
        found = getattr(library, name)
        found.restype, found.argtypes = result, arguments
        return found

    release = function(cf, "CFRelease", None, pointer)
    data_of = function(cf, "CFDataCreate", pointer, pointer, ctypes.c_char_p, size)
    new_data = function(cf, "CFDataCreateMutable", pointer, pointer, size)
    text_of = function(cf, "CFStringCreateWithCString", pointer, pointer, ctypes.c_char_p, number)
    source_of = function(io, "CGImageSourceCreateWithData", pointer, pointer, pointer)
    image_at = function(io, "CGImageSourceCreateImageAtIndex", pointer, pointer, size, pointer)
    target_of = function(io, "CGImageDestinationCreateWithData", pointer, pointer, pointer, size, pointer)
    add = function(io, "CGImageDestinationAddImage", None, pointer, pointer, pointer)
    finish = function(io, "CGImageDestinationFinalize", ctypes.c_bool, pointer)
    colors = function(cg, "CGColorSpaceCreateDeviceRGB", pointer)()
    context_of = function(cg, "CGBitmapContextCreate", pointer, pointer, size, size, size, size, pointer, number)
    draw = function(cg, "CGContextDrawImage", None, pointer, Rect, pointer)
    quality = function(cg, "CGContextSetInterpolationQuality", None, pointer, number)
    picture_of = function(cg, "CGBitmapContextCreateImage", pointer, pointer)
    memory = ctypes.create_string_buffer(options.width * options.height * 4)

    def drawn(image, width, height):
        context = context_of(memory, width, height, 8, width * 4, colors, 5)  # red first, and the fourth byte isn't used
        quality(context, 3)
        draw(context, Rect(0, 0, width, height), image)
        return context

    def read(file):
        data = data_of(None, file, len(file))
        source = source_of(data, None)
        image = image_at(source, 0, None)
        for each in (drawn(image, options.width, options.height), image, source, data):
            release(each)

    def write(image, kind):
        out, name = new_data(None, 0), text_of(None, kind, 0x08000100)
        target = target_of(out, name, 1, None)
        add(target, image, None)
        if not finish(target):
            sys.exit("ImageIO can't write the picture")
        for each in (target, name, out):
            release(each)

    png, jpeg = (folder / "picture.png").read_bytes(), (folder / "picture.jpg").read_bytes()
    ctypes.memmove(memory, (folder / "picture.rgba").read_bytes(), len(memory) - 1)
    context = context_of(memory, options.width, options.height, 8, options.width * 4, colors, 5)
    image = picture_of(context)
    small = options.small_width, round(options.height * options.small_width / options.width)
    keep, memory = memory, ctypes.create_string_buffer(options.width * options.height * 4)
    found = {
        "PNG write": timed(options.rounds, lambda: write(image, b"public.png")),
        "PNG read": timed(options.rounds, lambda: read(png)),
        "JPEG write": timed(options.rounds, lambda: write(image, b"public.jpeg")),
        "JPEG read": timed(options.rounds, lambda: read(jpeg)),
        "make smaller": timed(options.rounds, lambda: release(drawn(image, *small))),
    }
    del keep
    return found


def turbo_and_png(folder: Path, options: argparse.Namespace) -> dict[str, Times]:
    """What libjpeg-turbo and libpng take for the same files, each on one thread."""
    png, jpeg = (folder / "picture.png").read_bytes(), (folder / "picture.jpg").read_bytes()
    pixels = (folder / "picture.rgba").read_bytes()
    room, found = ctypes.create_string_buffer(len(pixels) * 2), {}
    width, height = options.width, options.height
    if path := options.turbojpeg or ctypes.util.find_library("turbojpeg"):
        turbo = ctypes.CDLL(str(path))
        turbo.tjInitDecompress.restype = turbo.tjInitCompress.restype = ctypes.c_void_p
        reader, writer = ctypes.c_void_p(turbo.tjInitDecompress()), ctypes.c_void_p(turbo.tjInitCompress())
        rgba, accurate, keeps_room = 7, 4096, 1024

        def read(side):
            if turbo.tjDecompress2(reader, jpeg, ctypes.c_ulong(len(jpeg)), room, side, 0, 0, rgba, accurate):
                sys.exit("libjpeg-turbo can't read the picture")

        def write():
            target, length = ctypes.cast(room, ctypes.c_void_p), ctypes.c_ulong(len(room))
            if turbo.tjCompress2(writer, pixels, width, 0, height, rgba, ctypes.byref(target), ctypes.byref(length), 0, 85, accurate | keeps_room):
                sys.exit("libjpeg-turbo can't write the picture")

        eighths = next(each for each in (1, 2, 4, 8) if (width * each + 7) // 8 >= options.small_width)
        found |= {"JPEG write": timed(options.rounds, write), "JPEG read": timed(options.rounds, lambda: read(width)),
                  "JPEG read small": timed(options.rounds, lambda: read((width * eighths + 7) // 8))}
    if path := options.libpng or ctypes.util.find_library("png16") or ctypes.util.find_library("png"):
        library = ctypes.CDLL(str(path))

        class Picture(ctypes.Structure):
            _fields_ = [("opaque", ctypes.c_void_p), *((name, ctypes.c_uint32) for name in ("version", "width", "height", "format", "flags", "colormap", "problem")),
                        ("message", ctypes.c_char * 64)]

        def read_png():
            image = Picture(version=1)
            if not library.png_image_begin_read_from_memory(ctypes.byref(image), png, ctypes.c_size_t(len(png))):
                sys.exit(image.message.decode())
            image.format = 3
            library.png_image_finish_read(ctypes.byref(image), None, room, 0, None)

        def write_png():
            image, length = Picture(version=1, width=width, height=height, format=3), ctypes.c_size_t(len(room))
            if not library.png_image_write_to_memory(ctypes.byref(image), room, ctypes.byref(length), 0, pixels, 0, None):
                sys.exit(image.message.decode())

        found |= {"PNG write": timed(options.rounds, write_png), "PNG read": timed(options.rounds, read_png)}
    return found


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--width", type=int, required=True)
    parser.add_argument("--height", type=int, required=True)
    parser.add_argument("--small-width", type=int, help="the width of the smaller picture, a tenth unless given")
    parser.add_argument("--rounds", type=int, required=True, help="times each case runs, of which the fastest and the middle one count")
    parser.add_argument("--jobs", type=int, default=2, help="compilers at once while building")
    parser.add_argument("--device", help="a device of tests.devices, or this computer")
    parser.add_argument("--store", type=Path, help="where builds are kept, so that the next run builds only what has changed")
    parser.add_argument("--against", type=Path, help="another tree to build the same program with")
    parser.add_argument("--system", action="store_true", help="measure this computer's own libraries too")
    parser.add_argument("--turbojpeg", type=Path)
    parser.add_argument("--libpng", type=Path)
    options = parser.parse_args()
    options.small_width = options.small_width or options.width // 10
    options.store = options.store and options.store.resolve()
    trees = [each.resolve() for each in (options.against, ROOT) if each]
    with tempfile.TemporaryDirectory(prefix="btrc-bench-") as directory:
        folder = Path(directory)
        programs = [built(tree, folder / str(n), options) for n, tree in enumerate(trees)]
        columns = {}
        for tree, program in zip(trees, programs):
            columns[tree.name] = times(run(program, options, folder if options.system and not options.device else None))
        if options.system and not options.device:
            columns["the system's"] = (image_io if sys.platform == "darwin" else turbo_and_png)(folder, options)
    (sizes,) = next(iter(columns.values())).pop("bytes")
    for each in columns.values():
        each.pop("bytes", None)
    print(f"{options.width}x{options.height}, PNG {sizes[0] / 1e6:.1f} MB, JPEG {sizes[1] / 1e6:.1f} MB, {options.rounds} rounds, load {os.getloadavg()[0]:.0f}")
    print(f"{'ms: first, fastest, middle, processors':<40}" + "".join(f"{name[-34:]:>36}" for name in columns))
    for case in next(iter(columns.values())):
        cells = [(each[case][0][0], *(sorted(each[case][0])[n] for n in (0, options.rounds // 2)), min(each[case][1])) if case in each else () for each in columns.values()]
        print(f"{case:<40}" + "".join(f"{'  '.join(f'{number:7.1f}' for number in each):>36}" for each in cells))


if __name__ == "__main__":
    main()
