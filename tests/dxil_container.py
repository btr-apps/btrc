"""Reads a shader of Direct3D 12 and checks what the validator of Windows checks about its structure."""

from __future__ import annotations

from typing import NamedTuple

from btrc import bitstream

PARTS = ["SFI0", "ISG1", "OSG1", "PSV0", "DXIL"]
STAGES = {0: "ps", 1: "vs", 5: "cs"}
NO_VALUE = (10, 11, 44)  # the instructions that make no value: return, branch and store


class Element(NamedTuple):
    """A row of a signature."""
    name: str
    system: int  # what the hardware does with it
    kind: int  # 1 is u32, 2 is i32, 3 is f32, 4 is u16, 5 is i16, 6 is f16
    register: int
    lanes: int  # one bit for each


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
        assert stream == index == precision == 0 and names <= name < len(part)
        elements.append(Element(part[name:part.index(0, name)].decode(), system, kind, register, masks & 0xFF))
    assert [each.register for each in elements] == list(range(count)), "a register for each row"
    assert len(part) == names + sum(len(name) + 1 for name in {each.name for each in elements})
    return elements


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
    assert words(part[at:at + 8]) == [4, 0], "a table of strings with nothing in it"
    at += 8
    if not (inputs or outputs):
        assert part[at:] == bytes(4)
        return stage, resources, []
    assert words(part[at:at + 12]) == [1, 0, 16]
    for i, each in enumerate([*inputs, *outputs]):
        row = part[at + 12 + 16 * i:at + 28 + 16 * i]
        assert row[8:10] == bytes([1, each.register]) and row[10] == 0x40 | each.lanes.bit_count() and row[12] == each.kind
    at += 12 + 16 * len([*inputs, *outputs])
    reach = words(part[at:])
    assert len(reach) == (4 * len(inputs) if outputs else 0) and all(each < 16 for each in reach)
    return stage, resources, reach


def bitcode(bc: bytes) -> tuple[list[int], list[tuple[int, int, list[int]]]]:
    """Walks an LLVM 3.7 bitstream: the ids of its blocks, and each record's block, code and operands."""
    assert bc[:4] == b"BC\xc0\xde"
    at, widths, blocks, records, open_blocks, total = 32, [2], [], [], [], int.from_bytes(bc, "little")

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
            records.append((open_blocks[-1][0], record, [vbr(6) for _ in range(count)]))
    assert not open_blocks and at == len(bc) * 8, "one module, and nothing after it"
    return blocks, records


def module(records: list[tuple[int, int, list[int]]]) -> dict:
    """What the validator wants of a module: scalars only, one function of type `void ()`, which calls every function
    that is declared, and the named metadata. Gives the entry point's name, what it calls, the constants that it adds and
    multiplies with, among which are a buffer's offsets and strides, and the offset and lanes (a mask) of each store."""
    def of(block: int, *codes: int) -> list[list[int]]:
        return [operands for where, code, operands in records if where == block and code in codes]

    types = [(code, operands) for where, code, operands in records if where == 17 and code not in (1, 19)]
    assert of(17, 1) == [[len(types)]], "the number of types"
    assert 12 not in {code for code, _ in types}, "DXIL has no vectors"
    functions = of(8, 8)
    [entry] = [i for i, operands in enumerate(functions) if not operands[2]]
    code, (_, result, *takes) = types[functions[entry][0]]
    assert code == 21 and types[result][0] == 2 and not takes, "an entry point is a void ()"
    names = {operands[0]: bytes(operands[1:]).decode() for operands in of(14, 1)}
    assert set(names) == set(range(len(functions))), "every function has a name"
    constants = [operands[0] >> 1 if code == 4 else None for where, code, operands in records if where == 11 and code != 1]
    known = dict(enumerate(constants, len(functions)))
    here, called, added, multiplied, offsets, stored = len(functions) + len(constants), set(), set(), set(), {}, set()
    for where, code, operands in records:
        if where != 12 or code == 1:
            continue
        if code == 34:
            callee = here - operands[3]
            called.add(names[callee])
            if "ufferStore" in names[callee]:
                _, _, where_to, _, *_, mask = [here - each for each in operands[4:13]]
                stored.add((offsets.get(where_to, 0), known[mask]))
            here += types[types[operands[2]][1][1]][0] != 2
        else:
            if code == 2 and operands[2] in (0, 2):
                (multiplied if operands[2] else added).add(known.get(here - operands[1]))
                offsets[here] = 0 if operands[2] else known.get(here - operands[1], 0)
            here += code not in NO_VALUE
    assert called == set(names.values()) - {names[entry]}, "every declared function is called"
    named = [bytes(operands).decode() for operands in of(15, 4)]
    assert named[:3] == ["dx.version", "dx.valver", "dx.shaderModel"] and named[-1] == "dx.entryPoints"
    assert set(named[3:-1]) <= {"dx.resources", "dx.viewIdState"}
    state = of(11, 22)  # the one array: how many lanes come in and go out, and which of these each of those can change
    assert len(state) == [code for code, _ in types].count(11) == named.count("dx.viewIdState")
    strings = [bytes(operands).decode() for operands in of(15, 1)]
    assert names[entry] in strings, "the metadata names the entry point"
    return {"entry": names[entry], "calls": called, "strings": strings, "added": added, "multiplied": multiplied, "stored": stored,
            "state": state[0] if state else []}


def verify_dxil(data: bytes) -> dict:
    """Checks a container: its digest, its five parts in the order and at the offsets that the validator computes, and
    that the signatures, the pipeline's part, the header and the bitcode say the same about the shader."""
    assert data[:4] == b"DXBC", "missing DXBC magic"
    assert data[4:20] == bitstream.md5_digest(data[20:], "framed"), "DXBC MD5 checksum mismatch"
    version, total, count = words(data[20:32])
    assert version == 1 and total == len(data) and count == len(PARTS)
    parts, end = {}, 32 + 4 * count
    for i, tag in enumerate(PARTS):
        at = word(data, 32 + 4 * i)
        assert at == end and data[at:at + 4] == tag.encode(), f"{tag} is part {i} and follows the one before"
        end = at + 8 + word(data, at + 4)
        parts[tag] = data[at + 8:end]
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
    blocks, records = bitcode(dxil[24:])
    made = module(records)
    if inputs or outputs:
        lanes_in = 4 * len(inputs[:-1]) + sum(each.lanes.bit_count() for each in inputs[-1:])
        assert made["state"] == [lanes_in, outputs[0].lanes.bit_count(), *reach[:lanes_in]] and not any(reach[lanes_in:])
    assert model == stage == next(each for each in made["strings"] if each in STAGES.values())
    return {"blocks": blocks, "records": records, "bc": dxil[24:], "stage": program, "inputs": inputs,
            "outputs": outputs, "resources": resources, "features": features, "minor": minor, **made}
