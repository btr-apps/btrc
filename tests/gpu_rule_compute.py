"""The compute scenes of test_stdlib_gpu_rules.py: atomic numbers, memory that a workgroup shares, and dispatches that need
what the one before wrote. The functions are btrc's own, so every device gets them in the form that btrc compiles."""

from __future__ import annotations

COMPUTE_IMPORTS = """import Library.Core.GPU.GPUArguments;
import Library.GPU.ShaderCalls;
"""

COMPUTE_SRC = """
/// Each thread takes the next free place, writes its number there, and joins in the sum and the highest number.
@gpu(compute, workgroup = [16, 1, 1])
public void takePlaces(ReadWriteBuffer<GPUAtomic<u32>> totals, WriteBuffer<u32> places) {
	u32 me = GPU.globalId().x;
	places[totals[0].add(1)] = me;
	totals[1].add(me);
	totals[2].max(me);
}

/// Turns each block of 16 numbers around in the memory that its threads share.
@gpu(compute, workgroup = [4, 4, 1])
public void turnBlocks(ReadBuffer<u32> input, WriteBuffer<u32> output) {
	@shared u32[16] block;
	u32 me = GPU.localId().x + GPU.localId().y * 4;
	u32 first = GPU.workgroupId().x * 16;
	block[me] = input[first + me];
	GPU.waitForWorkgroup();
	output[first + me] = block[15 - me];
}

/// Each number becomes three times the next one, plus 1.
@gpu(compute)
public void step(ReadBuffer<u32> from, WriteBuffer<u32> to, u32 count) {
	u32 me = GPU.globalId().x;
	if (me < count) {
		to[me] = from[(me + 1) % count] * 3 + 1;
	}
}

const i64 PLACES = 4096;

u32 word(MemoryRange<u8> bytes, i64 at) {
	return Bytes.readU32LE(bytes, at * 4);
}

MemoryRange<u8> squares() {
	MemoryRange<u8> made = MemoryRange.allocate<u8>(PLACES * 4);
	for (i64 n = 0; n < PLACES; n += 1) {
		Bytes.writeU32LE(made, n * 4, u32(n * n % 1009));
	}
	return made;
}

void atomicNumbers(GPUDevice dev, ShaderCalls shaders, GPUBuffer totals, GPUBuffer places) {
	totals.writeBytes(0, MemoryRange.allocate<u8>(16));
	places.writeBytes(0, MemoryRange.allocate<u8>(PLACES * 4));
	GPUCommandEncoder enc = dev.createCommandEncoder();
	enc.beginComputePass();
	shaders.dispatch(enc, GPU.call(takePlaces, totals.argument(), places.argument()), i32(PLACES));
	enc.endComputePass();
	dev.queue.submit(enc.finish());
	MemoryRange<u8> found = totals.readBytes(0, 16);
	MemoryRange<u8> taken = places.readBytes(0, PLACES * 4);
	Vector<bool> seen = Vector<bool>(PLACES);
	seen.resize(PLACES, false);
	i64 once = 0;
	for (i64 n = 0; n < PLACES; n += 1) {
		i64 thread = i64(word(taken, n));
		once += thread < PLACES && !seen[thread] ? 1 : 0;
		seen[thread % PLACES] = true;
	}
	Console.print(f"atomic numbers: {word(found, 0)} places, {once} threads in one each, sum {word(found, 1)}, highest {word(found, 2)}");
}

void sharedMemory(GPUDevice dev, ShaderCalls shaders, GPUBuffer from, GPUBuffer to) {
	from.writeBytes(0, squares());
	GPUCommandEncoder enc = dev.createCommandEncoder();
	enc.beginComputePass();
	shaders.dispatch(enc, GPU.call(turnBlocks, from.argument(), to.argument()), i32(PLACES / 4), 4);
	enc.endComputePass();
	dev.queue.submit(enc.finish());
	MemoryRange<u8> given = squares();
	MemoryRange<u8> made = to.readBytes(0, PLACES * 4);
	i64 wrongWords = 0;
	for (i64 n = 0; n < PLACES; n += 1) {
		wrongWords += word(made, n) == word(given, n / 16 * 16 + 15 - n % 16) ? 0 : 1;
	}
	Console.print(f"memory of a workgroup: {wrongWords} wrong words");
}

/// 21 dispatches between two buffers, each of which reads all that the one before wrote: 20 of them in one pass, and one in
/// the next pass.
void chainOfDispatches(GPUDevice dev, ShaderCalls shaders, GPUBuffer a, GPUBuffer b) {
	a.writeBytes(0, squares());
	GPUCommandEncoder enc = dev.createCommandEncoder();
	enc.beginComputePass();
	for (i32 n = 0; n < 10; n += 1) {
		shaders.dispatch(enc, GPU.call(step, a.argument(), b.argument(), u32(PLACES)), i32(PLACES));
		shaders.dispatch(enc, GPU.call(step, b.argument(), a.argument(), u32(PLACES)), i32(PLACES));
	}
	enc.endComputePass();
	enc.beginComputePass();
	shaders.dispatch(enc, GPU.call(step, a.argument(), b.argument(), u32(PLACES)), i32(PLACES));
	enc.endComputePass();
	dev.queue.submit(enc.finish());
	MemoryRange<u8> given = squares();
	MemoryRange<u8> made = b.readBytes(0, PLACES * 4);
	i64 wrongWords = 0;
	for (i64 n = 0; n < PLACES; n += 1) {
		u32 value = word(given, (n + 21) % PLACES);
		for (i32 round = 0; round < 21; round += 1) {
			value = value * 3 + 1;
		}
		wrongWords += word(made, n) == value ? 0 : 1;
	}
	Console.print(f"dispatches that need the one before: {wrongWords} wrong words");
}

/// Runs the compute scenes on `dev`.
void runCompute(GPUDevice dev) {
	ShaderCalls shaders = ShaderCalls(dev);
	GPUBuffer totals = dev.createBuffer(16, BUFFER_USAGE_STORAGE | COPIED); try {
	GPUBuffer a = dev.createBuffer(PLACES * 4, BUFFER_USAGE_STORAGE | COPIED); try {
	GPUBuffer b = dev.createBuffer(PLACES * 4, BUFFER_USAGE_STORAGE | COPIED); try {
		atomicNumbers(dev, shaders, totals, a);
		sharedMemory(dev, shaders, a, b);
		chainOfDispatches(dev, shaders, a, b);
	} finally { b.close(); } } finally { a.close(); } } finally { totals.close(); }
	shaders.clear();
}
"""

COMPUTE_EXPECTED = [
    f"atomic numbers: 4096 places, 4096 threads in one each, sum {4095 * 4096 // 2}, highest 4095",
    "memory of a workgroup: 0 wrong words",
    "dispatches that need the one before: 0 wrong words",
]
