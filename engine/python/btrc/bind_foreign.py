"""Own JVM `.class`/`.jar` binary declaration reader (JVMS §4) and Web IDL declaration reader.

Zero third-party tools or metadata: parses JVM classfiles directly via `int.from_bytes` + stdlib
`zipfile`, and parses Web IDL files using lexical tables from `Convention.syntax`. Both emit the
same unified `RawUnit` IR as `bind_c.py`.
"""

from __future__ import annotations

import re
import zipfile
from pathlib import Path

from .bind_scan import skip_balanced, split_delim
from .conventions import Convention, RawConst, RawFunc, RawParam, RawType, RawTypeRef, RawUnit

IDL_COMMENT = re.compile(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"', re.DOTALL)
IDL_TOKEN = re.compile(r'[A-Za-z_][\w-]*|0[xX][0-9A-Fa-f]+|-?\d+(?:\.\d+)?|"(?:\\.|[^"\\])*"|[^\s]')
STR_ESC = {"\\": "\\\\", '"': '\\"', "\n": "\\n", "\r": "\\r", "\t": "\\t", "\0": "\\0"}


def _btrc_str_lit(sv: str, origin: str) -> str:
    out = []
    for ch in sv:
        if ch in STR_ESC:
            out.append(STR_ESC[ch])
        elif ord(ch) < 32:
            raise ValueError(f"{origin}: unsupported control byte 0x{ord(ch):02x} in JVM constant")
        else:
            out.append(ch)
    return '"' + "".join(out) + '"'


def _u(b: bytes, off: int, n: int) -> tuple[int, int]:
    if off + n > len(b):
        raise ValueError("truncated JVM binary")
    return int.from_bytes(b[off:off + n], "big"), off + n


def _skip(b: bytes, off: int, n: int) -> int:
    if off + n > len(b):
        raise ValueError("truncated JVM binary")
    return off + n


def _cp(pool: list, idx: int, origin: str):
    if not (0 < idx < len(pool)):
        raise ValueError(f"{origin}: JVM constant pool index out of range")
    return pool[idx]


def _parse_jvm_type(desc: str, pos: int) -> tuple[str, int]:
    ch = desc[pos]
    if ch == "[":
        inner, end = _parse_jvm_type(desc, pos + 1)
        return "[" + inner, end
    if ch == "L":
        semi = desc.index(";", pos)
        return desc[pos:semi + 1], semi + 1
    return ch, pos + 1


def parse_jvm_descriptor(desc: str) -> tuple[list[str], str]:
    """Splits a JVM method descriptor `(P1P2...)R` into `([param_descs], ret_desc)`."""
    if not desc.startswith("("):
        return [], desc
    pos, params = 1, []
    while pos < len(desc) and desc[pos] != ")":
        t, pos = _parse_jvm_type(desc, pos)
        params.append(t)
    ret, _ = _parse_jvm_type(desc, pos + 1)
    return params, ret


def _skip_elem_value(data: bytes, off: int) -> int:
    tag, off = _u(data, off, 1)
    ch = chr(tag)
    if ch in "BCDFIJSZs" or ch == "c":
        return _skip(data, off, 2)
    if ch == "e":
        return _skip(data, off, 4)
    if ch == "@":
        _, off = _read_annotation(data, off, [])
        return off
    if ch == "[":
        count, off = _u(data, off, 2)
        for _ in range(count):
            off = _skip_elem_value(data, off)
        return off
    raise ValueError(f"unknown JVM annotation tag '{ch}'")


def _read_annotation(data: bytes, off: int, pool: list) -> tuple[tuple[str, dict[str, int]], int]:
    type_idx, off = _u(data, off, 2)
    num_pairs, off = _u(data, off, 2)
    tname = pool[type_idx] if 0 < type_idx < len(pool) and isinstance(pool[type_idx], str) else ""
    simple = tname.strip("L;").rsplit("/", 1)[-1].rsplit("$", 1)[-1]
    vals: dict[str, int] = {}
    for _ in range(num_pairs):
        name_idx, off = _u(data, off, 2)
        aname = pool[name_idx] if 0 < name_idx < len(pool) and isinstance(pool[name_idx], str) else ""
        tag, next_off = _u(data, off, 1)
        if chr(tag) == "I":
            ci, off = _u(data, next_off, 2)
            if 0 < ci < len(pool) and isinstance(pool[ci], tuple) and pool[ci][0] == "int":
                vals[aname] = pool[ci][1]
        else:
            off = _skip_elem_value(data, off)
    return (simple, vals), off


def _read_ann_list(data: bytes, off: int, pool: list) -> tuple[list[tuple[str, dict[str, int]]], int]:
    count, off = _u(data, off, 2)
    out = []
    for _ in range(count):
        ann, off = _read_annotation(data, off, pool)
        out.append(ann)
    return out, off


def _read_param_annotations_attr(data: bytes, pool: list) -> list[list[tuple[str, dict[str, int]]]]:
    num_p, off = _u(data, 0, 1)
    res = []
    for _ in range(num_p):
        anns, off = _read_ann_list(data, off, pool)
        res.append(anns)
    return res


def parse_class_bytes(data: bytes, conv: Convention, unit: RawUnit, origin: str = "<jvm>") -> None:
    """Parses one JVM `.class` binary blob into `unit` using `conv.syntax` annotation roles."""
    magic, off = _u(data, 0, 4)
    if magic != 0xCAFEBABE:
        raise ValueError(f"{origin}: invalid JVM binary magic 0x{magic:08x}")
    off = _skip(data, off, 4)
    cp_count, off = _u(data, off, 2)
    pool: list = [None] * cp_count
    i = 1
    while i < cp_count:
        tag, off = _u(data, off, 1)
        if tag == 1:  # Utf8
            ln, off = _u(data, off, 2)
            end = _skip(data, off, ln)
            pool[i] = data[off:end].decode("utf-8", errors="replace")
            off = end
        elif tag == 3:  # Integer
            v, off = _u(data, off, 4)
            pool[i] = ("int", v - 0x100000000 if v >= 0x80000000 else v)
        elif tag == 4:  # Float (unsupported ConstantValue)
            off = _skip(data, off, 4)
        elif tag == 5:  # Long (2 slots)
            end = _skip(data, off, 8)
            pool[i] = ("long", int.from_bytes(data[off:end], "big", signed=True))
            off, i = end, i + 1
        elif tag == 6:  # Double (2 slots, unsupported ConstantValue)
            off, i = _skip(data, off, 8), i + 1
        elif tag == 8:  # String -> tagged tuple pointing to Utf8 slot
            si, off = _u(data, off, 2)
            pool[i] = ("str_ref", si)
        elif tag in (7, 16, 19, 20):  # Class, MethodType, Module, Package
            ri, off = _u(data, off, 2)
            pool[i] = ("ref", ri)
        elif tag in (9, 10, 11, 12, 17, 18):
            off = _skip(data, off, 4)
        elif tag == 15:
            off = _skip(data, off, 3)
        else:
            raise ValueError(f"{origin}: unknown JVM constant pool tag {tag}")
        i += 1

    def cp_class(idx: int) -> str:
        if 0 < idx < len(pool) and isinstance(pool[idx], tuple) and pool[idx][0] == "ref":
            ni = pool[idx][1]
            return pool[ni] if 0 < ni < len(pool) and isinstance(pool[ni], str) else ""
        return ""

    _, off = _u(data, off, 2)
    this_idx, off = _u(data, off, 2)
    _, off = _u(data, off, 2)
    this_cls = cp_class(this_idx)
    simple_cls = this_cls.rsplit("/", 1)[-1].replace("$", "_")
    iface_count, off = _u(data, off, 2)
    ifaces = []
    for _ in range(iface_count):
        ii, off = _u(data, off, 2)
        ifaces.append(cp_class(ii))
    unit.types[simple_cls] = RawType(simple_cls, "contract",
                                     closeable=bool(set(ifaces) & conv.syntax_set("java_closeable")), header=origin)
    unit.types[f"L{this_cls};"] = unit.types[simple_cls]

    s_jstr = conv.syntax_set("java_string_desc")
    f_count, off = _u(data, off, 2)
    for _ in range(f_count):
        f_acc, off = _u(data, off, 2)
        f_name_i, off = _u(data, off, 2)
        f_desc_i, off = _u(data, off, 2)
        a_count, off = _u(data, off, 2)
        cval = None
        for _ in range(a_count):
            an_i, off = _u(data, off, 2)
            a_len, off = _u(data, off, 4)
            end = _skip(data, off, a_len)
            if _cp(pool, an_i, origin) == "ConstantValue" and a_len == 2:
                cval = _cp(pool, int.from_bytes(data[off:end], "big"), origin)
            off = end
        if (f_acc & 0x0019) == 0x0019 and cval is not None:
            fname, fdesc = _cp(pool, f_name_i, origin), _cp(pool, f_desc_i, origin)
            if not isinstance(fname, str) or not isinstance(fdesc, str):
                raise ValueError(f"{origin}: invalid JVM constant pool reference")
            if isinstance(cval, tuple) and cval[0] == "str_ref":
                sv = _cp(pool, cval[1], origin)
                if fdesc not in s_jstr or not isinstance(sv, str):
                    raise ValueError(f"{origin}: invalid JVM text ConstantValue")
                unit.consts[f"{simple_cls}.{fname}"] = RawConst(fname, _btrc_str_lit(sv, origin), "cstr",
                                                                origin, False, True)
            elif isinstance(cval, tuple) and cval[0] in ("int", "long"):
                if fdesc in s_jstr or fdesc not in conv.type_maps:
                    raise ValueError(f"{origin}: mismatched JVM numeric ConstantValue")
                unit.consts[f"{simple_cls}.{fname}"] = RawConst(fname, str(cval[1]), fdesc, origin, False, True,
                                                                cval[0])
            else:
                raise ValueError(f"{origin}: invalid JVM ConstantValue entry")

    s_nl, s_nn = conv.syntax_set("java_nullable"), conv.syntax_set("java_nonnull")
    s_ui, s_wk = conv.syntax_set("java_ui_thread"), conv.syntax_set("java_worker_thread")
    s_av = conv.syntax_set("java_availability")
    m_count, off = _u(data, off, 2)
    for _ in range(m_count):
        m_acc, off = _u(data, off, 2)
        m_name_i, off = _u(data, off, 2)
        m_desc_i, off = _u(data, off, 2)
        a_count, off = _u(data, off, 2)
        m_anns, p_anns, p_names = [], [], []
        for _ in range(a_count):
            an_i, off = _u(data, off, 2)
            a_len, off = _u(data, off, 4)
            end = _skip(data, off, a_len)
            a_name, blob = _cp(pool, an_i, origin), data[off:end]
            if a_name in ("RuntimeVisibleAnnotations", "RuntimeInvisibleAnnotations"):
                m_anns.extend(_read_ann_list(blob, 0, pool)[0])
            elif a_name in ("RuntimeVisibleParameterAnnotations", "RuntimeInvisibleParameterAnnotations"):
                got = _read_param_annotations_attr(blob, pool)
                while len(p_anns) < len(got):
                    p_anns.append([])
                for idx, extra in enumerate(got):
                    p_anns[idx].extend(extra)
            elif a_name == "MethodParameters":
                pc, poff = _u(blob, 0, 1)
                for _ in range(pc):
                    pni, poff = _u(blob, poff, 2)
                    poff = _skip(blob, poff, 2)
                    pn = _cp(pool, pni, origin) if pni else ""
                    if not isinstance(pn, str):
                        raise ValueError(f"{origin}: invalid JVM parameter name reference")
                    p_names.append(pn)
            off = end
        if not (m_acc & 0x0001):
            continue
        mname, mdesc = _cp(pool, m_name_i, origin), _cp(pool, m_desc_i, origin)
        if not isinstance(mname, str) or not isinstance(mdesc, str):
            raise ValueError(f"{origin}: invalid JVM member constant pool reference")
        if mname in ("<clinit>", "<init>"):
            continue
        p_descs, ret_desc = parse_jvm_descriptor(mdesc)
        ret_null = next((n in s_nl for n, _ in m_anns if n in s_nl or n in s_nn), None)
        thread = next(("ui" if n in s_ui else "worker" for n, _ in m_anns if n in s_ui or n in s_wk), "")
        avail = next((f"api {v.get('api', v.get('value', ''))}" for n, v in m_anns if n in s_av), "")
        params = [
            RawParam(
                p_names[idx] if idx < len(p_names) and p_names[idx] else f"arg{idx}",
                RawTypeRef(pd, pd, nullable=next(
                    (n in s_nl for n, _ in (p_anns[idx] if idx < len(p_anns) else ()) if n in s_nl or n in s_nn), None
                )),
            )
            for idx, pd in enumerate(p_descs)
        ]
        unit.functions[f"{simple_cls}.{mname}"] = RawFunc(
            mname, RawTypeRef(ret_desc, ret_desc, nullable=ret_null), params, kind="jvm_fn",
            owner=this_cls, is_static=bool(m_acc & 0x0008), jni_sig=mdesc, thread=thread,
            availability=avail, header=origin,
        )


def read_java_files(conv: Convention, paths: list[Path]) -> RawUnit:
    """Reads `.class` files and `.jar` archives into a `RawUnit`."""
    unit = RawUnit()
    jar_exts, cls_exts = conv.syntax_set("java_jar_ext"), tuple(conv.syntax_set("java_class_ext"))
    for p in paths:
        real = p.resolve()
        unit.files_read.append(real)
        if real.suffix in jar_exts:
            with zipfile.ZipFile(real, "r") as zf:
                for entry in sorted(zf.namelist()):
                    if entry.endswith(cls_exts):
                        parse_class_bytes(zf.read(entry), conv, unit, f"{real.name}!{entry}")
        else:
            parse_class_bytes(real.read_bytes(), conv, unit, real.name)
    return unit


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
                pos = (toks.index(";", pos) if ";" in toks[pos:] else n - 1) + 1
        return self.unit

    def _read_ext_attrs(self, toks: list[str], pos: int) -> tuple[list[str], int]:
        exposed: list[str] = []
        if pos >= len(toks) or toks[pos] != "[":
            return exposed, pos
        end = skip_balanced(toks, pos, "[", "]")
        inner, s_exp = toks[pos + 1:end - 1], self.conv.syntax_set("idl_exposed")
        for i, t in enumerate(inner):
            if t in s_exp and i + 2 < len(inner) and inner[i + 1] == "=":
                if inner[i + 2] == "(":
                    rp = skip_balanced(inner, i + 2, "(", ")")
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
            end = toks.index(";", pos) if ";" in toks[pos:] else len(toks)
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
            return (toks.index(";", pos) if ";" in toks[pos:] else len(toks)) + 1
        name, pos = toks[pos], pos + 1
        if pos < len(toks) and toks[pos] == ":":
            pos += 2
        if pos >= len(toks) or toks[pos] != "{":
            return (toks.index(";", pos) if ";" in toks[pos:] else len(toks)) + 1
        end = skip_balanced(toks, pos, "{", "}")
        self._parse_body(kw, name, toks[pos + 1:end - 1], thread, origin)
        return end + (1 if end < len(toks) and toks[end] == ";" else 0)

    def _parse_body(self, kw: str, owner: str, body: list[str], thread: str, origin: str) -> None:
        if kw in self.conv.syntax_set("idl_enum"):
            variants = [(t.strip('"'), idx) for idx, t in enumerate(t for t in body if t.startswith('"'))]
            self.unit.types[owner] = RawType(owner, "choice_set", variants=variants, header=origin)
            return
        self.unit.types.setdefault(owner, RawType(owner, "contract", header=origin))
        s_stat = self.conv.syntax_set("idl_static")
        s_mem = self.conv.syntax_set("idl_member_mod") | s_stat
        for st in split_delim(body, ";", "({", ")}"):
            _, i = self._read_ext_attrs(st, 0)
            is_stat = False
            while i < len(st) and st[i] in s_mem:
                is_stat = is_stat or (st[i] in s_stat)
                i += 1
            if i >= len(st):
                continue
            if "(" in st[i:]:
                lp = st.index("(", i)
                rp = skip_balanced(st, lp, "(", ")") - 1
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
