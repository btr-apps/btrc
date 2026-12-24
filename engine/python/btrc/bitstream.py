"""Bitstream writer, literal packer, MD5 digest, and container packer for `@format(bitstream)`.

Knows no container or bitcode specification: all bitstream widths, subblock/record control codes,
container fields, magic tags, and checksum modes come from the target's `.btrd` templates.
"""

from __future__ import annotations

import array
import sys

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


def unquote(atom: str) -> str:
    return atom[1:-1].replace('\\"', '"').replace("\\\\", "\\") if atom.startswith('"') else atom


def pack_flt(fmt: str, val: float) -> int:
    arr = array.array(fmt, [val])
    if sys.byteorder == "big":
        arr.byteswap()
    return int.from_bytes(arr.tobytes(), "little")


def pack_f16(val: float) -> int:
    bits = pack_flt("d", val)
    sign, exp, mant = (bits >> 48) & 0x8000, ((bits >> 52) & 0x7FF) - 1023, bits & 0xFFFFFFFFFFFFF
    if exp == 1024:
        return sign | (0x7C00 if mant == 0 else 0x7E00 | (mant >> 42))
    if exp > 15:
        return sign | 0x7C00
    if exp < -25:
        return sign
    if exp < -14:
        m, sh = mant | (1 << 52), 28 - exp
        q, rem, half = m >> sh, m & ((1 << sh) - 1), 1 << (sh - 1)
        return sign | (q + (1 if rem > half or (rem == half and (q & 1)) else 0))
    q, rem = mant >> 42, mant & ((1 << 42) - 1)
    q += 1 if rem > (1 << 41) or (rem == (1 << 41) and (q & 1)) else 0
    he = exp + 15 + (1 if q == 0x400 else 0)
    return sign | (0x7C00 if he >= 31 else (he << 10) | (q & 0x3FF))


def atom_words(atom: str) -> list[int | str]:
    """Converts one literal or tagged atom into integer word(s) or symbol/placeholder strings."""
    if atom.startswith(("%", "$")) or (":" in atom and atom.partition(":")[2].startswith("%")):
        return [atom]
    if atom.startswith("fl32:"):
        return [pack_flt("f", float(atom[5:]))]
    if atom.startswith("fl16:"):
        return [pack_f16(float(atom[5:]))]
    if atom.startswith("fl64:"):
        raw = pack_flt("d", float(atom[5:]))
        return [raw & 0xFFFFFFFF, (raw >> 32) & 0xFFFFFFFF]
    if atom.startswith("fl64w:"):
        return [pack_flt("d", float(atom[6:]))]
    if atom.startswith("w64:"):
        v = int(atom[4:], 0) & 0xFFFFFFFFFFFFFFFF
        return [v & 0xFFFFFFFF, (v >> 32) & 0xFFFFFFFF]
    if atom.startswith("svbr:"):
        v = int(atom[5:], 0)
        v = v - (1 << 64) if v >= (1 << 63) else v
        return [1 if v == -(1 << 63) else (v << 1 if v >= 0 else ((-v) << 1) | 1)]
    if atom.startswith("zstr:"):
        raw = unquote(atom[5:]).encode("utf-8") + b"\x00"
        raw += b"\x00" * ((4 - len(raw) % 4) % 4)
        return [int.from_bytes(raw[i:i + 4], "little") for i in range(0, len(raw), 4)]
    if atom.startswith("ascii:"):
        return list(unquote(atom[6:]).encode("utf-8"))
    return [int(atom, 0) & 0xFFFFFFFF]


def md5_digest(data: bytes, mode: str = "rfc") -> bytes:
    """Computes a 16-byte MD5 digest (`rfc` for standard RFC 1321; `framed` for tail-framed lengths)."""
    n, nbits = len(data), len(data) * 8
    h0, h1, h2, h3 = 0x67452301, 0xEFCDAB89, 0x98BADCFE, 0x10325476

    def step(blk: bytes) -> None:
        nonlocal h0, h1, h2, h3
        w = [int.from_bytes(blk[i:i + 4], "little") for i in range(0, 64, 4)]
        a, b, c, d = h0, h1, h2, h3
        for i in range(64):
            f, g = (((b & c) | (~b & d), i) if i < 16
                    else ((d & b) | (~d & c), (5 * i + 1) & 15) if i < 32
                    else (b ^ c ^ d, (3 * i + 5) & 15) if i < 48
                    else (c ^ (b | ~d), (7 * i) & 15))
            tmp, s = (a + f + MD5_K[i] + w[g]) & 0xFFFFFFFF, MD5_S[i]
            a, b, c, d = d, (b + (((tmp << s) | (tmp >> (32 - s))) & 0xFFFFFFFF)) & 0xFFFFFFFF, b, c
        h0, h1, h2, h3 = (h0 + a) & 0xFFFFFFFF, (h1 + b) & 0xFFFFFFFF, (h2 + c) & 0xFFFFFFFF, (h3 + d) & 0xFFFFFFFF

    full = n & ~63
    for off in range(0, full, 64):
        step(data[off:off + 64])
    tail, rem = data[full:], n - full
    if mode == "framed":
        tag = ((nbits >> 2) | 1) & 0xFFFFFFFF
        if rem >= 56:
            step(tail + b"\x80" + b"\x00" * (63 - rem))
            step(u32(nbits) + b"\x00" * 56 + u32(tag))
        else:
            step(u32(nbits) + tail + b"\x80" + b"\x00" * (55 - rem) + u32(tag))
    elif mode == "rfc":
        if rem >= 56:
            step(tail + b"\x80" + b"\x00" * (63 - rem))
            step(b"\x00" * 56 + nbits.to_bytes(8, "little"))
        else:
            step(tail + b"\x80" + b"\x00" * (55 - rem) + nbits.to_bytes(8, "little"))
    else:
        raise ValueError(f"unknown digest mode {mode!r}")
    return u32(h0) + u32(h1) + u32(h2) + u32(h3)


class BitWriter:
    """Variable-width LSB-first bitstream writer configured from target `.btrd` parameters."""

    def __init__(self, cfg: tuple[int, ...]) -> None:
        if len(cfg) != 7:
            raise ValueError("bit_cfg expects 7 integers: init_abw enter end unabbrev blk_vbr abw_vbr rec_vbr")
        init_abw, self.enter_c, self.end_c, self.unab_c, self.blk_w, self.abw_w, self.rec_w = cfg
        self.buf, self.acc, self.bits, self.stack = bytearray(), 0, 0, [(init_abw, -1)]

    def write_bits(self, val: int, width: int) -> None:
        self.acc |= (val & ((1 << width) - 1)) << self.bits
        self.bits += width
        while self.bits >= 8:
            self.buf.append(self.acc & 0xFF)
            self.acc >>= 8
            self.bits -= 8

    def write_vbr(self, val: int, width: int) -> None:
        if val < 0:
            raise ValueError(f"negative VBR operand {val}")
        mask, cont = (1 << (width - 1)) - 1, 1 << (width - 1)
        while val > mask:
            self.write_bits((val & mask) | cont, width)
            val >>= width - 1
        self.write_bits(val, width)

    def align32(self) -> None:
        if self.bits:
            self.buf.append(self.acc & 0xFF)
            self.acc = self.bits = 0
        self.buf.extend(b"\x00" * ((-len(self.buf)) & 3))

    def enter_subblock(self, block_id: int, abbrev_w: int) -> None:
        self.write_bits(self.enter_c, self.stack[-1][0])
        self.write_vbr(block_id, self.blk_w)
        self.write_vbr(abbrev_w, self.abw_w)
        self.align32()
        self.stack.append((abbrev_w, len(self.buf)))
        self.buf.extend(b"\x00\x00\x00\x00")

    def end_subblock(self) -> None:
        abw, patch = self.stack.pop()
        self.write_bits(self.end_c, abw)
        self.align32()
        self.buf[patch:patch + 4] = u32((len(self.buf) - patch - 4) // 4)

    def emit_record(self, code: int, ops: list[int]) -> None:
        self.write_bits(self.unab_c, self.stack[-1][0])
        self.write_vbr(code, self.rec_w)
        self.write_vbr(len(ops), self.rec_w)
        for op in ops:
            self.write_vbr(op, self.rec_w)

    def raw_word(self, word: int) -> None:
        self.align32()
        self.buf.extend(u32(word))


def pack_bitstream(lowerer) -> bytes:
    """Packs lowered sections, functions, and declarative `(container ...)` forms into bytes."""
    bit_cfg = tuple(lowerer.cfg.get("bit_cfg", ()))
    if not bit_cfg:
        raise ValueError("bitstream target requires (cfg (bit_cfg ...))")
    sections, tables, counts = lowerer.raw_sections, {}, {}

    def precount(nodes: list) -> None:
        for n in nodes:
            if not isinstance(n, list) or not n:
                continue
            h = n[0]
            if h == "def_id":
                tbl = tables.setdefault(n[1], {})
                if n[2] not in tbl:
                    tbl[n[2]] = counts.get(n[1], 0)
                    counts[n[1]] = counts.get(n[1], 0) + 1
                precount(n[3:])
            elif h == "emit_sec":
                precount(sections.get(int(n[1]), []))
            elif h in ("sub", "seq"):
                precount(n[3:] if h == "sub" else n[1:])

    def resolve_op(atom, fn_vals: dict[str, int], cur_id: int, blks: dict[str, int]) -> list[int]:
        if isinstance(atom, int):
            return [atom]
        if atom.startswith("$cnt:"):
            return [counts.get(atom[5:], 0)]
        if atom.startswith("$prop:"):
            return [lowerer.prop_value(atom[6:])]
        if atom.startswith("rel:"):
            if atom[4:] not in fn_vals:
                raise ValueError(f"undefined relative value symbol {atom[4:]!r}")
            return [cur_id - fn_vals[atom[4:]]]
        if atom.startswith("blk:"):
            if atom[4:] not in blks:
                raise ValueError(f"undefined block label {atom[4:]!r}")
            return [blks[atom[4:]]]
        if ":" in atom:
            pfx, _, rest = atom.partition(":")
            bias = 1 if pfx.endswith("1") and pfx[:-1] in tables else 0
            tbl = pfx[:-1] if bias else pfx
            if tbl in tables and rest.startswith("%"):
                if rest not in tables[tbl]:
                    raise ValueError(f"undefined {tbl} symbol {rest!r}")
                return [tables[tbl][rest] + bias]
        if atom.startswith("%"):
            for tbl_map in tables.values():
                if atom in tbl_map:
                    return [tbl_map[atom]]
            raise ValueError(f"undefined symbol {atom!r}")
        return [int(w) for w in atom_words(atom)]

    def emit_proc(bw: BitWriter, proc: dict) -> None:
        fn_vals, cur_id = dict(tables.get("val", {})), counts.get("val", 0)
        for p_sym in proc["params"]:
            fn_vals[p_sym] = cur_id
            cur_id += 1
        blks = {lbl: idx for idx, (lbl, _) in enumerate(proc["blocks"])}
        bw.enter_subblock(proc["blk_id"], proc["abw"])
        bw.emit_record(proc["decl_code"], [len(proc["blocks"])])
        for _, instrs in proc["blocks"]:
            for out_sym, code, ops in instrs:
                bw.emit_record(code, [w for a in ops for w in resolve_op(a, fn_vals, cur_id, blks)])
                if out_sym is not None:
                    fn_vals[out_sym] = cur_id
                    cur_id += 1
        bw.end_subblock()

    def emit_nodes(bw: BitWriter, nodes: list) -> None:
        val_tbl = tables.get("val", {})
        for node in nodes:
            if not isinstance(node, list) or not node:
                continue
            h = node[0]
            if h == "sub":
                bw.enter_subblock(int(node[1]), int(node[2]))
                emit_nodes(bw, node[3:])
                bw.end_subblock()
            elif h == "emit_sec":
                emit_nodes(bw, sections.get(int(node[1]), []))
            elif h in ("def_id", "seq"):
                emit_nodes(bw, node[3:] if h == "def_id" else node[1:])
            elif h == "proc_ref":
                emit_proc(bw, lowerer.procs[int(node[1])])
            elif h == "rec":
                flat = [x for a in node[2:] for x in (sections.get(int(a[1]), [])
                        if isinstance(a, list) and a and a[0] == "emit_ops" else [a])]
                bw.emit_record(int(node[1]), [w for a in flat for w in resolve_op(a, val_tbl, 0, {})])
            elif h == "raw":
                for a in node[1:]:
                    for w in resolve_op(a, val_tbl, 0, {}):
                        bw.raw_word(w)

    def build_stream(nodes: list) -> bytes:
        tables.clear()
        counts.clear()
        precount(nodes)
        bw = BitWriter(bit_cfg)
        emit_nodes(bw, nodes)
        bw.align32()
        return bytes(bw.buf)

    def build_part(node: list) -> tuple[bytes, bytes]:
        tag = unquote(node[1]).encode("ascii")[:4].ljust(4, b"\x00")
        hdr_words = [w for s in node[2:] if isinstance(s, list) and s and s[0] == "hdr" for w in s[1:]]
        body = build_stream([s for s in node[2:] if not (isinstance(s, list) and s and s[0] == "hdr")])
        if not hdr_words:
            return tag, body
        pwords = (len(hdr_words) * 4 + len(body)) // 4
        hdr = bytearray()
        for w in hdr_words:
            val = (len(body) if w == "$body_bytes" else pwords if w == "$part_words"
                   else lowerer.prop_value(w[6:]) if isinstance(w, str) and w.startswith("$prop:")
                   else int(atom_words(w)[0]))
            hdr.extend(u32(val))
        return tag, bytes(hdr) + body

    if not lowerer.containers:
        return build_stream(lowerer.top_forms)
    cont = lowerer.containers[-1]
    parts = [build_part(n) for n in cont[1:] if isinstance(n, list) and n and n[0] == "part"]
    fields = [n for n in cont[1:] if isinstance(n, list) and n and n[0] != "part"]
    hdr_size = sum(4 if f[0] in ("word_tag", "word", "word_total", "word_parts")
                   else int(f[2]) if f[0] == "digest"
                   else 4 * len(parts) if f[0] == "part_offsets" else -1 for f in fields)
    if any(f[0] not in ("word_tag", "word", "word_total", "word_parts", "digest", "part_offsets") for f in fields):
        raise ValueError("unknown container field")
    offsets, off, body = [], hdr_size, bytearray()
    for tag, payload in parts:
        offsets.append(off)
        body.extend(tag + u32(len(payload)) + payload)
        off += 8 + len(payload)
    total_bytes, prefix, suffix, digest_info = hdr_size + len(body), bytearray(), bytearray(), None
    for f in fields:
        h = f[0]
        if h == "digest":
            digest_info = (f[1], int(f[2]))
            continue
        dst = prefix if digest_info is None else suffix
        if h == "word_tag":
            dst.extend(unquote(f[1]).encode("ascii")[:4].ljust(4, b"\x00"))
        elif h == "word":
            dst.extend(u32(lowerer.prop_value(f[1][6:]) if f[1].startswith("$prop:") else int(atom_words(f[1])[0])))
        elif h == "word_total":
            dst.extend(u32(total_bytes))
        elif h == "word_parts":
            dst.extend(u32(len(parts)))
        elif h == "part_offsets":
            for o in offsets:
                dst.extend(u32(o))
    tail = bytes(suffix) + bytes(body)
    if digest_info is None:
        return bytes(prefix) + tail
    dig = b"\x00" * digest_info[1] if digest_info[0] == "none" else md5_digest(tail, digest_info[0])
    if len(dig) != digest_info[1]:
        raise ValueError(f"digest length {len(dig)} != declared {digest_info[1]}")
    return bytes(prefix) + dig + tail


def lval_chain(lowerer, lval):
    """Unwraps an extract/conversion lvalue chain into `(cur_ld, conv_ty, steps)`."""
    conv_op = lowerer.cfg.get("conv_lval")
    ext_ops = lowerer.cfg.get("ext_lval", ())
    steps = []
    cur = lval
    while isinstance(cur, list) and cur and cur[0] in ("res", "op") and int(cur[1]) in ext_ops:
        s_i = 3 if cur[0] == "res" else 2
        idx = cur[s_i + 1]
        steps.append((int(cur[1]), idx[1] if isinstance(idx, list) and idx and idx[0] == "rel" else idx))
        nxt = cur[s_i]
        cur = nxt[1] if isinstance(nxt, list) and nxt and nxt[0] == "rel" else nxt
    conv_ty = None
    if (isinstance(cur, list) and len(cur) > 3 and cur[0] == "res" and int(cur[1]) == conv_op
            and isinstance(cur[3], list) and cur[3] and cur[3][0] == "ld"):
        conv_ty, cur = cur[2], cur[3]
    if not (isinstance(cur, list) and cur and cur[0] == "ld"):
        return None
    return cur, conv_ty, steps


def store_chain(lowerer, cur, ptr, conv_ty, eval_steps, rval) -> None:
    """Writes `rval` back through an already-evaluated lvalue pointer and step chain."""
    conv_op = lowerer.cfg.get("conv_lval")
    ext_ops = lowerer.cfg.get("ext_lval", ())
    if not eval_steps:
        if conv_ty:
            cv = lowerer.fresh()
            lowerer.emit_fn(conv_op, [cur[1], cv, rval], out_sym=cv)
            rval = cv
        lowerer.emit_tpl("st", {"$ptr": ptr, "$val": rval, "$ty": cur[1]})
        return
    cur_v = lowerer.fresh()
    lowerer.emit_tpl("ld", {"$ty": cur[1], "$out": cur_v, "$ptr": ptr}, out_sym=cur_v)
    if len(ext_ops) == 1 and "ins_lane" in lowerer.tpl:
        if conv_ty:
            log = lowerer.fresh()
            lowerer.emit_fn(conv_op, [conv_ty, log, cur_v], out_sym=log)
            cur_v = log
        val = lowerer.fresh()
        lowerer.emit_tpl("ins_lane", {"$vty": conv_ty or cur[1], "$upd": val, "$val": rval,
                                      "$cur": cur_v, "lanes": [ix for _, ix, _ in eval_steps]}, out_sym=val)
        if conv_ty:
            back = lowerer.fresh()
            lowerer.emit_fn(conv_op, [cur[1], back, val], out_sym=back)
            val = back
    else:
        stack, val = [], rval
        for pos, (op, iv, is_dyn) in enumerate(eval_steps):
            stack.append((cur_v, op, iv))
            if pos + 1 < len(eval_steps):
                nxt = lowerer.fresh()
                lowerer.emit_fn(op, [f"rel:{cur_v}", f"rel:{iv}" if is_dyn else iv], out_sym=nxt)
                cur_v = nxt
        for parent_v, op, iv in reversed(stack):
            nxt = lowerer.fresh()
            lowerer.emit_tpl("vec_ins" if op == ext_ops[0] else "agg_ins",
                             {"$acc": parent_v, "$elt": val, "$ik": iv, "$i": iv, "$out": nxt}, out_sym=nxt)
            val = nxt
    lowerer.emit_tpl("st", {"$ptr": ptr, "$val": val, "$ty": cur[1]})


def mut_lval(lowerer, node: list, as_expr: bool) -> str | int:
    """Single-evaluation read-modify-write for `@mut` calls on GPU lvalues (`SPIR-V` and `DXIL`)."""
    ptr_ty = node[1]
    val_ty = node[2]
    var_sym = node[3]
    lval = node[4]
    call_node = node[5]
    conv_op = lowerer.cfg.get("conv_lval")
    ext_ops = lowerer.cfg.get("ext_lval", ())
    info = lval_chain(lowerer, lval)
    if info is None:
        raise ValueError(f"mut_lval target is not an addressable lvalue: {lval!r}")
    cur, conv_ty, steps = info
    ptr = lowerer.expr(cur[2])
    eval_steps = [(op, lowerer.expr(ix) if isinstance(ix, list) else int(ix), isinstance(ix, list))
                  for op, ix in reversed(steps)]
    if isinstance(call_node, list) and var_sym in call_node:
        v_pos = call_node.index(var_sym)
        call_node = [*call_node[:v_pos + 1], *(lowerer.expr(a) for a in call_node[v_pos + 1:])]
    init_v = lowerer.fresh()
    lowerer.emit_tpl("ld", {"$ty": cur[1], "$out": init_v, "$ptr": ptr}, out_sym=init_v)
    if conv_ty:
        log = lowerer.fresh()
        lowerer.emit_fn(conv_op, [conv_ty, log, init_v], out_sym=log)
        init_v = log
    if eval_steps:
        if len(ext_ops) == 1:
            nxt = lowerer.fresh()
            lowerer.emit_fn(ext_ops[0], [val_ty, nxt, init_v, *[ix for _, ix, _ in eval_steps]], out_sym=nxt)
            init_v = nxt
        else:
            for op, iv, is_dyn in eval_steps:
                nxt = lowerer.fresh()
                lowerer.emit_fn(op, [f"rel:{init_v}", f"rel:{iv}" if is_dyn else iv], out_sym=nxt)
                init_v = nxt
    sym = lowerer.bind_local(var_sym)
    lowerer.emit_tpl("var_loc", {"$vt": ptr_ty, "$vn": sym, "$et": ptr_ty}, lowerer.entry_vars, out_sym=sym)
    lowerer.emit_tpl("st", {"$ptr": sym, "$val": init_v, "$ty": val_ty})
    res = lowerer.expr(call_node) if as_expr else ""
    if not as_expr:
        lowerer.stmt(call_node)
    mod_v = lowerer.fresh()
    lowerer.emit_tpl("ld", {"$ty": val_ty, "$out": mod_v, "$ptr": sym}, out_sym=mod_v)
    store_chain(lowerer, cur, ptr, conv_ty, eval_steps, mod_v)
    return res
