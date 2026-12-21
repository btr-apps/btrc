"""Variable-width bitstream writer and checksummed container packer for `@format(bitstream)` targets.

Knows no container or bitcode specification: all block IDs, record codes, magic tags, and chunk
layouts come from the target's `.btrd` templates.
"""

from __future__ import annotations

MD5_S = (7, 12, 17, 22) * 4 + (5, 9, 14, 20) * 4 + (4, 11, 16, 23) * 4 + (6, 10, 15, 21) * 4
MD5_K = (
    0xD76AA478, 0xE8C7B756, 0x242070DB, 0xC1BDCEEE, 0xF57C0FAF, 0x4787C62A, 0xA8304613, 0xFD469501,
    0x698098D8, 0x8B44F7AF, 0xFFFF5BB1, 0x895CD7BE, 0x6B901122, 0xFD987193, 0xA679438E, 0x49B40821,
    0xF61E2562, 0xC040B340, 0x265E5A51, 0xE9B6C7AA, 0xD62F105D, 0x02441453, 0xD8A1E681, 0xE7D3FBC8,
    0x21E1CDE6, 0xC33707D6, 0xF4D50D87, 0x455A14ED, 0xA9E3E905, 0xFCEFA3F8, 0x676F02D9, 0x8D2A4C8A,
    0xFFFA3942, 0x8771F681, 0x6D9D6122, 0xFDE5380C, 0xA4BEEA44, 0x4BDECFA9, 0xF6BB4B60, 0xBEBFBC70,
    0x289B7EC6, 0xEAA127FA, 0xD4EF3085, 0x04881D05, 0xD9D4D039, 0xE6DB99E5, 0x1FA27CF8, 0xC4AC5665,
    0xF4292244, 0x432AFF97, 0xAB9423A7, 0xFC93A039, 0x655B59C3, 0x8F0CCC92, 0xFFEFF47D, 0x85845DD1,
    0x6FA87E4F, 0xFE2CE6E0, 0xA3014314, 0x4E0811A1, 0xF7537E82, 0xBD3AF235, 0x2AD7D2BB, 0xEB86D391,
)


def u32(val: int) -> bytes:
    return (val & 0xFFFFFFFF).to_bytes(4, "little")


def container_md5(data: bytes) -> bytes:
    """Computes the 16-byte container MD5 digest with tail bit-length framing over `data`."""
    n = len(data)
    h0, h1, h2, h3 = 0x67452301, 0xEFCDAB89, 0x98BADCFE, 0x10325476

    def step(blk: bytes) -> None:
        nonlocal h0, h1, h2, h3
        w = [int.from_bytes(blk[i:i + 4], "little") for i in range(0, 64, 4)]
        a, b, c, d = h0, h1, h2, h3
        for i in range(64):
            if i < 16:
                f, g = (b & c) | (~b & d), i
            elif i < 32:
                f, g = (d & b) | (~d & c), (5 * i + 1) & 15
            elif i < 48:
                f, g = b ^ c ^ d, (3 * i + 5) & 15
            else:
                f, g = c ^ (b | ~d), (7 * i) & 15
            tmp = (a + f + MD5_K[i] + w[g]) & 0xFFFFFFFF
            s = MD5_S[i]
            rot = ((tmp << s) | (tmp >> (32 - s))) & 0xFFFFFFFF
            a, b, c, d = d, (b + rot) & 0xFFFFFFFF, b, c
        h0, h1, h2, h3 = (h0 + a) & 0xFFFFFFFF, (h1 + b) & 0xFFFFFFFF, (h2 + c) & 0xFFFFFFFF, (h3 + d) & 0xFFFFFFFF

    full = n & ~63
    for off in range(0, full, 64):
        step(data[off:off + 64])
    tail, rem = data[full:], n - full
    if rem >= 56:
        step(tail + b"\x80" + b"\x00" * (63 - rem))
        step(u32(n * 8) + b"\x00" * 56 + u32((n >> 2) | 1))
    else:
        step(tail + b"\x80" + b"\x00" * (55 - rem) + u32(n * 8) + u32((n >> 2) | 1))
    return u32(h0) + u32(h1) + u32(h2) + u32(h3)


class BitWriter:
    """Variable-width LSB-first bitstream writer supporting nested 32-bit-aligned subblocks."""

    def __init__(self) -> None:
        self.buf = bytearray()
        self.acc = 0
        self.bits = 0
        self.stack: list[tuple[int, int]] = [(2, -1)]

    def write_bits(self, val: int, width: int) -> None:
        self.acc |= (val & ((1 << width) - 1)) << self.bits
        self.bits += width
        while self.bits >= 8:
            self.buf.append(self.acc & 0xFF)
            self.acc >>= 8
            self.bits -= 8

    def write_vbr(self, val: int, width: int) -> None:
        mask, cont = (1 << (width - 1)) - 1, 1 << (width - 1)
        while val > mask:
            self.write_bits((val & mask) | cont, width)
            val >>= width - 1
        self.write_bits(val, width)

    def align32(self) -> None:
        if self.bits:
            self.buf.append(self.acc & 0xFF)
            self.acc = self.bits = 0
        while len(self.buf) & 3:
            self.buf.append(0)

    def enter_subblock(self, block_id: int, abbrev_w: int) -> None:
        self.write_bits(1, self.stack[-1][0])
        self.write_vbr(block_id, 8)
        self.write_vbr(abbrev_w, 4)
        self.align32()
        patch = len(self.buf)
        self.buf.extend(b"\x00\x00\x00\x00")
        self.stack.append((abbrev_w, patch))

    def end_subblock(self) -> None:
        abw, patch = self.stack.pop()
        self.write_bits(0, abw)
        self.align32()
        self.buf[patch:patch + 4] = u32((len(self.buf) - patch - 4) // 4)

    def emit_record(self, code: int, ops: list[int]) -> None:
        self.write_bits(3, self.stack[-1][0])
        self.write_vbr(code, 6)
        self.write_vbr(len(ops), 6)
        for op in ops:
            self.write_vbr(op, 6)

    def raw_word(self, word: int) -> None:
        self.align32()
        self.buf.extend(u32(word))


def encode_bitstream(forms: list, atom_words, unquote) -> bytes:
    """Encodes `(pack ...)`, `(chunk ...)`, `(sub ...)`, `(rec ...)`, `(raw ...)` forms to bytes."""
    sections: dict[int, list] = {}
    seen_once: set[str] = set()
    packs: list = []

    def collect(form):
        if not isinstance(form, list) or not form:
            return form
        head = form[0]
        if head == "sec":
            sec_id = int(form[1])
            for sub in form[2:]:
                if (cleaned := collect(sub)) is not None:
                    sections.setdefault(sec_id, []).append(cleaned)
            return None
        if head == "once":
            key, sec_id = unquote(form[1]), int(form[2])
            if key not in seen_once:
                seen_once.add(key)
                for sub in form[3:]:
                    if (cleaned := collect(sub)) is not None:
                        sections.setdefault(sec_id, []).append(cleaned)
            return None
        out = [head, *(c for sub in form[1:] if (c := collect(sub)) is not None)]
        if head == "pack":
            packs.append(out)
        return out

    cleaned_forms = [c for f in forms if (c := collect(f)) is not None]

    def count_recs(nodes: list) -> int:
        total = 0
        for n in nodes:
            if isinstance(n, list) and n:
                if n[0] == "rec":
                    total += 1
                elif n[0] in ("seq", "def_sym"):
                    total += count_recs(n[2:] if n[0] == "def_sym" else n[1:])
                elif n[0] == "emit_sec":
                    total += count_recs(sections.get(int(n[1]), []))
        return total

    def emit_nodes(bw: BitWriter, nodes: list, sym_idx: dict[str, int], rec_no: list[int]) -> None:
        for node in nodes:
            if not isinstance(node, list) or not node:
                continue
            h = node[0]
            if h == "sub":
                bw.enter_subblock(int(node[1]), int(node[2]))
                emit_nodes(bw, node[3:], sym_idx, [0])
                bw.end_subblock()
            elif h == "emit_sec":
                emit_nodes(bw, sections.get(int(node[1]), []), sym_idx, rec_no)
            elif h == "def_sym":
                sym_idx[node[1]] = rec_no[0]
                emit_nodes(bw, node[2:], sym_idx, rec_no)
            elif h == "rec":
                code, ops = int(node[1]), []
                for a in node[2:]:
                    if isinstance(a, str) and a.startswith("$cnt:"):
                        ops.append(count_recs(sections.get(int(a[5:]), [])))
                    elif isinstance(a, str) and a.startswith("%"):
                        ops.append(sym_idx.setdefault(a, len(sym_idx)))
                    else:
                        ops.extend(atom_words(a))
                bw.emit_record(code, ops)
                rec_no[0] += 1
            elif h == "raw":
                for a in node[1:]:
                    for w in atom_words(a):
                        bw.raw_word(int(w))
            elif h == "seq":
                emit_nodes(bw, node[1:], sym_idx, rec_no)
            elif h == "once" and (key := unquote(node[1])) not in seen_once:
                seen_once.add(key)
                emit_nodes(bw, node[2:], sym_idx, rec_no)

    def build_chunk(node: list) -> tuple[bytes, bytes]:
        tag = unquote(node[1]).encode("ascii")[:4].ljust(4, b"\x00")
        hdr_words = [w for s in node[2:] if isinstance(s, list) and s and s[0] == "hdr" for w in s[1:]]
        bc_nodes = [s for s in node[2:] if not (isinstance(s, list) and s and s[0] == "hdr")]
        bw = BitWriter()
        emit_nodes(bw, bc_nodes, {}, [0])
        bw.align32()
        bc = bytes(bw.buf)
        if not hdr_words:
            return tag, bc
        total_dwords = (len(hdr_words) * 4 + len(bc)) // 4
        hdr = b"".join(u32(len(bc) if w == "$bc_size" else total_dwords if w == "$dxil_dwords"
                           else atom_words(w)[0]) for w in hdr_words)
        return tag, hdr + bc

    if not packs:
        bw = BitWriter()
        emit_nodes(bw, cleaned_forms, {}, [0])
        bw.align32()
        return bytes(bw.buf)
    p = packs[-1]
    magic, ver = unquote(p[1]).encode("ascii")[:4].ljust(4, b"\x00"), int(p[2], 0)
    use_md5 = len(p) > 3 and p[3] == "md5"
    parts = [build_chunk(c) for c in p[4 if use_md5 else 3:] if isinstance(c, list) and c and c[0] == "chunk"]
    hdr_size = 32 + 4 * len(parts)
    offsets, off, body = [], hdr_size, bytearray()
    for tag, payload in parts:
        offsets.append(off)
        body.extend(tag + u32(len(payload)) + payload)
        off += 8 + len(payload)
    tail = u32(ver) + u32(hdr_size + len(body)) + u32(len(parts)) + b"".join(u32(o) for o in offsets) + bytes(body)
    return magic + (container_md5(tail) if use_md5 else b"\x00" * 16) + tail
