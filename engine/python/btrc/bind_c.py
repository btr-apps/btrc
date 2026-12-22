"""Own C / Objective-C / Windows SAL declaration parser (no clang, no third-party tools).

Driven entirely by `Convention.syntax` tables from `spec/conventions/*.btrd`: extracts function
prototypes, typedefs, structs, enums (`CF_ENUM`/`NS_ENUM`), `#define` and global constants, SAL
annotations, nullability/ownership attributes, and Objective-C `@interface` methods into `RawUnit`.
"""

from __future__ import annotations

from pathlib import Path

from .bind_scan import (cast_spec, clean_attrs, eval_int, find_decl_end, resolve_header, scan_c_source,
                        skip_balanced, split_delim, split_fn_proto)
from .conventions import Convention, RawConst, RawFunc, RawParam, RawType, RawTypeRef, RawUnit


class CReader:
    """Convention-driven recursive reader for C, Objective-C, and Windows SAL declarations."""

    def __init__(self, conv: Convention, search_dirs: list[Path] = (),
                 type_ranges: dict[str, tuple[int, int]] | None = None):
        self.conv, self.search_dirs, self.unit = conv, list(search_dirs), RawUnit()
        self.visited: dict[Path, int] = {}
        self.objc_paths, self.c_included_paths, self.top_paths = set(), set(), set()
        self.hdr_children, self.hdr_parents, self.hdr_aliases = {}, {}, {}
        self.enum_vals, self.macros = {}, {}
        self.cast_words, self.cast_ranges, self.drop_quals = cast_spec(conv, type_ranges)
        self.s_ign = conv.syntax_union("ignored", "ignored_blocks", "objc_skip")
        self.s_const = conv.syntax_union("const_tok", "const_kw")
        self.s_objc_if = conv.syntax_union("objc_interface", "objc_protocol")
        self.s_tags = conv.syntax_union("type_decl", "struct_kw", "union_kw", "enum_kw")
        self.s_c_tags = conv.syntax_union("struct_kw", "union_kw", "enum_kw")
        self.s_attr_paren = self.s_ign | conv.syntax_union("storage", "avail_macro", "sal_in_reads", "sal_out_writes")
        self._const_macros = {r["macro"]: r["type"] for r in conv.rules_of("const_macro")
                              if "macro" in r and "type" in r}

    def read_header(self, logical: str, path: Path, follow_depth: int = 2, is_sdk: bool = False,
                    top_level: bool = True) -> bool:
        real = path.resolve()
        self.hdr_aliases.setdefault(real, set()).add(logical)
        if top_level:
            self.top_paths.add(real)
        if (prev := self.visited.get(real, -1)) >= follow_depth:
            if real in self.objc_paths:
                self.unit.objc_headers.update(self.hdr_aliases[real])
            elif top_level or real in self.c_included_paths:
                self._refresh_c_included()
            return real in self.objc_paths
        self.visited[real] = follow_depth
        if prev < 0:
            self.unit.files_read.append(real)
        if self._feed(real.read_text(errors="replace"), logical, follow_depth, real.parent, is_sdk, real):
            self._mark_objc(real)
            return True
        if top_level or real in self.c_included_paths:
            self._refresh_c_included()
        return False

    def _walk(self, seeds, edges: dict[Path, set[Path]], stop: set[Path]) -> set[Path]:
        seen, stack = set(), [p for p in seeds if p not in stop]
        while stack:
            if (rp := stack.pop()) not in seen and rp not in stop:
                seen.add(rp)
                stack.extend(edges.get(rp, ()))
        return seen

    def _mark_objc(self, root: Path) -> None:
        added = self._walk([root], self.hdr_parents, self.objc_paths)
        self.objc_paths.update(added)
        self.unit.objc_headers.update(a for rp in added for a in self.hdr_aliases.get(rp, ()))
        if added & self.c_included_paths:
            self._refresh_c_included()

    def _refresh_c_included(self) -> None:
        self.c_included_paths = self._walk(self.top_paths, self.hdr_children, self.objc_paths)
        self.unit.c_included_headers = {a for rp in self.c_included_paths for a in self.hdr_aliases.get(rp, ())}

    def read_text(self, text: str, logical: str = "<memory>") -> None:
        self._feed(text, logical, 0, None, False)

    def _feed(self, text: str, logical: str, follow_depth: int, current_dir: Path | None,
              is_sdk: bool, real: Path | None = None) -> bool:
        toks, includes, defines = scan_c_source(text, self.conv, follow_depth > 0)
        has_objc = False
        for inc_name, inc_sdk in includes:
            use_sdk = inc_sdk or is_sdk
            if (inc_path := resolve_header(inc_name, use_sdk, self.search_dirs,
                                           None if use_sdk else current_dir, self.conv)) is not None:
                kid = inc_path.resolve()
                if real is not None:
                    self.hdr_children.setdefault(real, set()).add(kid)
                    self.hdr_parents.setdefault(kid, set()).add(real)
                nxt = min(follow_depth - 1, 1) if use_sdk and not is_sdk else follow_depth - 1
                has_objc = self.read_header(inc_name, inc_path, nxt, use_sdk, False) or has_objc
        for name, body in defines:
            self._record_macro(name, body, logical)
        self._parse_tokens(toks, logical)
        return has_objc or (logical in self.unit.objc_headers)

    def _eval(self, expr: str) -> int | None:
        return eval_int(expr, self.enum_vals, self.cast_words, self.cast_ranges, self.drop_quals)

    def _record_macro(self, name: str, body: str, header: str) -> None:
        self.macros[name] = body
        if (val := self._eval(body)) is not None:
            self.enum_vals[name] = val
            self.unit.consts[name] = RawConst(name, str(val), "int_lit", header, False, True)
        elif body.startswith('"') and body.endswith('"'):
            self.unit.consts[name] = RawConst(name, body, "cstr", header, False, True)
        elif (hit := next(((m, t) for m, t in self._const_macros.items()
                           if body.startswith(f"{m}(") and body.endswith(")")), None)):
            self.unit.consts[name] = RawConst(name, body[len(hit[0]) + 1:-1].strip(), hit[1], header, False, True)
        elif body.isidentifier() and body in self.unit.consts:
            ref = self.unit.consts[body]
            self.unit.consts[name] = RawConst(name, ref.value, ref.type_hint, header,
                                              ref.nullable, ref.is_macro, ref.c_tag, ref.in_nonnull)

    def _parse_tokens(self, toks: list[str], header: str) -> None:
        pos, n, assume_nonnull = 0, len(toks), False
        s_nb, s_ne = self.conv.syntax_set("assume_nonnull_begin"), self.conv.syntax_set("assume_nonnull_end")
        s_stor, s_oskip = self.conv.syntax_set("storage"), self.conv.syntax_set("objc_skip")
        while pos < n:
            tok = toks[pos]
            if tok in (";", "}"):
                pos += 1
            elif tok in s_stor and pos + 1 < n and toks[pos + 1].startswith('"'):
                pos += 3 if pos + 2 < n and toks[pos + 2] == "{" else 2
            elif tok in s_nb or tok in s_ne:
                assume_nonnull, pos = (tok in s_nb), pos + 1
            elif tok in self.s_objc_if:
                pos, assume_nonnull = self._parse_objc(toks, pos, header, assume_nonnull)
            elif tok in self.s_ign:
                if tok in s_oskip:
                    self.unit.objc_headers.add(header)
                pos = skip_balanced(toks, pos + 1, "(", ")") if pos + 1 < n and toks[pos + 1] == "(" else pos + 1
            elif tok == "{":
                pos = skip_balanced(toks, pos, "{", "}")
            else:
                end = find_decl_end(toks, pos, self.s_tags, self.s_attr_paren, self.s_objc_if)
                if toks[pos:end]:
                    self._parse_stmt(toks[pos:end], header, assume_nonnull)
                pos = end + (1 if end < n and toks[end] == ";" else 0)

    def _clean_attrs(self, toks: list[str]) -> tuple[list[str], dict]:
        return clean_attrs(toks, self.conv, self.s_ign)

    def _parse_cf_enum(self, toks: list[str], header: str) -> None:
        if len(toks) > 4 and toks[1] == "(":
            rp = skip_balanced(toks, 1, "(", ")")
            inner = toks[2:rp - 1]
            if "," in inner and (ci := inner.index(",")) + 1 < len(inner):
                under, name = " ".join(inner[:ci]), inner[ci + 1]
                variants, failed = (self._parse_enum_body(toks[rp:], header, under)
                                    if rp < len(toks) and toks[rp] == "{" else ([], False))
                self.unit.types[name] = RawType(name, "choice_set", variants=variants, underlying=under,
                                                eval_failed=failed, header=header)

    def _parse_stmt(self, stmt: list[str], header: str, assume_nonnull: bool) -> None:
        c = self.conv
        if stmt[0] in c.syntax_set("type_decl"):
            return self._parse_typedef(stmt[1:], header)
        if stmt[0] in c.syntax_set("cf_enum"):
            return self._parse_cf_enum(stmt, header)
        if (split := split_fn_proto(stmt, self.s_attr_paren)) is not None:
            head, meta = self._clean_attrs(split[0])
            _, tmeta = self._clean_attrs(split[2])
            meta.update({k: tmeta[k] for k in ("own", "avail", "nullable") if tmeta[k] not in (None, "")})
            if len(head) >= 2 and head[-1].isidentifier():
                params, variadic = self._parse_params(split[1], assume_nonnull)
                rt = self._parse_type_ref(head[:-1], meta, assume_nonnull)
                self.unit.functions[head[-1]] = RawFunc(
                    head[-1], rt, params, variadic, "c_fn", availability=meta["avail"], header=header)
                return
        if stmt[0] in c.syntax_set("enum_kw"):
            return self._parse_enum(stmt, header)
        if stmt[0] in c.syntax_set("struct_kw") or stmt[0] in c.syntax_set("union_kw"):
            return self._parse_struct(stmt, header, assume_nonnull)
        clean, meta = self._clean_attrs(stmt)
        eq_i = clean.index("=") if "=" in clean else len(clean)
        lhs = clean[:eq_i]
        if (len(lhs) >= 2 and not ({"{", "(", ","} & set(lhs)) and lhs[-1].isidentifier()
                and any(t in self.s_const for t in lhs[:-1])):
            tref, cn = self._parse_type_ref(lhs[:-1], meta, assume_nonnull), lhs[-1]
            ev = self._eval(" ".join(clean[eq_i + 1:])) if eq_i < len(clean) else None
            if tref.pointers == 0 and tref.raw in self.conv.type_maps and ev is not None:
                self.enum_vals[cn] = ev
                self.unit.consts[cn] = RawConst(cn, str(ev), tref.raw, header, False, True, tref.c_tag)
            else:
                nl = True if ev == 0 else tref.nullable
                self.unit.consts[cn] = RawConst(cn, cn, tref.raw, header, nl, False, tref.c_tag, assume_nonnull)

    def _parse_typedef(self, toks: list[str], header: str) -> None:
        c = self.conv
        if not toks:
            return
        if toks[0] in c.syntax_set("cf_enum"):
            return self._parse_cf_enum(toks, header)
        if toks[0] in c.syntax_set("enum_kw"):
            return self._parse_enum(toks, header)
        if toks[0] in c.syntax_set("struct_kw") or toks[0] in c.syntax_set("union_kw"):
            return self._parse_struct(toks, header, False, is_typedef=True)
        clean, meta = self._clean_attrs(toks)
        if not clean:
            return
        lp = next((i for i, t in enumerate(clean) if t == "("), -1)
        if lp > 0 and lp + 2 < len(clean) and clean[lp + 1] == "*" and clean[lp + 2].isidentifier():
            rp1 = skip_balanced(clean, lp, "(", ")")
            if rp1 < len(clean) and clean[rp1] == "(":
                rp2, name = skip_balanced(clean, rp1, "(", ")") - 1, clean[lp + 2]
                fn = RawFunc(name, self._parse_type_ref(clean[:lp], meta, False),
                             *self._parse_params(clean[rp1 + 1:rp2], False), "c_fn", header=header)
                tref = RawTypeRef(" ".join(clean), name, 1, fn_ptr=fn)
                self.unit.types[name] = RawType(name, "callable_sig", target=tref, header=header)
                return
        if clean[-1].isidentifier():
            tref = self._parse_type_ref(clean[:-1], meta, False)
            self.unit.types[clean[-1]] = RawType(clean[-1], "type_alias", target=tref, header=header)

    def _parse_enum(self, toks: list[str], header: str) -> None:
        if (lb := next((i for i, t in enumerate(toks) if t == "{"), -1)) < 0:
            return
        rb = skip_balanced(toks, lb, "{", "}")
        variants, failed = self._parse_enum_body(toks[lb:rb], header)
        head, tail = self._clean_attrs(toks[:lb])[0], self._clean_attrs(toks[rb:])[0]
        name = (tail[0] if tail and tail[0].isidentifier()
                else (head[1] if len(head) > 1 and head[1].isidentifier() else ""))
        if name:
            self.unit.types[name] = RawType(name, "choice_set", variants=variants, eval_failed=failed, header=header)

    def _parse_enum_body(self, toks: list[str], header: str,
                         type_hint: str = "int_lit") -> tuple[list[tuple[str, int]], bool]:
        if not toks or toks[0] != "{":
            return [], False
        end = skip_balanced(toks, 0, "{", "}") - 1
        items, next_val, failed, valid = [], 0, False, True
        for cur in split_delim(toks[1:end], ",", "(", ")"):
            if not cur[0].isidentifier():
                continue
            vname = cur[0]
            if "=" in cur:
                ev = self._eval(" ".join(cur[cur.index("=") + 1:]))
                if ev is None:
                    failed, valid = True, False
                    continue
                next_val, valid = ev, True
            elif not valid:
                continue
            self.enum_vals[vname] = next_val
            self.unit.consts[vname] = RawConst(vname, str(next_val), type_hint, header, False, True)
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
        fields = []
        for cur in split_delim(toks[lb + 1:rb - 1], ";", "{(", "})"):
            cl, meta = self._clean_attrs(cur)
            if len(cl) >= 2 and cl[-1].isidentifier():
                fields.append(RawParam(cl[-1], self._parse_type_ref(cl[:-1], meta, assume_nonnull)))
        head, _ = self._clean_attrs(toks[:lb])
        tag = head[1] if len(head) > 1 and head[1].isidentifier() else ""
        if tag:
            self.unit.types[tag] = RawType(tag, "aggregate", fields=fields, header=header)
        if not is_typedef:
            return
        base_toks = head if tag else []
        for decl in split_delim(toks[rb:], ","):
            cl, meta = self._clean_attrs(decl)
            if not cl or not cl[-1].isidentifier():
                continue
            dname, ptr_part = cl[-1], cl[:-1]
            if not ptr_part:
                self.unit.types[dname] = RawType(dname, "aggregate", fields=fields, header=header)
                base_toks = base_toks or [dname]
            elif base_toks:
                tref = self._parse_type_ref(base_toks + ptr_part, meta, assume_nonnull)
                self.unit.types[dname] = RawType(dname, "type_alias", target=tref, header=header)

    def _parse_params(self, toks: list[str], assume_nonnull: bool) -> tuple[list[RawParam], bool]:
        chunks, s_void = split_delim(toks, ","), self.conv.syntax_set("void_tok")
        if not chunks or (len(chunks) == 1 and len(chunks[0]) == 1 and chunks[0][0] in s_void):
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
            if cl.count("[") == 1 and cl[-1] == "]":
                bi = cl.index("[")
                inner_b = cl[bi + 1:-1]
                if not inner_b:
                    decayed, cl = 1, cl[:bi]
                elif (arr_len := self._eval(" ".join(inner_b))) is not None:
                    cl = cl[:bi]
            pname = ""
            if (len(cl) >= 2 and cl[-1].isidentifier() and cl[-1] not in s_qual and cl[-1] not in s_void
                    and cl[-1] not in self.conv.type_maps and cl[-1] not in self.unit.types):
                pname, cl = cl[-1], cl[:-1]
            params.append(RawParam(pname, self._parse_type_ref(cl, meta, assume_nonnull, arr_len, decayed)))
        return params, variadic

    def _parse_type_ref(self, toks: list[str], meta: dict, assume_nonnull: bool,
                        arr_len: int | None = None, extra_ptrs: int = 0) -> RawTypeRef:
        last_star = len(toks) if extra_ptrs else max((i for i, t in enumerate(toks) if t == "*"), default=len(toks))
        ptrs = sum(1 for t in toks if t == "*") + extra_ptrs
        is_const = any(t in self.s_const for t in (toks[:last_star] if ptrs else toks))
        c_tag = next((t for t in toks if t in self.s_c_tags), "")
        skip = self.s_const | self.s_c_tags | self.conv.syntax_set("ptr_drop_qual")
        base = " ".join(t for t in toks if t != "*" and t not in skip).strip()
        c_tok = self.conv.first_token("const_tok")
        raw = " ".join(([c_tok] if is_const and ptrs and c_tok else []) + ([base] if base else []))
        raw = f"{raw} {'*' * ptrs}" if ptrs else raw
        raw = f"{raw} [{arr_len}]" if arr_len is not None else raw
        inner_null, outer_null = meta.get("inner_null"), meta.get("nullable")
        nv = outer_null if ptrs >= 2 else (outer_null if outer_null is not None else inner_null)
        nullable = False if (nv is None and assume_nonnull and ptrs == 1) else nv
        return RawTypeRef(raw, base, ptrs, is_const, nullable, arr_len, None, meta.get("sal_dir", ""),
                          meta.get("sal_count", ""), meta.get("own", ""), in_nonnull_region=assume_nonnull,
                          sal_bytes=bool(meta.get("sal_bytes")), inner_null=inner_null, c_tag=c_tag)

    def _parse_objc(self, toks: list[str], pos: int, header: str, assume_nonnull: bool) -> tuple[int, bool]:
        self.unit.objc_headers.add(header)
        pos += 1
        k = pos
        while k < len(toks) and (toks[k].isidentifier() or toks[k] == ","):
            k += 1
        if k < len(toks) and toks[k] == ";":
            return k + 1, assume_nonnull
        owner = toks[pos] if pos < len(toks) and toks[pos].isidentifier() else ""
        s_end, s_prop = self.conv.syntax_set("objc_end"), self.conv.syntax_set("objc_property")
        s_nb, s_ne = self.conv.syntax_set("assume_nonnull_begin"), self.conv.syntax_set("assume_nonnull_end")
        s_getter = self.conv.syntax_set("objc_getter")
        while pos < len(toks) and toks[pos] not in s_end:
            t = toks[pos]
            if t == "{":
                pos = skip_balanced(toks, pos, "{", "}")
            elif t in s_nb or t in s_ne:
                assume_nonnull, pos = (t in s_nb), pos + 1
            elif t in ("-", "+") and pos + 1 < len(toks) and toks[pos + 1] == "(":
                end = find_decl_end(toks, pos, self.s_tags, self.s_attr_paren, s_end)
                self._parse_objc_method(toks[pos + 1:end], owner, t == "+", header, assume_nonnull)
                pos = end + (1 if end < len(toks) and toks[end] == ";" else 0)
            elif t in s_prop:
                end = find_decl_end(toks, pos, self.s_tags, self.s_attr_paren, s_end)
                body = toks[pos + 1:end]
                bpos = skip_balanced(body, 0, "(", ")") if body and body[0] == "(" else 0
                pattrs = body[1:bpos - 1] if bpos > 1 else []
                is_cls = bool(set(pattrs) & self.conv.syntax_set("objc_class_prop"))
                getter = next((pattrs[j + 2] for j in range(len(pattrs) - 2)
                               if pattrs[j] in s_getter and pattrs[j + 1] == "=" and pattrs[j + 2].isidentifier()), "")
                cl, meta = self._clean_attrs(body[bpos:])
                if meta["nullable"] is None and pattrs:
                    meta["nullable"] = self._clean_attrs(pattrs)[1]["nullable"]
                if len(cl) >= 2 and cl[-1].isidentifier():
                    self.unit.functions[f"{owner}.{cl[-1]}" if owner else cl[-1]] = RawFunc(
                        getter or cl[-1], self._parse_type_ref(cl[:-1], meta, assume_nonnull), [], kind="objc_msg",
                        owner=owner, is_static=is_cls, header=header)
                pos = end + (1 if end < len(toks) and toks[end] == ";" else 0)
            else:
                pos += 1
        return pos + (1 if pos < len(toks) and toks[pos] in s_end else 0), assume_nonnull

    def _parse_objc_method(self, toks: list[str], owner: str, is_static: bool, header: str,
                           assume_nonnull: bool) -> None:
        rp = skip_balanced(toks, 0, "(", ")")
        ret_clean, ret_meta = self._clean_attrs(toks[1:rp - 1])
        if owner and len(ret_clean) == 1 and ret_clean[0] in self.conv.syntax_set("objc_instancetype"):
            ret_clean = [owner, "*"]
        rest, sel_parts, params, tail, i = toks[rp:], [], [], [], 0
        while i < len(rest):
            if rest[i] in self.s_attr_paren and i + 1 < len(rest) and rest[i + 1] == "(":
                end = skip_balanced(rest, i + 1, "(", ")")
                tail.extend(rest[i:end])
                i = end
            elif i + 1 < len(rest) and rest[i + 1] == ":" and rest[i].isidentifier():
                sel_parts.append(rest[i] + ":")
                i += 2
                if i < len(rest) and rest[i] == "(":
                    prp = skip_balanced(rest, i, "(", ")")
                    pc, pm = self._clean_attrs(rest[i + 1:prp - 1])
                    has_name = prp < len(rest) and rest[prp].isidentifier() and rest[prp] not in self.s_attr_paren
                    params.append(RawParam(rest[prp] if has_name else f"arg{len(params)}",
                                           self._parse_type_ref(pc, pm, assume_nonnull)))
                    i = prp + (1 if has_name else 0)
            else:
                (sel_parts if not sel_parts and rest[i].isidentifier() and rest[i] not in self.s_attr_paren
                 else tail).append(rest[i])
                i += 1
        variadic = any(t in self.conv.syntax_set("varargs") for t in tail)
        _, tmeta = self._clean_attrs(tail)
        ret_meta.update({k: tmeta[k] for k in ("own", "avail") if tmeta[k]})
        if sel_parts:
            sel = "".join(sel_parts)
            self.unit.functions[f"{owner}.{sel}" if owner else sel] = RawFunc(
                sel, self._parse_type_ref(ret_clean, ret_meta, assume_nonnull), params, variadic, "objc_msg",
                owner=owner, is_static=is_static, availability=ret_meta["avail"], header=header)


def read_c_headers(conv: Convention, headers: list[tuple[str, bool]], search_dirs: list[Path] = (),
                   type_ranges: dict[str, tuple[int, int]] | None = None) -> RawUnit:
    """Reads a list of `(header_name, is_sdk)` headers with `CReader`."""
    reader = CReader(conv, search_dirs, type_ranges)
    for logical, is_sdk in headers:
        if (resolved := resolve_header(logical, is_sdk, reader.search_dirs, None, conv)) is None:
            raise FileNotFoundError(f"cannot locate header '{logical}'")
        reader.read_header(logical, resolved, 2 if is_sdk else 8, is_sdk)
    return reader.unit
