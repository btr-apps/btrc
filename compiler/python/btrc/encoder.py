"""Data-driven binary encoder for targets marked with `@format(words)` or `@format(bitstream)`.

Knows no shader language, instruction set, or container specification: all opcode numbers, section
indices, magic words, block IDs, record codes, and container tags come from the target's `.btrd`
templates as S-expression assembly text emitted by `code_generator.Writer`.
"""

from __future__ import annotations

import array
import re
import sys

from .bitstream import container_md5, encode_bitstream  # noqa: F401

TOKEN = re.compile(r'\s*(?:;[^\n]*\n?)*([()]|(?:[A-Za-z0-9_]+:)?"(?:[^"\\]|\\.)*"|[^\s()"]+)')


def parse_sexp(text: str) -> list:
    """Parses S-expression assembly forms into nested Python lists and atoms."""
    stack: list[list] = [[]]
    for m in TOKEN.finditer(text):
        tok = m.group(1)
        if tok == "(":
            nxt: list = []
            stack[-1].append(nxt)
            stack.append(nxt)
        elif tok == ")":
            if len(stack) > 1:
                stack.pop()
        else:
            stack[-1].append(tok)
    return stack[0]


def unquote(atom: str) -> str:
    return atom[1:-1].replace('\\"', '"').replace("\\\\", "\\") if atom.startswith('"') else atom


def pack_f32(val: float) -> int:
    arr = array.array("f", [val])
    if sys.byteorder == "big":
        arr.byteswap()
    return int.from_bytes(arr.tobytes(), "little")


def pack_f64(val: float) -> tuple[int, int]:
    arr = array.array("d", [val])
    if sys.byteorder == "big":
        arr.byteswap()
    raw = arr.tobytes()
    return int.from_bytes(raw[:4], "little"), int.from_bytes(raw[4:], "little")


def pack_f16(val: float) -> int:
    bits = pack_f32(val)
    sign, exp, mant = (bits >> 16) & 0x8000, ((bits >> 23) & 0xFF) - 127, bits & 0x7FFFFF
    if exp == 128:
        return sign | (0x7C00 if mant == 0 else 0x7E00 | (mant >> 13))
    if exp > 15:
        return sign | 0x7C00
    if exp < -25:
        return sign
    if exp < -14:
        m, sh = mant | 0x800000, -1 - exp
        q, rem, half = m >> sh, m & ((1 << sh) - 1), 1 << (sh - 1)
        return sign | (q + (1 if rem > half or (rem == half and (q & 1)) else 0))
    q, rem = mant >> 13, mant & 0x1FFF
    if rem > 0x1000 or (rem == 0x1000 and (q & 1)):
        q += 1
    he = exp + 15
    if q == 0x400:
        q, he = 0, he + 1
    return sign | (0x7C00 if he >= 31 else (he << 10) | q)


def atom_words(atom: str) -> list[int | str]:
    """Converts one literal or tagged atom into 32-bit word values or `%sym`/`$var` placeholders."""
    if atom.startswith(("%", "$")):
        return [atom]
    if atom.startswith("fl32:"):
        return [pack_f32(float(atom[5:]))]
    if atom.startswith("fl16:"):
        return [pack_f16(float(atom[5:]))]
    if atom.startswith("fl64:"):
        return list(pack_f64(float(atom[5:])))
    if atom.startswith("zstr:"):
        raw = unquote(atom[5:]).encode("utf-8") + b"\x00"
        raw += b"\x00" * ((4 - len(raw) % 4) % 4)
        return [int.from_bytes(raw[i:i + 4], "little") for i in range(0, len(raw), 4)]
    if atom.startswith("ascii:"):
        return list(unquote(atom[6:]).encode("utf-8"))
    return [int(atom, 16 if atom.startswith(("0x", "-0x")) else 10) & 0xFFFFFFFF]


class WordsLowerer:
    """Target-configured SSA and structured control-flow lowerer for `@format(words)` targets."""

    def __init__(self, forms: list):
        self.cfg: dict[str, int] = {}
        self.header: list[int | str] = []
        self.sections: dict[int, list[tuple[int, list]]] = {}
        self.seen_once: set[str] = set()
        self.globals: set[str] = set()
        self.proc_refs: dict[str, set[str]] = {}
        self.proc_calls: dict[str, set[str]] = {}
        self.entries: list[tuple[int, int, list, str]] = []
        self.seq = 0
        self.cur_proc = ""
        self.entry_vars: list[tuple[int, list]] = []
        self.body: list[tuple[int, list]] = []
        self.term = False
        self.loops: list[tuple[str, str]] = []
        self.env: dict[str, str] = {}
        for form in forms:
            self.top(form)

    def fresh(self, prefix: str = "%_r") -> str:
        self.seq += 1
        return f"{prefix}{self.seq}"

    def add(self, sec: int, op: int, ops: list) -> None:
        self.sections.setdefault(sec, []).append((op, ops))

    def emit_fn(self, op: int, ops: list) -> None:
        if not self.term:
            self.body.append((op, ops))
            if op in (self.cfg.get("op_br"), self.cfg.get("op_brc"), self.cfg.get("op_ret"),
                      self.cfg.get("op_retv"), self.cfg.get("op_kill"), self.cfg.get("op_unreach")):
                self.term = True

    def top(self, form) -> None:
        if not isinstance(form, list) or not form:
            return
        head = form[0]
        if head == "cfg":
            for pair in form[1:]:
                k, _, v = pair.partition("=")
                self.cfg[k] = int(v, 0)
        elif head == "raw":
            for a in form[1:]:
                self.header.extend(atom_words(a))
        elif head == "sec":
            for sub in form[2:]:
                self.top_in(int(form[1]), sub)
        elif head == "once":
            key, sec_id = unquote(form[1]), int(form[2])
            if key not in self.seen_once:
                self.seen_once.add(key)
                for sub in form[3:]:
                    self.top_in(sec_id, sub)
        elif head == "var_glb":
            sec_id, op, ty, sym, sc = int(form[1]), int(form[2]), form[3], form[4], int(form[5])
            self.globals.add(sym)
            if sym not in self.seen_once:
                self.seen_once.add(sym)
                self.add(sec_id, op, [ty, sym, sc])
        elif head == "ent":
            sec_id, op, model, fn_sym = int(form[1]), int(form[2]), int(form[3]), form[4]
            self.entries.append((sec_id, op, [model, fn_sym, *atom_words(form[5])], fn_sym))
        elif head == "proc":
            self.lower_proc(form)
        elif head == "seq":
            for sub in form[1:]:
                self.top(sub)

    def top_in(self, sec_id: int, form) -> None:
        if not isinstance(form, list) or not form:
            return
        if form[0] == "ins":
            self.add(sec_id, int(form[1]), [w for a in form[2:] for w in atom_words(a)])
        elif form[0] == "once" and (key := unquote(form[1])) not in self.seen_once:
            self.seen_once.add(key)
            for sub in form[2:]:
                self.top_in(sec_id, sub)
        elif form[0] != "once":
            self.top(form)

    def lower_proc(self, form: list) -> None:
        sec_id, ret_t, fn_sym, fn_t, params, stmts = int(form[1]), form[2], form[3], form[4], form[5], form[6:]
        self.cur_proc, self.entry_vars, self.body, self.term, self.loops, self.env = fn_sym, [], [], False, [], {}
        self.proc_refs.setdefault(fn_sym, set())
        self.proc_calls.setdefault(fn_sym, set())
        for stmt in stmts:
            self.stmt(stmt)
        if not self.term:
            has_retv = any(op == self.cfg.get("op_retv") for op, _ in self.body)
            self.emit_fn(self.cfg.get("op_unreach", self.cfg["op_ret"]) if has_retv else self.cfg["op_ret"], [])
        self.add(sec_id, self.cfg["op_fn"], [ret_t, fn_sym, 0, fn_t])
        for p in params:
            self.add(sec_id, self.cfg["op_fnp"], [p[0], p[1]])
        self.add(sec_id, self.cfg["op_lbl"], [self.fresh("%_e")])
        for item in (*self.entry_vars, *self.body):
            self.add(sec_id, *item)
        self.add(sec_id, self.cfg["op_fne"], [])
        self.cur_proc = ""

    def stmt(self, node) -> None:
        if not isinstance(node, list) or not node:
            return
        head = node[0]
        if head == "seq":
            for s in node[1:]:
                self.stmt(s)
        elif head == "alias_sym":
            self.env[node[1]] = node[2]
        elif head == "var_loc":
            self.entry_vars.append((self.cfg["op_var"], [node[1], node[2], self.cfg["sc_fn"]]))
        elif head == "st" and not self.term:
            lval, rval = node[1], self.expr(node[2])
            if isinstance(lval, list) and lval and lval[0] == "ld":
                self.emit_fn(self.cfg["op_st"], [self.expr(lval[2]), rval])
            elif (isinstance(lval, list) and lval and lval[0] == "res" and int(lval[1]) == self.cfg["op_ext"]
                  and isinstance(lval[3], list) and lval[3][0] == "ld"):
                vec_t, ptr = lval[3][1], self.expr(lval[3][2])
                cur, upd = self.fresh(), self.fresh()
                self.emit_fn(self.cfg["op_ld"], [vec_t, cur, ptr])
                self.emit_fn(self.cfg["op_ins"], [vec_t, upd, rval, cur, int(lval[4])])
                self.emit_fn(self.cfg["op_st"], [ptr, upd])
            else:
                self.emit_fn(self.cfg["op_st"], [self.expr(lval), rval])
        elif head == "eff" and not self.term:
            self.emit_fn(int(node[1]), [self.arg(a) for a in node[2:]])
        elif head == "sel" and not self.term:
            cond, then_s, else_s = self.expr(node[1]), node[2], node[3] if len(node) > 3 else []
            l_then, l_merge = self.fresh("%_t"), self.fresh("%_m")
            l_else = self.fresh("%_f") if else_s else l_merge
            self.emit_fn(self.cfg["op_selm"], [l_merge, 0])
            self.emit_fn(self.cfg["op_brc"], [cond, l_then, l_else])
            then_term = self.block(l_then, then_s, l_merge)
            else_term = self.block(l_else, else_s, l_merge) if else_s else False
            self.body.append((self.cfg["op_lbl"], [l_merge]))
            self.term = False
            if then_term and else_term and "op_unreach" in self.cfg:
                self.emit_fn(self.cfg["op_unreach"], [])
        elif head == "rep" and not self.term:
            l_hdr, l_chk, l_bdy, l_cnt, l_mrg = (self.fresh(p) for p in ("%_h", "%_c", "%_b", "%_s", "%_e"))
            self.emit_fn(self.cfg["op_br"], [l_hdr])
            self.body.append((self.cfg["op_lbl"], [l_hdr]))
            self.term = False
            self.emit_fn(self.cfg["op_loopm"], [l_mrg, l_cnt, 0])
            self.emit_fn(self.cfg["op_br"], [l_chk])
            self.body.append((self.cfg["op_lbl"], [l_chk]))
            self.term = False
            self.emit_fn(self.cfg["op_brc"], [self.expr(node[1]), l_bdy, l_mrg])
            self.loops.append((l_mrg, l_cnt))
            self.block(l_bdy, node[3], l_cnt)
            self.loops.pop()
            self.block(l_cnt, node[2], l_hdr)
            self.body.append((self.cfg["op_lbl"], [l_mrg]))
            self.term = False
        elif head == "exit_loop" and self.loops:
            self.emit_fn(self.cfg["op_br"], [self.loops[-1][0]])
        elif head == "next_loop" and self.loops:
            self.emit_fn(self.cfg["op_br"], [self.loops[-1][1]])
        elif head in ("res", "ext", "ld", "let_tmp"):
            self.expr(node)

    def block(self, label: str, stmts: list, target: str) -> bool:
        self.body.append((self.cfg["op_lbl"], [label]))
        self.term = False
        for s in stmts:
            self.stmt(s)
        ended = self.term
        if not self.term:
            self.emit_fn(self.cfg["op_br"], [target])
        return ended

    def arg(self, node, prev=None):
        if node == "$dup":
            return prev
        if isinstance(node, list):
            return self.expr(node)
        val = self.env.get(node, node) if isinstance(node, str) else node
        out = atom_words(val)[0] if isinstance(val, str) else val
        if isinstance(out, str) and out in self.globals and self.cur_proc:
            self.proc_refs.setdefault(self.cur_proc, set()).add(out)
        return out

    def expr(self, node) -> str | int:
        if not isinstance(node, list):
            return self.arg(node)
        head = node[0]
        if head == "kon":
            op, ty, raw_vals = int(node[1]), node[2], [w for a in node[3:] for w in atom_words(a)]
            key = f"kon:{op}:{ty}:{raw_vals}"
            sym = f"%_k_{key}"
            if key not in self.seen_once:
                self.seen_once.add(key)
                self.add(self.cfg["sec_const"], op, [ty, sym, *raw_vals])
            return sym
        if head == "ld":
            ptr, out = self.expr(node[2]), self.fresh()
            self.emit_fn(self.cfg["op_ld"], [node[1], out, ptr])
            return out
        if head == "let_tmp":
            val, old = self.expr(node[2]), self.env.get(node[1])
            self.env[node[1]] = val
            try:
                return self.expr(node[3])
            finally:
                if old is None:
                    self.env.pop(node[1], None)
                else:
                    self.env[node[1]] = old
        if head in ("res", "ext"):
            op, start = int(node[1]), 3 if head == "res" else 5
            ty = node[2] if head == "res" else node[4]
            ops, prev = ([] if head == "res" else [node[2], int(node[3])]), None
            for a in node[start:]:
                prev = self.arg(a, prev)
                ops.append(prev)
            if head == "res" and op == self.cfg.get("op_call") and ops and isinstance(ops[0], str) and self.cur_proc:
                self.proc_calls.setdefault(self.cur_proc, set()).add(ops[0])
            out = self.fresh()
            self.emit_fn(op, [ty, out, *ops])
            return out
        return self.arg(node[0])

    def pack(self) -> bytes:
        for sec_id, op, base_ops, fn_sym in self.entries:
            seen, stack, refs = set(), [fn_sym], set()
            while stack:
                if (cur := stack.pop()) not in seen:
                    seen.add(cur)
                    refs |= self.proc_refs.get(cur, set())
                    stack.extend(self.proc_calls.get(cur, set()))
            self.add(sec_id, op, [*base_ops, *sorted(refs)])
        ids: dict[str, int] = {}

        def id_of(x) -> int:
            return ids.setdefault(x, len(ids) + 1) if isinstance(x, str) and x.startswith("%") else int(x) & 0xFFFFFFFF

        body_words: list[int] = []
        for sec_id in sorted(self.sections):
            for op, ops in self.sections[sec_id]:
                enc = [id_of(o) for o in ops]
                body_words.extend([((1 + len(enc)) << 16) | (op & 0xFFFF), *enc])
        bound = len(ids) + 1
        arr = array.array("I", [bound if w == "$bound" else id_of(w) for w in self.header] + body_words)
        if sys.byteorder == "big":
            arr.byteswap()
        return arr.tobytes()


def encode(target, text: str) -> bytes:
    """Encodes S-expression target output text into binary bytes per `target.format`."""
    forms = parse_sexp(text)
    if target.format == "words":
        return WordsLowerer(forms).pack()
    if target.format == "bitstream":
        return encode_bitstream(forms, atom_words, unquote)
    return text.encode()
