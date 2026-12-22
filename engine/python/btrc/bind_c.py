"""Own C / Objective-C / Windows SAL declaration parser (no clang, no third-party tools).

Driven entirely by `Convention.syntax` tables from `spec/conventions/*.btrd`: extracts function
prototypes, typedefs, structs, enums (`CF_ENUM`/`NS_ENUM`), `#define` and global constants, SAL
annotations, nullability/ownership attributes, and Objective-C `@interface` methods into `RawUnit`.
"""

from __future__ import annotations

from pathlib import Path

from .bind_eval import cast_spec, convert_c_const, eval_int_typed, next_enum_val
from .bind_scan import (clean_attrs, find_decl_end, parse_c_type_ref, resolve_header, resolve_header_traced,
                        scan_c_source, skip_balanced, split_callable_typedef, split_delim, split_fn_proto,
                        strip_array_dims, walk_graph)
from .conventions import Convention, RawConst, RawFunc, RawParam, RawType, RawTypeRef, RawUnit


class CReader:
    """Convention-driven recursive reader for C, Objective-C, and Windows SAL declarations."""

    def __init__(self, conv: Convention, search_dirs: list[Path] = (),
                 type_ranges: dict[str, tuple[int, int]] | None = None, quote_dirs: list[Path] = ()):
        self.conv, self.search_dirs, self.quote_dirs, self.unit = conv, list(search_dirs), list(quote_dirs), RawUnit()
        self.visited, self.seen_files, self.top_paths = {}, set(), set()
        self.hdr_children, self.hdr_parents, self.top_aliases = {}, {}, {}
        self.enum_vals, self.macros = {}, {}
        self.cast_words, self.cast_ranges, self.drop_quals = cast_spec(conv, type_ranges)
        self.s_ign = conv.syntax_union("ignored", "ignored_blocks", "objc_skip")
        self.s_const = conv.syntax_union("const_tok", "const_kw")
        self.s_objc_if = conv.syntax_union("objc_interface", "objc_protocol")
        self.s_tags = conv.syntax_union("type_decl", "struct_kw", "union_kw", "enum_kw")
        self.s_c_tags, self.s_block = conv.syntax_union("struct_kw", "union_kw", "enum_kw"), conv.syntax_set("block_op")
        self.s_attr_paren = self.s_ign | conv.syntax_union("storage", "avail_macro", "sal_in_reads", "sal_out_writes")
        self._const_macros = {r["macro"]: r["type"] for r in conv.rules_of("const_macro")
                              if "macro" in r and "type" in r}

    def read_header(self, logical: str, path: Path, follow_depth: int = 2, is_sdk: bool = False,
                    top_level: bool = True) -> bool:
        real = path.resolve()
        if top_level:
            self.top_paths.add(real)
            self.top_aliases.setdefault(real, set()).add((logical, is_sdk))
            if real in self.unit.objc_paths:
                self.unit.objc_headers.add((logical, is_sdk))
        vkey = (real, is_sdk)
        if self.visited.get(vkey, -1) >= follow_depth:
            if real not in self.unit.objc_paths and (top_level or real in self.unit.c_included_paths):
                self._refresh_c_included()
            return real in self.unit.objc_paths
        self.visited[vkey] = follow_depth
        if real not in self.seen_files:
            self.seen_files.add(real)
            self.unit.files_read.append(real)
        if self._feed(real.read_text(errors="replace"), logical, follow_depth, real.parent, is_sdk, real):
            self._mark_objc(real)
            return True
        if top_level or real in self.unit.c_included_paths:
            self._refresh_c_included()
        return False

    def _mark_objc(self, root: Path) -> None:
        added = walk_graph([root], self.hdr_parents, self.unit.objc_paths)
        self.unit.objc_paths.update(added)
        self.unit.objc_headers.update(a for rp in (added | {root}) for a in self.top_aliases.get(rp, ()))
        if added & self.unit.c_included_paths:
            self._refresh_c_included()

    def _refresh_c_included(self) -> None:
        self.unit.c_included_paths.clear()
        self.unit.c_included_paths.update(walk_graph(self.top_paths, self.hdr_children, self.unit.objc_paths))

    def read_text(self, text: str, logical: str = "<memory>") -> None:
        self._feed(text, logical, 0, None, False)

    def _feed(self, text: str, logical: str, follow_depth: int, current_dir: Path | None,
              is_sdk: bool, real: Path | None = None) -> bool:
        toks, includes, defines = scan_c_source(text, self.conv, follow_depth > 0)
        has_objc = False
        for inc_name, inc_sdk in includes:
            use_sdk = inc_sdk or is_sdk
            inc_path, _, hit_sdk = resolve_header_traced(
                inc_name, use_sdk, self.search_dirs, None if use_sdk else current_dir, self.conv,
                sdk_fallback=True, quote_dirs=self.quote_dirs)
            if inc_path is not None:
                kid = inc_path.resolve()
                if real is not None:
                    self.hdr_children.setdefault(real, set()).add(kid)
                    self.hdr_parents.setdefault(kid, set()).add(real)
                nxt = min(follow_depth - 1, 1) if hit_sdk and not is_sdk else follow_depth - 1
                has_objc = self.read_header(inc_name, inc_path, nxt, hit_sdk, False) or has_objc
        for name, body in defines:
            self._record_macro(name, body, logical, real)
        saw_objc = self._parse_tokens(toks, logical, real)
        return has_objc or saw_objc

    def _eval_typed(self, expr: str) -> tuple[int, int] | None:
        return eval_int_typed(expr, self.enum_vals, self.cast_words, self.cast_ranges, self.drop_quals)

    def _eval(self, expr: str) -> int | None:
        return None if (res := self._eval_typed(expr)) is None else res[0]

    def _record_macro(self, name: str, body: str, header: str, real: Path | None) -> None:
        self.macros[name] = body
        if (tv := self._eval_typed(body)) is not None:
            self.enum_vals[name] = tv
            self.unit.consts[name] = RawConst(name, str(tv[0]), "int_lit", header, False, True, header_path=real)
        elif body.startswith('"') and body.endswith('"'):
            self.unit.consts[name] = RawConst(name, body, "cstr", header, False, True, header_path=real)
        elif (hit := next(((m, t) for m, t in self._const_macros.items()
                           if body.startswith(f"{m}(") and body.endswith(")")), None)):
            self.unit.consts[name] = RawConst(name, body[len(hit[0]) + 1:-1].strip(), hit[1], header, False, True,
                                              header_path=real)
        elif (ref := self.unit.consts.get(body)) is not None and body.isidentifier():
            self.unit.consts[name] = RawConst(name, ref.value, ref.type_hint, header,
                                              ref.nullable, ref.is_macro, ref.c_tag, ref.in_nonnull, real)

    def _parse_tokens(self, toks: list[str], header: str, real: Path | None) -> bool:
        pos, n, assume_nonnull, saw_objc = 0, len(toks), False, False
        s_nb, s_ne, s_stor, s_oskip = (self.conv.syntax_set(r) for r in (
            "assume_nonnull_begin", "assume_nonnull_end", "storage", "objc_skip"))
        while pos < n:
            tok = toks[pos]
            if tok in (";", "}"):
                pos += 1
            elif tok in s_stor and pos + 1 < n and toks[pos + 1].startswith('"'):
                pos += 3 if pos + 2 < n and toks[pos + 2] == "{" else 2
            elif tok in s_nb or tok in s_ne:
                assume_nonnull, pos = (tok in s_nb), pos + 1
            elif tok in self.s_objc_if:
                saw_objc = True
                pos, assume_nonnull = self._parse_objc(toks, pos, header, assume_nonnull, real)
            elif tok in self.s_ign:
                saw_objc = saw_objc or tok in s_oskip
                pos = skip_balanced(toks, pos + 1, "(", ")") if pos + 1 < n and toks[pos + 1] == "(" else pos + 1
            elif tok == "{":
                pos = skip_balanced(toks, pos, "{", "}")
            else:
                end = find_decl_end(toks, pos, self.s_tags, self.s_attr_paren, self.s_objc_if)
                if toks[pos:end]:
                    self._parse_stmt(toks[pos:end], header, assume_nonnull, real)
                pos = end + (1 if end < n and toks[end] == ";" else 0)
        if saw_objc and real is None:
            self.unit.objc_headers.add((header, False))
        return saw_objc

    def _clean_attrs(self, toks: list[str]) -> tuple[list[str], dict]:
        return clean_attrs(toks, self.conv, self.s_ign)

    def _parse_cf_enum(self, toks: list[str], header: str, real: Path | None) -> None:
        if len(toks) > 4 and toks[1] == "(":
            rp = skip_balanced(toks, 1, "(", ")")
            inner = toks[2:rp - 1]
            if "," in inner and (ci := inner.index(",")) + 1 < len(inner):
                under, name = " ".join(inner[:ci]), inner[ci + 1]
                variants, failed = (self._parse_enum_body(toks[rp:], header, real, under)
                                    if rp < len(toks) and toks[rp] == "{" else ([], False))
                self.unit.types[name] = RawType(name, "choice_set", variants=variants, underlying=under,
                                                eval_failed=failed, header=header)

    def _parse_stmt(self, stmt: list[str], header: str, assume_nonnull: bool, real: Path | None) -> None:
        c = self.conv
        if stmt[0] in c.syntax_set("type_decl"):
            return self._parse_typedef(stmt[1:], header, real)
        if stmt[0] in c.syntax_set("cf_enum"):
            return self._parse_cf_enum(stmt, header, real)
        if (split := split_fn_proto(stmt, self.s_attr_paren)) is not None:
            head, meta = self._clean_attrs(split[0])
            meta.update({k: v for k, v in self._clean_attrs(split[2])[1].items()
                         if k in ("own", "avail", "nullable") and v not in (None, "")})
            if len(head) >= 2 and head[-1].isidentifier():
                params, variadic = self._parse_params(split[1], assume_nonnull)
                rt = self._parse_type_ref(head[:-1], meta, assume_nonnull)
                self.unit.functions[head[-1]] = RawFunc(
                    head[-1], rt, params, variadic, "c_fn", availability=meta["avail"], header=header, header_path=real)
                return
        if stmt[0] in c.syntax_set("enum_kw"):
            return self._parse_enum(stmt, header, real)
        if stmt[0] in c.syntax_set("struct_kw") or stmt[0] in c.syntax_set("union_kw"):
            return self._parse_struct(stmt, header, assume_nonnull)
        clean, meta = self._clean_attrs(stmt)
        eq_i = clean.index("=") if "=" in clean else len(clean)
        lhs = clean[:eq_i]
        if (len(lhs) >= 2 and not ({"{", "(", ","} & set(lhs)) and lhs[-1].isidentifier()
                and any(t in self.s_const for t in lhs[:-1])):
            tref, cn = self._parse_type_ref(lhs[:-1], meta, assume_nonnull), lhs[-1]
            tv = self._eval_typed(" ".join(clean[eq_i + 1:])) if eq_i < len(clean) else None
            cv = (convert_c_const(tv[0], self.cast_ranges.get(tref.raw), tv[1])
                  if tref.pointers == 0 and tref.raw in self.conv.type_maps and tv is not None else None)
            if cv is not None:
                self.enum_vals[cn] = cv
                self.unit.consts[cn] = RawConst(cn, str(cv[0]), tref.raw, header, False, True, tref.c_tag, False, real)
            else:
                nl = True if (tv is not None and tv[0] == 0) else tref.nullable
                self.unit.consts[cn] = RawConst(cn, cn, tref.raw, header, nl, False, tref.c_tag, assume_nonnull, real)

    def _record_typedef_decls(self, clean: list[str], meta: dict, header: str) -> None:
        decls = split_delim(clean, ",")
        if not decls:
            return
        d0, a0, h0 = strip_array_dims(decls[0], self._eval)
        if len(d0) < 2 or not d0[-1].isidentifier():
            return
        fs = next((i for i, t in enumerate(d0) if t == "*"), len(d0) - 1)
        base_spec, items = d0[:fs], [(d0[fs:], meta, a0, h0)]
        for dk in decls[1:]:
            ck, dm = self._clean_attrs(dk)
            ck, ak, hk = strip_array_dims(ck, self._eval)
            items.append((ck, dm, ak, hk))
        for dtoks, dm, alen, harr in items:
            if dtoks and dtoks[-1].isidentifier():
                tref = self._parse_type_ref(base_spec + dtoks[:-1], dm, False, alen if harr else None)
                self.unit.types[dtoks[-1]] = RawType(dtoks[-1], "type_alias", target=tref, header=header)

    def _parse_typedef(self, toks: list[str], header: str, real: Path | None) -> None:
        c = self.conv
        if not toks:
            return
        if toks[0] in c.syntax_set("cf_enum"):
            return self._parse_cf_enum(toks, header, real)
        if "{" in toks:
            if toks[0] in c.syntax_set("enum_kw"):
                return self._parse_enum(toks, header, real, is_typedef=True)
            if toks[0] in c.syntax_set("struct_kw") or toks[0] in c.syntax_set("union_kw"):
                return self._parse_struct(toks, header, False, is_typedef=True)
        clean, meta = self._clean_attrs(toks)
        if not clean:
            return
        if (cb := split_callable_typedef(clean, self.s_block)) is not None:
            name, kind, rtoks, ptoks = cb
            fn = (None if kind == "ptr_array" else RawFunc(
                name, self._parse_type_ref(rtoks, meta, False), *self._parse_params(ptoks, False),
                "c_fn", header=header, header_path=real))
            tref = RawTypeRef(" ".join(clean), name, 1, array_len=0 if fn is None else None, fn_ptr=fn)
            self.unit.types[name] = RawType(name, "type_alias" if fn is None else "callable_sig", tref, header=header)
            return
        self._record_typedef_decls(clean, meta, header)

    def _parse_tag_decls(self, tail: list[str], base_toks: list[str], head_kw: str, plain_fn,
                         header: str, assume_nonnull: bool, is_enum: bool = False) -> None:
        for decl in split_delim(tail, ","):
            cl, dm = self._clean_attrs(decl)
            if (cb := split_callable_typedef((base_toks or [head_kw]) + cl, self.s_block)) is not None:
                self.unit.types[cb[0]] = RawType(cb[0], "callable_sig", header=header)
                continue
            cl, alen, harr = strip_array_dims(cl, self._eval)
            if not cl or not cl[-1].isidentifier():
                continue
            dname, ptr_part = cl[-1], cl[:-1]
            if not ptr_part and not harr:
                self.unit.types[dname] = plain_fn(dname)
                base_toks = [head_kw, dname] if is_enum else (base_toks or [dname])
            elif base_toks or harr:
                tref = self._parse_type_ref((base_toks or [head_kw, dname]) + ptr_part, dm, assume_nonnull,
                                            alen if harr else None)
                self.unit.types[dname] = RawType(dname, "type_alias", target=tref, header=header)

    def _parse_enum(self, toks: list[str], header: str, real: Path | None, is_typedef: bool = False) -> None:
        if (lb := next((i for i, t in enumerate(toks) if t == "{"), -1)) < 0:
            return
        rb = skip_balanced(toks, lb, "{", "}")
        variants, failed = self._parse_enum_body(toks[lb:rb], header, real)
        head = self._clean_attrs(toks[:lb])[0]
        tag = head[1] if len(head) > 1 and head[1].isidentifier() else ""
        mk = lambda nm: RawType(nm, "choice_set", variants=variants, eval_failed=failed, header=header)
        if tag:
            self.unit.types[tag] = mk(tag)
        if is_typedef:
            self._parse_tag_decls(toks[rb:], head if tag else [head[0], "__anon_e"], head[0], mk, header, False, True)

    def _parse_enum_body(self, toks: list[str], header: str, real: Path | None,
                         type_hint: str = "int_lit") -> tuple[list[tuple[str, int]], bool]:
        if not toks or toks[0] != "{":
            return [], False
        end = skip_balanced(toks, 0, "{", "}") - 1
        items, next_val, next_k, failed, valid = [], 0, 0, False, True
        for cur in split_delim(toks[1:end], ",", "(", ")"):
            if not cur[0].isidentifier():
                continue
            vname = cur[0]
            if "=" in cur:
                tv = self._eval_typed(" ".join(cur[cur.index("=") + 1:]))
                if tv is None:
                    failed, valid = True, False
                    continue
                next_val, next_k, valid = tv[0], tv[1], True
            elif not valid:
                continue
            self.enum_vals[vname] = (next_val, next_k)
            self.unit.consts[vname] = RawConst(vname, str(next_val), type_hint, header, False, True, header_path=real)
            items.append((vname, next_val))
            next_val, next_k = next_enum_val(next_val, next_k)
        return items, failed

    def _parse_struct(self, toks: list[str], header: str, assume_nonnull: bool, is_typedef: bool = False) -> None:
        if (lb := next((i for i, t in enumerate(toks) if t == "{"), -1)) < 0:
            return
        rb = skip_balanced(toks, lb, "{", "}")
        fields = [RawParam(cl[-1], self._parse_type_ref(cl[:-1], meta, assume_nonnull))
                  for cur in split_delim(toks[lb + 1:rb - 1], ";", "{(", "})")
                  for cl, meta in [self._clean_attrs(cur)] if len(cl) >= 2 and cl[-1].isidentifier()]
        head = self._clean_attrs(toks[:lb])[0]
        tag = head[1] if len(head) > 1 and head[1].isidentifier() else ""
        mk = lambda nm: RawType(nm, "aggregate", fields=fields, header=header)
        if tag:
            self.unit.types[tag] = mk(tag)
        if is_typedef:
            self._parse_tag_decls(toks[rb:], head if tag else [], head[0], mk, header, assume_nonnull)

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
            if lp > 0 and lp + 1 < len(cl) and (cl[lp + 1] == "*" or cl[lp + 1] in self.s_block):
                rp1 = skip_balanced(cl, lp, "(", ")")
                pname = cl[lp + 2] if lp + 2 < rp1 - 1 and cl[lp + 2].isidentifier() else ""
                rp2 = skip_balanced(cl, rp1, "(", ")") - 1 if rp1 < len(cl) and cl[rp1] == "(" else rp1
                fp_p, fp_v = self._parse_params(cl[rp1 + 1:rp2], assume_nonnull) if rp2 > rp1 else ([], False)
                fn = RawFunc(pname, self._parse_type_ref(cl[:lp], {}, assume_nonnull), fp_p, fp_v, "c_fn")
                tref = RawTypeRef(" ".join(cl), pname or "cb", 1, fn_ptr=fn, nullable=meta["nullable"])
                params.append(RawParam(pname, tref))
                continue
            arr_len, decayed = None, 0
            if cl.count("[") == 1 and cl[-1] == "]":
                bi = cl.index("[")
                if not (inner_b := cl[bi + 1:-1]):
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
        return parse_c_type_ref(toks, meta, assume_nonnull, self.conv, self.s_const, self.s_c_tags, arr_len, extra_ptrs)

    def _parse_objc(self, toks: list[str], pos: int, header: str, assume_nonnull: bool,
                    real: Path | None) -> tuple[int, bool]:
        pos += 1
        k = pos
        while k < len(toks) and (toks[k].isidentifier() or toks[k] == ","):
            k += 1
        if k < len(toks) and toks[k] == ";":
            return k + 1, assume_nonnull
        owner = toks[pos] if pos < len(toks) and toks[pos].isidentifier() else ""
        s_end, s_prop, s_getter = (self.conv.syntax_set(r) for r in ("objc_end", "objc_property", "objc_getter"))
        s_nb, s_ne = self.conv.syntax_set("assume_nonnull_begin"), self.conv.syntax_set("assume_nonnull_end")
        while pos < len(toks) and toks[pos] not in s_end:
            t = toks[pos]
            if t == "{":
                pos = skip_balanced(toks, pos, "{", "}")
            elif t in s_nb or t in s_ne:
                assume_nonnull, pos = (t in s_nb), pos + 1
            elif t in ("-", "+") and pos + 1 < len(toks) and toks[pos + 1] == "(":
                end = find_decl_end(toks, pos, self.s_tags, self.s_attr_paren, s_end)
                self._parse_objc_method(toks[pos + 1:end], owner, t == "+", header, assume_nonnull, real)
                pos = end + (1 if end < len(toks) and toks[end] == ";" else 0)
            elif t in s_prop:
                end = find_decl_end(toks, pos, self.s_tags, self.s_attr_paren, s_end)
                body = toks[pos + 1:end]
                bpos = skip_balanced(body, 0, "(", ")") if body and body[0] == "(" else 0
                pattrs = body[1:bpos - 1] if bpos > 1 else []
                getter = next((pattrs[j + 2] for j in range(len(pattrs) - 2)
                               if pattrs[j] in s_getter and pattrs[j + 1] == "=" and pattrs[j + 2].isidentifier()), "")
                cl, meta = self._clean_attrs(body[bpos:])
                if meta["nullable"] is None and pattrs:
                    meta["nullable"] = self._clean_attrs(pattrs)[1]["nullable"]
                if len(cl) >= 2 and cl[-1].isidentifier():
                    self.unit.functions[f"{owner}.{cl[-1]}" if owner else cl[-1]] = RawFunc(
                        getter or cl[-1], self._parse_type_ref(cl[:-1], meta, assume_nonnull), [], kind="objc_msg",
                        owner=owner, is_static=bool(set(pattrs) & self.conv.syntax_set("objc_class_prop")),
                        header=header, header_path=real)
                pos = end + (1 if end < len(toks) and toks[end] == ";" else 0)
            else:
                pos += 1
        return pos + (1 if pos < len(toks) and toks[pos] in s_end else 0), assume_nonnull

    def _parse_objc_method(self, toks: list[str], owner: str, is_static: bool, header: str,
                           assume_nonnull: bool, real: Path | None) -> None:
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
                owner=owner, is_static=is_static, availability=ret_meta["avail"], header=header, header_path=real)


def read_c_headers(conv: Convention, headers: list[tuple[str, bool]], search_dirs: list[Path] = (),
                   type_ranges: dict[str, tuple[int, int]] | None = None) -> RawUnit:
    """Reads a list of `(header_name, is_sdk)` headers with `CReader`."""
    reader = CReader(conv, search_dirs, type_ranges)
    for logical, is_sdk in headers:
        if (resolved := resolve_header(logical, is_sdk, reader.search_dirs, None, conv)) is None:
            raise FileNotFoundError(f"cannot locate header '{logical}'")
        reader.read_header(logical, resolved, 2 if is_sdk else 8, is_sdk)
    return reader.unit
