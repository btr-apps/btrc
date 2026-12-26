"""Reads a shader of Direct3D 12 and checks what the validator of Windows checks about its structure."""

from __future__ import annotations

import math
import re
import struct
from typing import NamedTuple

PARTS = ["SFI0", "ISG1", "OSG1", "PSV0", "DXIL"]
STAGES = {0: "ps", 1: "vs", 5: "cs"}
KINDS = {5: 1, 4: 2, 9: 3, 3: 4, 2: 5, 8: 6}  # a scalar's code in the metadata, and in a signature
NO_VALUE = (10, 11, 44)  # the instructions that make no value: return, branch and store


class Element(NamedTuple):
    """A row of a signature."""
    name: str
    system: int  # what the hardware does with it
    kind: int  # 1 is u32, 2 is i32, 3 is f32, 4 is u16, 5 is i16, 6 is f16
    register: int
    lanes: int  # one bit for each
    index: int = 0  # the register again, for a value that a vertex shader gives to the pixels


def word(data: bytes, at: int) -> int:
    return int.from_bytes(data[at:at + 4], "little")


def words(data: bytes) -> list[int]:
    assert len(data) % 4 == 0
    return [word(data, at) for at in range(0, len(data), 4)]


def signature(part: bytes) -> list[Element]:
    count, start = word(part, 0), word(part, 4)
    assert start == 8, "a signature's rows follow its header"
    elements, names = [], 8 + 32 * count
    for at in range(8, names, 32):
        stream, name, index, system, kind, register, masks, precision = words(part[at:at + 32])
        assert stream == precision == 0 and names <= name < len(part)
        elements.append(Element(part[name:part.index(0, name)].decode(), system, kind, register, masks & 0xFF, index))
        assert index == (0 if elements[-1].name.startswith("SV_") else register)
    assert [each.register for each in elements] == list(range(count)), "a register for each row"
    assert len(part) == names + sum(len(each.name) + 1 for each in elements), "a name for each row"
    return elements


def lanes_of(elements: list[Element]) -> int:
    """How many lanes there are up to the last one: a row has four, whether they are used or not."""
    return 4 * len(elements[:-1]) + sum(each.lanes.bit_count() for each in elements[-1:])


def pipeline_state(part: bytes, inputs: list[Element], outputs: list[Element]) -> tuple[str, list[tuple[int, ...]], list[int]]:
    """What `PSV0` says: the stage, the resources (type, space, first and last register), and the lanes of the output that
    each lane of an input can change."""
    assert word(part, 0) == 36 and words(part[8:28]) == [0, 0, 0, 0, 0xFFFFFFFF]
    assert part[32:40] == bytes([len(inputs), len(outputs), 0, len(inputs), len(outputs), 0, 0, 0])
    stage = STAGES[word(part, 28)]
    assert word(part, 4) == (stage == "vs"), "only a vertex shader gives a position to the rasterizer"
    count, at, resources = word(part, 40), 44, []
    if count:
        assert word(part, at) == 16
        resources = [tuple(words(part[at + 4 + 16 * i:at + 20 + 16 * i])) for i in range(count)]
        at += 4 + 16 * count
    texts, at = part[at + 4:at + 4 + word(part, at)], at + 4 + word(part, at)
    given = [each for each in [*inputs, *outputs] if not each.name.startswith("SV_")]  # what the system doesn't name
    text = b"".join(b"\0" + each.name.encode() for each in given) + b"\0"
    assert texts == text.ljust(len(text) + 3 & ~3, b"\0"), "a name for each of these"
    if not (inputs or outputs):
        assert part[at:] == bytes(4)
        return stage, resources, []
    indices = [0, *(each.index for each in given)]
    assert words(part[at:at + 4 * len(indices) + 8]) == [len(indices), *indices, 16]
    at += 4 * len(indices) + 8
    for i, each in enumerate([*inputs, *outputs]):
        row = part[at + 16 * i:at + 16 + 16 * i]
        name, index = words(row[:8])
        assert texts[name:texts.index(0, name)].decode() == ("" if each.name.startswith("SV_") else each.name)
        assert indices[index] == each.index and row[14:] == bytes(2)
        assert row[8:10] == bytes([1, each.register]) and row[10] == 0x40 | each.lanes.bit_count() and row[12] == each.kind
    at += 16 * len([*inputs, *outputs])
    wide = 4 * (len(outputs) + 7 >> 3)
    assert len(part) - at == 4 * len(inputs) * wide
    reach = [int.from_bytes(part[here:here + wide], "little") for here in range(at, len(part), wide or 1)]
    assert all(each < 1 << lanes_of(outputs) for each in reach)
    return stage, resources, reach


def wide(value: int) -> int:
    """The bits of a number in seven pieces of six, as a constant that a pipeline sets has them."""
    return sum((value >> 5 * i & 31 | (32 if i < 6 else 0)) << 6 * i for i in range(7))


def bitcode(bc: bytes) -> tuple[list[int], list[tuple[int, int, list[int]]], dict[int, tuple[int, int, bool]]]:
    """Walks an LLVM 3.7 bitstream: the ids of its blocks, each record's block, code and operands, and the constants in seven pieces of six
    bits. Of those it has by their first bits: the record's code, the number, and whether it would fit into fewer pieces."""
    assert bc[:4] == b"BC\xc0\xde"
    at, widths, blocks, records, open_blocks, total = 32, [2], [], [], [], int.from_bytes(bc, "little")
    long, named = {}, {}

    def bits(width: int) -> int:
        nonlocal at
        at += width
        return total >> (at - width) & ((1 << width) - 1)

    def vbr(width: int) -> int:
        value, shift, more = 0, 0, 1 << (width - 1)
        while (piece := bits(width)) & more:
            value |= (piece & (more - 1)) << shift
            shift += width - 1
        return value | piece << shift

    while at < len(bc) * 8:
        code = bits(widths[-1])
        if code == 1:
            blocks.append(vbr(8))
            widths.append(vbr(4))
            at = (at + 31) & ~31
            size = bits(32)
            open_blocks.append((blocks[-1], at + size * 32))
        elif code == 0:
            at = (at + 31) & ~31
            assert at == open_blocks.pop()[1], "block end mismatch"
            widths.pop()
            if len(widths) == 1:
                break
        else:
            assert code == 3, f"unexpected abbreviation {code}"
            record, count = vbr(6), vbr(6)
            start = at
            records.append((open_blocks[-1][0], record, [vbr(6) for _ in range(count)]))
            if open_blocks[-1][0] == 15:
                named.setdefault(open_blocks[-1][1], set()).add(record)
            if open_blocks[-1][0] == 11 and count == 1 and at - start == 42:
                value = records[-1][2][0]
                long[start] = record, value, value < 1 << 30
    assert not open_blocks and at == len(bc) * 8, "one module, and nothing after it"
    assert all(codes == {6} for codes in named.values() if 6 in codes), "the kinds of metadata have a block of their own, as Microsoft writes it"
    return blocks, records, long


def metadata(records: list[tuple[int, int, list[int]]], constant) -> dict[str, list]:
    """The named metadata: a node is a list, a string is text, and a value is what `constant` gives for its number."""
    every = [(code, operands) for where, code, operands in records if where == 15 and code in (1, 2, 3)]

    def read(i: int):
        code, operands = every[i]
        if code == 3:
            return [read(each - 1) if each else None for each in operands]
        return bytes(operands).decode() if code == 1 else constant(operands[1])

    names = [bytes(operands).decode() for where, code, operands in records if where == 15 and code == 4]
    return dict(zip(names, [[read(i) for i in operands] for where, code, operands in records if where == 15 and code == 10], strict=True))


def needed(types: list[tuple[int, list[int]]], records: list[tuple[int, int, list[int]]], functions: dict, stage: str,
           buffers: list[list], writes: int) -> tuple[int, int]:
    """The flags that the validator works out for a module's entry point, and those of the container's first part."""
    def inside(ty: int) -> set[tuple[int, ...]]:
        code, operands = types[ty]
        within = {18: operands[1:], 21: operands[1:], 11: operands[1:], 8: operands[:1]}.get(code, [])
        return {(code, *operands)} if not within else {each for part in within for each in inside(part)}

    used = [operands[0] for operands in functions.values()]  # the types of what the shader calls, converts to and keeps
    used += [operands[1] if code == 3 else operands[0] for where, code, operands in records if where == 12 and code in (3, 19)]
    used += [operands[0] for where, code, operands in records if where == 8 and code == 7]
    scalars = {each for ty in used for each in inside(ty)}
    long, short = (7, 64) in scalars, bool({(7, 16), (10,)} & scalars)
    many, early = writes > 8, stage == "vs" and writes > 0
    return (0x10 * any(each[6] == 11 for each in buffers) | 0x100000 * long | 0x800020 * short | 0x8000 * many | 0x10000 * early,
            0x8000 * long | 0x40000 * short | 8 * many | 4 * early)


def module(records: list[tuple[int, int, list[int]]], threads: tuple[int, int, int]) -> dict:
    """What the validator wants of a module: scalars only, one function of type `void ()`, which calls every function
    that is declared, and the named metadata. Gives the entry point's name, what it calls, the constants that it adds and
    multiplies with, among which are a buffer's offsets and strides, the offset and lanes (a mask) of each store, and for each
    texture's register its shape, 24 bits up, the type of its numbers, 16 bits up, and a bit for each sampler that it's read with."""
    def of(block: int, *codes: int) -> list[list[int]]:
        return [operands for where, code, operands in records if where == block and code in codes]

    types = [(code, operands) for where, code, operands in records if where == 17 and code not in (1, 19)]
    assert of(17, 1) == [[len(types)]], "the number of types"
    plain = [(code, *operands) for code, operands in types if code != 20]  # a struct has a name of its own
    assert len(set(plain)) == len(plain), "each type is there once"
    assert of(17, 16) == [[]], "one metadata type for the nodes"
    assert 12 not in {code for code, _ in types}, "DXIL has no vectors"
    values = [(code, operands) for where, code, operands in records if where == 8 and code in (7, 8)]
    functions = {i: operands for i, (code, operands) in enumerate(values) if code == 8}
    pointers = {tuple(operands) for operands in of(17, 8)}
    assert all((ty, 0) in pointers for ty, *_ in functions.values()), "every function has a pointer type"
    arrays = [(ty, flags >> 2) for code, (ty, flags, *_) in values if code == 7]
    arrays.extend((ty, 0) for ty, *_ in of(12, 19))
    for ty, space in arrays:
        assert types[ty][0] == 11, "globals and local allocations are arrays"
        assert (ty, space) in pointers and (types[ty][1][1], space) in pointers, "the array and its elements have pointer types"
    [entry] = [i for i, operands in functions.items() if not operands[2]]
    shared = 0
    for code, (ty, *more) in values:  # a table of constants, which never changes, or memory of a workgroup, in address space 3
        if code == 7:
            kind, (count, scalar) = types[ty]
            assert kind == 11 and (more[0] == 3 and more[1] and more[2] == 3 or more[:4] == [14, 0, 0, 3] and threads)
            shared += (more[0] == 14) * count * {(3, ()): 4, (10, ()): 2}.get((types[scalar][0], (*types[scalar][1],)), sum(types[scalar][1]) // 8)
    assert shared <= 32768, "Direct3D gives a workgroup 32 KiB"
    code, (_, result, *takes) = types[functions[entry][0]]
    assert code == 21 and types[result][0] == 2 and not takes, "an entry point is a void ()"
    names = {operands[0]: bytes(operands[1:]).decode() for operands in of(14, 1)}
    assert set(names) == set(functions), "every function has a name"
    constants = [operands[0] >> 1 if code == 4 else None for where, code, operands in records if where == 11 and code != 1]
    known = dict(enumerate(constants, len(values)))
    here, called, added, multiplied, offsets, stored = len(values) + len(constants), set(), set(), set(), {}, set()
    handles, read = {}, {}  # the register of each handle, and what is read with the samplers in which registers
    exact = set()  # the numbers of the calls that compute with fractions
    for n, (code, operands) in enumerate([(code, operands) for where, code, operands in records if where == 12 and code != 1]):
        if code == 34:
            callee = here - operands[3]
            called.add(names[callee])
            if re.match(r"dx\.op\.(unary|tertiary)\.f", names[callee]):
                exact.add(n)
            if "ufferStore" in names[callee]:
                _, _, where_to, _, *_, mask = [here - each for each in operands[4:13]]
                stored.add((offsets.get(where_to, 0), known[mask]))
            if names[callee] == "dx.op.createHandle":
                handles[here] = known[here - operands[7]]
            if names[callee].startswith("dx.op.sample"):
                picture, sampler = (handles[here - each] for each in operands[5:7])
                read[picture] = read.get(picture, 0) | 1 << sampler
            here += types[types[operands[2]][1][1]][0] != 2
        else:
            if code == 2 and operands[2] in (0, 2):
                (multiplied if operands[2] else added).add(known.get(here - operands[1]))
                offsets[here] = 0 if operands[2] else known.get(here - operands[1], 0)
            here += code not in NO_VALUE
    assert called == set(names.values()) - {names[entry]}, "every declared function is called"
    kinds = [(number, bytes(name).decode()) for number, *name in of(15, 6)]
    assert {n for n, kind, _ in of(16, 11) if kinds == [(kind, "dx.precise")]} == exact, "such a call has the mark `dx.precise`"
    named = [bytes(operands).decode() for operands in of(15, 4)]
    assert named[:3] == ["dx.version", "dx.valver", "dx.shaderModel"] and named[-1] == "dx.entryPoints"
    assert set(named[3:-1]) <= {"dx.resources", "dx.viewIdState"}
    state = of(11, 22)  # an array of numbers: how many lanes come in and go out, and which of these each of those can change
    assert len(state) == named.count("dx.viewIdState")
    assert all(types[of_type][0] in (3, 7, 10) for code, operands in types if code == 11 for of_type in operands[1:]), "an array has scalars"
    strings = [bytes(operands).decode() for operands in of(15, 1)]
    told = metadata(records, lambda i: known.get(i, i))
    [[main, name, rows, lists, properties]] = told["dx.entryPoints"]
    [[stage, *model]] = told["dx.shaderModel"]
    assert (main, name) == (entry, names[entry]), "the metadata names the entry point"
    assert told.get("dx.resources", [None]) == [lists], "the entry point has the module's resources"
    views, writes, constant_buffers, samplers = [each or [] for each in lists or [None] * 4]
    for each in (views, writes, constant_buffers, samplers):
        assert [row[0] for row in each] == list(range(len(each))) and all(row[5] == 1 for row in each), "one register for each"
    has = dict(zip((properties or [])[::2], (properties or [])[1::2]))
    flags, features = needed(types, records, functions, stage, [*views, *writes], len(writes))
    assert has.pop(0, 0) == flags, f"the module's flags are {has}, and it needs {flags:#x}"
    assert has == ({4: [*threads]} if stage == "cs" else {}), "the threads of a group"
    resources = [*((2, *row[3:5]) for row in constant_buffers), *((1, *row[3:5]) for row in samplers),
                 *((4 if row[6] == 11 else 3, *row[3:5]) for row in views), *((7 if row[6] == 11 else 6, *row[3:5]) for row in writes)]
    return {"entry": names[entry], "calls": called, "strings": strings, "added": added, "multiplied": multiplied, "stored": stored,
            "state": state[0] if state else [], "model": (stage, *model), "features": features, "rows": rows or [None] * 3,
            "resources": [(*each, each[2]) for each in resources],
            "textures": {row[4]: row[6] << 24 | row[8][1] << 16 | read.get(row[4], 0) for row in views if row[6] != 11}}


def md5_of_blocks(data: bytes) -> bytes:
    """What RFC 1321 makes of blocks of 64 bytes that have their padding already."""
    turned = lambda value, by: (value << by | value >> 32 - by) & 0xFFFFFFFF
    state = [0x67452301, 0xEFCDAB89, 0x98BADCFE, 0x10325476]
    for block in struct.iter_unpack("<16I", data):
        a, b, c, d = state
        for i in range(64):
            mixed, at = ((b & c | ~b & d, i), (d & b | ~d & c, 5 * i + 1), (b ^ c ^ d, 3 * i + 5), (c ^ (b | ~d), 7 * i))[i // 16]
            by = ((7, 12, 17, 22), (5, 9, 14, 20), (4, 11, 16, 23), (6, 10, 15, 21))[i // 16][i % 4]
            added = a + mixed + int(abs(math.sin(i + 1)) * 2 ** 32) + block[at % 16] & 0xFFFFFFFF
            a, b, c, d = d, b + turned(added, by) & 0xFFFFFFFF, b, c
        state = [old + new & 0xFFFFFFFF for old, new in zip(state, (a, b, c, d))]
    return struct.pack("<4I", *state)


def digest(data: bytes) -> bytes:
    """The MD5 digest of a container, whose padding isn't the one of RFC 1321: the number of bits is the first word of the
    last block, and what comes last is a quarter of it with the lowest bit set."""
    size, rest = 8 * len(data), len(data) % 64
    whole, left = data[:len(data) - rest], data[len(data) - rest:]
    count, last = size.to_bytes(4, "little"), (size >> 2 | 1).to_bytes(4, "little")
    if rest < 56:
        blocks = whole + (count + left + b"\x80").ljust(60, b"\0") + last
    else:
        blocks = whole + (left + b"\x80").ljust(64, b"\0") + count.ljust(60, b"\0") + last
    return md5_of_blocks(blocks)


def verify_dxil(data: bytes, threads: tuple[int, int, int] = (64, 1, 1)) -> dict:
    """Checks a container: its digest, its parts in the order and at the offsets that the validator computes, and
    that the signatures, the pipeline's part, the header and the bitcode say the same about the shader, whose groups
    have `threads` if it computes."""
    assert data[:4] == b"DXBC", "missing DXBC magic"
    assert data[4:20] == digest(data[20:]), "DXBC MD5 checksum mismatch"
    version, total, count = words(data[20:32])
    assert version == 1 and total == len(data)
    parts, begins, end = {}, {}, 32 + 4 * count
    for i, tag in enumerate(PARTS if count == len(PARTS) else [*PARTS, "PRIV"]):
        at = word(data, 32 + 4 * i)
        assert at == end and data[at:at + 4] == tag.encode(), f"{tag} is part {i} and follows the one before"
        end = at + 8 + word(data, at + 4)
        parts[tag], begins[tag] = data[at + 8:end], at + 8
    assert end == total and len(parts["SFI0"]) == 8
    inputs, outputs = signature(parts["ISG1"]), signature(parts["OSG1"])
    stage, resources, reach = pipeline_state(parts["PSV0"], inputs, outputs)
    dxil = parts["DXIL"]
    program, size, magic, language, start, length = words(dxil[:24])
    model, minor = STAGES[program >> 16], program & 15
    assert program >> 4 & 0xFFF == 6 and size * 4 == len(dxil) and magic == word(b"DXIL", 0)
    assert language == 0x100 | minor and start == 16 and length == len(dxil) - 24
    features = int.from_bytes(parts["SFI0"], "little")
    assert minor == (3 if features & 0x8000 else 2 if features & 0x40000 else 0), "the model that its numbers need"
    blocks, records, long = bitcode(dxil[24:])
    made = module(records, threads)
    if inputs or outputs:
        lanes_in, wide = lanes_of(inputs), len(outputs) + 7 >> 3
        said = [each >> 32 * i & 0xFFFFFFFF for each in reach[:lanes_in] for i in range(wide)]
        assert made["state"] == [lanes_in, lanes_of(outputs), *said] and not any(reach[lanes_in:])
    assert (model, 6, minor) == made.pop("model") and model == stage, "one stage and one model"
    assert made.pop("features") == features, "the features that the module needs"
    assert made.pop("resources") == resources, "the module's resources, in the order of the pipeline's part"
    textures = made.pop("textures")
    facts = b"btrc" + struct.pack("<16I", *(textures.get(slot, 0) for slot in range(16))) if textures or "PRIV" in parts else b""
    assert parts.get("PRIV", b"")[:68] == facts, "what the shader reads its textures for"
    places = list(struct.iter_unpack("<3I", parts.get("PRIV", b"")[68:]))
    assert "PRIV" not in parts or textures or places, "a part with something in it"
    begin, constants = 8 * (begins["DXIL"] + 24), []
    for number, kind, at in places:
        code, value, _ = long.pop(at - begin)
        assert code == (4 if kind else 6), "a float's bits, or an integer"
        constants.append((number, kind, value if kind == 0 else -(value >> 1) if value & 1 else value >> 1))
    assert not any(short for *_, short in long.values()), "a number has as many pieces as it needs, unless a pipeline sets it"
    for listed, elements, table in zip(made.pop("rows"), (inputs, outputs), ("ISG1", "OSG1")):
        said = [(row[1], KINDS[row[2]], row[8], row[7], row[4]) for row in listed or []]
        assert said == [(each.name, each.kind, each.register, each.lanes.bit_count(), [each.index]) for each in elements], f"{table} and the module"
    return {"blocks": blocks, "records": records, "bc": dxil[24:], "stage": program, "inputs": inputs,
            "outputs": outputs, "resources": resources, "features": features, "minor": minor,
            "places": places, "constants": constants, **made}
