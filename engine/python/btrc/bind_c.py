"""Own C / Objective-C / Windows SAL declaration parser (no clang, no third-party tools).

Driven entirely by `Convention.syntax` tables from `spec/conventions/*.btrd`: extracts function
prototypes, typedefs, structs, enums (`CF_ENUM`/`NS_ENUM`), `#define` and global constants, SAL
annotations, nullability/ownership attributes, and Objective-C `@interface` methods into `RawUnit`.
"""

from __future__ import annotations

from pathlib import Path
import re

from .bind_eval import (cast_spec, convert_c_const, eval_enum_body, eval_int_typed, has_alias_cycle,
                        is_ptr_only_union, match_str_macro, resolve_scalar_type, sync_cast_range)
from .bind_objc import parse_objc_block
from .bind_scan import (C_TOKEN, clean_attrs, failed_decl_names, find_decl_end, parse_c_declarator, parse_c_type_ref,
                        resolve_header, resolve_header_traced, scan_c_source, skip_balanced, split_delim,
                        split_fn_proto, split_typedef_base, top_group_ops, trailing_paren, walk_graph)
from .conventions import Convention, RawConst, RawFunc, RawParam, RawType, RawTypeRef, RawUnit


class CReader:
    """Convention-driven recursive reader for C, Objective-C, and Windows SAL declarations."""

    def __init__(self, conv: Convention, search_dirs: list[Path] = (),
                 type_ranges: dict[str, tuple[int, int]] | None = None, quote_dirs: list[Path] = (),
                 bool_type: str = ""):
        self.conv, self.search_dirs, self.quote_dirs, self.unit = conv, list(search_dirs), list(quote_dirs), RawUnit()
        self.bool_type = bool_type
        self.visited, self.seen_files, self.top_paths = {}, set(), set()
        self.hdr_children, self.hdr_parents, self.top_aliases = {}, {}, {}
        self.enum_vals, self.macros = {}, {}
        cw, self.cast_ranges, self.drop_quals = cast_spec(conv, type_ranges)
        self.cast_words, self._base_cast_ranges = set(cw), dict(self.cast_ranges)
        self.s_tu_mac = conv.syntax_set("transparent_union_macro")
        self.s_tu_attr, self.s_op_mac = conv.syntax_set("transparent_union_attr"), conv.syntax_set("opaque_ptr_macro")
        self.s_ign = conv.syntax_union("ignored", "ignored_blocks", "objc_skip", "transparent_union_macro")
        self._spec_handles = [re.compile(h["pattern"]) for h in conv.handles if h.get("catchAll", "")[:1] != "t"]
        self.s_const = conv.syntax_union("const_tok", "const_kw")
        self.s_objc_if = conv.syntax_union("objc_interface", "objc_protocol")
        self.s_tags = conv.syntax_union("type_decl", "struct_kw", "union_kw", "enum_kw")
        self.s_c_tags, self.s_block = conv.syntax_union("struct_kw", "union_kw", "enum_kw"), conv.syntax_set("block_op")
        self.s_forbid = self.s_c_tags | conv.syntax_set("c_type_kw")
        self.s_bad_qual = ((conv.syntax_set("qualifiers") - conv.syntax_set("c_type_kw") - self.drop_quals)
                           | conv.syntax_set("atomic_kw"))
        self._decl_args = (self.s_block, self.drop_quals, self._eval, self.s_const, self.s_forbid, self.s_bad_qual)
        self._unb_skip = self.s_forbid | self.drop_quals | self.s_bad_qual
        self._bad_cast_toks = conv.syntax_set("c_type_kw") | self.s_bad_qual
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
            inc_path, _, hit_sdk = resolve_header_traced(
                inc_name, inc_sdk, self.search_dirs, None if inc_sdk else current_dir, self.conv,
                sdk_fallback=True, quote_dirs=self.quote_dirs)
            if inc_path is not None:
                kid, child_sdk = inc_path.resolve(), hit_sdk or is_sdk
                if real is not None:
                    self.hdr_children.setdefault(real, set()).add(kid)
                    self.hdr_parents.setdefault(kid, set()).add(real)
                nxt = min(follow_depth - 1, 1) if child_sdk and not is_sdk else follow_depth - 1
                has_objc = self.read_header(inc_name, inc_path, nxt, child_sdk, False) or has_objc
        saw_objc = self._parse_tokens(toks, logical, real, defines)
        return has_objc or saw_objc

    def _eval_typed(self, expr: str) -> tuple[int, int] | None:
        return eval_int_typed(expr, self.enum_vals, self.cast_words, self.cast_ranges, self.drop_quals)

    def _eval(self, expr: str) -> int | None:
        return None if (res := self._eval_typed(expr)) is None else res[0]

    def _record_macro(self, name: str, body: str, header: str, real: Path | None) -> None:
        self.macros[name] = body
        self.enum_vals.pop(name, None)
        self.unit.consts.pop(name, None)
        if (tv := self._eval_typed(body)) is not None:
            self.enum_vals[name] = tv
            self.unit.consts[name] = RawConst(name, str(tv[0]), "<int_lit>", header, False, True, header_path=real)
        elif (hit := match_str_macro(body, C_TOKEN, skip_balanced, self._const_macros)) is not None:
            self.unit.consts[name] = RawConst(name, hit[0], hit[1], header, False, True, header_path=real)
        elif (ref := self.unit.consts.get(body)) is not None and body.isidentifier():
            self.unit.consts[name] = RawConst(name, ref.value, ref.type_hint, header,
                                              ref.nullable, ref.is_macro, ref.c_tag, ref.in_nonnull, real)

    def _flush_defs(self, defs: list[tuple[int, str, str]], di: int, upto: int,
                    header: str, real: Path | None, seen: list[tuple[str, str]]) -> int:
        while di < len(defs) and defs[di][0] <= upto:
            _, dn, db = defs[di]
            self._record_macro(dn, db, header, real)
            seen.append((dn, db))
            di += 1
        return di

    def _parse_tokens(self, toks: list[str], header: str, real: Path | None,
                      defines: list[tuple[int, str, str]] = ()) -> bool:
        pos, n, assume_nonnull, saw_objc, di, seen_defs = 0, len(toks), False, False, 0, []
        s_nb, s_ne, s_stor, s_oskip = (self.conv.syntax_set(r) for r in (
            "assume_nonnull_begin", "assume_nonnull_end", "storage", "objc_skip"))
        while pos < n:
            di = self._flush_defs(defines, di, pos, header, real, seen_defs)
            tok = toks[pos]
            if tok in (";", "}"):
                pos += 1
            elif tok in s_stor and pos + 1 < n and toks[pos + 1].startswith('"'):
                pos += 3 if pos + 2 < n and toks[pos + 2] == "{" else 2
            elif tok in s_nb or tok in s_ne:
                assume_nonnull, pos = (tok in s_nb), pos + 1
            elif tok in self.s_objc_if:
                saw_objc = True
                pos, assume_nonnull = parse_objc_block(self, toks, pos, header, assume_nonnull, real)
            elif tok in self.s_ign:
                saw_objc = saw_objc or tok in s_oskip
                pos = skip_balanced(toks, pos + 1, "(", ")") if pos + 1 < n and toks[pos + 1] == "(" else pos + 1
            elif tok == "{":
                pos = skip_balanced(toks, pos, "{", "}")
            else:
                end = find_decl_end(toks, pos, self.s_tags, self.s_attr_paren, self.s_objc_if)
                if toks[pos:end]:
                    prev_r = dict(self.cast_ranges) if seen_defs else None
                    self._parse_stmt(toks[pos:end], header, assume_nonnull, real)
                    if prev_r is not None and self.cast_ranges != prev_r:
                        for dn, db in seen_defs:
                            self._record_macro(dn, db, header, real)
                pos = end + (1 if end < n and toks[end] == ";" else 0)
        self._flush_defs(defines, di, n, header, real, seen_defs)
        if saw_objc and real is None:
            self.unit.objc_headers.add((header, False))
        return saw_objc

    def _clean_attrs(self, toks: list[str]) -> tuple[list[str], dict]:
        return clean_attrs(toks, self.conv, self.s_ign)

    def _resolve_scalar(self, name: str) -> str:
        res = resolve_scalar_type(name, self.unit.types, self._parse_type_ref)
        return name if (res and res not in self.conv.type_maps and name in self.cast_ranges) else res

    def _parse_cf_enum(self, toks: list[str], header: str, real: Path | None) -> None:
        if len(toks) > 4 and toks[1] == "(":
            rp = skip_balanced(toks, 1, "(", ")")
            inner = toks[2:rp - 1]
            if "," in inner and (ci := inner.index(",")) + 1 < len(inner):
                utr = self._parse_type_ref(inner[:ci], {}, False)
                under, name = (f"{utr.c_tag} {utr.raw}" if utr.c_tag else utr.raw), inner[ci + 1]
                variants, failed = (self._parse_enum_body(toks[rp:], header, real, under)
                                    if rp < len(toks) and toks[rp] == "{" else ([], False))
                self.unit.types[name] = RawType(name, "choice_set", variants=variants, underlying=under,
                                                eval_failed=failed, header=header)
                self._sync_cast(name)

    def _parse_stmt(self, stmt: list[str], header: str, assume_nonnull: bool, real: Path | None) -> None:
        c = self.conv
        if stmt[0] in c.syntax_set("type_decl"):
            return self._parse_typedef(stmt[1:], header, real)
        if stmt[0] in c.syntax_set("cf_enum"):
            return self._parse_cf_enum(stmt, header, real)
        if stmt[0] in self.s_op_mac and len(stmt) >= 4 and stmt[1] == "(" and stmt[2].isidentifier():
            self.unit.types[f"{stmt[2]}_t"] = RawType(
                f"{stmt[2]}_t", "type_alias", target=RawTypeRef(f"{stmt[2]}_s *", f"{stmt[2]}_s", 1), header=header)
            return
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
            res = self._resolve_scalar(tref.raw) if tref.pointers == 0 and not tref.c_tag else ""
            is_b = bool(self.bool_type and self.conv.type_maps.get(res, {}).get("to") == self.bool_type)
            cv = (convert_c_const(tv[0], self.cast_ranges.get(res), is_b)
                  if res in self.conv.type_maps and tv is not None else None)
            if cv is not None:
                self.enum_vals[cn] = cv
                self.unit.consts[cn] = RawConst(cn, str(cv[0]), tref.raw, header, False, True, tref.c_tag, False, real)
            else:
                self.enum_vals.pop(cn, None)
                nl = True if (tv is not None and tv[0] == 0) else tref.nullable
                self.unit.consts[cn] = RawConst(cn, cn, tref.raw, header, nl, False, tref.c_tag, assume_nonnull, real)

    def _sync_cast(self, name: str) -> None:
        sync_cast_range(name, self.unit.types, self.conv, self._base_cast_ranges, self.cast_ranges,
                        self.cast_words, self._parse_type_ref, self._bad_cast_toks)

    def _mark_unbindable(self, toks: list[str], header: str) -> None:
        known = frozenset(self.conv.type_maps) | frozenset(
            k for k, v in self.unit.types.items() if v.kind != "unbindable")
        for name in failed_decl_names(toks, self._unb_skip, known):
            if name and name not in self._unb_skip:
                self.unit.types[name] = RawType(name, "unbindable", header=header)
                self.cast_ranges.pop(name, None)

    def _known_type(self, name: str) -> bool:
        ut = self.unit.types.get(name)
        return name in self._unb_skip or name in self.conv.type_maps or (ut is not None and ut.kind != "unbindable")

    def _store_decl(self, base_spec: list[str], decl_toks: list[str], dm: dict, header: str,
                    assume_nonnull: bool = False, plain_fn=None) -> str | None:
        if (parsed := parse_c_declarator(decl_toks, *self._decl_args)) is None:
            return None
        dname, ptrs, kind, alen, harr, p_const, t_const = parsed
        if kind == "callable" and decl_toks and decl_toks[-1] == ")":
            lp, inner = trailing_paren(decl_toks)
            is_fnptr = decl_toks[0] == "(" and lp > 0 and bool({"*", "^"} & set(decl_toks[:lp]))
            if (not is_fnptr and inner and not top_group_ops(inner)[0] and (in0 := inner[0]).isidentifier()
                    and not self._known_type(in0)):
                if not (base_spec == [self.conv.first_token("void_tok")] and ptrs == 0 and len(inner) == 1
                        and decl_toks[0] not in ("*", "^", "(") and any(rx.match(in0) for rx in self._spec_handles)):
                    return None
        ret = ""
        if kind == "unbindable":
            self.unit.types[dname] = RawType(dname, "unbindable", header=header)
        elif kind == "callable":
            tref = RawTypeRef(" ".join(base_spec + decl_toks), dname, max(ptrs, 1),
                              fn_ptr=RawFunc(dname, RawTypeRef("", "")))
            self.unit.types[dname] = RawType(dname, "callable_sig", target=tref, header=header)
        elif kind == "ptr_array":
            tref = RawTypeRef(" ".join(base_spec + decl_toks), dname, max(ptrs, 1), array_len=0)
            self.unit.types[dname] = RawType(dname, "type_alias", target=tref, header=header)
        elif plain_fn is not None and ptrs == 0 and not harr:
            self.unit.types[dname] = plain_fn(dname)
            ret = dname
        else:
            ct = [self.conv.first_token("const_tok")] if p_const and ptrs and self.conv.first_token("const_tok") else []
            tref = self._parse_type_ref(base_spec + ct + ["*"] * ptrs, dm, assume_nonnull,
                                        alen if harr else None, top_const=t_const)
            if not tref.c_tag and has_alias_cycle(tref.base, dname, self.unit.types):
                if not (ptrs == 0 and not harr and dname in self.unit.types):
                    self.unit.types[dname] = RawType(dname, "unbindable", header=header)
            else:
                self.unit.types[dname] = RawType(dname, "type_alias", target=tref, header=header)
        self._sync_cast(dname)
        return ret

    def _parse_typedef(self, toks: list[str], header: str, real: Path | None) -> None:
        c = self.conv
        if not toks:
            return
        if toks[0] in c.syntax_set("cf_enum"):
            return self._parse_cf_enum(toks, header, real)
        if (lb := next((i for i, t in enumerate(toks) if t == "{"), -1)) >= 0:
            pre, all_q = self._clean_attrs(toks[:lb])[0], self.drop_quals | self.s_bad_qual
            j = next((i for i, t in enumerate(pre) if t not in all_q), len(pre))
            if j < len(pre):
                rebuilt = pre[j:] + toks[lb:]
                lc, bq = any(t in self.s_const for t in pre[:j]), any(t in self.s_bad_qual for t in pre[:j])
                if pre[j] in c.syntax_set("enum_kw"):
                    return self._parse_enum(rebuilt, header, real, is_typedef=True, lead_const=lc, bad_qual=bq)
                if pre[j] in c.syntax_set("struct_kw") or pre[j] in c.syntax_set("union_kw"):
                    return self._parse_struct(rebuilt, header, False, is_typedef=True, lead_const=lc, bad_qual=bq,
                                              raw_pre=toks[:lb])
        if not (decls := split_delim(toks, ",")):
            return
        c0, m0 = self._clean_attrs(decls[0])
        base_spec, d0 = split_typedef_base(c0, self.conv, self.s_const, self.s_c_tags)
        if not base_spec or self._store_decl(base_spec, d0, m0, header) is None:
            for dt in (*([d0] if d0 else []), *(self._clean_attrs(dk)[0] for dk in decls[1:])):
                self._mark_unbindable(dt, header)
            return
        for dk in decls[1:]:
            ck, dm = self._clean_attrs(dk)
            if self._store_decl(base_spec, ck, dm, header) is None:
                self._mark_unbindable(ck, header)

    def _parse_tag_decls(self, tail: list[str], base_toks: list[str], has_tag: bool, plain_fn,
                         header: str, assume_nonnull: bool, lead_const: bool = False, bad_qual: bool = False) -> None:
        c_tok, all_q = self.conv.first_token("const_tok"), self.drop_quals | self.s_bad_qual
        ct = [c_tok] if lead_const and c_tok else []
        bt = ct + base_toks
        for idx, decl in enumerate(split_delim(tail, ",")):
            cl, dm = self._clean_attrs(decl)
            if idx == 0:
                j = next((i for i, t in enumerate(cl) if t not in all_q), len(cl))
                bad_qual = bad_qual or any(t in self.s_bad_qual for t in cl[:j])
                if any(t in self.s_const for t in cl[:j]) and c_tok and not ct:
                    ct, bt = [c_tok], [c_tok] + base_toks
                cl = cl[j:]
            if bad_qual:
                self._mark_unbindable(cl, header)
                continue
            pfn = None if ct else plain_fn
            if (plain := self._store_decl(bt, cl, dm, header, assume_nonnull, pfn)) is None:
                self._mark_unbindable(cl, header)
            elif plain and not has_tag:
                bt, has_tag = ct + [plain], True

    def _parse_enum(self, toks: list[str], header: str, real: Path | None, is_typedef: bool = False,
                    lead_const: bool = False, bad_qual: bool = False) -> None:
        if (lb := next((i for i, t in enumerate(toks) if t == "{"), -1)) < 0:
            return
        rb = skip_balanced(toks, lb, "{", "}")
        head, under = self._clean_attrs(toks[:lb])[0], ""
        if ":" in head:
            ci = head.index(":")
            utr = self._parse_type_ref(head[ci + 1:], {}, False)
            under, head = (f"{utr.c_tag} {utr.raw}" if utr.c_tag else utr.raw), head[:ci]
        variants, failed = self._parse_enum_body(toks[lb:rb], header, real, under or "<int_lit>")
        tag = head[1] if len(head) > 1 and head[1].isidentifier() else ""
        mk = lambda nm: RawType(nm, "choice_set", variants=variants, underlying=under,
                                eval_failed=failed, header=header)
        if tag:
            self.unit.tags[tag] = mk(tag)
        if is_typedef:
            bt = head if tag else [head[0], "__anon_e"]
            self._parse_tag_decls(toks[rb:], bt, bool(tag), mk, header, False, lead_const, bad_qual)

    def _parse_enum_body(self, toks: list[str], header: str, real: Path | None,
                         type_hint: str = "<int_lit>") -> tuple[list[tuple[str, int]], bool]:
        return eval_enum_body(toks, header, real, type_hint, self.cast_ranges, self.enum_vals, self.unit.consts,
                              self._resolve_scalar, self._eval_typed, skip_balanced, split_delim)

    def _parse_struct(self, toks: list[str], header: str, assume_nonnull: bool, is_typedef: bool = False,
                      lead_const: bool = False, bad_qual: bool = False, raw_pre: list[str] | None = None) -> None:
        if (lb := next((i for i, t in enumerate(toks) if t == "{"), -1)) < 0:
            return
        rb = skip_balanced(toks, lb, "{", "}")
        raw_m = split_delim(toks[lb + 1:rb - 1], ";", "{(", "})")
        fields = [RawParam(cl[-1], self._parse_type_ref(cl[:-1], meta, assume_nonnull))
                  for cur in raw_m for cl, meta in [self._clean_attrs(cur)] if len(cl) >= 2 and cl[-1].isidentifier()]
        head = self._clean_attrs(toks[:lb])[0]
        tag = head[1] if len(head) > 1 and head[1].isidentifier() else ""
        is_u = bool(head) and head[0] in self.conv.syntax_set("union_kw")
        is_pu = is_u and is_ptr_only_union(raw_m, self._clean_attrs, self._parse_type_ref, assume_nonnull,
                                           (raw_pre if raw_pre is not None else toks[:lb]) + toks[rb:],
                                           self.s_tu_mac, self.s_tu_attr, self.s_ign, skip_balanced)
        kind = ("ptr_union" if is_pu else "union_agg") if is_u else "aggregate"
        mk = lambda nm: RawType(nm, kind, fields=fields, header=header)
        if tag:
            self.unit.tags[tag] = mk(tag)
        if is_typedef:
            bt = head if tag else [head[0], "__anon_s"]
            self._parse_tag_decls(toks[rb:], bt, bool(tag), mk, header, assume_nonnull, lead_const, bad_qual)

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
                    and cl[-1] not in self.s_forbid and cl[-1] not in self.drop_quals and cl[-2] not in self.s_c_tags
                    and cl[-1] not in self.conv.type_maps and cl[-1] not in self.unit.types):
                pname, cl = cl[-1], cl[:-1]
            params.append(RawParam(pname, self._parse_type_ref(cl, meta, assume_nonnull, arr_len, decayed)))
        return params, variadic

    def _parse_type_ref(self, toks: list[str], meta: dict, assume_nonnull: bool, arr_len: int | None = None,
                        extra_ptrs: int = 0, top_const: bool = False) -> RawTypeRef:
        return parse_c_type_ref(toks, meta, assume_nonnull, self.conv, self.s_const, self.s_c_tags,
                                arr_len, extra_ptrs, top_const)


def read_c_headers(conv: Convention, headers: list[tuple[str, bool]], search_dirs: list[Path] = (),
                   type_ranges: dict[str, tuple[int, int]] | None = None) -> RawUnit:
    """Reads a list of `(header_name, is_sdk)` headers with `CReader`."""
    reader = CReader(conv, search_dirs, type_ranges)
    for logical, is_sdk in headers:
        if (resolved := resolve_header(logical, is_sdk, reader.search_dirs, None, conv)) is None:
            raise FileNotFoundError(f"cannot locate header '{logical}'")
        reader.read_header(logical, resolved, 2 if is_sdk else 8, is_sdk)
    return reader.unit
