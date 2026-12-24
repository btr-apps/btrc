"""Runs compute shaders of the `dxil` target without Windows.

LLVM's `lli` executes the code of a container's module, and what Direct3D gives a shader is written here in LLVM's text:
its buffers, the numbers of its threads, and the operations that the shaders of dxil_shaders.py use. The threads run one
after the other. A job is a line `dispatch` for direct3d.py, with the same files. This says whether a module computes the
right thing, and not whether Direct3D accepts it."""

import re
import subprocess
from pathlib import Path

SHORT = {"i16": "i16", "f16": "half", "i32": "i32", "f32": "float", "i64": "i64"}
# The operations that a function does by its number: `{0}` is its result, and the operands follow.
NUMBERED = {("unary", 24): "{0} = call {t} @llvm.sqrt.{n}({t} {1})", ("binary", 40): "{0} = call {t} @llvm.umin.{n}({t} {1}, {t} {2})",
            ("unaryBits", 33): "%bits = call {t} @llvm.ctlz.{n}({t} {1}, i1 false)\n  %none = icmp eq {t} {1}, 0\n"
                               "  {0} = select i1 %none, {t} -1, {t} %bits"}
HANDLE = "%dx.types.Handle"
PADDING = 32  # a load of four lanes may reach past the last element


def loads(name: str, n: str, more: str) -> str:
    row, t = f"%dx.types.ResRet.{n}", SHORT[n]
    lanes = "".join(f"  %v{i} = extractvalue [4 x {t}] %all, {i}\n  %r{i + 1} = insertvalue {row} %r{i}, {t} %v{i}, {i}\n" for i in range(4))
    return (f"define {row} @dx.op.{name}.{n}(i32, {HANDLE} %h, i32 %at, i32{more}) {{\n  %p = extractvalue {HANDLE} %h, 0\n"
            f"  %from = getelementptr i8, ptr %p, i32 %at\n  %all = load [4 x {t}], ptr %from, align 1\n"
            f"  %r0 = insertvalue {row} zeroinitializer, i32 0, 4\n{lanes}  ret {row} %r4\n}}\n")


def stores(name: str, n: str, more: str) -> str:
    t = SHORT[n]
    lanes = "".join(f"  %b{i} = and i8 %mask, {1 << i}\n  %on{i} = icmp ne i8 %b{i}, 0\n  br i1 %on{i}, label %do{i}, label %next{i}\n"
                    f"do{i}:\n  %to{i} = getelementptr {t}, ptr %first, i32 {i}\n  store {t} %v{i}, ptr %to{i}, align 1\n  br label %next{i}\n"
                    f"next{i}:\n" for i in range(4))
    return (f"define void @dx.op.{name}.{n}(i32, {HANDLE} %h, i32 %at, i32, {', '.join(f'{t} %v{i}' for i in range(4))}, i8 %mask{more}) {{\n"
            f"  %p = extractvalue {HANDLE} %h, 0\n  %first = getelementptr i8, ptr %p, i32 %at\n{lanes}  ret void\n}}\n")


def function(name: str) -> str:
    """The function `dx.op.<name>`, or `dx.op.<name>.<number>` for one that does several things."""
    kind, _, n = name.partition(".")
    if kind == "createHandle":
        return (f"define {HANDLE} @dx.op.createHandle(i32, i8, i32, i32 %slot, i1) {{\n  %at = getelementptr ptr, ptr @slots, i32 %slot\n"
                f"  %p = load ptr, ptr %at\n  %h = insertvalue {HANDLE} zeroinitializer, ptr %p, 0\n  ret {HANDLE} %h\n}}\n")
    if kind in ("threadId", "threadIdInGroup", "groupId"):
        return (f"define i32 @dx.op.{name}(i32, i32 %lane) {{\n  %x = load i32, ptr @{kind}\n  %first = icmp eq i32 %lane, 0\n"
                "  %n = select i1 %first, i32 %x, i32 0\n  ret i32 %n\n}\n")
    if kind == "barrier":
        return "define void @dx.op.barrier(i32, i32) {\n  ret void\n}\n"
    if kind == "cbufferLoadLegacy":
        row = f"%dx.types.CBufRet.{n}" + (".8" if n.endswith("16") else "")
        return (f"define {row} @dx.op.{name}(i32, {HANDLE} %h, i32 %n) {{\n  %p = extractvalue {HANDLE} %h, 0\n  %b = mul i32 %n, 16\n"
                f"  %at = getelementptr i8, ptr %p, i32 %b\n  %row = load {row}, ptr %at, align 1\n  ret {row} %row\n}}\n")
    if kind in ("bufferLoad", "rawBufferLoad"):
        return loads(kind, n, ", i8, i32" if kind[0] == "r" else "")
    if kind in ("bufferStore", "rawBufferStore"):
        return stores(kind, n, ", i32" if kind[0] == "r" else "")
    if kind == "atomicBinOp":
        n, _, number = n.partition(".")
        do = {"0": "add", "1": "and", "2": "or"}[number]
        return (f"define i32 @dx.op.{name}(i32, {HANDLE} %h, i32, i32 %at, i32, i32, i32 %v) {{\n  %p = extractvalue {HANDLE} %h, 0\n"
                f"  %to = getelementptr i8, ptr %p, i32 %at\n  %old = atomicrmw {do} ptr %to, i32 %v seq_cst\n  ret i32 %old\n}}\n")
    n, _, number = n.partition(".")
    t, count = SHORT[n], {"unary": 1, "unaryBits": 1, "binary": 2, "tertiary": 3}[kind]
    takes = [f"%x{i}" for i in range(count)]
    return (f"define {t} @dx.op.{name}(i32, {', '.join(f'{t} {x}' for x in takes)}) {{\n"
            f"  {NUMBERED[kind, int(number)].format('%made', *takes, t=t, n=n)}\n  ret {t} %made\n}}\n")


def program(ir: str, entry: str, threads: int, slots: dict[int, bytes], outputs: list[int]) -> str:
    """The module with the functions of Direct3D, its buffers, and a `main` that runs the threads and writes the outputs."""
    text = "\n".join(line for line in ir.splitlines() if not line.startswith(("target ", "declare ", "source_filename")))
    text = re.sub(r"@dx\.op\.((?:unary|unaryBits|binary|tertiary)\.\w+)\(i32 (\d+),", r"@dx.op.\1.\2(i32 \2,", text)
    text = re.sub(r"@dx\.op\.(atomicBinOp\.\w+)\((i32 \d+, [^,]+, i32 (\d+),)", r"@dx.op.\1.\3(\2", text)
    data = "".join(f"@slot{i} = global [{len(each) + PADDING} x i8] c\"{''.join(f'\\{b:02X}' for b in each + bytes(PADDING))}\", align 16\n"
                   for i, each in slots.items())
    table = ", ".join(f"ptr @slot{i}" if i in slots else "ptr null" for i in range(max(slots, default=0) + 1))
    written = "".join(f"  %w{i} = call i64 @write(i32 1, ptr @slot{i}, i64 {len(slots[i])})\n" for i in outputs)
    return (f"{text}\n{data}@slots = global [{max(slots, default=0) + 1} x ptr] [{table}]\n@threadId = global i32 0\n@threadIdInGroup = global i32 0\n"
            + "@groupId = global i32 0\ndeclare i64 @write(i32, ptr, i64)\n"
            + "".join(function(name) for name in sorted(set(re.findall(r"@dx\.op\.([\w.]+)\(", text))))
            + f"define i32 @main() {{\nstart:\n  br label %each\neach:\n  %i = phi i32 [ 0, %start ], [ %j, %each ]\n"
            f"  %in = and i32 %i, 63\n  %group = lshr i32 %i, 6\n  store i32 %i, ptr @threadId\n  store i32 %in, ptr @threadIdInGroup\n"
            f"  store i32 %group, ptr @groupId\n  call void @{entry}()\n  %j = add i32 %i, 1\n  %more = icmp ult i32 %j, {threads}\n"
            f"  br i1 %more, label %each, label %done\ndone:\n{written}  ret i32 0\n}}\n")


def run(tools: Path, ir: str, entry: str, folder: Path, job: str, optimized: bool) -> dict[str, bytes]:
    """What each `u` binding of a job `dispatch <container> <groups> <bindings...>` has afterwards, by its file."""
    _, _, groups, *bindings = job.split()
    given = {int(kind[1:].partition(".")[0]): (kind[0], file) for kind, _, file in (each.partition("=") for each in bindings)}
    slots = {slot: (folder / file).read_bytes() for slot, (_, file) in given.items()}
    outputs = [slot for slot, (kind, _) in given.items() if kind == "u"]
    text = program(ir, entry, int(groups) * 64, slots, outputs).encode()
    if optimized:
        text = subprocess.run([tools / "opt", "-S", "-O2"], input=text, capture_output=True, check=True, timeout=300).stdout
    done = subprocess.run([tools / "lli", "-mcpu=native", "-O2" if optimized else "-O0", "-"], input=text, capture_output=True, timeout=300)
    assert done.returncode == 0, f"{done.returncode} {done.stderr.decode()[:2000]}"
    made, at = {}, 0
    for slot in outputs:
        made[given[slot][1]] = done.stdout[at:at + len(slots[slot])]
        at += len(slots[slot])
    assert at == len(done.stdout)
    return made
