"""Own C / Objective-C / Windows SAL declaration parser (no clang, no third-party tools).

Driven entirely by `Convention.syntax` tables from `spec/conventions/*.btrd`: extracts function
prototypes, typedefs, structs, enums (`CF_ENUM`/`NS_ENUM`), `#define` and global constants, SAL
annotations, nullability/ownership attributes, and Objective-C `@interface` methods into `RawUnit`.
"""

from __future__ import annotations

from pathlib import Path

from .bind_scan import eval_int, resolve_header, scan_c_source, skip_balanced, split_delim
from .conventions import Convention, RawConst, RawFunc, RawParam, RawType, RawTypeRef, RawUnit


class CReader:
    """Convention-driven recursive reader for C, Objective-C, and Windows SAL declarations."""

    def __init__(self, conv: Convention, search_dirs: list[Path] = ()):
        self.conv, self.search_dirs, self.unit = conv, list(search_dirs), RawUnit()
        self.visited, self.enum_vals, self.macros = set(), {}, {}
        self.s_ign = conv.syntax_union("ignored", "ignored_blocks", "objc_skip")
        self.s_const = conv.syntax_union("const_tok", "const_kw")
        self.s_objc_if = conv.syntax_union("objc_interface", "objc_protocol")
        self.s_attr_paren = self.s_ign | conv.syntax_union("storage", "avail_macro", "sal_in_reads", "sal_out_writes")
        self._const_macros = {r["macro"]: r["type"] for r in conv.rules_of("const_macro")
                              if "macro" in r and "type" in r}

    def read_header(self, logical: str, path: Path, follow_depth: int = 2, is_sdk: bool = False) -> None:
        real = path.resolve()
        if real in self.visited:
            return
        self.visited.add(real)
        self.unit.files_read.append(real)
        before = len(self.unit.objc_headers)
        self._feed(real.read_text(errors="replace"), logical, follow_depth, real.parent, is_sdk)
        if len(self.unit.objc_headers) > before:
            self.unit.objc_headers.add(logical)

    def read_text(self, text: str, logical: str = "<memory>") -> None:
        self._feed(text, logical, 0, None, False)

    def _feed(self, text: str, logical: str, follow_depth: int, current_dir: Path | None, is_sdk: bool) -> None:
        toks, includes, defines = scan_c_source(text, self.conv, follow_depth > 0)
        for inc_name, inc_sdk in includes:
            use_sdk = inc_sdk or is_sdk
            inc_path = resolve_header(inc_name, use_sdk, self.search_dirs, None if use_sdk else current_dir)
            if inc_path is not None:
                nxt = min(follow_depth - 1, 1) if use_sdk and not is_sdk else follow_depth - 1
                self.read_header(inc_name, inc_path, nxt, use_sdk)
        for name, body in defines:
            self._record_macro(name, body, logical)
        self._parse_tokens(toks, logical)

    def _record_macro(self, name: str, body: str, header: str) -> None:
        self.macros[name] = body
        if (val := eval_int(body, self.enum_vals)) is not None:
            self.enum_vals[name] = val
            self.unit.consts[name] = RawConst(name, str(val), "int_lit", header)
        elif body.startswith('"') and body.endswith('"'):
            self.unit.consts[name] = RawConst(name, body, "cstr", header)
        elif (hit := next(((m, t) for m, t in self._const_macros.items()
                           if body.startswith(f"{m}(") and body.endswith(")")), None)):
            self.unit.consts[name] = RawConst(name, body[len(hit[0]) + 1:-1].strip(), hit[1], header)
        elif body.isidentifier() and body in self.unit.consts:
            ref = self.unit.consts[body]
            self.unit.consts[name] = RawConst(name, ref.value, ref.type_hint, header)

    def _parse_tokens(self, toks: list[str], header: str) -> None:
        pos, n, assume_nonnull = 0, len(toks), False
        s_nb, s_ne = self.conv.syntax_set("assume_nonnull_begin"), self.conv.syntax_set("assume_nonnull_end")
        s_stor = self.conv.syntax_set("storage")
        while pos < n:
            tok = toks[pos]
            if tok in (";", "}"):
                pos += 1
            elif tok in s_stor and pos + 1 < n and toks[pos + 1].startswith('"'):
                pos += 3 if pos + 2 < n and toks[pos + 2] == "{" else 2
            elif tok in s_nb or tok in s_ne:
                assume_nonnull = tok in s_nb
                pos += 1
            elif tok in self.s_objc_if:
                pos = self._parse_objc(toks, pos, header, assume_nonnull)
            elif tok in self.s_ign:
                if tok in self.conv.syntax_set("objc_skip"):
                    self.unit.objc_headers.add(header)
                pos = skip_balanced(toks, pos + 1, "(", ")") if pos + 1 < n and toks[pos + 1] == "(" else pos + 1
            elif tok == "{":
                pos = skip_balanced(toks, pos, "{", "}")
            else:
                end = self._find_decl_end(toks, pos)
                stmt = toks[pos:end]
                pos = end + (1 if end < n and toks[end] == ";" else 0)
                if stmt:
                    self._parse_stmt(stmt, header, assume_nonnull)

    def _find_decl_end(self, toks: list[str], pos: int) -> int:
        is_tag = toks[pos] in self.conv.syntax_union("type_decl", "struct_kw", "union_kw", "enum_kw")
        dp, db = 0, 0
        while pos < len(toks):
            t = toks[pos]
            if t == "(":
                dp += 1
            elif t == ")" and dp > 0:
                dp -= 1
            elif t == "{":
                db += 1
            elif t == "}" and db > 0:
                db -= 1
                nxt = toks[pos + 1] if pos + 1 < len(toks) else ";"
                if db == 0 and dp == 0 and (not is_tag or (nxt not in (";", "*") and not nxt.isidentifier())):
                    return pos + 1
            elif t == ";" and dp == 0 and db == 0:
                return pos
            pos += 1
        return pos

    def _clean_attrs(self, toks: list[str]) -> tuple[list[str], dict]:
        c = self.conv
        out, meta = [], {"nullable": None, "own": "", "sal_dir": "", "sal_count": "", "avail": ""}
        s_in_r, s_out_w = c.syntax_set("sal_in_reads"), c.syntax_set("sal_out_writes")
        s_in, s_out, s_opt = c.syntax_set("sal_in"), c.syntax_set("sal_out"), c.syntax_set("sal_opt")
        s_avail, s_stor = c.syntax_set("avail_macro"), c.syntax_set("storage")
        i, n = 0, len(toks)
        while i < n:
            t = toks[i]
            if t in c.syntax_set("nullable") or t in c.syntax_set("nonnull"):
                meta["nullable"], i = (t in c.syntax_set("nullable")), i + 1
            elif t in c.syntax_set("returns_retained"):
                meta["own"], i = "retained", i + 1
            elif t in c.syntax_set("returns_not_retained"):
                meta["own"], i = "not_retained", i + 1
            elif t in c.syntax_set("consumed"):
                meta["own"], i = "consumed", i + 1
            elif t in s_in_r or t in s_out_w or t in s_in or t in s_out:
                meta["sal_dir"] = "out" if (t in s_out_w or t in s_out) else "inp"
                if t in s_opt:
                    meta["nullable"] = True
                i += 1
                if (t in s_in_r or t in s_out_w) and i < n and toks[i] == "(":
                    end = skip_balanced(toks, i, "(", ")")
                    meta["sal_count"], i = "".join(toks[i + 1:end - 1]).strip(), end
            elif t in s_avail:
                i += 1
                if i < n and toks[i] == "(":
                    end = skip_balanced(toks, i, "(", ")")
                    meta["avail"], i = " ".join(toks[i + 1:end - 1]), end
                else:
                    meta["avail"] = t
            elif t in self.s_ign or t in s_stor:
                i = skip_balanced(toks, i + 1, "(", ")") if i + 1 < n and toks[i + 1] == "(" else i + 1
            else:
                out.append(t)
                i += 1
        return out, meta

    def _split_fn_proto(self, stmt: list[str]) -> tuple[list[str], list[str], list[str]] | None:
        """Splits a C prototype into `(head, param_toks, tail)` without stripping param attrs."""
        i, n = 0, len(stmt)
        while i < n:
            t = stmt[i]
            if t in ("{", "="):
                return None
            if t in self.s_attr_paren and i + 1 < n and stmt[i + 1] == "(":
                i = skip_balanced(stmt, i + 1, "(", ")")
                continue
            if t == "(":
                if i == 0 or not stmt[i - 1].isidentifier():
                    return None
                rp = skip_balanced(stmt, i, "(", ")") - 1
                tail = stmt[rp + 1:]
                brace = next((k for k, tok in enumerate(tail) if tok == "{"), len(tail))
                return stmt[:i], stmt[i + 1:rp], tail[:brace]
            i += 1
        return None

    def _parse_stmt(self, stmt: list[str], header: str, assume_nonnull: bool) -> None:
        c = self.conv
        if stmt[0] in c.syntax_set("type_decl"):
            self._parse_typedef(stmt[1:], header, assume_nonnull)
            return
        if (split := self._split_fn_proto(stmt)) is not None:
            head, meta = self._clean_attrs(split[0])
            _, tmeta = self._clean_attrs(split[2])
            meta.update({k: tmeta[k] for k in ("own", "avail") if tmeta[k]})
            if tmeta["nullable"] is not None:
                meta["nullable"] = tmeta["nullable"]
            if len(head) >= 2 and head[-1].isidentifier():
                params, variadic = self._parse_params(split[1], assume_nonnull)
                self.unit.functions[head[-1]] = RawFunc(
                    head[-1], self._parse_type_ref(head[:-1], meta, assume_nonnull), params, variadic, "c_fn",
                    availability=meta["avail"], header=header,
                )
                return
        if stmt[0] in c.syntax_set("enum_kw"):
            self._parse_enum(stmt, header)
            return
        if stmt[0] in c.syntax_set("struct_kw") or stmt[0] in c.syntax_set("union_kw"):
            self._parse_struct(stmt, header, assume_nonnull)
            return
        clean, meta = self._clean_attrs(stmt)
        if len(clean) >= 2 and "{" not in clean and clean[-1].isidentifier() and any(
            t in self.s_const for t in clean[:-1]
        ):
            tref = self._parse_type_ref(clean[:-1], meta, assume_nonnull)
            self.unit.consts[clean[-1]] = RawConst(clean[-1], clean[-1], tref.raw, header)

    def _parse_typedef(self, toks: list[str], header: str, assume_nonnull: bool) -> None:
        c = self.conv
        if not toks:
            return
        if toks[0] in c.syntax_set("cf_enum") and len(toks) > 4 and toks[1] == "(":
            rp = skip_balanced(toks, 1, "(", ")")
            inner = toks[2:rp - 1]
            if "," in inner:
                ci = inner.index(",")
                under, name = " ".join(inner[:ci]), inner[ci + 1]
                variants, failed = (self._parse_enum_body(toks[rp:], header, under)
                                    if rp < len(toks) and toks[rp] == "{" else ([], False))
                self.unit.types[name] = RawType(name, "choice_set", variants=variants, underlying=under,
                                                eval_failed=failed, header=header)
            return
        if toks[0] in c.syntax_set("enum_kw"):
            self._parse_enum(toks, header)
            return
        if toks[0] in c.syntax_set("struct_kw") or toks[0] in c.syntax_set("union_kw"):
            self._parse_struct(toks, header, assume_nonnull, is_typedef=True)
            return
        clean, meta = self._clean_attrs(toks)
        if not clean:
            return
        lp = next((i for i, t in enumerate(clean) if t == "("), -1)
        if lp > 0 and lp + 2 < len(clean) and clean[lp + 1] == "*" and clean[lp + 2].isidentifier():
            rp1 = skip_balanced(clean, lp, "(", ")")
            if rp1 < len(clean) and clean[rp1] == "(":
                rp2 = skip_balanced(clean, rp1, "(", ")") - 1
                name = clean[lp + 2]
                ret_ref = self._parse_type_ref(clean[:lp], meta, assume_nonnull)
                params, var = self._parse_params(clean[rp1 + 1:rp2], assume_nonnull)
                fn = RawFunc(name, ret_ref, params, var, "c_fn", header=header)
                tref = RawTypeRef(" ".join(clean), name, pointers=1, fn_ptr=fn)
                self.unit.types[name] = RawType(name, "callable_sig", target=tref, header=header)
                return
        if clean[-1].isidentifier():
            tref = self._parse_type_ref(clean[:-1], meta, assume_nonnull)
            self.unit.types[clean[-1]] = RawType(clean[-1], "type_alias", target=tref, header=header)

    def _parse_enum(self, toks: list[str], header: str) -> None:
        lb = next((i for i, t in enumerate(toks) if t == "{"), -1)
        if lb < 0:
            return
        rb = skip_balanced(toks, lb, "{", "}")
        variants, failed = self._parse_enum_body(toks[lb:rb], header)
        name = toks[rb] if rb < len(toks) and toks[rb].isidentifier() else (
            toks[1] if lb > 1 and toks[1].isidentifier() else "")
        if name:
            self.unit.types[name] = RawType(name, "choice_set", variants=variants, eval_failed=failed, header=header)

    def _parse_enum_body(self, toks: list[str], header: str,
                         type_hint: str = "int_lit") -> tuple[list[tuple[str, int]], bool]:
        if not toks or toks[0] != "{":
            return [], False
        end = skip_balanced(toks, 0, "{", "}") - 1
        items, next_val, failed = [], 0, False
        for cur in split_delim(toks[1:end], ",", "(", ")"):
            if not cur[0].isidentifier():
                continue
            vname = cur[0]
            if "=" in cur:
                ev = eval_int(" ".join(cur[cur.index("=") + 1:]), self.enum_vals)
                if ev is None:
                    failed = True
                    continue
                next_val = ev
            self.enum_vals[vname] = next_val
            self.unit.consts[vname] = RawConst(vname, str(next_val), type_hint, header)
            items.append((vname, next_val))
            next_val += 1
        return items, failed

    def _parse_struct(self, toks: list[str], header: str, assume_nonnull: bool, is_typedef: bool = False) -> None:
        lb = next((i for i, t in enumerate(toks) if t == "{"), -1)
        if lb < 0:
            clean, meta = self._clean_attrs(toks)
            if is_typedef and len(clean) >= 3 and clean[-1].isidentifier():
                tref = self._parse_type_ref(clean[:-1], meta, assume_nonnull)
                self.unit.types[clean[-1]] = RawType(clean[-1], "type_alias", target=tref, header=header)
            return
        rb = skip_balanced(toks, lb, "{", "}")
        tail = toks[rb:]
        if is_typedef and tail and "*" in tail and tail[-1].isidentifier():
            clean, meta = self._clean_attrs(toks[:lb] + tail[:-1])
            self.unit.types[tail[-1]] = RawType(tail[-1], "type_alias",
                                                target=self._parse_type_ref(clean, meta, assume_nonnull), header=header)
            return
        name = tail[0] if is_typedef and tail and tail[0].isidentifier() else (
            toks[1] if lb > 1 and toks[1].isidentifier() else "")
        fields = []
        for cur in split_delim(toks[lb + 1:rb - 1], ";", "{(", "})"):
            cl, meta = self._clean_attrs(cur)
            if len(cl) >= 2 and cl[-1].isidentifier():
                fields.append(RawParam(cl[-1], self._parse_type_ref(cl[:-1], meta, assume_nonnull)))
        if name:
            self.unit.types[name] = RawType(name, "aggregate", fields=fields, header=header)

    def _parse_params(self, toks: list[str], assume_nonnull: bool) -> tuple[list[RawParam], bool]:
        if not toks:
            return [], False
        chunks = split_delim(toks, ",")
        s_void = self.conv.syntax_set("void_tok")
        if len(chunks) == 1 and len(chunks[0]) == 1 and chunks[0][0] in s_void:
            return [], False
        params, variadic = [], False
        s_var, s_qual = self.conv.syntax_set("varargs"), self.conv.syntax_set("qualifiers")
        for ch in chunks:
            if len(ch) == 1 and ch[0] in s_var:
                variadic = True
                continue
            cl, meta = self._clean_attrs(ch)
            if not cl:
                continue
            lp = next((i for i, t in enumerate(cl) if t == "("), -1)
            if lp > 0 and lp + 1 < len(cl) and cl[lp + 1] == "*":
                rp1 = skip_balanced(cl, lp, "(", ")")
                pname = cl[lp + 2] if lp + 2 < rp1 - 1 and cl[lp + 2].isidentifier() else ""
                rp2 = skip_balanced(cl, rp1, "(", ")") - 1 if rp1 < len(cl) and cl[rp1] == "(" else rp1
                fp_p, fp_v = self._parse_params(cl[rp1 + 1:rp2], assume_nonnull) if rp2 > rp1 else ([], False)
                fn = RawFunc(pname, self._parse_type_ref(cl[:lp], {}, assume_nonnull), fp_p, fp_v, "c_fn")
                params.append(RawParam(pname, RawTypeRef(" ".join(cl), pname or "cb", 1, fn_ptr=fn,
                                                         nullable=meta["nullable"])))
                continue
            arr_len, decayed = None, 0
            if "[" in cl and cl[-1] == "]":
                bi = cl.index("[")
                arr_len = eval_int(" ".join(cl[bi + 1:-1]), self.enum_vals)
                decayed, cl = (1 if arr_len is None else 0), cl[:bi]
            pname = ""
            if (len(cl) >= 2 and cl[-1].isidentifier() and cl[-1] not in s_qual and cl[-1] not in s_void
                    and cl[-1] not in self.conv.type_maps and cl[-1] not in self.unit.types):
                pname, cl = cl[-1], cl[:-1]
            params.append(RawParam(pname, self._parse_type_ref(cl, meta, assume_nonnull, arr_len, decayed)))
        return params, variadic

    def _parse_type_ref(self, toks: list[str], meta: dict, assume_nonnull: bool,
                        arr_len: int | None = None, extra_ptrs: int = 0) -> RawTypeRef:
        first_star = next((i for i, t in enumerate(toks) if t == "*"), len(toks))
        ptrs = sum(1 for t in toks if t == "*") + extra_ptrs
        # On pointer types, `is_const` records pointee constness (`const T *`), not `T * const`.
        is_const = any(t in self.s_const for t in (toks[:first_star] if ptrs else toks))
        skip = self.s_const | self.conv.syntax_union("struct_kw", "union_kw", "enum_kw", "ptr_drop_qual")
        base = " ".join(t for t in toks if t != "*" and t not in skip).strip()
        c_tok = self.conv.first_token("const_tok")
        raw = " ".join(([c_tok] if is_const and ptrs and c_tok else []) + ([base] if base else []))
        raw = f"{raw} {'*' * ptrs}" if ptrs else raw
        raw = f"{raw} [{arr_len}]" if arr_len is not None else raw
        nullable = False if (meta.get("nullable") is None and assume_nonnull and ptrs > 0) else meta.get("nullable")
        return RawTypeRef(
            raw, base, ptrs, is_const, nullable, arr_len, None, meta.get("sal_dir", ""),
            meta.get("sal_count", ""), meta.get("own", ""), in_nonnull_region=assume_nonnull,
        )

    def _parse_objc(self, toks: list[str], pos: int, header: str, assume_nonnull: bool) -> int:
        self.unit.objc_headers.add(header)
        pos += 1
        owner = toks[pos] if pos < len(toks) and toks[pos].isidentifier() else ""
        s_end, s_prop = self.conv.syntax_set("objc_end"), self.conv.syntax_set("objc_property")
        while pos < len(toks) and toks[pos] not in s_end:
            t = toks[pos]
            if t == "{":
                pos = skip_balanced(toks, pos, "{", "}")
            elif t in ("-", "+") and pos + 1 < len(toks) and toks[pos + 1] == "(":
                end = self._find_decl_end(toks, pos)
                self._parse_objc_method(toks[pos + 1:end], owner, t == "+", header, assume_nonnull)
                pos = end + 1
            elif t in s_prop:
                end = self._find_decl_end(toks, pos)
                body = toks[pos + 1:end]
                bpos = skip_balanced(body, 0, "(", ")") if body and body[0] == "(" else 0
                cl, meta = self._clean_attrs(body[bpos:])
                if len(cl) >= 2 and cl[-1].isidentifier():
                    key = f"{owner}.{cl[-1]}" if owner else cl[-1]
                    self.unit.functions[key] = RawFunc(
                        cl[-1], self._parse_type_ref(cl[:-1], meta, assume_nonnull), [], kind="objc_msg",
                        owner=owner, header=header,
                    )
                pos = end + 1
            else:
                pos += 1
        return pos + (1 if pos < len(toks) and toks[pos] in s_end else 0)

    def _parse_objc_method(self, toks: list[str], owner: str, is_static: bool, header: str,
                           assume_nonnull: bool) -> None:
        rp = skip_balanced(toks, 0, "(", ")")
        ret_clean, ret_meta = self._clean_attrs(toks[1:rp - 1])
        if owner and len(ret_clean) == 1 and ret_clean[0] in self.conv.syntax_set("objc_instancetype"):
            ret_clean = [owner, "*"]
        rest, sel_parts, params, tail, i = toks[rp:], [], [], [], 0
        while i < len(rest):
            if i + 1 < len(rest) and rest[i + 1] == ":" and rest[i].isidentifier():
                sel_parts.append(rest[i] + ":")
                i += 2
                if i < len(rest) and rest[i] == "(":
                    prp = skip_balanced(rest, i, "(", ")")
                    pc, pm = self._clean_attrs(rest[i + 1:prp - 1])
                    has_name = prp < len(rest) and rest[prp].isidentifier() and rest[prp] not in self.s_attr_paren
                    params.append(RawParam(rest[prp] if has_name else f"arg{len(params)}",
                                           self._parse_type_ref(pc, pm, assume_nonnull)))
                    i = prp + (1 if has_name else 0)
                continue
            if not sel_parts and rest[i].isidentifier() and rest[i] not in self.s_attr_paren:
                sel_parts.append(rest[i])
            else:
                tail.append(rest[i])
            i += 1
        _, tmeta = self._clean_attrs(tail)
        ret_meta.update({k: tmeta[k] for k in ("own", "avail") if tmeta[k]})
        if sel_parts:
            sel = "".join(sel_parts)
            self.unit.functions[f"{owner}.{sel}" if owner else sel] = RawFunc(
                sel, self._parse_type_ref(ret_clean, ret_meta, assume_nonnull), params, kind="objc_msg",
                owner=owner, is_static=is_static, availability=ret_meta["avail"], header=header,
            )


def read_c_headers(conv: Convention, headers: list[tuple[str, bool]], search_dirs: list[Path] = ()) -> RawUnit:
    """Reads a list of `(header_name, is_sdk)` headers with `CReader`."""
    reader = CReader(conv, search_dirs)
    for logical, is_sdk in headers:
        if (resolved := resolve_header(logical, is_sdk, reader.search_dirs)) is None:
            raise FileNotFoundError(f"cannot locate header '{logical}'")
        reader.read_header(logical, resolved, 2 if is_sdk else 8, is_sdk)
    return reader.unit
