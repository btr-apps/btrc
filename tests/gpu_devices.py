"""Runs a compiled `@gpu(compute)` function on this machine's GPU, off screen, and gives back its
buffers: Metal on a Mac, and CUDA and Vulkan where an NVIDIA driver is installed.

    run("metal", path, "Shaders_qKernels_qadd", [input_bytes, output_bytes], count)

Buffer n is the kernel's parameter n; in Vulkan, texture n has the binding 16 + n and sampler n has 32 + n. A `Value`, `Texture` or `SAMPLER` can stand where a buffer does. The last two
come back as no bytes; the sampler filters between texels and repeats the last one at an edge. `count` is the number of invocations, which is rounded up to
whole workgroups of 64. The answer is the contents of every buffer, or None without such a device.
"""

import ctypes as C
import glob
import os
import struct
import subprocess
import tempfile
from pathlib import Path
from typing import NamedTuple
from unittest import mock

import shared_tools  # noqa: F401
from gpu_expected import goes_without

# The GPU that runs the shaders of a target.
KINDS = {"metal": "metal", "ptx": "cuda", "spirv": "vulkan"}


class Texture(NamedTuple):
    """A texture with one level: `form` is 2 for rows and columns, 5 for layers of them and 3 for a block, `size` is
    its width, height and depth or number of layers, and each texel is four numbers of `kind`, "f16" or "u32"."""
    form: int
    size: tuple[int, int, int]
    kind: str
    texels: bytes


SAMPLER = Texture(0, (0, 0, 0), "", b"")


class Longer(bytes):
    """A buffer with more bytes than the kernel is told about, to see what an index past the end does to them."""
    told = 0

    @classmethod
    def by(cls, seen: bytes, more: bytes) -> "Longer":
        made = cls(seen + more)
        made.told = len(seen)
        return made


class Value(bytes):
    """The bytes of a parameter that is a value: a uniform buffer in Vulkan, and the value itself in CUDA."""


class StructValue(Value):
    """The same for a struct or an array, which Vulkan reads from a storage buffer."""



SWIFT = """
import Foundation
import Metal
let args = CommandLine.arguments, device = MTLCreateSystemDefaultDevice()!
var input = FileHandle.standardInput.readDataToEndOfFile()
let options = MTLCompileOptions()
if #available(macOS 15.0, *) { options.mathMode = args[4] == "fast" ? .fast : .safe }
let library = try! device.makeLibrary(source: String(contentsOfFile: args[1], encoding: .utf8), options: options)
let pipeline = try! device.makeComputePipelineState(function: library.makeFunction(name: args[2])!)
let command = device.makeCommandQueue()!.makeCommandBuffer()!, encoder = command.makeComputeCommandEncoder()!
encoder.setComputePipelineState(pipeline)
var buffers: [MTLBuffer] = [], lengths = [UInt64](repeating: 0, count: 16)
for (index, words) in args[5...].map({ $0.split(separator: ":").map({ Int($0)! }) }).enumerated() {
    let size = words[0]
    if words[1] == 1 {  // a sampler
        let how = MTLSamplerDescriptor(); how.minFilter = .linear; how.magFilter = .linear
        encoder.setSamplerState(device.makeSamplerState(descriptor: how)!, index: index); continue
    }
    if words[1] != 0 {
        let how = MTLTextureDescriptor(), wide = words[5] * 4 * words[2], layers = words[1] == 5 ? words[4] : 1
        how.textureType = words[1] == 5 ? .type2DArray : words[1] == 3 ? .type3D : .type2D
        how.pixelFormat = words[5] == 2 ? .rgba16Float : .rgba32Uint
        (how.width, how.height, how.depth, how.arrayLength) = (words[2], words[3], words[1] == 3 ? words[4] : 1, layers)
        let texture = device.makeTexture(descriptor: how)!
        for layer in 0..<layers {
            input.withUnsafeBytes { texture.replace(region: MTLRegionMake3D(0, 0, 0, how.width, how.height, how.depth), mipmapLevel: 0,
                slice: layer, withBytes: $0.baseAddress! + layer * wide * how.height, bytesPerRow: wide, bytesPerImage: words[1] == 3 ? wide * how.height : 0) }
        }
        input = Data(input.dropFirst(size)); encoder.setTexture(texture, index: index); continue
    }
    let buffer = input.withUnsafeBytes { device.makeBuffer(bytes: $0.baseAddress!, length: size)! }
    input = Data(input.dropFirst(size)); encoder.setBuffer(buffer, offset: 0, index: index); buffers.append(buffer)
    lengths[index] = UInt64(words[2])
}
encoder.setBytes(&lengths, length: 128, index: 22)
encoder.dispatchThreadgroups(MTLSize(width: (Int(args[3])! + 63) / 64, height: 1, depth: 1),
                             threadsPerThreadgroup: MTLSize(width: 64, height: 1, depth: 1))
encoder.endEncoding(); command.commit(); command.waitUntilCompleted()
if let error = command.error { fatalError("\\(error)") }
for buffer in buffers { FileHandle.standardOutput.write(Data(bytes: buffer.contents(), count: buffer.length)) }
"""

def run(target: str, path: str, kernel: str, buffers: list[bytes | Texture], count: int, fast: bool = False) -> list[bytes] | None:
    return {"metal": metal, "ptx": cuda, "spirv": vulkan}[target](path, kernel, buffers, count, fast)


def metal(path: str, kernel: str, buffers: list[bytes | Texture], count: int, fast: bool) -> list[bytes] | None:
    if not os.path.isfile("/usr/bin/swift") or os.environ.get("NIX_BUILD_TOP") and not os.environ.get("IN_NIX_SHELL"):
        return None
    with tempfile.TemporaryDirectory(prefix="btrc-metal-") as folder:
        program = Path(folder) / "run.swift"
        program.write_text(SWIFT)
        made = subprocess.run(["/usr/bin/swift", str(program), path, kernel, str(count), "fast" if fast else "safe",
                               *map(described, buffers)], input=b"".join(map(contents, buffers)), capture_output=True,
                              timeout=300, env={"PATH": "/usr/bin:/bin", "HOME": os.environ.get("HOME", "/")})
    assert made.returncode == 0, made.stderr.decode()[-3000:]
    return split(made.stdout, buffers)


def contents(each: bytes | Texture) -> bytes:
    return each.texels if isinstance(each, Texture) else each


def described(each: bytes | Texture) -> str:
    if not isinstance(each, Texture):
        return f"{len(each)}:0:{told(each)}"
    return ":".join(map(str, [len(each.texels), each.form or 1, *each.size, {"f16": 2, "u32": 4, "": 0}[each.kind]]))


def told(each: bytes) -> int:
    return each.told if isinstance(each, Longer) else len(each)


def split(data: bytes, like: list[bytes | Texture]) -> list[bytes]:
    out, at = [], 0
    for each in (b"" if isinstance(each, Texture) else each for each in like):
        out.append(data[at:at + len(each)])
        at += len(each)
    return out


def loaded(*names: str):
    for name in names:
        for path in glob.glob(name):
            try:
                return C.CDLL(path)
            except OSError:
                continue
    return None


def ok(result: int, what: str) -> None:
    assert result == 0, f"{what} gave {result}"


def cuda_device():
    """NVIDIA's driver and a context on its first GPU, or None."""
    api = loaded("/run/opengl-driver/lib/libcuda.so.1", "/usr/lib/x86_64-linux-gnu/libcuda.so.1")
    if api is None or api.cuInit(0):
        return None
    device, context = C.c_int(), C.c_void_p()
    ok(api.cuDeviceGet(C.byref(device), 0), "cuDeviceGet")
    ok(api.cuCtxCreate_v2(C.byref(context), 0, device), "cuCtxCreate")
    return api, context


def cuda_function(api, text: bytes, kernel: str) -> tuple[C.c_void_p, str]:
    """What the driver compiles PTX to, or what it says is wrong with it."""
    module, function, log = C.c_void_p(), C.c_void_p(), C.create_string_buffer(8192)
    options, values = (C.c_int * 2)(5, 6), (C.c_void_p * 2)(C.addressof(log), len(log))  # where the errors go, and the size
    status = api.cuModuleLoadDataEx(C.byref(module), C.c_char_p(text + b"\0"), 2, options, values)
    if status:
        return function, f"cuModuleLoadDataEx gave {status}: {log.value.decode(errors='replace')}"
    # With lazy loading, the driver may only compile a kernel when asked for its address.
    status = api.cuModuleGetFunction(C.byref(function), module, kernel.encode())
    return function, f"cuModuleGetFunction({kernel}) gave {status}" if status else ""


def ptx_errors(text: str, kernel: str) -> str:
    """What NVIDIA's driver says is wrong with PTX: nothing without a driver."""
    if (made := cuda_device()) is None:
        goes_without("cuda", "found no NVIDIA driver with CUDA")
        return ""
    try:
        return cuda_function(made[0], text.encode(), kernel)[1]
    finally:
        made[0].cuCtxDestroy_v2(made[1])


def cuda(path: str, kernel: str, buffers: list[bytes | Texture], count: int, fast: bool) -> list[bytes] | None:
    if (made := cuda_device()) is None:
        return None
    api, context = made
    try:
        function, errors = cuda_function(api, Path(path).read_bytes(), kernel)
        if errors:
            raise RuntimeError(errors)
        places = [C.c_uint64() for _ in buffers]
        for place, each in zip(places, buffers):
            if not isinstance(each, Texture):
                ok(api.cuMemAlloc_v2(C.byref(place), C.c_size_t(len(each))), "cuMemAlloc")
                ok(api.cuMemcpyHtoD_v2(place, each, C.c_size_t(len(each))), "cuMemcpyHtoD")
        values = [C.create_string_buffer(bytes(each), len(each) + 16) if isinstance(each, Value)
                  else cuda_objects(api, each, n, buffers) if isinstance(each, Texture)
                  else (C.c_uint64 * 2)(place.value, told(each))  # a buffer is its address and its bytes
                  for n, (place, each) in enumerate(zip(places, buffers))]
        given = (C.c_void_p * len(buffers))(*(C.cast(each, C.c_void_p) for each in values))
        ok(api.cuLaunchKernel(function, (count + 63) // 64, 1, 1, 64, 1, 1, 0, None, given, None), "cuLaunchKernel")
        ok(api.cuCtxSynchronize(), "cuCtxSynchronize")
        out = [C.create_string_buffer(0 if isinstance(each, Texture) else len(each)) for each in buffers]
        for place, each in zip(places, out):
            if len(each):
                ok(api.cuMemcpyDtoH_v2(each, place, C.c_size_t(len(each))), "cuMemcpyDtoH")
        return [each.raw for each in out]
    finally:
        api.cuCtxDestroy_v2(context)


def cuda_objects(api, texture: Texture, slot: int, buffers: list[bytes | Texture]) -> C.Array:
    """What a kernel gets for a texture: 16 texture objects, of which the one with the texture's own number gives its
    texels as they are, and the one with a sampler's number filters. Behind them come the bits of an alpha that the format
    lacks, and none do here. A sampler itself is nothing."""
    objects = (C.c_uint64 * 17)()
    if texture is SAMPLER:
        return objects
    layered, (width, height, depth) = texture.form == 5, texture.size
    kind, size = {"f16": (0x10, 2), "u32": (0x03, 4)}[texture.kind]
    array, level = C.c_void_p(), C.c_void_p()
    whole = struct.pack("@3Q3I4x", width, height, 0 if texture.form == 2 else depth, kind, 4, int(layered))
    ok(api.cuMipmappedArrayCreate(C.byref(array), whole, 1), "cuMipmappedArrayCreate")
    ok(api.cuMipmappedArrayGetLevel(C.byref(level), array, 0), "cuMipmappedArrayGetLevel")
    texels, row = C.create_string_buffer(texture.texels, len(texture.texels)), 4 * size * width
    copy = struct.pack("@4QI4x6Q", 0, 0, 0, 0, 1, C.addressof(texels), 0, 0, 0, row, height)
    copy += struct.pack("@4QI4x6Q", 0, 0, 0, 0, 3, 0, 0, level.value, 0, 0, 0) + struct.pack("@3Q", row, height, depth)
    ok(api.cuMemcpy3D_v2(copy), "cuMemcpy3D")
    for n, each in enumerate(buffers):
        if n == slot or each is SAMPLER:  # both repeat the last texel at an edge and take coordinates from 0 to 1
            look = struct.pack("@6I", 1, 1, 1, int(n != slot), 2 | (texture.kind == "u32"), 0) + bytes(80)
            one = C.c_uint64()
            ok(api.cuTexObjectCreate(C.byref(one), struct.pack("@I4xQ128x", 1, array.value), look, None), "cuTexObjectCreate")
            objects[n] = one.value
    return objects


def vulkan(path: str, kernel: str, buffers: list[bytes | Texture], count: int, fast: bool) -> list[bytes] | None:
    api = loaded(*("/nix/store/*-vulkan-loader-1.4.*/lib/libvulkan.so.1", "/usr/lib/x86_64-linux-gnu/libvulkan.so.1"))
    driver = glob.glob("/run/opengl-driver/share/vulkan/icd.d/nvidia_icd*.json")
    if api is None or not driver:
        return None
    kept = []

    def data(form: str, *values):
        """A structure in memory, with C's own alignment, that lives until the end of the run."""
        kept.append(C.create_string_buffer(struct.pack("@" + form + "0P", *values)))
        return C.addressof(kept[-1])

    def made(name: str, owner, *arguments) -> int:
        handle = C.c_uint64()
        ok(getattr(api, name)(owner, *map(C.c_void_p, arguments), C.byref(handle)), name)
        return handle.value

    app = data("iPPIPII", 0, 0, 0, 0, 0, 0, 1 << 22 | 2 << 12)
    instance = C.c_uint64()
    # Only while the loader reads it: with NVIDIA's driver alone, Wine's Direct3D 12 can't start, whose programs get it too.
    with mock.patch.dict(os.environ, {"VK_DRIVER_FILES": driver[0]}):
        if api.vkCreateInstance(C.c_void_p(data("iPIPIPIP", 1, 0, 0, app, 0, 0, 0, 0)), None, C.byref(instance)):
            return None
    instance = C.c_void_p(instance.value)
    number, first = C.c_uint32(1), C.c_uint64()
    api.vkEnumeratePhysicalDevices(instance, C.byref(number), C.byref(first))
    physical = C.c_void_p(first.value)
    # Every feature that the device has: a kernel may use small types.
    v12 = data("iP50I", 51, 0, *[0] * 50)
    v11 = data("iP14I", 49, v12, *[0] * 14)
    features = data("iP60I", 1000059000, v11, *[0] * 60)
    api.vkGetPhysicalDeviceFeatures2(physical, C.c_void_p(features))
    queue_info = data("iPIIIP", 2, 0, 0, 0, 1, data("f", 1.0))
    device = C.c_void_p(made("vkCreateDevice", physical, data("iPIIPIPIPP", 3, features, 0, 1, queue_info, 0, 0, 0, 0, 0), 0))
    memory = C.create_string_buffer(1024)
    api.vkGetPhysicalDeviceMemoryProperties(physical, memory)
    kinds = [struct.unpack_from("<II", memory.raw, 4 + 8 * i)[0] for i in range(struct.unpack_from("<I", memory.raw)[0])]
    places, images, written = [], [], []

    def memory_for(what: str, handle: int, wanted: int) -> tuple[int, int]:
        needs = C.create_string_buffer(24)
        getattr(api, f"vkGet{what}MemoryRequirements")(device, C.c_uint64(handle), needs)
        size, _, allowed = struct.unpack("@QQI4x", needs.raw)
        kind = next(i for i, flags in enumerate(kinds) if allowed >> i & 1 and flags & wanted == wanted)
        block = made("vkAllocateMemory", device, data("iPQI", 5, 0, size, kind), 0)
        ok(getattr(api, f"vkBind{what}Memory")(device, C.c_uint64(handle), C.c_uint64(block), C.c_uint64(0)), f"vkBind{what}Memory")
        return block, size

    for each in buffers:
        if each is SAMPLER:
            sampler = made("vkCreateSampler", device, data("iPIiiiiiifIfIiffiI", 31, 0, 0, 1, 1, 0, 2, 2, 2, 0.0, 0, 1.0, 0, 0, 0.0, 0.0, 0, 0), 0)
            written.append((0, data("QQi", sampler, 0, 0)))
            continue
        # A texture's texels go through a buffer.
        handle = made("vkCreateBuffer", device, data("iPIQIIIP", 12, 0, 0, len(contents(each)), 0x31, 0, 0, 0), 0)
        if isinstance(each, Texture):
            (width, height, deep), block = each.size, each.form == 3
            depth, layers = (deep, 1) if block else (1, deep)
            form = {"f16": 97, "u32": 107}[each.kind]
            image = made("vkCreateImage", device, data("iPIii3IIIiiIiIPi", 14, 0, 0, 2 if block else 1, form, width, height, depth,
                                                       1, layers, 1, 0, 6, 0, 0, 0, 0), 0)
            memory_for("Image", image, 1)
            view = made("vkCreateImageView", device, data("iPIQii4i5I", 15, 0, 0, image, {2: 1, 3: 2, 5: 5}[each.form], form,
                                                          0, 0, 0, 0, 1, 0, 1, 0, layers), 0)
            images.append((handle, image, layers, (width, height, depth)))
            written.append((2, data("QQi", 0, view, 1)))
        else:
            written.append((6 if type(each) is Value else 7, data("QQQ", handle, 0, told(each))))
        block, size = memory_for("Buffer", handle, 6)
        place = C.c_void_p()
        ok(api.vkMapMemory(device, C.c_uint64(block), C.c_uint64(0), C.c_uint64(size), 0, C.byref(place)), "vkMapMemory")
        C.memmove(place, contents(each), len(contents(each)))
        places.append((place, 0 if isinstance(each, Texture) else len(each)))
    code = Path(path).read_bytes()
    n = len(buffers)
    module = made("vkCreateShaderModule", device, data("iPIQP", 16, 0, 0, len(code), data(f"{len(code)}s", code)), 0)
    numbers = [i + {0: 32, 2: 16}.get(kind, 0) for i, (kind, _) in enumerate(written)]  # samplers, textures and buffers
    slots = data("".join(["IIIIP"] * n), *(value for i in range(n) for value in (numbers[i], written[i][0], 1, 0x20, 0)))
    layout = made("vkCreateDescriptorSetLayout", device, data("iPIIP", 32, 0, 0, n, slots), 0)
    pipeline_layout = made("vkCreatePipelineLayout", device,
                           data("iPIIPIP", 30, 0, 0, 1, data("Q", layout), 0, 0), 0)
    name = data(f"{len(kernel) + 1}s", kernel.encode())
    pipeline = C.c_uint64()
    info = data("iPI4xiPIIQPPQQi", 29, 0, 0, 18, 0, 0, 0x20, module, name, 0, pipeline_layout, 0, 0)
    ok(api.vkCreateComputePipelines(device, C.c_uint64(0), 1, C.c_void_p(info), None, C.byref(pipeline)),
       "vkCreateComputePipelines")
    pool = made("vkCreateDescriptorPool", device, data("iPIIIP", 33, 0, 0, 1, 4, data("8I", 7, n, 6, n, 2, n, 0, n)), 0)
    group = C.c_uint64()
    ok(api.vkAllocateDescriptorSets(device, C.c_void_p(data("iPQIP", 34, 0, pool, 1, data("Q", layout))),
                                    C.byref(group)), "vkAllocateDescriptorSets")
    for i, (kind, what) in enumerate(written):
        write = data("iPQIIIiPPP", 35, 0, group.value, numbers[i], 0, 1, kind, what if kind < 6 else 0, what if kind >= 6 else 0, 0)
        api.vkUpdateDescriptorSets(device, 1, C.c_void_p(write), 0, None)
    commands = made("vkCreateCommandPool", device, data("iPII", 39, 0, 0, 0), 0)
    command = C.c_void_p()
    ok(api.vkAllocateCommandBuffers(device, C.c_void_p(data("iPQiI", 40, 0, commands, 0, 1)), C.byref(command)),
       "vkAllocateCommandBuffers")
    ok(api.vkBeginCommandBuffer(command, C.c_void_p(data("iPIP", 42, 0, 1, 0))), "vkBeginCommandBuffer")
    for handle, image, layers, size in images:
        for step, (before, after, was) in enumerate(((0, 0x1000, 0), (0x1000, 0x20, 1))):  # copy, then read in a shader
            barrier = data("iPIIiiIIQ5I", 45, 0, before, after, was, 1, 0, 0, image, 1, 0, 1, 0, layers)
            api.vkCmdPipelineBarrier(command, 0x10000, 0x10000, 0, 0, None, 0, None, 1, C.c_void_p(barrier))
            if step == 0:
                api.vkCmdCopyBufferToImage(command, C.c_uint64(handle), C.c_uint64(image), 1, 1, C.c_void_p(
                    data("QII4I3i3I", 0, 0, 0, 1, 0, 0, layers, 0, 0, 0, *size)))
    api.vkCmdBindPipeline(command, 1, pipeline)
    api.vkCmdBindDescriptorSets(command, 1, C.c_uint64(pipeline_layout), 0, 1, C.byref(group), 0, None)
    api.vkCmdDispatch(command, (count + 63) // 64, 1, 1)
    ok(api.vkEndCommandBuffer(command), "vkEndCommandBuffer")
    queue = C.c_void_p()
    api.vkGetDeviceQueue(device, 0, 0, C.byref(queue))
    submit = data("iPIPPIPIP", 4, 0, 0, 0, 0, 1, data("P", command.value), 0, 0)
    ok(api.vkQueueSubmit(queue, 1, C.c_void_p(submit), C.c_uint64(0)), "vkQueueSubmit")
    ok(api.vkDeviceWaitIdle(device), "vkDeviceWaitIdle")
    found = iter(places)
    return [b"" if each is SAMPLER else C.string_at(*next(found)) for each in buffers]
