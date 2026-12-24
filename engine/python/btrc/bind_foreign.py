"""Own JVM `.class`/`.jar` binary declaration reader (JVMS §4) and Web IDL declaration reader.

Zero third-party tools or metadata: parses JVM classfiles directly via `int.from_bytes` + stdlib
`zipfile`, and parses Web IDL files using lexical tables from `Convention.syntax`. Both emit the
same unified `RawUnit` IR as `bind_c.py`.
"""

import re
import zipfile
from pathlib import Path

from .bind_webidl import WebIdlReader, read_webidl_files  # noqa: F401
from .conventions import Convention, RawConst, RawFunc, RawParam, RawType, RawTypeRef, RawUnit

JVM_CLS_RE = re.compile(r"\A[A-Za-z0-9_$]+(?:/[A-Za-z0-9_$]+)*\Z")
JVM_ID_RE = re.compile(r"\A[A-Za-z0-9_$<>]+\Z")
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


def _u2s(data: bytes, off: int, count: int) -> tuple[list[int], int]:
    """Reads several unsigned 16-bit integers, and returns them with the offset after them."""
    return [_u(data, off + 2 * i, 2)[0] for i in range(count)], off + 2 * count


def _skip(b: bytes, off: int, n: int) -> int:
    if off + n > len(b):
        raise ValueError("truncated JVM binary")
    return off + n


def _cp(pool: list, idx: int, origin: str):
    if not (0 < idx < len(pool)):
        raise ValueError(f"{origin}: JVM constant pool index out of range")
    return pool[idx]


def _parse_jvm_type(desc: str, pos: int, allow_void: bool = False) -> tuple[str, int]:
    if pos >= len(desc):
        raise ValueError(f"truncated JVM descriptor '{desc}'")
    ch = desc[pos]
    if ch == "[":
        inner, end = _parse_jvm_type(desc, pos + 1, False)
        return "[" + inner, end
    if ch == "L":
        semi = desc.index(";", pos)
        if not JVM_CLS_RE.match(desc[pos + 1:semi]):
            raise ValueError(f"invalid JVM type descriptor '{desc[pos:semi + 1]}'")
        return desc[pos:semi + 1], semi + 1
    if ch in "BCDFIJSZ" or (allow_void and ch == "V"):
        return ch, pos + 1
    raise ValueError(f"invalid JVM descriptor char '{ch}'")


def parse_jvm_descriptor(desc: str) -> tuple[list[str], str]:
    """Splits a JVM method descriptor `(P1P2...)R` into `([param_descs], ret_desc)`."""
    if not desc.startswith("("):
        raise ValueError(f"invalid JVM signature '{desc}'")
    pos, params = 1, []
    while pos < len(desc) and desc[pos] != ")":
        t, pos = _parse_jvm_type(desc, pos)
        params.append(t)
    if pos >= len(desc) or desc[pos] != ")":
        raise ValueError(f"unterminated JVM signature '{desc}'")
    ret, end = _parse_jvm_type(desc, pos + 1, True)
    if end != len(desc):
        raise ValueError(f"trailing characters in JVM signature '{desc}'")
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
    if not JVM_CLS_RE.match(this_cls):
        raise ValueError(f"{origin}: invalid JVM type name '{this_cls}'")
    simple_cls = this_cls.rsplit("/", 1)[-1].replace("$", "_")
    iface_count, off = _u(data, off, 2)
    ifaces = []
    for _ in range(iface_count):
        ii, off = _u(data, off, 2)
        ifaces.append(cp_class(ii))
    rt = RawType(simple_cls, "contract", closeable=bool(set(ifaces) & conv.syntax_set("java_closeable")),
                 header=origin)
    unit.types.setdefault(simple_cls, rt)
    unit.types[f"L{this_cls};"] = rt

    s_jstr = conv.syntax_set("java_string_desc")
    f_count, off = _u(data, off, 2)
    for _ in range(f_count):
        (f_acc, f_name_i, f_desc_i, a_count), off = _u2s(data, off, 4)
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
            if not isinstance(fname, str) or not isinstance(fdesc, str) or not JVM_ID_RE.match(fname):
                raise ValueError(f"{origin}: invalid JVM constant pool reference")
            if isinstance(cval, tuple) and cval[0] == "str_ref":
                sv = _cp(pool, cval[1], origin)
                if fdesc not in s_jstr or not isinstance(sv, str):
                    raise ValueError(f"{origin}: invalid JVM text ConstantValue")
                try:
                    lit = _btrc_str_lit(sv, origin)
                except ValueError:
                    continue
                rc = RawConst(fname, lit, "<cstr>", origin, False, True)
                unit.consts.setdefault(f"{simple_cls}.{fname}", rc)
                unit.consts[f"{this_cls}.{fname}"] = rc
            elif isinstance(cval, tuple) and cval[0] in ("int", "long"):
                if fdesc in s_jstr or fdesc not in conv.type_maps:
                    raise ValueError(f"{origin}: mismatched JVM numeric ConstantValue")
                rc = RawConst(fname, str(cval[1]), fdesc, origin, False, True, cval[0])
                unit.consts.setdefault(f"{simple_cls}.{fname}", rc)
                unit.consts[f"{this_cls}.{fname}"] = rc
            else:
                raise ValueError(f"{origin}: invalid JVM ConstantValue entry")

    s_nl, s_nn = conv.syntax_set("java_nullable"), conv.syntax_set("java_nonnull")
    s_ui, s_wk = conv.syntax_set("java_ui_thread"), conv.syntax_set("java_worker_thread")
    s_av = conv.syntax_set("java_availability")
    m_count, off = _u(data, off, 2)
    for _ in range(m_count):
        (m_acc, m_name_i, m_desc_i, a_count), off = _u2s(data, off, 4)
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
        if not isinstance(mname, str) or not isinstance(mdesc, str) or not JVM_ID_RE.match(mname):
            raise ValueError(f"{origin}: invalid JVM member constant pool reference")
        if mname == "<clinit>":
            continue
        p_descs, ret_desc = parse_jvm_descriptor(mdesc)
        is_ctor = mname == "<init>"
        exp_name = "new" if is_ctor else mname
        ret_null = False if is_ctor else next((n in s_nl for n, _ in m_anns if n in s_nl or n in s_nn), None)
        res_desc = f"L{this_cls};" if is_ctor else ret_desc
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
        rf = RawFunc(
            mname, RawTypeRef(res_desc, res_desc, nullable=ret_null,
                              ownership_attr="retained" if res_desc.startswith("L") else ""),
            params, kind="jvm_fn", owner=this_cls, is_static=is_ctor or bool(m_acc & 0x0008),
            jni_sig=mdesc, thread=thread, availability=avail, header=origin,
        )
        unit.functions.setdefault(f"{simple_cls}.{exp_name}", rf)
        unit.functions.setdefault(f"{this_cls}.{exp_name}", rf)
        unit.functions.setdefault(f"{simple_cls}.{exp_name}{mdesc}", rf)
        unit.functions[f"{this_cls}.{exp_name}{mdesc}"] = rf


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
                    base = entry.rsplit("/", 1)[-1]
                    if (entry.endswith(cls_exts) and not entry.startswith("META-INF/")
                            and base.rsplit(".", 1)[0] not in ("package-info", "module-info")):
                        parse_class_bytes(zf.read(entry), conv, unit, f"{real.name}!{entry}")
        else:
            parse_class_bytes(real.read_bytes(), conv, unit, real.name)
    return unit
