"""Objective-C `@interface`/`@protocol` declaration parser driven by `apple.btrd` syntax roles."""

from __future__ import annotations

from pathlib import Path

from .bind_scan import find_decl_end, matched_close, skip_angle, skip_balanced
from .conventions import RawFunc, RawParam, RawTypeRef


def _prop_attr(pattrs: list[str], keys: frozenset[str]) -> str:
    return next((pattrs[j + 2] for j in range(len(pattrs) - 2)
                 if pattrs[j] in keys and pattrs[j + 1] == "=" and pattrs[j + 2].isidentifier()), "")


def _extended(toks: list[str], pos: int) -> tuple[list[str], str]:
    """The words between angle brackets after the name of a class or protocol, and the superclass."""
    words, above = [], ""
    while pos < len(toks):
        if (angle := skip_angle(toks, pos)) is not None:
            pos, words = angle[0], words + angle[1]
        elif toks[pos] == "(":
            pos = skip_balanced(toks, pos, "(", ")")
        elif toks[pos] == ":" and pos + 1 < len(toks):
            above, pos = toks[pos + 1], pos + 2
        else:
            break
    return words, above


def _keep(reader, fn: RawFunc, name: str = "") -> None:
    """Takes a method. A property goes by its `name` too, where nothing else has that. If a class and its objects each
    have a method by the same name, both are kept."""
    functions, key = reader.unit.functions, f"{fn.owner}.{fn.name}".lstrip(".")
    known = functions.get(key)
    if known is not None and known.name == fn.name and known.is_static != fn.is_static:
        functions["-+"[known.is_static] + key], functions["-+"[fn.is_static] + key] = known, fn
    functions[key] = fn
    if name:
        functions.setdefault(f"{fn.owner}.{name}".lstrip("."), fn)


def _forget_parameters(reader, toks: list[str], pos: int, inner: list[str]) -> None:
    """Every object is an `id` for the type parameters of a class, as in `NSArray<ObjectType>`, once it's compiled."""
    names = {name for name, after in zip(inner, [*inner[1:], ","]) if name.isidentifier() and after in (",", ":")
             and name not in reader.objc_types and name not in reader.unit.protocols}
    end = next((k for k in range(pos, len(toks)) if toks[k] in reader.conv.syntax_set("objc_end")), len(toks))
    if names:
        toks[pos:end] = [reader.conv.first_token("objc_id") if tok in names else tok for tok in toks[pos:end]]


def parse_objc_block(reader, toks: list[str], pos: int, header: str, assume_nonnull: bool,
                     real: Path | None) -> tuple[int, bool]:
    """Parses one Objective-C `@interface`/`@protocol`/`@class` block, recording types, methods, and properties."""
    is_proto = toks[pos] in reader.conv.syntax_set("objc_protocol")
    pos += 1
    k, fwd = pos, []
    while k < len(toks):
        if toks[k].isidentifier():
            fwd.append(toks[k])
            k += 1
        elif toks[k] == ",":
            k += 1
        elif toks[k] == "<" and (ang := skip_angle(toks, k)) is not None:
            k = ang[0]
        else:
            break
    if k < len(toks) and toks[k] == ";":
        reader.objc_types.update(fwd)
        return k + 1, assume_nonnull
    owner = toks[pos] if pos < len(toks) and toks[pos].isidentifier() else ""
    if owner:
        reader.objc_types.add(owner)
        reader.unit.protocols |= {owner} if is_proto else set()
        (words, above), known = _extended(toks, pos + 1), reader.unit.extends.setdefault(owner, [])
        known[:0] = [each for each in words if each in reader.unit.protocols and each not in known]
        known += [above] if above else []
    if not is_proto and (made_for := skip_angle(toks, pos + 1)) is not None:
        _forget_parameters(reader, toks, *made_for)
    s_end, s_prop, s_getter, s_setter, s_ro = (
        reader.conv.syntax_set(r) for r in ("objc_end", "objc_property", "objc_getter", "objc_setter", "objc_readonly"))
    s_nb, s_ne = reader.conv.syntax_set("assume_nonnull_begin"), reader.conv.syntax_set("assume_nonnull_end")
    while pos < len(toks) and toks[pos] not in s_end:
        t = toks[pos]
        if t == "{":
            pos = skip_balanced(toks, pos, "{", "}")
        elif t in s_nb or t in s_ne:
            assume_nonnull, pos = (t in s_nb), pos + 1
        elif t in ("-", "+") and pos + 1 < len(toks) and toks[pos + 1] == "(":
            end = find_decl_end(toks, pos, reader.s_tags, reader.s_attr_paren, s_end)
            _parse_objc_method(reader, toks[pos + 1:end], owner, t == "+", header, assume_nonnull, real)
            pos = end + (1 if end < len(toks) and toks[end] == ";" else 0)
        elif t in s_prop:
            end = find_decl_end(toks, pos, reader.s_tags, reader.s_attr_paren, s_end)
            body = toks[pos + 1:end]
            bpos = matched_close(body, 0, "(", ")") if body and body[0] == "(" else 0
            if bpos >= 0:
                pattrs = body[1:bpos - 1] if bpos > 1 else []
                getter = _prop_attr(pattrs, s_getter)
                cl, meta = reader._clean_attrs(body[bpos:])
                if meta["nullable"] is None and pattrs:
                    meta["nullable"] = reader._clean_attrs(pattrs)[1]["nullable"]
                if len(cl) >= 2 and cl[-1].isidentifier():
                    fn = RawFunc(
                        getter or cl[-1], reader._parse_type_ref(cl[:-1], meta, assume_nonnull), [], kind="objc_msg",
                        owner=owner, is_static=bool(set(pattrs) & reader.conv.syntax_set("objc_class_prop")),
                        header=header, header_path=real)
                    _keep(reader, fn, cl[-1])
                    if not (set(pattrs) & s_ro) and (void_t := reader.conv.first_token("void_tok")):
                        cust = _prop_attr(pattrs, s_setter)
                        setter = (cust + ":") if cust else f"set{cl[-1][0].upper()}{cl[-1][1:]}:"
                        sfn = RawFunc(setter, RawTypeRef(void_t, void_t), [RawParam(cl[-1], fn.result)],
                                      kind="objc_msg", owner=owner, is_static=fn.is_static, header=header,
                                      header_path=real)
                        known = reader.unit.functions.get(f"{owner}.{setter}".lstrip("."))
                        if known is None or known.is_static != fn.is_static:
                            _keep(reader, sfn)
            pos = end + (1 if end < len(toks) and toks[end] == ";" else 0)
        else:
            pos += 1
    return pos + (1 if pos < len(toks) and toks[pos] in s_end else 0), assume_nonnull


def _eat_param_attrs(reader, rest: list[str], i: int, s_p_paren: frozenset[str],
                     s_p_skip: frozenset[str], pm: dict) -> int:
    pattr = []
    while i < len(rest):
        if rest[i] in s_p_paren and i + 1 < len(rest) and rest[i + 1] == "(":
            end = skip_balanced(rest, i + 1, "(", ")")
            pattr.extend(rest[i:end])
            i = end
        elif rest[i] in s_p_skip:
            pattr.append(rest[i])
            i += 1
        else:
            break
    if pattr:
        _, am = reader._clean_attrs(pattr)
        if pm.get("nullable") is None and am["nullable"] is not None:
            pm["nullable"] = am["nullable"]
        if not pm.get("own") and am["own"]:
            pm["own"] = am["own"]
    return i


def _parse_objc_method(reader, toks: list[str], owner: str, is_static: bool, header: str,
                       assume_nonnull: bool, real: Path | None) -> None:
    if (rp := matched_close(toks, 0, "(", ")")) < 0:
        return
    ret_clean, ret_meta = reader._clean_attrs(toks[1:rp - 1])
    if own := bool(owner) and len(ret_clean) == 1 and ret_clean[0] in reader.conv.syntax_set("objc_instancetype"):
        ret_clean = [owner, "*"]
    rest, sel_parts, params, pre_attrs, tail, i = toks[rp:], [], [], [], [], 0
    s_skip = reader.s_attr_paren | reader.s_bare | reader.s_bare_avail | reader.s_stor | reader.s_bare_attr
    s_avail_p = reader.conv.syntax_set("avail_macro")
    s_ret_own = reader.conv.syntax_union("returns_retained", "returns_not_retained")
    s_p_paren, s_p_skip = reader.s_attr_paren - s_avail_p, s_skip - s_ret_own - s_avail_p - reader.s_bare_avail
    while i < len(rest):
        if rest[i] in reader.s_attr_paren and i + 1 < len(rest) and rest[i + 1] == "(":
            end = skip_balanced(rest, i + 1, "(", ")")
            (pre_attrs if not sel_parts else tail).extend(rest[i:end])
            i = end
        elif (i + 1 < len(rest) and rest[i + 1] == ":" and rest[i].isidentifier()) or rest[i] == ":":
            named = rest[i] != ":"
            sel_parts.append((rest[i] + ":") if named else ":")
            i += 2 if named else 1
            if i < len(rest) and rest[i] == "(":
                if (prp := matched_close(rest, i, "(", ")")) < 0:
                    return
                pc, pm = reader._clean_attrs(rest[i + 1:prp - 1])
                i = _eat_param_attrs(reader, rest, prp, s_p_paren, s_p_skip, pm)
            else:
                oid = reader.conv.first_token("objc_id")
                pc, pm = ([oid] if oid else []), {}
                i = _eat_param_attrs(reader, rest, i, s_p_paren, s_p_skip, pm)
            has_name = i < len(rest) and rest[i].isidentifier() and rest[i] not in s_skip
            params.append(RawParam(rest[i] if has_name else f"arg{len(params)}",
                                   reader._parse_type_ref(pc, pm, assume_nonnull)))
            i += 1 if has_name else 0
        else:
            if not sel_parts and rest[i].isidentifier() and rest[i] not in s_skip:
                sel_parts.append(rest[i])
            else:
                (pre_attrs if not sel_parts else tail).append(rest[i])
            i += 1
    variadic = any(t in reader.conv.syntax_set("varargs") for t in tail)
    _, pmeta = reader._clean_attrs(pre_attrs)
    _, tmeta = reader._clean_attrs(tail)
    for src, allow_nl in ((pmeta, True), (tmeta, False)):
        if src["own"] in ("retained", "not_retained"):
            ret_meta["own"] = src["own"]
        if src["avail"]:
            ret_meta["avail"] = src["avail"]
        if allow_nl and ret_meta["nullable"] is None and src["nullable"] is not None:
            ret_meta["nullable"] = src["nullable"]
    if sel_parts:
        sel = "".join(sel_parts)
        _keep(reader, RawFunc(
            sel, reader._parse_type_ref(ret_clean, ret_meta, assume_nonnull), params, variadic, "objc_msg", owner=owner,
            is_static=is_static, availability=ret_meta["avail"], header=header, header_path=real, returns_own=own))
