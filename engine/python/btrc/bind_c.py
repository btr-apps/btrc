"""Own C / Objective-C / Windows SAL declaration parser (no clang, no third-party tools).

Driven entirely by `Convention.syntax` tables from `spec/conventions/*.btrd`: extracts function
prototypes, typedefs, structs, enums (`CF_ENUM`/`NS_ENUM`), `#define` and global constants, SAL
annotations, nullability/ownership attributes, and Objective-C `@interface` methods into `RawUnit`.
"""

from __future__ import annotations

from dataclasses import replace
from functools import partial
from pathlib import Path

from . import bind_c_decl, bind_c_valid, bind_eval, bind_graph, bind_objc, bind_pp, bind_scan
from .conventions import ANON_TAG, Convention, RawConst, RawFunc, RawParam, RawType, RawTypeRef, RawUnit


class CReader:
    """Convention-driven recursive reader for C, Objective-C, and Windows SAL declarations."""

    def __init__(self, conv: Convention, search_dirs: list[Path] = (),
                 type_ranges: dict[str, tuple[int, int]] | None = None, quote_dirs: list[Path] = (),
                 bool_type: str = ""):
        self.conv, self.unit, self.bool_type, self.enum_vals, self.consts = conv, RawUnit(), bool_type, {}, {}
        self.pp, self.top_aliases = bind_pp.Preprocessor(conv, search_dirs, quote_dirs), {}
        self._alias_deps, self._alias_base, self._cast_state = {}, {}, {}
        self._non_int = set()
        self.objc_types = set(conv.syntax_union("objc_id", "objc_sel", "objc_instancetype"))
        self._objc_res = bind_scan.compile_objc_patterns(conv, self.objc_types)
        self._objc_no_angle = conv.syntax_union("objc_sel", "objc_instancetype")
        cw, self.cast_ranges, self.drop_quals = bind_eval.cast_spec(conv, type_ranges)
        self.cast_words, self._base_cast_ranges, cs = set(cw), dict(self.cast_ranges), conv.syntax_set
        self.s_at, self.s_typeof, self.s_int_mac, self.s_size = (
            cs("atomic_kw"), cs("typeof_kw"), cs("int_macro"), cs("size_op"))
        self.handle_macros = {m: r for r in reversed(conv.rules_of("handle_macro")) for m in r["macros"].split(",")}
        self._not_macros = conv.type_maps.keys() | conv.syntax_union(*conv.syntax)
        self._casts = (self.cast_words, self.cast_ranges, self.drop_quals, self.s_int_mac, self.s_size,
                       conv.char_unsigned)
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
                              | self.s_tags | self.handle_macros.keys() | cs("cf_enum"))
        self._c_macros = {r["macro"]: r["type"] for r in conv.rules_of("const_macro") if "macro" in r and "type" in r}

    def read_header(self, logical: str, path: Path, is_sdk: bool = False) -> None:
        """Reads a header after the ones before it, as one C file includes them."""
        self.top_aliases.setdefault(path.resolve(), set()).add((logical, is_sdk))
        self.pp.read(logical, path)
        self._parse_tokens(*self.pp.take(), logical)
        self._record_macros()
        seen = bind_graph.walk_graph(self.unit.objc_paths, self.pp.parents, set())
        self.unit.objc_paths = seen
        self.unit.objc_headers.update(name for top in seen for name in self.top_aliases.get(top, ()))
        self.unit.c_included_paths = bind_graph.walk_graph(self.top_aliases, self.pp.children, seen)

    def read_text(self, text: str, logical: str = "<memory>") -> None:
        self.pp.text(text)
        self._parse_tokens(*self.pp.take(), logical)
        self._record_macros()

    def _eval_typed(self, expr: str | list[str]) -> tuple[int, int] | None:
        tv = bind_eval.eval_int_typed(expr, self.enum_vals, *self._casts)
        return None if tv is None or tv[0] is None else tv

    def _eval(self, expr: str) -> int | None:
        return None if (res := self._eval_typed(expr)) is None else res[0]

    def _record_macros(self) -> None:
        """Works out what each macro is worth after the last line, where a program uses it. A macro that another names
        comes first, and stays a name in the other if it is one operand."""
        unit, left, known = self.unit, dict(self.pp.shown), dict(self.enum_vals)
        unit.consts, unit.sized, unit.macros = dict(self.consts), {}, frozenset(left)
        texts = {name: kind for name, kind in self._c_macros.items() if self.pp.macros.get(name, ((),))[0] is not None}
        todo, seen = [(name, False) for name in left], set()
        while todo:
            name, ready = todo.pop()
            if not ready and name in left and name not in seen:
                seen.add(name)
                todo += [(name, True), *((tok, False) for tok in left[name][1])]
            if not ready or left[name][0] is not None or left[name][1] == [name] or not left[name][2]:
                continue
            _, body, header, real = left[name]
            toks = bind_pp.expand(body, left, hidden=frozenset((name,)))
            const = partial(RawConst, name, header=header, nullable=False, is_macro=True, header_path=real)
            unit.consts.pop(name, None)
            tv = bind_eval.eval_int_typed(toks, known, *self._casts)
            one = toks[:1] == ["("] and bind_scan.matched_close(toks, 0, "(", ")") == len(toks)
            if bind_pp.LIMIT in toks or len(toks) > bind_eval.MAX_TOKENS:
                unit.consts[name] = const("", bind_pp.LIMIT)
            elif one and tv is None:
                left[name] = None, ["(", ")"], "", None  # what names it has no value either
            elif tv is not None:
                if one or len(toks) == 1:
                    known[name] = tv
                    del left[name]
                if tv[0] is None:
                    unit.sized[name] = const(" ".join(body), self.conv.syntax["wide_int"][tv[1] == 3])
                else:
                    unit.consts[name] = const(str(tv[0]), "<int_lit>")
            elif hit := bind_eval.match_str_macro(toks, bind_scan.matched_close, texts):
                unit.consts[name] = const(*hit)
            elif len(toks) == 1 and toks[0] in self.consts:
                unit.consts[name] = replace(self.consts[toks[0]], name=name, header=header, header_path=real)
            elif len(toks) == 1 and toks[0] in unit.functions:
                unit.functions[name] = replace(unit.functions[toks[0]], name=name, symbol=toks[0])

    def _parse_tokens(self, toks: list[str], marks: list[tuple[int, str, object]], header: str,
                      real: Path | None = None, assume_nonnull: bool = False) -> None:
        pos, n, at, outer, lead = 0, len(toks), 0, [], []
        s_nb, s_ne, s_oskip = (
            self.conv.syntax_set(r) for r in ("assume_nonnull_begin", "assume_nonnull_end", "objc_skip"))
        while pos < n or at < len(marks):
            if at < len(marks) and (marks[at][0] <= pos or pos >= n):
                _, kind, value = marks[at]
                at += 1
                if kind == "enter":
                    outer.append((header, real, assume_nonnull))
                    (header, real), assume_nonnull = value, False
                else:
                    header, real, assume_nonnull = outer.pop()
                continue
            tok = toks[pos]
            if tok in s_oskip or tok in self.s_objc_if:
                (self.unit.objc_paths.add(real) if real else self.unit.objc_headers.add((header, False)))
            if tok in (";", "}") or tok in self.s_bare:
                pos += 1
            elif tok in self.s_stor and pos + 1 < n and toks[pos + 1].startswith('"'):
                pos += 3 if pos + 2 < n and toks[pos + 2] == "{" else 2
            elif tok in s_nb or tok in s_ne:
                assume_nonnull, pos = (tok in s_nb), pos + 1
            elif tok in self.s_objc_if:
                pos, assume_nonnull = bind_objc.parse_objc_block(self, toks, pos, header, assume_nonnull, real)
            elif tok in self.s_ign:
                end = (bind_scan.skip_balanced(toks, pos + 1, "(", ")")
                       if pos + 1 < n and toks[pos + 1] == "(" else pos + 1)
                lead, pos = lead + toks[pos:end], end
            elif tok == "{":
                pos = bind_scan.skip_balanced(toks, pos, "{", "}")
            else:
                end = bind_scan.find_decl_end(toks, pos, self.s_tags, self.s_attr_paren, self.s_objc_if, self._ptr_ops,
                                              self._not_macros)
                stmt, kept = toks[pos:end], self.unit.statements
                before = {} if kept is None else self._known(stmt)
                if stmt:
                    self._parse_stmt(stmt, header, assume_nonnull, real, lead)
                if kept is not None:
                    for name in [name for name, each in self._known(stmt).items() if each != before.get(name)]:
                        kept.pop(name, None)  # a struct has its place where it says its fields
                        kept[name] = lead + stmt
                    if len(stmt) == 2 and stmt[0] in self.s_c_tags:
                        kept.setdefault(" ".join(stmt), stmt)  # `struct x;`
                lead, pos = [], end + (1 if end < n and toks[end] == ";" else 0)

    def _known(self, stmt: list[str]) -> dict[str, object]:
        """What is known by each name in a declaration. A tag goes by two words, `struct x`."""
        unit, words = self.unit, {"aggregate": "struct_kw", "choice_set": "enum_kw"}
        names = [name for name in stmt if name.isidentifier()]
        tags = {f"{self.conv.first_token(words.get(tag.kind, 'union_kw'))} {name}": tag
                for name in names if (tag := unit.tags.get(name))}
        return tags | {name: known for name in names if any(
            known := (unit.types.get(name), unit.functions.get(name), self.consts.get(name)))}

    def _clean_attrs(self, toks: list[str]) -> tuple[list[str], dict]:
        return bind_c_decl.clean_attrs(toks, self.conv, self.s_ign, self.s_bare, bool(self.s_objc_if))

    def _resolve_scalar(self, name: str) -> str:
        res = bind_eval.resolve_scalar_type(name, self.unit.types, self._parse_type_ref)
        return name if (res and res not in self.conv.type_maps and name in self.cast_ranges) else res

    def _parse_cf_enum(self, toks: list[str], header: str, real: Path | None) -> None:
        if len(toks) > 4 and toks[1] == "(" and (rp := bind_scan.matched_close(toks, 1, "(", ")")) > 0:
            under, name = [*bind_scan.split_delim(toks[2:rp - 1], ","), [""]][:2]
            utr = self._parse_type_ref(under, {}, False)
            under = f"{utr.c_tag} {utr.raw}" if utr.c_tag else utr.raw
            vs, fail = self._parse_enum_body(toks[rp:], header, real, under)
            if name[0]:
                self.unit.types[name[0]] = RawType(name[0], "choice_set", variants=vs, underlying=under,
                                                   eval_failed=fail, header=header)
                self._sync_cast(name[0])

    def _parse_stmt(self, stmt: list[str], header: str, assume_nonnull: bool, real: Path | None,
                    lead: list[str]) -> None:
        if stmt[0] in self.conv.syntax_set("type_decl"):
            return self._parse_typedef(stmt[1:], header, real)
        if stmt[0] in self.conv.syntax_set("cf_enum"):
            return self._parse_cf_enum(stmt, header, real)
        if ((mac := self.handle_macros.get(stmt[0])) and len(stmt) >= 4 and stmt[1] == "(" and stmt[2].isidentifier()
                and bind_scan.matched_close(stmt, 1, "(", ")") > 0):
            s, nm = mac["tag"].replace("{name}", stmt[2]), mac["alias"].replace("{name}", stmt[2])
            return self._store_alias(nm, RawTypeRef(f"{s} *", s, 1), header)
        if (split := bind_scan.split_fn_proto(stmt, self.s_attr_paren, self._ptr_ops, self._non_fn_names)) is not None:
            head, meta = self._clean_attrs(split[0])
            meta.update({k: v for k, v in self._clean_attrs(split[2])[1].items()
                         if k in ("own", "avail", "nullable") and v not in (None, "")})
            if len(head) >= 2 and head[-1].isidentifier():
                params, variadic = bind_c_decl.parse_c_params(self, split[1], assume_nonnull)
                self.unit.functions[head[-1]] = RawFunc(
                    head[-1], self._parse_type_ref(head[:-1], meta, assume_nonnull), params, variadic, "c_fn",
                    availability=meta["avail"], header=header, header_path=real,
                    never_null=bind_c_decl.never_null(lead + split[0] + split[2], len(params), self.conv))
                return
        if stmt[0] in self.s_c_tags:
            return (self._parse_enum(stmt, header, real) if stmt[0] in self.s_enum
                    else self._parse_struct(stmt, header, assume_nonnull))
        clean, meta = self._clean_attrs(stmt)
        lhs = clean[:(eq_i := clean.index("=") if "=" in clean else len(clean))]
        fixed = any(t in self.s_const for t in lhs[:-1])  # else it's worth what C last wrote to it
        if (len(lhs) >= 2 and not ({"{", "(", ","} & set(lhs)) and lhs[-1].isidentifier()
                and (fixed or any(t in self.s_stor for t in stmt))):
            tref, cn = self._parse_type_ref(lhs[:-1], meta, assume_nonnull), lhs[-1]
            tv = self._eval_typed(clean[eq_i + 1:]) if fixed else None
            res = self._resolve_scalar(tref.raw) if tref.pointers == 0 and not tref.c_tag else ""
            is_b = bool(self.bool_type and self.conv.type_maps.get(res, {}).get("to") == self.bool_type)
            cv = (bind_eval.convert_c_const(tv[0], self.cast_ranges.get(res), is_b)
                  if res in self.conv.type_maps and tv is not None else None)
            if cv is not None:
                self.enum_vals[cn] = cv
                self.consts[cn] = RawConst(cn, str(cv[0]), tref.raw, header, False, True, tref.c_tag, False, real)
            else:
                self.enum_vals.pop(cn, None)
                nl = True if (tv is not None and tv[0] == 0) else tref.nullable
                self.consts[cn] = RawConst(cn, cn, tref.raw, header, nl, False, tref.c_tag, assume_nonnull, real)

    def _sync_cast(self, name: str) -> None:
        bind_graph.sync_cast_graph(self, name)

    def _store_alias(self, name: str, tref: RawTypeRef, header: str) -> None:
        """Takes a typedef. C lets a header repeat one, and the reader looks once whether it leads back to itself."""
        known = self.unit.types.get(name)
        if known is not None and known.target == tref:
            self.unit.types[name] = replace(known, header=header)
        elif (circle := bind_graph.names_itself(name, tref, self.unit.types, self._alias_deps)) != 1:
            kind = "unbindable" if circle else "type_alias"
            self.unit.types[name] = RawType(name, kind, target=tref, header=header)
        self._sync_cast(name)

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
            fn_sig = bind_c_decl.parse_callable_sig(self, dname, base_spec, decl_toks, dm, assume_nonnull)
            tref = RawTypeRef(" ".join(base_spec + decl_toks), dname, max(ptrs, 1), fn_ptr=fn_sig)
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
            return self._store_alias(dname, tref, header) or ret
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
        self._finish_tag(head, [] if rb < 0 else toks[rb:], f"{ANON_TAG}e", mk, header, False, is_typedef,
                         lead_const, bad_qual)
        if rb < 0 and is_typedef:
            self._mark_unbindable(toks[lb:], header, raw=True)

    def _parse_enum_body(self, toks: list[str], header: str, real: Path | None, type_hint: str = "<int_lit>"):
        return bind_eval.eval_enum_body(
            self._clean_attrs(toks)[0], header, real, type_hint, self.cast_ranges, self.enum_vals, self.consts,
            self._resolve_scalar, self._eval_typed, bind_scan.matched_close, bind_scan.split_delim)[:2]

    def _parse_struct(self, toks: list[str], header: str, assume_nonnull: bool, is_typedef: bool = False,
                      lead_const: bool = False, bad_qual: bool = False, raw_pre: list[str] | None = None) -> None:
        if (lb := bind_scan.find_top_tok(toks, ("{",))) < 0:
            return
        head, rb = self._clean_attrs(toks[:lb])[0], bind_scan.matched_close(toks, lb, "{", "}")
        if rb < 0 or (self._tag_stop & set(head)):
            return self._mark_unbindable(toks[lb:], header, raw=True) if (rb < 0 and is_typedef) else None
        raw_m = bind_scan.split_delim(toks[lb + 1:rb - 1], ";", "{(", "})")
        fields = [each for cur in raw_m if cur for one in bind_c_decl.declarations(cur)
                  for each in bind_c_decl.parse_c_params(self, one, assume_nonnull)[0]]
        is_u = bool(head) and head[0] in self.conv.syntax_set("union_kw")
        is_pu = is_u and bind_c_decl.is_ptr_only_union(raw_m, self, assume_nonnull,
                                                       (raw_pre if raw_pre is not None else toks[:lb]) + toks[rb:])
        stag = head[1] if len(head) > 1 and head[1].isidentifier() else ""
        mk = lambda nm: RawType(nm, ("ptr_union" if is_pu else "union_agg") if is_u else "aggregate",
                                fields=fields, header=header, c_tag=stag)
        self._finish_tag(head, toks[rb:], f"{ANON_TAG}s", mk, header, assume_nonnull, is_typedef, lead_const, bad_qual)

    def _parse_type_ref(self, toks: list[str], meta: dict, assume_nonnull: bool, arr_len: int | None = None,
                        extra_ptrs: int = 0, top_const: bool = False) -> RawTypeRef:
        return bind_c_decl.parse_c_type_ref(toks, meta, assume_nonnull, self.conv, self.s_const, self.s_c_tags,
                                            arr_len, extra_ptrs, top_const, bool(self.s_objc_if))
