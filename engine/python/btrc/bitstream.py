"""Bitstream writer, literal packer, MD5 digest, and container packer for `@format(bitstream)`, and the lines of
`@format(text)`.

Knows no container or bitcode specification: all bitstream widths, subblock/record control codes,
container fields, magic tags, and checksum modes come from the target's `.btrd` templates.
"""

import array
import re
import sys

MD5_S = (7, 12, 17, 22) * 4 + (5, 9, 14, 20) * 4 + (4, 11, 16, 23) * 4 + (6, 10, 15, 21) * 4
MD5_TABLE = bytes.fromhex(
    "d76aa478e8c7b756242070dbc1bdceeef57c0faf4787c62aa8304613fd469501698098d88b44f7afffff5bb1895cd7be6b901122"
    "fd987193a679438e49b40821f61e2562c040b340265e5a51e9b6c7aad62f105d02441453d8a1e681e7d3fbc821e1cde6c33707d6"
    "f4d50d87455a14eda9e3e905fcefa3f8676f02d98d2a4c8afffa39428771f6816d9d6122fde5380ca4beea444bdecfa9f6bb4b60"
    "bebfbc70289b7ec6eaa127fad4ef308504881d05d9d4d039e6db99e51fa27cf8c4ac5665f4292244432aff97ab9423a7fc93a039"
    "655b59c38f0ccc92ffeff47d85845dd16fa87e4ffe2ce6e0a30143144e0811a1f7537e82bd3af2352ad7d2bbeb86d391")
MD5_K = [int.from_bytes(MD5_TABLE[at:at + 4]) for at in range(0, 256, 4)]


def u32(val: int) -> bytes:
    return (val & 0xFFFFFFFF).to_bytes(4, "little")


def unquote(atom: str) -> str:
    return atom[1:-1].replace('\\"', '"').replace("\\\\", "\\") if atom.startswith('"') else atom


def pack_flt(fmt: str, val: float) -> int:
    return int.from_bytes(array.array(fmt, [val]).tobytes(), sys.byteorder)


def pack_f16(val: float) -> int:
    """The nearest 16-bit number, the even one of two that are as near."""
    bits = pack_flt("d", val)
    sign, power = bits >> 48 & 0x8000, (bits >> 52 & 0x7FF) - 1023
    if power > 15:
        return sign | (0x7C00 if val == val else 0x7E00 | bits >> 42 & 0x3FF)
    least = max(power, -14)
    return sign | (least + 14 << 10) + round(abs(val) * 2.0 ** (10 - least))


def atom_words(atom: str) -> list[int | str]:
    """Converts one literal or tagged atom into integer word(s) or symbol/placeholder strings."""
    tag, _, text = atom.partition(":")
    if atom.startswith(("%", "$")) or text.startswith("%"):
        return [atom]
    if tag in ("fl32", "fl64"):
        return [pack_flt("f" if tag == "fl32" else "d", float(text))]
    if tag == "fl16":
        return [pack_f16(float(text))]
    if tag == "w64":
        v = int(text, 0)
        return [v & 0xFFFFFFFF, v >> 32 & 0xFFFFFFFF]
    if tag == "svbr":
        v = (int(text, 0) + (1 << 63)) % (1 << 64) - (1 << 63)
        return [v << 1 if v >= 0 else 1 if v == -(1 << 63) else -v << 1 | 1]
    if tag == "zstr":
        raw = unquote(text).encode()
        raw += bytes(4 - len(raw) % 4)
        return [int.from_bytes(raw[i:i + 4], "little") for i in range(0, len(raw), 4)]
    if tag == "sum":
        return [sum(map(int, text.split("+")))]
    if tag == "ascii":
        return list(unquote(text).encode())
    return [int(atom, 0) & 0xFFFFFFFF]


def md5_digest(data: bytes, mode: str = "rfc") -> bytes:
    """Computes a 16-byte MD5 digest (`rfc` for standard RFC 1321; `framed` for tail-framed lengths)."""
    if mode not in ("rfc", "framed"):
        raise ValueError(f"unknown digest mode {mode!r}")
    nbits, last = len(data) * 8, len(data) + 8 & ~63
    before, after = (b"", nbits.to_bytes(8, "little")) if mode == "rfc" else (u32(nbits), u32(nbits >> 2 | 1))
    text = (data + b"\x80").ljust(last, b"\0")
    text = text[:last] + (before + text[last:]).ljust(64 - len(after), b"\0") + after
    state = [0x67452301, 0xEFCDAB89, 0x98BADCFE, 0x10325476]
    for at in range(0, len(text), 64):
        w = [int.from_bytes(text[i:i + 4], "little") for i in range(at, at + 64, 4)]
        a, b, c, d = state
        for i in range(64):
            f, g = (((b & c) | (~b & d), i) if i < 16
                    else ((d & b) | (~d & c), (5 * i + 1) & 15) if i < 32
                    else (b ^ c ^ d, (3 * i + 5) & 15) if i < 48
                    else (c ^ (b | ~d), (7 * i) & 15))
            tmp, s = (a + f + MD5_K[i] + w[g]) & 0xFFFFFFFF, MD5_S[i]
            a, b, c, d = d, (b + (tmp << s | tmp >> (32 - s))) & 0xFFFFFFFF, b, c
        state = [old + new & 0xFFFFFFFF for old, new in zip(state, (a, b, c, d))]
    return b"".join(map(u32, state))


class BitWriter:
    """Bytes from numbers of any width, the lowest bit first."""

    def __init__(self) -> None:
        self.buf, self.acc, self.bits = bytearray(), 0, 0

    def write(self, val: int, width: int) -> None:
        self.acc |= (val & ((1 << width) - 1)) << self.bits
        self.bits += width
        while self.bits >= 8:
            self.buf.append(self.acc & 0xFF)
            self.acc >>= 8
            self.bits -= 8

    def write_vbr(self, val: int, width: int) -> None:
        """A number in pieces of `width` bits, whose highest one says that another piece follows."""
        if val < 0:
            raise ValueError(f"negative VBR operand {val}")
        more = 1 << (width - 1)
        while val >= more:
            self.write(val | more, width)
            val >>= width - 1
        self.write(val, width)

    def align32(self) -> None:
        self.write(0, -self.bits % 8)
        self.buf += bytes(-len(self.buf) % 4)


def flat(nodes):
    """The nodes in nested lists of them, in order."""
    for node in nodes:
        if isinstance(node, list):
            yield from flat(node)
        else:
            yield node


class Assembler:
    """Turns nodes into bytes. A string is a literal or a symbol, and a tuple starts with what it is:

    - `rec code operands`, `subblock id width nodes`: a record, and a block, of a bitstream
    - `def symbol table nodes`, `ins symbol table code operands`: a definition, and an instruction, whose symbol
      gets the table's next number
    - `bits nodes`: a whole bitstream; `bytes literals`: one byte for each; any other literal is a 32-bit word
    - `mark name`, `span end start [unit]`: a place, and the distance between two of them
    - `digest mode`: the digest of everything after it"""

    def __init__(self, cfg: dict):
        self.widths, self.relative = cfg["bit_cfg"], cfg["relative"]
        self.base, self.ids, self.counts, self.here = cfg["base"], {}, {}, 0

    def number(self, nodes: list) -> None:
        for node in flat(nodes):
            if node[0] == "subblock":
                self.number(node[3])
            elif node[0] in ("def", "ins") and node[1]:
                self.ids[node[1]] = node[2], self.counts.get(node[2], 0)
                self.counts[node[2]] = self.counts.get(node[2], 0) + 1

    def words(self, atom: str, inside: bool = False) -> list[int]:
        """`table:%symbol` is a symbol's number, `after:%symbol` the next one, and `count:table` how many a table has.
        `%symbol` alone is how the format refers to it: in an instruction, how far back a value is, and else its number
        from the table's base."""
        table, _, symbol = ("", "", atom) if atom.startswith("%") else atom.partition(":")
        if table == "count":
            return [self.counts.get(symbol, 0)]
        if not symbol.startswith("%"):
            return atom_words(atom)
        if symbol not in self.ids:
            raise ValueError(f"undefined symbol {atom!r}")
        home, number = self.ids[symbol]
        if table:
            return [number + (table == "after")]
        return [self.here - number if inside and home == self.relative else number + (home == self.base)]

    def write(self, bits: BitWriter, nodes: list, width: int) -> None:
        """Writes the nodes of a block whose abbreviations have `width` bits."""
        _, enter, leave, plain, id_width, inner_width, op_width = self.widths
        for kind, *node in flat(nodes):
            if kind == "subblock":
                inner = int(node[1])
                bits.write(enter, width)
                bits.write_vbr(int(node[0]), id_width)
                bits.write_vbr(inner, inner_width)
                bits.align32()
                at = len(bits.buf)
                bits.buf += bytes(4)
                self.write(bits, node[2], inner)
                bits.write(leave, inner)
                bits.align32()
                bits.buf[at:at + 4] = u32((len(bits.buf) - at) // 4 - 1)
            elif kind == "def":
                self.write(bits, node[2], width)
            else:
                *_, code, operands = node
                words = [word for each in flat(operands) for word in self.words(each, kind == "ins")]
                bits.write(plain, width)
                for word in (int(code), len(words), *words):
                    bits.write_vbr(word, op_width)
            if kind in ("def", "ins") and node[0] and node[1] == self.relative:
                self.here += 1

    def assemble(self, nodes: list) -> bytes:
        out, marks, spans, seal = bytearray(), {}, [], None
        for node in flat(nodes):
            kind = node[0]
            if isinstance(node, str):
                out += b"".join(u32(word) for word in atom_words(node))
            elif kind == "bytes":
                out += bytes(word for each in flat(node[1]) for word in atom_words(each))
            elif kind == "mark":
                marks[node[1]] = len(out)
            elif kind == "bits":
                self.number(node[1])
                bits = BitWriter()
                self.write(bits, node[1], self.widths[0])
                bits.align32()
                out += bits.buf
            elif kind == "span":
                spans.append((len(out), *node[1:]))
                out += bytes(4)
            else:
                seal = len(out), node[1]
                out += bytes(16)
        for at, end, start, *unit in spans:
            out[at:at + 4] = u32((marks[end] - marks[start]) // int(*unit or "1"))
        if seal:
            out[seal[0]:seal[0] + 16] = md5_digest(bytes(out[seal[0] + 16:]), seal[1])
        return bytes(out)


def written(nodes: list) -> bytes:
    """The nodes as lines. A definition or an instruction is a pattern, in which `#0` is its symbol, `#1` the first
    operand and `#*` all of them. A float with a tag, like `fl32:0.5`, is its bits in hexadecimal digits."""
    lines = []
    for node in flat(nodes):
        _, symbol, _, *text = node if isinstance(node, tuple) else ("", "", "", node)
        pattern, *operands = flat(text)
        lines.append(re.sub(r"#(\d|\*)", lambda spot: ", ".join(operands) if spot[1] == "*"
                            else [symbol, *operands][int(spot[1])], unquote(pattern)))
    return re.sub(r"fl(16|32|64):[-+.\w]+", lambda spot: f"{atom_words(spot[0])[0]:0{int(spot[1]) // 4}X}",
                  "\n".join([*lines, ""])).encode()


def lval_chain(lowerer, lval):
    """Unwraps an extract/conversion lvalue chain into `(cur_ld, conv_ty, steps)`."""
    conv_op = lowerer.cfg.get("conv_lval")
    ext_ops = lowerer.cfg.get("ext_lval", ())
    steps = []
    cur = lval
    while isinstance(cur, list) and cur and cur[0] == "res" and int(cur[1]) in ext_ops:
        steps.append(cur[4])
        cur = cur[3]
    if isinstance(cur, list) and cur and cur[0] == "item":
        cur = element(lowerer, cur)
    conv_ty = None
    if (isinstance(cur, list) and len(cur) > 3 and cur[0] == "res" and int(cur[1]) == conv_op
            and isinstance(cur[3], list) and cur[3] and cur[3][0] == "ld"):
        conv_ty, cur = cur[2], cur[3]
    if not (isinstance(cur, list) and cur and cur[0] == "ld"):
        return None
    return cur, conv_ty, steps


def element(lowerer, node: list) -> list:
    """The read of an array's element, `(item type stored-type pointer stored-pointer array-pointer array index)`,
    whose place in the array it finds. An array that is in no place gets a variable."""
    _, ty, stored, ptr_ty, stored_ptr, array_ptr, values, index = node
    cur, conv_ty, steps = lval_chain(lowerer, values) or (None, None, [])
    if cur is None or lowerer.constant(cur):
        array, conv_ty, steps = variable(lowerer, array_ptr, values), None, []
    else:
        array = lowerer.expr(cur[2])
    at, (op, step_ty) = lowerer.fresh(), (lowerer.cfg[k] for k in ("index_op", "index_type"))
    lowerer.emit_tpl("item", {"$ty": stored_ptr if conv_ty else ptr_ty, "$out": at, "$ptr": array, "steps": [
        *(lowerer.expr(["kon", op, step_ty, step]) for step in reversed(steps)), lowerer.expr(index)]})
    if not conv_ty or stored == ty:
        return ["ld", ty, at]
    return ["res", lowerer.cfg["conv_lval"], ty, ["ld", stored, at]]


def variable(lowerer, ptr_ty: str, value: list) -> str:
    """A variable that holds a value. A constant's is filled once, where the function starts."""
    name, blocks = lowerer.constant(value), lowerer.blocks
    if name in lowerer.tables:
        return lowerer.tables[name]
    out = lowerer.fresh()
    lowerer.emit_tpl("var_loc", {"$vt": ptr_ty, "$vn": out}, lowerer.entry_vars)
    if name:
        lowerer.tables[name], lowerer.blocks = out, [("", lowerer.first)]
    lowerer.emit_tpl("st", {"$ptr": out, "$val": lowerer.expr(value), "$ty": ""})
    lowerer.blocks = blocks
    return out


def made(lowerer, op: int, ty, *ops) -> str:
    """A new value of a type, which an instruction makes from other values."""
    out = lowerer.fresh()
    lowerer.emit_fn(op, [ty, out, *ops])
    return out


def lanes(lowerer, steps: list) -> list:
    return [lowerer.expr(each) if isinstance(each, list) else int(each) for each in reversed(steps)]


def store_chain(lowerer, cur, ptr, conv_ty, steps: list, rval) -> None:
    """Writes `rval` back through an already-evaluated lvalue pointer and step chain."""
    conv_op, val = lowerer.cfg.get("conv_lval"), rval
    if steps:
        old = lowerer.fresh()
        lowerer.emit_tpl("ld", {"$ty": cur[1], "$out": old, "$ptr": ptr})
        if conv_ty:
            old = made(lowerer, conv_op, conv_ty, old)
        val = lowerer.fresh()
        lowerer.emit_tpl("ins_lane", {"$vty": conv_ty or cur[1], "$upd": val, "$val": rval,
                                      "$cur": old, "lanes": steps})
    lowerer.emit_tpl("st", {"$ptr": ptr, "$val": made(lowerer, conv_op, cur[1], val) if conv_ty else val,
                            "$ty": cur[1]})


def mut_lval(lowerer, node: list, as_expr: bool) -> str | int:
    """Single-evaluation read-modify-write for `@mut` calls on lvalues that a function can't take by address."""
    _, ptr_ty, val_ty, var_sym, lval, call_node = node[:6]
    info = lval_chain(lowerer, lval)
    if info is None:
        raise ValueError(f"mut_lval target is not an addressable lvalue: {lval!r}")
    cur, conv_ty, steps = info
    ptr, steps = lowerer.expr(cur[2]), lanes(lowerer, steps)
    if isinstance(call_node, list) and var_sym in call_node:
        v_pos = call_node.index(var_sym)
        call_node = [*call_node[:v_pos + 1], *(lowerer.expr(a) for a in call_node[v_pos + 1:])]
    init_v = lowerer.fresh()
    lowerer.emit_tpl("ld", {"$ty": cur[1], "$out": init_v, "$ptr": ptr})
    if conv_ty:
        init_v = made(lowerer, lowerer.cfg.get("conv_lval"), conv_ty, init_v)
    if steps:
        init_v = made(lowerer, lowerer.cfg["ext_lval"][0], val_ty, init_v, *steps)
    sym = lowerer.bind_local(var_sym)
    lowerer.emit_tpl("var_loc", {"$vt": ptr_ty, "$vn": sym}, lowerer.entry_vars)
    lowerer.emit_tpl("st", {"$ptr": sym, "$val": init_v, "$ty": val_ty})
    res = lowerer.expr(call_node) if as_expr else ""
    if not as_expr:
        lowerer.stmt(call_node)
    mod_v = lowerer.fresh()
    lowerer.emit_tpl("ld", {"$ty": val_ty, "$out": mod_v, "$ptr": sym})
    store_chain(lowerer, cur, ptr, conv_ty, steps, mod_v)
    return res
