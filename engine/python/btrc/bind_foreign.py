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


def _u1(b: bytes, off: int) -> tuple[int, int]:
    return b[off], off + 1


def _u2(b: bytes, off: int) -> tuple[int, int]:
    return int.from_bytes(b[off:off + 2], "big"), off + 2


def _u4(b: bytes, off: int) -> tuple[int, int]:
    return int.from_bytes(b[off:off + 4], "big"), off + 4


def _parse_jvm_type(desc: str, pos: int) -> tuple[str, int]:
    """Parses one JVM field/param/return descriptor starting at `pos`."""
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
    tag, off = _u1(data, off)
    ch = chr(tag)
    if ch in "BCDFIJSZs" or ch == "c":
        return off + 2
    if ch == "e":
        return off + 4
    if ch == "@":
        _, off = _read_annotation(data, off, [])
        return off
    if ch == "[":
        count, off = _u2(data, off)
        for _ in range(count):
            off = _skip_elem_value(data, off)
        return off
    return off


def _read_annotation(data: bytes, off: int, pool: list) -> tuple[tuple[str, dict[str, int]], int]:
    type_idx, off = _u2(data, off)
    num_pairs, off = _u2(data, off)
    tname = pool[type_idx] if type_idx < len(pool) and isinstance(pool[type_idx], str) else ""
    simple = tname.strip("L;").rsplit("/", 1)[-1].rsplit("$", 1)[-1]
    vals: dict[str, int] = {}
    for _ in range(num_pairs):
        name_idx, off = _u2(data, off)
        aname = pool[name_idx] if name_idx < len(pool) and isinstance(pool[name_idx], str) else ""
        tag = chr(data[off])
        if tag == "I":
            ci, off = _u2(data, off + 1)
            if ci < len(pool) and isinstance(pool[ci], int):
                vals[aname] = pool[ci]
        else:
            off = _skip_elem_value(data, off)
    return (simple, vals), off


def _read_annotations_attr(data: bytes, pool: list) -> list[tuple[str, dict[str, int]]]:
    count, off = _u2(data, 0)
    out = []
    for _ in range(count):
        ann, off = _read_annotation(data, off, pool)
        out.append(ann)
    return out


def _read_param_annotations_attr(data: bytes, pool: list) -> list[list[tuple[str, dict[str, int]]]]:
    num_p, off = _u1(data, 0)
    res = []
    for _ in range(num_p):
        count, off = _u2(data, off)
        anns = []
        for _ in range(count):
            ann, off = _read_annotation(data, off, pool)
            anns.append(ann)
        res.append(anns)
    return res


def parse_class_bytes(data: bytes, conv: Convention, unit: RawUnit, origin: str = "<jvm>") -> None:
    """Parses one JVM `.class` binary blob into `unit` using `conv.syntax` annotation roles."""
    magic, off = _u4(data, 0)
    if magic != 0xCAFEBABE:
        raise ValueError(f"{origin}: invalid JVM classfile magic 0x{magic:08x}")
    off += 4  # minor + major version
    cp_count, off = _u2(data, off)
    pool: list = [None] * cp_count
    i = 1
    while i < cp_count:
        tag, off = _u1(data, off)
        if tag == 1:  # Utf8
            ln, off = _u2(data, off)
            pool[i] = data[off:off + ln].decode("utf-8", errors="replace")
            off += ln
        elif tag == 3:  # Integer
            v, off = _u4(data, off)
            pool[i] = v - 0x100000000 if v >= 0x80000000 else v
        elif tag == 4:  # Float
            off += 4
        elif tag in (5, 6):  # Long, Double (2 slots)
            v = int.from_bytes(data[off:off + 8], "big", signed=(tag == 5))
            pool[i] = v
            off += 8
            i += 1
        elif tag in (7, 8, 16, 19, 20):  # Class, String, MethodType, Module, Package
            pool[i], off = _u2(data, off)
        elif tag in (9, 10, 11, 12, 17, 18):  # Ref, NameAndType, Dynamic, InvokeDynamic
            off += 4
        elif tag == 15:  # MethodHandle
            off += 3
        else:
            raise ValueError(f"{origin}: unknown JVM constant pool tag {tag}")
        i += 1

    def cp_class(idx: int) -> str:
        if 0 < idx < len(pool) and isinstance(pool[idx], int):
            ni = pool[idx]
            return pool[ni] if 0 < ni < len(pool) and isinstance(pool[ni], str) else ""
        return ""

    _, off = _u2(data, off)  # access_flags
    this_idx, off = _u2(data, off)
    _, off = _u2(data, off)  # super_class
    this_cls = cp_class(this_idx)
    simple_cls = this_cls.rsplit("/", 1)[-1].replace("$", "_")
    iface_count, off = _u2(data, off)
    ifaces = []
    for _ in range(iface_count):
        ii, off = _u2(data, off)
        ifaces.append(cp_class(ii))
    closeable = bool(set(ifaces) & conv.syntax_set("java_closeable"))
    unit.types[simple_cls] = RawType(simple_cls, "contract", closeable=closeable, header=origin)

    s_null = conv.syntax_set("java_nullable")
    s_nonnull = conv.syntax_set("java_nonnull")
    s_ui = conv.syntax_set("java_ui_thread")
    s_work = conv.syntax_set("java_worker_thread")
    s_avail = conv.syntax_set("java_availability")

    # Fields (extract static final ConstantValue entries).
    f_count, off = _u2(data, off)
    for _ in range(f_count):
        f_acc, off = _u2(data, off)
        f_name_i, off = _u2(data, off)
        f_desc_i, off = _u2(data, off)
        a_count, off = _u2(data, off)
        cval = None
        for _ in range(a_count):
            an_i, off = _u2(data, off)
            a_len, off = _u4(data, off)
            if pool[an_i] == "ConstantValue" and a_len == 2:
                cv_i = int.from_bytes(data[off:off + 2], "big")
                cval = pool[cv_i]
            off += a_len
        if (f_acc & 0x0019) == 0x0019 and cval is not None:  # public static final
            fname = pool[f_name_i]
            unit.consts[f"{simple_cls}.{fname}"] = RawConst(fname, str(cval), pool[f_desc_i], origin)

    # Methods.
    m_count, off = _u2(data, off)
    for _ in range(m_count):
        m_acc, off = _u2(data, off)
        m_name_i, off = _u2(data, off)
        m_desc_i, off = _u2(data, off)
        a_count, off = _u2(data, off)
        m_anns: list[tuple[str, dict[str, int]]] = []
        p_anns: list[list[tuple[str, dict[str, int]]]] = []
        p_names: list[str] = []
        for _ in range(a_count):
            an_i, off = _u2(data, off)
            a_len, off = _u4(data, off)
            a_name = pool[an_i]
            blob = data[off:off + a_len]
            if a_name in ("RuntimeVisibleAnnotations", "RuntimeInvisibleAnnotations"):
                m_anns.extend(_read_annotations_attr(blob, pool))
            elif a_name in ("RuntimeVisibleParameterAnnotations", "RuntimeInvisibleParameterAnnotations"):
                p_anns = _read_param_annotations_attr(blob, pool)
            elif a_name == "MethodParameters":
                pc, poff = _u1(blob, 0)
                for _ in range(pc):
                    pni, poff = _u2(blob, poff)
                    poff += 2
                    p_names.append(pool[pni] if pni and pni < len(pool) else "")
            off += a_len
        if not (m_acc & 0x0001):  # public only
            continue
        mname, mdesc = pool[m_name_i], pool[m_desc_i]
        if mname == "<clinit>":
            continue
        is_static = bool(m_acc & 0x0008)
        p_descs, ret_desc = parse_jvm_descriptor(mdesc)
        ret_null = next((True if n in s_null else False for n, _ in m_anns if n in s_null or n in s_nonnull), None)
        thread = next(("ui" if n in s_ui else "worker" for n, _ in m_anns if n in s_ui or n in s_work), "")
        avail = next((f"api {v.get('api', v.get('value', ''))}" for n, v in m_anns if n in s_avail), "")
        params = []
        for idx, pd in enumerate(p_descs):
            pname = p_names[idx] if idx < len(p_names) and p_names[idx] else f"arg{idx}"
            pa = p_anns[idx] if idx < len(p_anns) else []
            pn = next((True if n in s_null else False for n, _ in pa if n in s_null or n in s_nonnull), None)
            params.append(RawParam(pname, RawTypeRef(pd, pd, nullable=pn)))
        fn_key = f"{simple_cls}.{mname}"
        unit.functions[fn_key] = RawFunc(
            name=mname, result=RawTypeRef(ret_desc, ret_desc, nullable=ret_null), params=params,
            kind="jvm_fn", owner=this_cls, is_static=is_static, jni_sig=mdesc, thread=thread,
            availability=avail, header=origin,
        )


def read_java_files(conv: Convention, paths: list[Path]) -> RawUnit:
    """Reads `.class` files and `.jar` archives into a `RawUnit`."""
    unit = RawUnit()
    jar_exts = conv.syntax_set("java_jar_ext")
    cls_exts = tuple(conv.syntax_set("java_class_ext"))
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
        self.conv = conv
        self.unit = RawUnit()
        self.s_decl = conv.syntax_set("idl_decl")
        self.s_mod = conv.syntax_set("idl_mod")
        self.s_mem = conv.syntax_set("idl_member")
        self.s_prom = conv.syntax_set("idl_promise")
        self.s_seq = conv.syntax_set("idl_sequence")
        self.s_exp = conv.syntax_set("idl_exposed")
        self.s_ui = conv.syntax_set("idl_ui_exposure")

    def read_text(self, text: str, origin: str = "<idl>") -> RawUnit:
        cleaned = IDL_COMMENT.sub(lambda m: m.group() if m.group().startswith('"') else " ", text)
        toks = IDL_TOKEN.findall(cleaned)
        pos, n = 0, len(toks)
        while pos < n:
            ext_attrs, pos = self._read_ext_attrs(toks, pos)
            thread = "ui" if ext_attrs.get("exposed") in self.s_ui else ""
            while pos < n and toks[pos] in self.s_mod:
                pos += 1
            if pos >= n:
                break
            kw = toks[pos]
            if kw in self.s_decl:
                pos = self._read_decl(toks, pos, thread, origin)
            else:
                while pos < n and toks[pos] != ";":
                    pos += 1
                pos += 1
        return self.unit

    def _read_ext_attrs(self, toks: list[str], pos: int) -> tuple[dict[str, str], int]:
        out: dict[str, str] = {}
        if pos >= len(toks) or toks[pos] != "[":
            return out, pos
        end = skip_balanced(toks, pos, "[", "]")
        inner = toks[pos + 1:end - 1]
        for i, t in enumerate(inner):
            if t in self.s_exp and i + 2 < len(inner) and inner[i + 1] == "=":
                out["exposed"] = inner[i + 2]
        return out, end

    def _read_decl(self, toks: list[str], pos: int, thread: str, origin: str) -> int:
        kw = toks[pos]
        pos += 1
        while pos < len(toks) and toks[pos] in self.s_mod:
            pos += 1
        if pos >= len(toks):
            return pos
        # Alias (`typedef T Name;`)
        if kw == self.conv.syntax["idl_decl"][4] if len(self.conv.syntax.get("idl_decl", ())) > 4 else False:
            end = toks.index(";", pos) if ";" in toks[pos:] else len(toks)
            if end > pos + 1:
                tname = toks[end - 1]
                tref, _ = self._parse_type(toks, pos, end - 1)
                self.unit.types[tname] = RawType(tname, "type_alias", target=tref, header=origin)
            return end + 1
        name = toks[pos]
        pos += 1
        if pos < len(toks) and toks[pos] == ":":
            pos += 2
        if pos >= len(toks) or toks[pos] != "{":
            while pos < len(toks) and toks[pos] != ";":
                pos += 1
            return pos + 1
        end = skip_balanced(toks, pos, "{", "}")
        body = toks[pos + 1:end - 1]
        self._parse_body(kw, name, body, thread, origin)
        return end + (1 if end < len(toks) and toks[end] == ";" else 0)

    def _parse_body(self, kw: str, owner: str, body: list[str], thread: str, origin: str) -> None:
        if all(t.startswith('"') or t == "," for t in body if t):
            variants = [(t.strip('"'), idx) for idx, t in enumerate(t for t in body if t.startswith('"'))]
            self.unit.types[owner] = RawType(owner, "choice_set", variants=variants, header=origin)
            return
        self.unit.types.setdefault(owner, RawType(owner, "contract", header=origin))
        stmts, cur = [], []
        for t in body:
            if t == ";":
                if cur:
                    stmts.append(cur)
                cur = []
            else:
                cur.append(t)
        for st in stmts:
            _, i = self._read_ext_attrs(st, 0)
            mods = set()
            while i < len(st) and st[i] in self.s_mem:
                mods.add(st[i])
                i += 1
            if i >= len(st):
                continue
            if "(" in st[i:]:
                lp = st.index("(", i)
                rp = st.index(")", lp)
                ret_ref, _ = self._parse_type(st, i, lp - 1)
                fname = st[lp - 1]
                params = self._parse_idl_params(st[lp + 1:rp])
                self.unit.functions[f"{owner}.{fname}"] = RawFunc(
                    name=fname, result=ret_ref, params=params, kind="idl_fn",
                    owner=owner, is_static=(len(mods) > 0 and any(m in self.s_mem for m in mods)),
                    thread=thread, header=origin,
                )
            elif "=" in st[i:]:
                eq = st.index("=", i)
                cname = st[eq - 1]
                self.unit.consts[f"{owner}.{cname}"] = RawConst(cname, " ".join(st[eq + 1:]), " ".join(st[i:eq - 1]),
                                                                 origin)
            elif len(st) - i >= 2:
                aname = st[-1]
                tref, _ = self._parse_type(st, i, len(st) - 1)
                self.unit.functions[f"{owner}.{aname}"] = RawFunc(
                    name=aname, result=tref, params=[], kind="idl_fn", owner=owner, thread=thread, header=origin,
                )
                self.unit.types[owner].fields.append(RawParam(aname, tref))

    def _parse_idl_params(self, toks: list[str]) -> list[RawParam]:
        if not toks:
            return []
        out = []
        for ch in split_delim(toks, ",", "<", ">"):
            _, i = self._read_ext_attrs(ch, 0)
            opt = False
            while i < len(ch) and ch[i] in self.s_mem:
                opt = True
                i += 1
            end = ch.index("=", i) if "=" in ch[i:] else len(ch)
            if end - i >= 2:
                pname = ch[end - 1]
                tref, _ = self._parse_type(ch, i, end - 1)
                out.append(RawParam(pname, tref, optional=opt))
        return out

    def _parse_type(self, toks: list[str], start: int, end: int) -> tuple[RawTypeRef, int]:
        seg = toks[start:end]
        if not seg:
            return RawTypeRef("", ""), end
        nullable = seg[-1] == "?"
        if nullable:
            seg = seg[:-1]
        if seg and seg[0] in self.s_prom and "<" in seg and seg[-1] == ">":
            inner, _ = self._parse_type(seg, 2, len(seg) - 1)
            inner.is_promise = True
            return inner, end
        if seg and seg[0] in self.s_seq and "<" in seg and seg[-1] == ">":
            inner_s = " ".join(seg[2:-1])
            return RawTypeRef(f"{seg[0]}<{inner_s}>", inner_s, nullable=nullable or None, seq_elem=inner_s), end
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
