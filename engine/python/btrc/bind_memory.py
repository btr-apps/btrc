"""Memory that C hands out: its length, the views and handles that read and write it, and copies of it."""

from . import bind_report as brep, bind_rules as br
from .bind_report import check_bind
from .conventions import BoundFunc, BoundParam, Convention, HandleSpec, RawParam, RawTypeRef, RawUnit, Surface

HANDLE_METHODS = {"readOnly": ("memoryRead", "asReadView"),
                  "readWrite": ("memoryRead", "asReadView", "memoryWrite", "asWriteView")}


def length_args(surf: Surface, conv: Convention, length: str, c_type: str, view: str = "") -> str:
    """The arguments that give `length` to a view or handle of what the pointer `c_type` points to.

    The length counts the records of a record's `view`, and otherwise numbers or pointers if the pointer is to
    those, and bytes if it is to anything else.
    """
    cp, c_tok = lambda k: surf.part("cb", k), conv.first_token("const_tok")
    args = cp("viewLength").format(length=length)
    if view not in ("", cp("readViewName"), cp("writeViewName")):
        return args
    tm = conv.type_maps.get(brep.c_base_type(c_type, c_tok), {})
    raw_void = surf.part("module", "rawVoid")
    number = tm.get("to", raw_void) != raw_void and not tm.get("valueRecord")
    if number or brep.c_ptr_info(c_type, c_tok)[0] > 1:
        args += cp("viewSize").format(c_type=brep.strip_one_ptr(c_type))
    return args


def _memory_results(fn: BoundFunc, handles: dict[str, HandleSpec]) -> list[tuple[str, str]]:
    """The C type and view of each result of `fn` that is memory."""
    is_memory = lambda role, name: role == "view" or role == "handle" and bool(handles[name].memory)
    return [(fn.c_result, fn.ret_handle if fn.ret_role == "view" else "")
            for _ in range(fn.ret_role == "copy" or is_memory(fn.ret_role, fn.ret_handle))] + [
        (brep.strip_one_ptr(p.c_type), p.handle if p.role == "out_view" else "")
        for p in fn.params if p.role.startswith("out_") and is_memory(p.role[4:], p.handle)]


def _asked(fn: BoundFunc) -> list[BoundParam]:
    return [p for p in fn.params if p.role not in ("out_scalar", "out_handle", "out_view", "out_array", "callback_fn")]


def resolve_lengths(surf: Surface, conv: Convention, funcs: list[BoundFunc], handles: dict[str, HandleSpec],
                    int_types) -> None:
    """Turns the `length` a manifest gives each function, a parameter or a function, into arguments or a value."""
    by_name = {n: f for f in funcs for n in (f.name, f.sym_key, f.safe_name)}
    for fn in funcs:
        if not fn.length:
            check_bind(fn.ret_role == "copy", f"'{fn.name}' copies its result, so it needs a 'length'")
            continue
        what, memory = f"length '{fn.length}' of '{fn.name}'", _memory_results(fn, handles)
        check_bind(len(memory) != 1, f"{what} needs one result that is memory, and there are {len(memory)}")
        value = next((p.name + "_out" * p.role.endswith("out_scalar") for p in fn.params if p.name == fn.length
                      and p.role in ("scalar", "out_scalar", "inout_scalar") and p.btrc_type in int_types), "")
        if not value:
            other, asked = by_name.get(fn.length), _asked(fn)
            check_bind(other is None or [p.btrc_type for p in _asked(other)] != [p.btrc_type for p in asked],
                       f"{what} is no integer parameter, and no bound function with the same parameters")
            check_bind(other.emitted_result not in int_types or bool(other.status),
                       f"{what} is a function whose result is checked or is no integer")
            check_bind(fn.realtime and not other.realtime, f"{what} needs 'realtime = true' too")
            value = surf.part("wrapper", "callExpr").format(name=other.safe_name, args=", ".join(p.name for p in asked))
        fn.length = value if fn.ret_role == "copy" else length_args(surf, conv, value, *memory[0])


def inout_len_type(cls, p: RawParam) -> str:
    """Returns integer btrc type if `p` is a non-const 1-pointer integer length out/inout param."""
    lref = cls._resolve_alias(p.type)
    if lref.c_tag or lref.pointers != 1 or lref.is_const or lref.array_len is not None or lref.sal_count:
        return ""
    tm = cls.conv.type_maps.get(lref.base, {})
    bt = "" if tm.get("valueRecord") else tm.get("to", "")
    return bt if bt in cls.int_types else ""


def prepass_buf_pairs(cls, raw_params: list[RawParam], pnames: list[str], by_name: dict[str, int],
                      p_ov: dict[str, str], skip: set[int], sym_key: str) -> dict[int, tuple[str, int]]:
    """Pre-pass pairing non-adjacent `text:<len>`, `[nullable_]buffer:<len>` and `[nullable_]inout_buffer:<len>`."""
    pairs: dict[int, tuple[str, int]] = {}
    for i, p in enumerate(raw_params):
        if i in skip:
            continue
        okey = next((k for k in (p.name, pnames[i], f"arg{i}") if k in p_ov), "")
        po = p_ov.get(okey, "")
        if not po.startswith(("buffer:", "nullable_buffer:", "text:", "inout_buffer:", "nullable_inout_buffer:")):
            continue
        if p.type.sal_count:
            raise cls._err(f"buffer override conflicts with SAL count on '{p.name or pnames[i]}' in '{sym_key}'")
        mode, lname = po.split(":", 1)
        if lname not in by_name:
            raise cls._err(f"buffer override on '{p.name or pnames[i]}' names unknown length '{lname}' in '{sym_key}'")
        lidx = by_name[lname]
        if lidx == i or lidx in skip:
            raise cls._err(f"invalid paired length parameter '{lname}' in '{sym_key}'")
        if mode in ("buffer", "nullable_buffer", "text"):
            if not cls._int_len_type(raw_params[lidx]):
                raise cls._err(f"buffer length parameter '{lname}' must be integer in '{sym_key}'")
        elif not inout_len_type(cls, raw_params[lidx]):
            raise cls._err(f"inout_buffer length '{lname}' must be non-const integer pointer in '{sym_key}'")
        skip.add(lidx)
        pairs[i] = (mode, lidx)
    return pairs


def lend_lengths(surf: Surface, conv: Convention, params: list[dict], int_types) -> None:
    """Turns the `length` of each parameter of a callback, the name of another one, into arguments."""
    numbers = {p["name"] for p in params if p["role"] == "value" and p["type"] in int_types}
    for p in params:
        if name := p["length"]:
            check_bind(name not in numbers or not (p["role"] in ("view", "texts") or p.get("memory")),
                       f"length '{name}' of '{p['name']}' is no integer parameter, or '{p['name']}' is no memory")
            if p["role"] != "texts":
                p["length"] = length_args(surf, conv, name, p["c_type"], p["type"] if p["role"] == "view" else "")


def field_length(surf: Surface, conv: Convention, unit: RawUnit, fields: list[dict], field: dict, c_type: str,
                  int_types, pointer: str, view: str = "") -> str:
    """The arguments that give the memory at `field` its length: another field of the record with C type `c_type`."""
    if not (length := field.get("length", "")):
        return ""
    what = f"length '{length}' of '{c_type}.{field['name']}'"
    check_bind(not any(f.get("name") == length and f.get("kind", "scalar") == "scalar" and f.get("type") in int_types
                       for f in fields), f"{what} is no integer field that 'fields' lists")
    if not pointer:
        tag, _, name = c_type.rpartition(" ")
        pointer = next((br.format_c_abi(p.type.raw, p.type.c_tag, conv.first_token("const_tok"))
                        for p in br.fields_of(RawTypeRef(name, name, c_tag=tag), unit) if p.name == field["name"]), "")
        check_bind(not pointer, f"{what} needs the field's 'c-type', which the header doesn't show")
    count = surf.part("cb", "recLength").format(c_type=c_type, field=length)
    return length_args(surf, conv, count, pointer, view)


def emit_foreign_views(surf: Surface, used_views: set[str]) -> list[str]:
    """The structs `ForeignReadView` and `ForeignWriteView`, if they are used."""
    rv, wv, hp = surf.part("cb", "readViewName"), surf.part("cb", "writeViewName"), lambda k: surf.part("handle", k)
    views = {rv: hp("memoryRead")} if used_views & {rv, wv} else {}
    if wv in used_views:
        views[wv] = hp("memoryRead") + hp("memoryWrite") + surf.part("cb", "viewReadOnly")
    return [surf.part("cb", "viewStruct").format(name=name, memory=methods, count=hp("memoryCount"),
                                                 bytes=hp("memoryBytes")) for name, methods in views.items()]


def emit_handle_class(surf: Surface, h: HandleSpec, hlp_fn, float_types: frozenset[str]) -> str:
    """Emits the safe class of a handle, with the methods that read and write its memory if it has any."""
    is_ptr = h.raw_type == surf.part("module", "rawPtr")
    body = (surf.part("handle", "rcRelease" if is_ptr else "scalarRelease").format(release_fn=hlp_fn(h.release))
            if h.release else "")
    send = surf.part("handle", "sendMark") if h.send else ""
    extra = (surf.part("handle", "rawGetter").format(send=send, raw_type=h.raw_type, name=h.name)
             + surf.part("handle", "rawRtGetter").format(send=send, raw_type=h.raw_type,
                                                         zero=brep.zero_literal(surf, h.raw_type, float_types))
             + (surf.part("handle", "rawAddrMethod").format(send=send) if is_ptr else "")
             + "".join(surf.part("handle", k) for k in HANDLE_METHODS.get(h.memory, ())))
    if h.ownership == "unique":
        extra += surf.part("handle", "consumeClosesMethod" if h.closes else "consumeMethod").format(
            raw_type=h.raw_type, name=h.name)
    if h.closes:
        extra += surf.part("handle", "closeMethod").format(close_body=body or surf.part("handle", "noopRelease"))
    count, size = (surf.part("handle", k) if h.memory else "" for k in ("memoryCount", "memoryBytes"))
    return surf.main("handle").format(name=h.name, raw_type=h.raw_type, dtor_body=body, extra=extra, count=count,
                                      bytes=size)
