"""Own C / Objective-C / Windows SAL declaration parser (no clang, no third-party tools).

Driven entirely by `Convention.syntax` tables from `spec/conventions/*.btrd`: extracts function
prototypes, typedefs, structs, enums (`CF_ENUM`/`NS_ENUM`), `#define` and global constants, SAL
annotations, nullability/ownership attributes, and Objective-C `@interface` methods into `RawUnit`.
"""

from __future__ import annotations

from pathlib import Path

from . import bind_c_decl, bind_c_valid, bind_eval, bind_graph, bind_objc, bind_scan
from .conventions import Convention, RawConst, RawFunc, RawParam, RawType, RawTypeRef, RawUnit


class CReader:
    """Convention-driven recursive reader for C, Objective-C, and Windows SAL declarations."""

    def __init__(self, conv: Convention, search_dirs: list[Path] = (),
                 type_ranges: dict[str, tuple[int, int]] | None = None, quote_dirs: list[Path] = (),
                 bool_type: str = ""):
        self.conv, self.search_dirs, self.quote_dirs, self.unit, self.bool_type = (
            conv, list(search_dirs), list(quote_dirs), RawUnit(), bool_type)
        self.visited, self.seen_files, self.top_paths, self._def_seq, self.hdr_children = {}, set(), set(), 0, {}
        self.hdr_parents, self.top_aliases, self.enum_vals, self.macros = {}, {}, {}, {}
        self._active_defs, self._sym_defs, self._def_ord, self._ord_out, self._def_gap = {}, {}, {}, {}, {}
        self._alias_deps, self._alias_base, self._cast_state, self._aliases = {}, {}, {}, bind_graph.AliasForest()
        self._non_int, self._dirty_casts, self._ord_min, self._ord_ver = set(), set(), {}, {}
        self._def_g = (self._active_defs, self._sym_defs, self._def_ord, self._ord_out, self._ord_min,
                       self._ord_ver, self._def_gap, self.enum_vals, self.unit.consts)
        self.objc_types = set(conv.syntax_union("objc_id", "objc_sel", "objc_instancetype"))
        self._objc_res = bind_scan.compile_objc_patterns(conv, self.objc_types)
        self._objc_no_angle = conv.syntax_union("objc_sel", "objc_instancetype")
        cw, self.cast_ranges, self.drop_quals = bind_eval.cast_spec(conv, type_ranges)
        self.cast_words, self._base_cast_ranges, cs = set(cw), dict(self.cast_ranges), conv.syntax_set
        self.s_op_mac, self.s_at, self.s_typeof = cs("opaque_ptr_macro"), cs("atomic_kw"), cs("typeof_kw")
        self.s_ign = conv.syntax_union("ignored", "ignored_blocks")
        self.s_bare = conv.syntax_union("bare_ignored", "transparent_union_macro", "objc_skip")
        self.s_bare_attr = conv.syntax_union("nullable", "nonnull", "returns_retained", "returns_not_retained",
                                             "consumed", "sal_in", "sal_out")
        self.s_bare_avail, self.s_stor, self.s_const = (
            cs("bare_avail"), cs("storage"), conv.syntax_union("const_tok", "const_kw"))
        self.s_objc_if = conv.syntax_union("objc_interface", "objc_protocol", "objc_class_fwd")
        self.s_c_tags, self.s_enum, self.s_block = (
            conv.syntax_union("struct_kw", "union_kw", "enum_kw"), cs("enum_kw"), cs("block_op"))
        self._ptr_ops = frozenset({"*"}) | self.s_block
        self._tag_stop = frozenset({"(", ")", "[", "]", ",", "="}) | self._ptr_ops
        self.s_tags, self.s_forbid = cs("type_decl") | self.s_c_tags, self.s_c_tags | cs("c_type_kw") | self.s_typeof
        self.s_bad_qual = (cs("qualifiers") - self.s_forbid - self.drop_quals) | self.s_at
        self._p_ctx = (self.drop_quals | self.s_bad_qual, self.s_forbid - self.s_c_tags - self.s_at - self.s_typeof,
                       self.s_c_tags, self.s_at, self._known_type, bool(self.s_objc_if), self._is_objc_type,
                       self._ptr_ops, self.s_typeof)
        self._decl_args = (self.s_block, self.drop_quals, self._eval, self.s_const, self.s_forbid, self.s_bad_qual,
                           self._p_ctx)
        self._unb_skip, self._bad_cast_toks = (self.s_forbid | self.drop_quals | self.s_bad_qual), (
            cs("c_type_kw") | self.s_bad_qual)
        self.s_attr_paren = self.s_ign | conv.syntax_union("avail_macro", "sal_in_reads", "sal_out_writes")
        self._non_fn_names = (self._unb_skip | self.s_bare | self.s_bare_avail | self.s_stor | self.s_bare_attr
                              | self.s_tags | self.s_op_mac | cs("cf_enum"))
        self._c_macros = {r["macro"]: r["type"] for r in conv.rules_of("const_macro") if "macro" in r and "type" in r}

    def read_header(self, logical: str, path: Path, follow_depth: int = 2, is_sdk: bool = False,
                    top_level: bool = True) -> bool:
        real = path.resolve()
        if top_level:
            self.top_paths.add(real)
            self.top_aliases.setdefault(real, set()).add((logical, is_sdk))
            if real in self.unit.objc_paths:
                self.unit.objc_headers.add((logical, is_sdk))
        if self.visited.get((real, is_sdk), -1) >= follow_depth:
            if real not in self.unit.objc_paths and (top_level or real in self.unit.c_included_paths):
                self._refresh_c_included()
            return real in self.unit.objc_paths
        self.visited[(real, is_sdk)] = follow_depth
        if real not in self.seen_files:
            self.seen_files.add(real)
            self.unit.files_read.append(real)
        toks, dirs = bind_scan.scan_c_source(real.read_text(errors="replace"), self.conv, follow_depth > 0)
        if self._parse_tokens(toks, logical, real, dirs, follow_depth, real.parent, is_sdk):
            self._mark_objc(real)
            return True
        if top_level or real in self.unit.c_included_paths:
            self._refresh_c_included()
        return False

    def _mark_objc(self, root: Path) -> None:
        added = bind_graph.walk_graph([root], self.hdr_parents, self.unit.objc_paths)
        self.unit.objc_paths.update(added)
        self.unit.objc_headers.update(a for rp in (added | {root}) for a in self.top_aliases.get(rp, ()))
        if added & self.unit.c_included_paths:
            self._refresh_c_included()

    def _refresh_c_included(self) -> None:
        self.unit.c_included_paths = bind_graph.walk_graph(self.top_paths, self.hdr_children, self.unit.objc_paths)

    def read_text(self, text: str, logical: str = "<memory>") -> None:
        toks, dirs = bind_scan.scan_c_source(text, self.conv, False)
        self._parse_tokens(toks, logical, None, dirs)

    def _eval_typed(self, expr: str) -> tuple[int, int] | None:
        return bind_eval.eval_int_typed(expr, self.enum_vals, self.cast_words, self.cast_ranges, self.drop_quals)

    def _eval(self, expr: str) -> int | None:
        return None if (res := self._eval_typed(expr)) is None else res[0]

    def _record_macro(self, name: str, body: str, header: str, real: Path | None, eval_val: bool = True) -> None:
        self.macros[name] = body
        self.enum_vals.pop(name, None)
        self.unit.consts.pop(name, None)
        if not eval_val:
            return
        if (tv := self._eval_typed(body)) is not None:
            self.enum_vals[name] = tv
            self.unit.consts[name] = RawConst(name, str(tv[0]), "<int_lit>", header, False, True, header_path=real)
        elif (hit := bind_eval.match_str_macro(body, bind_scan.C_TOKEN, bind_scan.matched_close, self._c_macros)):
            self.unit.consts[name] = RawConst(name, hit[0], hit[1], header, False, True, header_path=real)
        elif (ref := self.unit.consts.get(body)) is not None and body.isidentifier():
            self.unit.consts[name] = RawConst(name, ref.value, ref.type_hint, header,
                                              ref.nullable, ref.is_macro, ref.c_tag, ref.in_nonnull, real)

    def _drop_def(self, dn: str, clear_val: bool = True) -> tuple[bool, int | None, bool]:
        old_ord, was_unr = bind_graph.drop_active_def(dn, *self._def_g[:4])
        if (had := self.macros.pop(dn, None) is not None) and clear_val:
            self.enum_vals.pop(dn, None)
            self.unit.consts.pop(dn, None)
        return had, old_ord, was_unr

    def _flush_pp(self, dirs: list[tuple[int, str, object]], di: int, upto: int, hdr: str, real: Path | None,
                  depth: int, cur_dir: Path | None, is_sdk: bool) -> tuple[int, bool]:
        has_objc, pend = False, set()
        while di < len(dirs) and dirs[di][0] <= upto:
            _, kind, payload = dirs[di]
            if kind == "inc":
                if pend:
                    self._replay_defs(pend)
                inc_path, _, hit_sdk = bind_scan.resolve_header_traced(
                    *payload, self.search_dirs, None if payload[1] else cur_dir, self.conv,
                    sdk_fallback=True, quote_dirs=self.quote_dirs)
                if inc_path is not None:
                    kid, c_sdk = inc_path.resolve(), hit_sdk or is_sdk
                    if real is not None:
                        self.hdr_children.setdefault(real, set()).add(kid)
                        self.hdr_parents.setdefault(kid, set()).add(real)
                    nxt = min(depth - 1, 1) if c_sdk and not is_sdk else depth - 1
                    has_objc = self.read_header(payload[0], inc_path, nxt, c_sdk, False) or has_objc
            elif kind == "undef":
                hv, (hm, _, wu) = (payload in self.enum_vals or payload in self.unit.consts), self._drop_def(payload)
                if hm and (hv or wu) and self._sym_defs.get(payload):
                    pend.add(payload)
            else:
                dn, db = payload
                prev_v = (self.enum_vals.get(dn), self.unit.consts.get(dn))
                _, old_ord, was_unr = self._drop_def(dn, False)
                deps = (frozenset(tk for tk in bind_scan.C_TOKEN.findall(db) if tk.isidentifier())
                        if any(ch.isalpha() or ch == "_" for ch in db) else frozenset())
                self._def_seq += 1 if deps else 0
                cyc = bind_graph.set_active_def(dn, self._def_seq, db, hdr, real, deps, old_ord, *self._def_g)
                self._record_macro(dn, db, hdr, real, not cyc)
                cur_v = (self.enum_vals.get(dn), self.unit.consts.get(dn))
                if self._sym_defs.get(dn) and (cur_v != prev_v or cyc != was_unr):
                    pend.add(dn)
            di += 1
        if pend:
            self._replay_defs(pend)
        return di, has_objc

    def _replay_defs(self, changed: set[str]) -> None:
        dirty, ordered = bind_graph.topo_order_defs(changed, self._sym_defs, self._active_defs, self._def_ord)
        for dn in dirty:
            self.enum_vals.pop(dn, None)
            self.unit.consts.pop(dn, None)
        for dn, db, hdr, real in ordered:
            self._record_macro(dn, db, hdr, real)
        bind_graph.restore_def_ords(dirty, ordered, changed, self._active_defs, *self._def_g[2:6])
        changed.clear()

    def _parse_tokens(self, toks: list[str], header: str, real: Path | None,
                      dirs: list[tuple[int, str, object]] = (), depth: int = 0,
                      cur_dir: Path | None = None, is_sdk: bool = False) -> bool:
        pos, n, assume_nonnull, saw_objc, di = 0, len(toks), False, False, 0
        s_nb, s_ne, s_oskip = (
            self.conv.syntax_set(r) for r in ("assume_nonnull_begin", "assume_nonnull_end", "objc_skip"))
        while pos < n:
            di, inc_o = self._flush_pp(dirs, di, pos, header, real, depth, cur_dir, is_sdk)
            saw_objc = saw_objc or inc_o
            tok = toks[pos]
            if tok in (";", "}") or tok in self.s_bare:
                saw_objc, pos = (saw_objc or tok in s_oskip), pos + 1
            elif tok in self.s_stor and pos + 1 < n and toks[pos + 1].startswith('"'):
                pos += 3 if pos + 2 < n and toks[pos + 2] == "{" else 2
            elif tok in s_nb or tok in s_ne:
                assume_nonnull, pos = (tok in s_nb), pos + 1
            elif tok in self.s_objc_if:
                saw_objc = True
                pos, assume_nonnull = bind_objc.parse_objc_block(self, toks, pos, header, assume_nonnull, real)
            elif tok in self.s_ign:
                pos = (bind_scan.skip_balanced(toks, pos + 1, "(", ")")
                       if pos + 1 < n and toks[pos + 1] == "(" else pos + 1)
            elif tok == "{":
                pos = bind_scan.skip_balanced(toks, pos, "{", "}")
            else:
                end = bind_scan.find_decl_end(toks, pos, self.s_tags, self.s_attr_paren, self.s_objc_if, self._ptr_ops)
                if toks[pos:end]:
                    self._parse_stmt(toks[pos:end], header, assume_nonnull, real)
                    if self._dirty_casts and self._active_defs:
                        self._replay_defs(self._dirty_casts)
                    self._dirty_casts.clear()
                pos = end + (1 if end < n and toks[end] == ";" else 0)
        saw_objc |= self._flush_pp(dirs, di, n, header, real, depth, cur_dir, is_sdk)[1]
        if saw_objc and real is None:
            self.unit.objc_headers.add((header, False))
        return saw_objc

    def _clean_attrs(self, toks: list[str]) -> tuple[list[str], dict]:
        return bind_c_decl.clean_attrs(toks, self.conv, self.s_ign, self.s_bare, bool(self.s_objc_if))

    def _resolve_scalar(self, name: str) -> str:
        res = bind_eval.resolve_scalar_type(name, self.unit.types, self._parse_type_ref)
        return name if (res and res not in self.conv.type_maps and name in self.cast_ranges) else res

    def _parse_cf_enum(self, toks: list[str], header: str, real: Path | None) -> None:
        if len(toks) > 4 and toks[1] == "(" and (rp := bind_scan.matched_close(toks, 1, "(", ")")) > 0:
            inner = toks[2:rp - 1]
            if "," in inner and (ci := inner.index(",")) + 1 < len(inner):
                utr = self._parse_type_ref(inner[:ci], {}, False)
                under, name = (f"{utr.c_tag} {utr.raw}" if utr.c_tag else utr.raw), inner[ci + 1]
                vs, fail = (self._parse_enum_body(toks[rp:], header, real, under)
                            if rp < len(toks) and toks[rp] == "{" else ([], False))
                self.unit.types[name] = RawType(name, "choice_set", variants=vs, underlying=under,
                                                eval_failed=fail, header=header)
                self._sync_cast(name)

    def _parse_stmt(self, stmt: list[str], header: str, assume_nonnull: bool, real: Path | None) -> None:
        if stmt[0] in self.conv.syntax_set("type_decl"):
            return self._parse_typedef(stmt[1:], header, real)
        if stmt[0] in self.conv.syntax_set("cf_enum"):
            return self._parse_cf_enum(stmt, header, real)
        if (stmt[0] in self.s_op_mac and len(stmt) >= 4 and stmt[1] == "(" and stmt[2].isidentifier()
                and bind_scan.matched_close(stmt, 1, "(", ")") > 0):
            s, nm = f"{stmt[2]}_s", f"{stmt[2]}_t"
            self.unit.types[nm] = (RawType(nm, "unbindable", header=header) if self._aliases.check(nm, s)
                                   else RawType(nm, "type_alias", target=RawTypeRef(f"{s} *", s, 1), header=header))
            return self._sync_cast(nm)
        if (split := bind_scan.split_fn_proto(stmt, self.s_attr_paren, self._ptr_ops, self._non_fn_names)) is not None:
            head, meta = self._clean_attrs(split[0])
            meta.update({k: v for k, v in self._clean_attrs(split[2])[1].items()
                         if k in ("own", "avail", "nullable") and v not in (None, "")})
            if len(head) >= 2 and head[-1].isidentifier():
                params, variadic = bind_c_decl.parse_c_params(self, split[1], assume_nonnull)
                self.unit.functions[head[-1]] = RawFunc(
                    head[-1], self._parse_type_ref(head[:-1], meta, assume_nonnull), params, variadic, "c_fn",
                    availability=meta["avail"], header=header, header_path=real)
                return
        if stmt[0] in self.s_c_tags:
            return (self._parse_enum(stmt, header, real) if stmt[0] in self.s_enum
                    else self._parse_struct(stmt, header, assume_nonnull))
        clean, meta = self._clean_attrs(stmt)
        lhs = clean[:(eq_i := clean.index("=") if "=" in clean else len(clean))]
        if (len(lhs) >= 2 and not ({"{", "(", ","} & set(lhs)) and lhs[-1].isidentifier()
                and any(t in self.s_const for t in lhs[:-1])):
            tref, cn = self._parse_type_ref(lhs[:-1], meta, assume_nonnull), lhs[-1]
            prev_v = (self.enum_vals.get(cn), self.unit.consts.get(cn))
            self._drop_def(cn, False)
            tv = self._eval_typed(" ".join(clean[eq_i + 1:])) if eq_i < len(clean) else None
            res = self._resolve_scalar(tref.raw) if tref.pointers == 0 and not tref.c_tag else ""
            is_b = bool(self.bool_type and self.conv.type_maps.get(res, {}).get("to") == self.bool_type)
            cv = (bind_eval.convert_c_const(tv[0], self.cast_ranges.get(res), is_b)
                  if res in self.conv.type_maps and tv is not None else None)
            if cv is not None:
                self.enum_vals[cn] = cv
                self.unit.consts[cn] = RawConst(cn, str(cv[0]), tref.raw, header, False, True, tref.c_tag, False, real)
            else:
                self.enum_vals.pop(cn, None)
                nl = True if (tv is not None and tv[0] == 0) else tref.nullable
                self.unit.consts[cn] = RawConst(cn, cn, tref.raw, header, nl, False, tref.c_tag, assume_nonnull, real)
            if self._sym_defs.get(cn) and (self.enum_vals.get(cn), self.unit.consts.get(cn)) != prev_v:
                self._replay_defs({cn})

    def _sync_cast(self, name: str) -> None:
        self._aliases.sync(name, self.unit.types.get(name))
        bind_graph.sync_cast_graph(name, self.unit.types, self.conv, self._base_cast_ranges, self.cast_ranges,
                                   self._non_int, self.cast_words, self._bad_cast_toks, self._alias_deps,
                                   self._alias_base, self._cast_state, self._dirty_casts)

    def _mark_unbindable(self, toks: list[str], header: str, raw: bool = False) -> None:
        ids = (bind_scan.collect_failed_ids(toks, self._unb_skip) if raw
               else bind_c_valid.failed_decl_names(toks, self._p_ctx))
        for name in ids:
            self.unit.types[name] = RawType(name, "unbindable", header=header)
            self._sync_cast(name)

    def _is_objc_type(self, name: str) -> bool:
        return name not in self._objc_no_angle and (
            name in self.objc_types or (name not in self.unit.types and name not in self.conv.type_maps
                                        and any(rx.match(f"{name} *") for rx in self._objc_res)))

    def _known_type(self, name: str) -> bool:
        return (name in self._unb_skip or name in self.conv.type_maps or name in self.objc_types
                or ((ut := self.unit.types.get(name)) is not None and ut.kind != "unbindable"))

    def _store_decl(self, base_spec: list[str], decl_toks: list[str], dm: dict, header: str,
                    assume_nonnull: bool = False, plain_fn=None) -> str | None:
        if (parsed := bind_c_decl.parse_c_declarator(decl_toks, *self._decl_args)) is None:
            return None
        dname, ptrs, kind, alen, harr, p_const, t_const, _ = parsed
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
            self.unit.types[dname], ret = plain_fn(dname), dname
        else:
            ct = [self.conv.first_token("const_tok")] if p_const and ptrs and self.conv.first_token("const_tok") else []
            tref = self._parse_type_ref(base_spec + ct + ["*"] * ptrs, dm, assume_nonnull,
                                        alen if harr else None, top_const=t_const)
            if not tref.c_tag and (cyc := self._aliases.check(dname, tref.base)):
                if not (cyc == 1 and ptrs == 0 and not harr and dname in self.unit.types):
                    self.unit.types[dname] = RawType(dname, "unbindable", header=header)
            else:
                self.unit.types[dname] = RawType(dname, "type_alias", target=tref, header=header)
        self._sync_cast(dname)
        return ret

    def _parse_typedef(self, toks: list[str], header: str, real: Path | None) -> None:
        if not toks or toks[0] in self.conv.syntax_set("cf_enum"):
            return self._parse_cf_enum(toks, header, real) if toks else None
        if (lb := bind_scan.find_top_tok(toks, ("{",))) >= 0:
            pre, all_q = self._clean_attrs(toks[:lb])[0], self.drop_quals | self.s_bad_qual
            j = next((i for i, t in enumerate(pre) if t not in all_q), len(pre))
            if j < len(pre) and not (self._tag_stop & set(pre[j:])):
                rebuilt = pre[j:] + toks[lb:]
                lc, bq = any(t in self.s_const for t in pre[:j]), any(t in self.s_bad_qual for t in pre[:j])
                if pre[j] in self.s_c_tags:
                    return (self._parse_enum(rebuilt, header, real, True, lc, bq) if pre[j] in self.s_enum
                            else self._parse_struct(rebuilt, header, False, True, lc, bq, toks[:lb]))
        if not (decls := bind_scan.split_delim(toks, ",", allow_angle=bool(self.s_objc_if))):
            return
        c0, m0 = self._clean_attrs(decls[0])
        base_spec, d0 = bind_c_decl.split_typedef_base(c0, self.conv, self.s_const, self.s_c_tags, bool(self.s_objc_if))
        bc = bind_c_valid.check_typedef_base(base_spec, self._p_ctx, self.s_at, self.s_typeof)
        if bc or self._store_decl(base_spec, d0, m0, header) is None:
            raw0 = bc == 2 or not d0
            for i, dt in enumerate((c0 if raw0 else d0, *(self._clean_attrs(dk)[0] for dk in decls[1:]))):
                self._mark_unbindable(dt, header, raw=(i == 0 and raw0))
            return
        for dk in decls[1:]:
            ck, dm = self._clean_attrs(dk)
            if self._store_decl(base_spec, ck, dm, header) is None:
                self._mark_unbindable(ck, header)

    def _finish_tag(self, head: list[str], tail: list[str], anon: str, plain_fn, header: str,
                    assume_nonnull: bool, is_typedef: bool, lead_const: bool, bad_qual: bool) -> None:
        tag = head[1] if len(head) > 1 and head[1].isidentifier() else ""
        if tag:
            self.unit.tags[tag] = plain_fn(tag)
        if not is_typedef:
            return
        base_toks, has_tag = (head if tag else [head[0], anon]), bool(tag)
        c_tok, all_q, at_p = self.conv.first_token("const_tok"), self.drop_quals | self.s_bad_qual, False
        ct, bt = ([c_tok] if lead_const and c_tok else []), ([c_tok] if lead_const and c_tok else []) + base_toks
        for idx, decl in enumerate(bind_scan.split_delim(tail, ",")):
            cl, dm = self._clean_attrs(decl)
            if idx == 0:
                j = next((i for i, t in enumerate(cl) if t not in all_q), len(cl))
                bad_qual = bad_qual or any(t in self.s_bad_qual for t in cl[:j])
                at_p = j > 0 and j < len(cl) and cl[j - 1] in self.s_at and cl[j] == "("
                if any(t in self.s_const for t in cl[:j]) and c_tok and not ct:
                    ct, bt = [c_tok], [c_tok] + base_toks
                cl = cl[j:]
            if bad_qual or (plain := self._store_decl(
                    bt, cl, dm, header, assume_nonnull, None if ct else plain_fn)) is None:
                self._mark_unbindable(cl, header, raw=(idx == 0 and at_p))
            elif plain and not has_tag:
                bt, has_tag = ct + [plain], True

    def _parse_enum(self, toks: list[str], header: str, real: Path | None, is_typedef: bool = False,
                    lead_const: bool = False, bad_qual: bool = False) -> None:
        if (lb := bind_scan.find_top_tok(toks, ("{",))) < 0:
            return
        head, rb, under = self._clean_attrs(toks[:lb])[0], bind_scan.matched_close(toks, lb, "{", "}"), ""
        if self._tag_stop & set(head):
            return
        if ":" in head:
            utr = self._parse_type_ref(head[(ci := head.index(":")) + 1:], {}, False)
            under, head = (f"{utr.c_tag} {utr.raw}" if utr.c_tag else utr.raw), head[:ci]
        vs, failed = ([], True) if rb < 0 else self._parse_enum_body(toks[lb:rb], header, real, under or "<int_lit>")
        mk = lambda nm: RawType(nm, "choice_set", variants=vs, underlying=under, eval_failed=failed, header=header)
        self._finish_tag(head, [] if rb < 0 else toks[rb:], "__anon_e", mk, header, False, is_typedef,
                         lead_const, bad_qual)
        if rb < 0 and is_typedef:
            self._mark_unbindable(toks[lb:], header, raw=True)

    def _parse_enum_body(self, toks: list[str], header: str, real: Path | None,
                         type_hint: str = "<int_lit>") -> tuple[list[tuple[str, int]], bool]:
        items, failed, names = bind_eval.eval_enum_body(
            toks, header, real, type_hint, self.cast_ranges, self.enum_vals, self.unit.consts,
            self._resolve_scalar, self._eval_typed, bind_scan.matched_close, bind_scan.split_delim)
        for vn in names:
            self._drop_def(vn, False)
        if chg := {vn for vn in names if self._sym_defs.get(vn)}:
            self._replay_defs(chg)
        return items, failed

    def _parse_struct(self, toks: list[str], header: str, assume_nonnull: bool, is_typedef: bool = False,
                      lead_const: bool = False, bad_qual: bool = False, raw_pre: list[str] | None = None) -> None:
        if (lb := bind_scan.find_top_tok(toks, ("{",))) < 0:
            return
        head, rb = self._clean_attrs(toks[:lb])[0], bind_scan.matched_close(toks, lb, "{", "}")
        if rb < 0 or (self._tag_stop & set(head)):
            return self._mark_unbindable(toks[lb:], header, raw=True) if (rb < 0 and is_typedef) else None
        raw_m = bind_scan.split_delim(toks[lb + 1:rb - 1], ";", "{(", "})")
        fields = [RawParam(cl[-1], self._parse_type_ref(cl[:-1], meta, assume_nonnull))
                  for cur in raw_m for cl, meta in [self._clean_attrs(cur)] if len(cl) >= 2 and cl[-1].isidentifier()]
        is_u = bool(head) and head[0] in self.conv.syntax_set("union_kw")
        is_pu = is_u and bind_c_decl.is_ptr_only_union(raw_m, self, assume_nonnull,
                                                       (raw_pre if raw_pre is not None else toks[:lb]) + toks[rb:])
        mk = lambda nm: RawType(nm, ("ptr_union" if is_pu else "union_agg") if is_u else "aggregate",
                                fields=fields, header=header)
        self._finish_tag(head, toks[rb:], "__anon_s", mk, header, assume_nonnull, is_typedef, lead_const, bad_qual)

    def _parse_type_ref(self, toks: list[str], meta: dict, assume_nonnull: bool, arr_len: int | None = None,
                        extra_ptrs: int = 0, top_const: bool = False) -> RawTypeRef:
        return bind_c_decl.parse_c_type_ref(toks, meta, assume_nonnull, self.conv, self.s_const, self.s_c_tags,
                                            arr_len, extra_ptrs, top_const, bool(self.s_objc_if))


def read_c_headers(conv: Convention, headers: list[tuple[str, bool]], search_dirs: list[Path] = (),
                   type_ranges: dict[str, tuple[int, int]] | None = None) -> RawUnit:
    """Reads a list of `(header_name, is_sdk)` headers with `CReader`."""
    reader = CReader(conv, search_dirs, type_ranges)
    for logical, is_sdk in headers:
        if (resolved := bind_scan.resolve_header(logical, is_sdk, reader.search_dirs, None, conv)) is None:
            raise FileNotFoundError(f"cannot locate header '{logical}'")
        reader.read_header(logical, resolved, 2 if is_sdk else 8, is_sdk)
    return reader.unit
