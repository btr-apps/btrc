"""Own Web IDL declaration reader emitting the unified `RawUnit` IR."""

from __future__ import annotations

import re
from pathlib import Path

from .bind_scan import matched_close, skip_balanced, split_delim
from .conventions import Convention, RawConst, RawFunc, RawParam, RawType, RawTypeRef, RawUnit

IDL_COMMENT = re.compile(
    r'//[^\n]*|/\*[^*]*(?:\*(?!/)[^*]*)*(?:\*/|$)|"(?:\\[^\n]|[^"\\\n])*(?:"|\\?(?:\n|$))', re.DOTALL)
IDL_TOKEN = re.compile(
    r'[A-Za-z_][\w-]*|0[xX][0-9A-Fa-f]+|-?\d+(?:\.\d+)?|"(?:\\[^\n]|[^"\\\n])*(?:"|\\?(?:\n|$))|[^\s]')


def _find_semi(toks: list[str], pos: int) -> int:
    try:
        return toks.index(";", pos)
    except ValueError:
        return len(toks)


class WebIdlReader:
    """Convention-driven Web IDL parser emitting `RawUnit`."""

    def __init__(self, conv: Convention):
        self.conv, self.unit = conv, RawUnit()
        self._thread_map = {r["exposure"]: r["effect"] for r in conv.rules_of("thread")
                            if "exposure" in r and "effect" in r}

    def read_text(self, text: str, origin: str = "<idl>") -> RawUnit:
        cleaned = IDL_COMMENT.sub(lambda m: m.group() if m.group().startswith('"') else " ", text)
        toks = IDL_TOKEN.findall(cleaned)
        pos, n = 0, len(toks)
        s_mod, s_decl = self.conv.syntax_set("idl_mod"), self.conv.syntax_set("idl_decl")
        while pos < n:
            exposed, pos = self._read_ext_attrs(toks, pos)
            thread = next((self._thread_map[e] for e in exposed if e in self._thread_map), "")
            while pos < n and toks[pos] in s_mod:
                pos += 1
            if pos >= n:
                break
            if toks[pos] in s_decl:
                pos = self._read_decl(toks, pos, thread, origin)
            else:
                pos = _find_semi(toks, pos) + 1
        return self.unit

    def _read_ext_attrs(self, toks: list[str], pos: int) -> tuple[list[str], int]:
        exposed: list[str] = []
        if pos >= len(toks) or toks[pos] != "[":
            return exposed, pos
        if (end := matched_close(toks, pos, "[", "]")) < 0:
            return exposed, len(toks)
        inner, s_exp = toks[pos + 1:end - 1], self.conv.syntax_set("idl_exposed")
        for i, t in enumerate(inner):
            if t in s_exp and i + 2 < len(inner) and inner[i + 1] == "=":
                if inner[i + 2] == "(":
                    if (rp := matched_close(inner, i + 2, "(", ")")) > 0:
                        exposed.extend(x for x in inner[i + 3:rp - 1] if x.isidentifier())
                else:
                    exposed.append(inner[i + 2])
        return exposed, end

    def _read_decl(self, toks: list[str], pos: int, thread: str, origin: str) -> int:
        kw, pos = toks[pos], pos + 1
        s_mod = self.conv.syntax_set("idl_mod")
        while pos < len(toks) and toks[pos] in s_mod:
            pos += 1
        if pos >= len(toks):
            return pos
        if kw in self.conv.syntax_set("idl_typedef"):
            end = _find_semi(toks, pos)
            if end > pos + 1:
                tref, _ = self._parse_type(toks, pos, end - 1)
                self.unit.types[toks[end - 1]] = RawType(toks[end - 1], "type_alias", target=tref, header=origin)
            return end + 1
        if kw in self.conv.syntax_set("idl_callback"):
            if pos < len(toks) and toks[pos] in self.conv.syntax_set("idl_decl"):
                pos += 1
            if pos >= len(toks):
                return pos
            name, pos = toks[pos], pos + 1
            self.unit.types[name] = RawType(name, "callable_sig", header=origin)
            if pos < len(toks) and toks[pos] == "{":
                end = skip_balanced(toks, pos, "{", "}")
                return end + (1 if end < len(toks) and toks[end] == ";" else 0)
            return _find_semi(toks, pos) + 1
        name, pos = toks[pos], pos + 1
        if pos < len(toks) and toks[pos] == ":":
            pos += 2
        if pos >= len(toks) or toks[pos] != "{":
            return _find_semi(toks, pos) + 1
        end = matched_close(toks, pos, "{", "}")
        self._parse_body(kw, name, toks[pos + 1:end - 1] if end >= 0 else toks[pos + 1:], thread, origin, end < 0)
        return (end + (1 if end < len(toks) and toks[end] == ";" else 0)) if end >= 0 else len(toks)

    def _parse_body(self, kw: str, owner: str, body: list[str], thread: str, origin: str,
                    unclosed: bool = False) -> None:
        if kw in self.conv.syntax_set("idl_enum"):
            ok = lambda t: (len(t) >= 2 and t[0] == '"' and t[-1] == '"'
                            and (len(t) - 1 - len(t[:-1].rstrip("\\"))) % 2 == 0)
            lits = [t[1:-1] for t in body if ok(t)]
            bad = unclosed or any((t != "," if i % 2 else not ok(t)) for i, t in enumerate(body))
            self.unit.types[owner] = RawType(owner, "choice_set", variants=[(v, i) for i, v in enumerate(lits)],
                                             eval_failed=bad, header=origin)
            return
        self.unit.types.setdefault(owner, RawType(owner, "contract", header=origin))
        s_stat, is_ns = self.conv.syntax_set("idl_static"), kw in self.conv.syntax_set("idl_namespace")
        s_mem = self.conv.syntax_set("idl_member_mod") | s_stat
        for st in split_delim(body, ";", "({", ")}"):
            _, i = self._read_ext_attrs(st, 0)
            is_stat = is_ns
            while i < len(st) and st[i] in s_mem:
                is_stat = is_stat or (st[i] in s_stat)
                i += 1
            if i >= len(st):
                continue
            if "(" in st[i:]:
                lp = st.index("(", i)
                if (rp := matched_close(st, lp, "(", ")") - 1) < lp:
                    continue
                ret_ref, _ = self._parse_type(st, i, lp - 1)
                self.unit.functions[f"{owner}.{st[lp - 1]}"] = RawFunc(
                    st[lp - 1], ret_ref, self._parse_idl_params(st[lp + 1:rp]), kind="idl_fn",
                    owner=owner, is_static=is_stat, thread=thread, header=origin,
                )
            elif "=" in st[i:]:
                eq = st.index("=", i)
                self.unit.consts[f"{owner}.{st[eq - 1]}"] = RawConst(
                    st[eq - 1], " ".join(st[eq + 1:]), " ".join(st[i:eq - 1]), origin,
                )
            elif len(st) - i >= 2:
                aname = st[-1]
                tref, _ = self._parse_type(st, i, len(st) - 1)
                self.unit.functions[f"{owner}.{aname}"] = RawFunc(
                    aname, tref, [], kind="idl_fn", owner=owner, is_static=is_stat, thread=thread, header=origin,
                )
                self.unit.types[owner].fields.append(RawParam(aname, tref))

    def _parse_idl_params(self, toks: list[str]) -> list[RawParam]:
        out, s_opt = [], self.conv.syntax_set("idl_optional")
        for ch in split_delim(toks, ",", "<([", ">)]"):
            _, i = self._read_ext_attrs(ch, 0)
            opt = False
            while i < len(ch) and ch[i] in s_opt:
                opt = True
                i += 1
            end = ch.index("=", i) if "=" in ch[i:] else len(ch)
            if end - i >= 2:
                tref, _ = self._parse_type(ch, i, end - 1)
                out.append(RawParam(ch[end - 1], tref, optional=opt))
        return out

    def _parse_type(self, toks: list[str], start: int, end: int) -> tuple[RawTypeRef, int]:
        seg = toks[start:end]
        if not seg:
            return RawTypeRef("", ""), end
        nullable = seg[-1] == "?"
        seg = seg[:-1] if nullable else seg
        if seg and seg[0] in self.conv.syntax_set("idl_promise") and "<" in seg and seg[-1] == ">":
            inner, _ = self._parse_type(seg, 2, len(seg) - 1)
            inner.is_promise = True
            if nullable:
                inner.nullable = True
            return inner, end
        if seg and seg[0] in self.conv.syntax_set("idl_sequence") and "<" in seg and seg[-1] == ">":
            inner_s = " ".join(seg[2:-1])
            return RawTypeRef(f"{seg[0]}<{inner_s}>", "", nullable=True if nullable else None, seq_elem=inner_s), end
        raw = " ".join(seg)
        return RawTypeRef(raw, raw, nullable=True if nullable else None), end


def read_webidl_files(conv: Convention, paths: list[Path]) -> RawUnit:
    """Reads one or more Web IDL files into a `RawUnit`."""
    reader = WebIdlReader(conv)
    for p in paths:
        real = p.resolve()
        reader.unit.files_read.append(real)
        reader.read_text(real.read_text(errors="replace"), real.name)
    return reader.unit
