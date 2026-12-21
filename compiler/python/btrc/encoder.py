"""Target-agnostic SSA/CFG lowerer and binary encoder for `@format(words)` and `@format(bitstream)`.

Knows no shader language, instruction set, or container specification: all opcode numbers, word
headers, control masks, lowering instruction templates, section indices, and container layouts
come from the target's `.btrd` templates as S-expression assembly text.
"""

from __future__ import annotations

import array
import re
import sys

from .bitstream import atom_words, pack_bitstream, unquote

TOKEN = re.compile(r'\s*(?:;[^\n]*\n?)*([()]|(?:[A-Za-z0-9_]+:)?"(?:[^"\\]|\\.)*"|[^\s()"]+)')


def parse_sexp(text: str) -> list:
    """Strictly parses S-expression forms into nested lists and atoms, rejecting unbalanced parens."""
    stack, pos = [[]], 0
    for m in (*TOKEN.finditer(text), None):
        gap = text[pos:m.start()] if m else text[pos:]
        if gap.strip() and not all(ln.lstrip().startswith(";") for ln in gap.splitlines() if ln.strip()):
            raise ValueError(f"unexpected token near {gap!r}")
        if m is None:
            break
        pos, tok = m.end(), m.group(1)
        if tok == "(":
            stack[-1].append(nxt := [])
            stack.append(nxt)
        elif tok == ")":
            if len(stack) == 1:
                raise ValueError("unmatched ')'")
            stack.pop()
        else:
            stack[-1].append(tok)
    if len(stack) != 1:
        raise ValueError("unclosed '('")
    return stack[0]


class Lowerer:
    """Unified target-configured SSA and structured-CFG lowerer for binary targets."""

    def __init__(self, forms: list, mode: str):
        self.mode, self.cfg, self.tpl, self.props = mode, {}, {}, {}
        self.header, self.sections, self.raw_sections = [], {}, {}
        self.containers, self.top_forms, self.procs, self.entries = [], [], [], []
        self.seen_once, self.globals, self.consts = set(), set(), {}
        self.proc_refs, self.proc_calls = {}, {}
        self.seq, self.proc_seq, self.cur_proc, self.scope_pfx = 0, 0, "", ""
        self.entry_vars, self.blocks, self.term, self.loops, self.env = [], [], False, [], {}
        for form in forms:
            self.top(form)

    def fresh(self, prefix: str = "%_r") -> str:
        self.seq += 1
        return f"{prefix}{self.seq}"

    def prop_value(self, name: str) -> int:
        vals = list(dict.fromkeys(self.props.get(name, [])))
        if not vals:
            return int(self.cfg.get(f"prop_default:{name}", 0))
        return vals[0] if len(vals) == 1 else int(self.cfg.get(f"prop_multi:{name}", vals[0]))

    def add_word(self, sec: int, op: int, ops: list) -> None:
        self.sections.setdefault(sec, []).append((op, ops))

    def emit_tpl(self, role: str, bindings: dict, target_list: list | None = None,
                 out_sym: str | None = None) -> None:
        """Expands one named `(tpl <role> ...)` instruction template into the active block or list."""
        specs = self.tpl.get(role, ())
        for spec in specs:
            sym = out_sym if spec is specs[-1] else None
            if spec[0] == "def":
                sym, spec = bindings[spec[1]], spec[2]
            op = int(bindings[spec[1]] if isinstance(spec[1], str) and spec[1] in bindings else spec[1])
            ops: list = []
            for tok in spec[2:]:
                if isinstance(tok, str) and tok.startswith("*"):
                    ops.extend(bindings[tok[1:]])
                elif isinstance(tok, str) and tok in bindings:
                    ops.append(bindings[tok])
                elif isinstance(tok, str) and ":" in tok and tok.partition(":")[2] in bindings:
                    pfx, _, rest = tok.partition(":")
                    ops.append(f"{pfx}:{bindings[rest]}")
                else:
                    ops.extend(atom_words(tok))
            if target_list is not None:
                target_list.append((sym, op, ops))
            else:
                self.emit_fn(op, ops, sym)

    def emit_fn(self, op: int, ops: list, out_sym: str | None = None) -> None:
        if not self.term:
            self.blocks[-1][1].append((out_sym, op, ops))
            if op in self.cfg.get("term", ()):
                self.term = True

    def start_block(self, label: str) -> None:
        self.blocks.append((label, []))
        self.term = False

    def top(self, form) -> None:
        if not isinstance(form, list) or not form:
            return
        h = form[0]
        if h == "cfg":
            for it in form[1:]:
                if isinstance(it, list) and it:
                    k = it[0]
                    if k == "tpl":
                        self.tpl[it[1]] = it[2:]
                    elif k in ("term", "bit_cfg", "word_header", "fn_blk"):
                        self.cfg[k] = tuple(int(x, 0) for x in it[1:])
                    elif k in ("prop_default", "prop_multi"):
                        self.cfg[f"{k}:{it[1]}"] = int(it[2], 0)
                    else:
                        self.cfg[k] = int(it[1], 0) if len(it) == 2 else tuple(it[1:])
        elif h == "prop":
            self.props.setdefault(form[1], []).append(int(form[2], 0))
        elif h == "raw":
            if self.mode == "bitstream":
                self.top_forms.append(form)
            else:
                self.header.extend(w for a in form[1:] for w in atom_words(a))
        elif h == "sec":
            for sub in form[2:]:
                self.top_in(int(form[1]), sub)
        elif h == "once":
            key = unquote(form[1])
            if key not in self.seen_once:
                self.seen_once.add(key)
                for sub in form[3:]:
                    self.top_in(int(form[2]), sub)
        elif h == "var_glb":
            sym = form[4]
            self.globals.add(sym)
            if sym not in self.seen_once:
                self.seen_once.add(sym)
                self.add_word(int(form[1]), int(form[2]), [form[3], sym, int(form[5])])
        elif h == "const_glb":
            self.consts[form[1]] = form[2]
        elif h == "ent":
            self.entries.append((int(form[1]), int(form[2]),
                                 [int(form[3]), form[4], *atom_words(form[5])], form[4]))
        elif h == "proc":
            self.lower_proc(form)
        elif h == "container":
            self.containers.append(form)
        elif h == "seq":
            for sub in form[1:]:
                self.top(sub)
        elif self.mode == "bitstream":
            self.top_forms.append(form)

    def top_in(self, sec_id: int, form) -> None:
        if isinstance(form, str):
            self.raw_sections.setdefault(sec_id, []).append(form)
            return
        if not isinstance(form, list) or not form:
            return
        h = form[0]
        if h == "ins":
            self.add_word(sec_id, int(form[1]), [w for a in form[2:] for w in atom_words(a)])
        elif h == "once":
            key = unquote(form[1])
            if key not in self.seen_once:
                self.seen_once.add(key)
                for sub in form[2:]:
                    self.top_in(sec_id, sub)
        elif h in ("rec", "sub", "def_id", "raw", "emit_sec"):
            self.raw_sections.setdefault(sec_id, []).append(form)
        elif h == "seq":
            for sub in form[1:]:
                self.top_in(sec_id, sub)
        else:
            self.top(form)

    def lower_proc(self, form: list) -> None:
        sec_id, ret_t, fn_sym, fn_t, params, stmts = int(form[1]), form[2], form[3], form[4], form[5], form[6:]
        self.proc_seq += 1
        self.scope_pfx = f"%f{self.proc_seq}_"
        self.cur_proc, self.entry_vars, self.blocks, self.term, self.has_retv = fn_sym, [], [], False, False
        self.loops, self.env = [], {}
        self.proc_refs.setdefault(fn_sym, set())
        self.proc_calls.setdefault(fn_sym, set())
        scoped_params = [(p[0], self.bind_local(p[1])) for p in params]
        self.start_block(self.fresh("%_e"))
        for s in stmts:
            self.stmt(s)
        if not self.term:
            self.emit_tpl("unreach" if self.has_retv and "unreach" in self.tpl else "ret_void", {})
        self.blocks[0][1][:0] = self.entry_vars
        if self.mode == "bitstream":
            blk_id, abw, decl_code = self.cfg["fn_blk"]
            self.raw_sections.setdefault(sec_id, []).append(["proc_ref", str(len(self.procs))])
            self.procs.append({"blk_id": blk_id, "abw": abw, "decl_code": decl_code,
                               "params": [ps for _, ps in scoped_params], "blocks": self.blocks})
        else:
            out: list = []
            self.emit_tpl("fn_begin", {"$ret": ret_t, "$fn": fn_sym, "$fnt": fn_t}, out)
            for pt, pn in scoped_params:
                self.emit_tpl("fn_param", {"$pt": pt, "$pn": pn}, out)
            for lbl, instrs in self.blocks:
                self.emit_tpl("label", {"$lbl": lbl}, out)
                out.extend(instrs)
            self.emit_tpl("fn_end", {}, out)
            for _, op, ops in out:
                self.add_word(sec_id, op, ops)
        self.cur_proc = self.scope_pfx = ""

    def bind_local(self, sym: str) -> str:
        scoped = self.fresh(f"{self.scope_pfx}{sym.lstrip('%')}_")
        self.env[sym] = scoped
        return scoped

    def stmt(self, node) -> None:
        if not isinstance(node, list) or not node:
            return
        h = node[0]
        if h == "seq":
            for s in node[1:]:
                self.stmt(s)
        elif h == "alias_sym":
            self.env[node[1]] = self.expr(node[2]) if isinstance(node[2], list) else self.env.get(node[2], node[2])
        elif h == "var_loc":
            sym = self.bind_local(node[2])
            self.emit_tpl("var_loc", {"$vt": node[1], "$vn": sym, "$et": node[3] if len(node) > 3 else node[1]},
                          self.entry_vars, out_sym=sym)
        elif h == "st" and not self.term:
            lval, rval = node[1], self.expr(node[2])
            if isinstance(lval, list) and lval and lval[0] == "ld":
                self.emit_tpl("st", {"$ptr": self.expr(lval[2]), "$val": rval, "$ty": lval[1]})
            elif (isinstance(lval, list) and len(lval) > 3 and lval[0] == "res"
                  and int(lval[1]) == self.cfg.get("conv_lval")
                  and isinstance(lval[3], list) and lval[3] and lval[3][0] == "ld"):
                self.emit_tpl("st_conv", {"$ty": lval[3][1], "$cv": self.fresh(),
                                          "$ptr": self.expr(lval[3][2]), "$val": rval})
            elif (isinstance(lval, list) and lval and lval[0] in ("res", "op")
                  and int(lval[1]) == self.cfg.get("ext_lval")
                  and isinstance(src := (lval[3] if lval[0] == "res" else lval[2]), list)
                  and (src := src[1] if src and src[0] == "rel" else src)
                  and isinstance(src, list) and src and src[0] == "ld"):
                lane_n = lval[4] if lval[0] == "res" else lval[3]
                lane_n = lane_n[1] if isinstance(lane_n, list) and lane_n and lane_n[0] == "rel" else lane_n
                lane_v = self.expr(lane_n) if isinstance(lane_n, list) else int(lane_n)
                self.emit_tpl("st_lane", {"$vty": src[1], "$cur": self.fresh(), "$upd": self.fresh(),
                                          "$ptr": self.expr(src[2]), "$val": rval, "$lane": lane_v})
            else:
                self.emit_tpl("st", {"$ptr": self.expr(lval), "$val": rval, "$ty": ""})
        elif h == "eff" and not self.term:
            self.emit_fn(int(node[1]), [self.arg(a) for a in node[2:]])
        elif h == "eff_rel" and not self.term:
            n_lit = int(node[2])
            ops = [self.arg(a) for a in node[3:3 + n_lit]] + [f"rel:{self.arg(a)}" for a in node[3 + n_lit:]]
            self.emit_fn(int(node[1]), ops)
        elif h == "retv" and not self.term:
            self.has_retv = True
            self.emit_tpl("ret_val", {"$val": self.expr(node[1])})
        elif h == "sel" and not self.term:
            cond, then_s, else_s = self.expr(node[1]), node[2], node[3] if len(node) > 3 else []
            l_then, l_merge = self.fresh("%_t"), self.fresh("%_m")
            l_else = self.fresh("%_f") if else_s else l_merge
            self.emit_tpl("sel_head" if "sel_head" in self.tpl else "cbr",
                          {"$cond": cond, "$t": l_then, "$f": l_else, "$mrg": l_merge})
            t_end, e_end = self.block(l_then, then_s, l_merge), self.block(l_else, else_s, l_merge) if else_s else False
            self.start_block(l_merge)
            if t_end and e_end and "unreach" in self.tpl:
                self.emit_tpl("unreach", {})
        elif h in ("rep", "rep_post") and not self.term:
            l_hdr, l_chk, l_bdy, l_cnt, l_mrg = (self.fresh(p) for p in ("%_h", "%_c", "%_b", "%_s", "%_e"))
            self.emit_tpl("br", {"$dst": l_hdr})
            self.start_block(l_hdr)
            if h == "rep":
                pre_s, cond_n, step_s, body_s = (node[1], node[2], node[3], node[4]) if len(node) == 5 else (
                    [], node[1], node[2], node[3])
                if "loop_head" in self.tpl:
                    self.emit_tpl("loop_head", {"$mrg": l_mrg, "$cnt": l_cnt, "$chk": l_chk})
                    self.start_block(l_chk)
                for s in pre_s:
                    self.stmt(s)
                self.emit_tpl("cbr", {"$cond": self.expr(cond_n), "$t": l_bdy, "$f": l_mrg})
                self.loops.append((l_mrg, l_cnt))
                self.block(l_bdy, body_s, l_cnt)
                self.loops.pop()
                self.block(l_cnt, step_s, l_hdr)
            else:
                body_s, pre_s, cond_n = node[1], node[2], node[3]
                if "loop_post" in self.tpl:
                    self.emit_tpl("loop_post", {"$mrg": l_mrg, "$cnt": l_cnt, "$bdy": l_bdy})
                self.loops.append((l_mrg, l_cnt))
                self.block(l_bdy, body_s, l_cnt) if "loop_post" in self.tpl else self.body_to(body_s, l_cnt)
                self.loops.pop()
                self.start_block(l_cnt)
                for s in pre_s:
                    self.stmt(s)
                self.emit_tpl("cbr", {"$cond": self.expr(cond_n), "$t": l_hdr, "$f": l_mrg})
            self.start_block(l_mrg)
        elif h == "exit_loop" and self.loops:
            self.emit_tpl("br", {"$dst": self.loops[-1][0]})
        elif h == "next_loop" and self.loops:
            self.emit_tpl("br", {"$dst": self.loops[-1][1]})
        elif h in ("res", "ext", "ld", "let_tmp", "op", "op_rel", "pack_seq"):
            self.expr(node)

    def block(self, label: str, stmts: list, target: str) -> bool:
        self.start_block(label)
        return self.body_to(stmts, target)

    def body_to(self, stmts: list, target: str) -> bool:
        old_env = dict(self.env)
        for s in stmts:
            self.stmt(s)
        self.env = old_env
        ended = self.term
        if not self.term:
            self.emit_tpl("br", {"$dst": target})
        return ended

    def arg(self, node, prev=None):
        if node == "$dup":
            return prev
        if isinstance(node, list):
            return self.expr(node)
        if isinstance(node, str) and node.startswith("rel:"):
            return "rel:" + self.env.get(node[4:], node[4:])
        if isinstance(node, str) and node in self.consts and node not in self.env:
            return self.expr(self.consts[node])
        val = self.env.get(node, node) if isinstance(node, str) else node
        out = atom_words(val)[0] if isinstance(val, str) else val
        if isinstance(out, str) and out in self.globals and self.cur_proc:
            self.proc_refs.setdefault(self.cur_proc, set()).add(out)
        return out

    def expr(self, node) -> str | int:
        if not isinstance(node, list):
            return self.arg(node)
        h = node[0]
        if h == "seq":
            old_env = dict(self.env)
            for s in node[1:-1]:
                self.stmt(s)
            val = self.expr(node[-1])
            self.env = old_env
            return val
        if h in ("rel", "abs"):
            return ("rel:" if h == "rel" else "val:") + str(self.expr(node[1]))
        if h == "kon":
            op, ty, raw_vals = int(node[1]), node[2], [w for a in node[3:] for w in atom_words(a)]
            key = f"kon:{op}:{ty}:{raw_vals}"
            sym = f"%_k_{key}"
            if key not in self.seen_once:
                self.seen_once.add(key)
                if self.mode == "bitstream":
                    self.raw_sections.setdefault(int(self.cfg["sec_const"]), []).append(
                        ["seq", ["rec", str(int(self.cfg["const_set_op"])), f"ty:{ty}"],
                         ["def_id", "val", sym, ["rec", str(op), *raw_vals]]])
                else:
                    self.add_word(int(self.cfg["sec_const"]), op, [ty, sym, *raw_vals])
            return sym
        if h == "ld":
            if isinstance(node[2], str) and node[2] in self.consts and node[2] not in self.env:
                return self.expr(self.consts[node[2]])
            ptr, out = self.expr(node[2]), self.fresh()
            self.emit_tpl("ld", {"$ty": node[1], "$out": out, "$ptr": ptr}, out_sym=out)
            return out
        if h == "let_tmp":
            val, old = self.expr(node[2]), self.env.get(node[1])
            self.env[node[1]] = val
            try:
                return self.expr(node[3])
            finally:
                if old is None:
                    self.env.pop(node[1], None)
                else:
                    self.env[node[1]] = old
        if h == "pack_seq":
            role, acc, ik_cfg = node[1], self.expr(node[2]), self.cfg.get("idx_kon")
            for idx, item in enumerate(node[3:]):
                elt, out = self.expr(item), self.fresh()
                ik = self.expr(["kon", ik_cfg[0], ik_cfg[1], f"svbr:{idx}"]) if ik_cfg else idx
                self.emit_tpl(role, {"$acc": acc, "$elt": elt, "$i": idx, "$ik": ik, "$out": out}, out_sym=out)
                acc = out
            return acc
        if h == "op_rel":
            n_lit, out = int(node[2]), self.fresh()
            ops = [self.arg(a) for a in node[3:3 + n_lit]] + [f"rel:{self.arg(a)}" for a in node[3 + n_lit:]]
            self.emit_fn(int(node[1]), ops, out_sym=out)
            return out
        if h in ("res", "ext", "op"):
            start = 3 if h == "res" else 5 if h == "ext" else 2
            op, prev, out = int(node[1]), None, self.fresh()
            ops = [prev := self.arg(a, prev) for a in node[start:]]
            if h == "res" and op == self.cfg.get("call_op") and ops and isinstance(ops[0], str) and self.cur_proc:
                self.proc_calls.setdefault(self.cur_proc, set()).add(ops[0])
            if h == "op":
                self.emit_fn(op, ops, out_sym=out)
            elif h == "ext":
                self.emit_tpl("ext", {"$op": op, "$set": node[2], "$inst": int(node[3]),
                                      "$ty": node[4], "$out": out, "args": ops}, out_sym=out)
            elif "res" in self.tpl:
                self.emit_tpl("res", {"$op": op, "$ty": node[2], "$out": out, "args": ops}, out_sym=out)
            else:
                self.emit_fn(op, [node[2], out, *ops], out_sym=out)
            return out
        return self.arg(node[0])

    def pack_words(self) -> bytes:
        if self.cfg.get("collect_refs"):
            for sec_id, op, base_ops, fn_sym in self.entries:
                seen, stack, refs = set(), [fn_sym], set()
                while stack:
                    if (cur := stack.pop()) not in seen:
                        seen.add(cur)
                        refs |= self.proc_refs.get(cur, set())
                        stack.extend(self.proc_calls.get(cur, set()))
                self.add_word(sec_id, op, [*base_ops, *sorted(refs)])
        base, (shift, bias), ids = int(self.cfg.get("id_base", 1)), self.cfg.get("word_header", (16, 1)), {}
        id_of = lambda x: ids.setdefault(x, len(ids) + base) if isinstance(x, str) and x.startswith("%") else (
            int(x) & 0xFFFFFFFF)
        body = [w for sec_id in sorted(self.sections) for op, ops in self.sections[sec_id]
                for enc in [[id_of(o) for o in ops]]
                for w in (((bias + len(enc)) << shift) | (op & ((1 << shift) - 1)), *enc)]
        bound = len(ids) + base
        arr = array.array("I", [bound if w == "$bound" else id_of(w) for w in self.header] + body)
        if sys.byteorder == "big":
            arr.byteswap()
        return arr.tobytes()


def encode(target, text: str) -> bytes:
    """Encodes S-expression target output text into binary bytes per `target.format`."""
    lowerer = Lowerer(parse_sexp(text), target.format)
    return lowerer.pack_words() if target.format == "words" else pack_bitstream(lowerer)
