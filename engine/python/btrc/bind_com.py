"""The methods of C objects by their names in the headers, and the C functions that take a declared callback."""

from __future__ import annotations

import re
from dataclasses import replace

from . import bind_rec as brec, bind_report as brep, bind_rules as br
from .bind_c_decl import parse_variadic_types
from .bind_const import c_number
from .bind_eval import parse_const_int
from .bind_report import check_bind
from .bind_resources import RECORD_KINDS
from .bind_valrec import type_map_for
from .conventions import BoundFunc, BoundParam, RawFunc, RawParam, RawTypeRef

CALL_KEYS = frozenset({"name", "symbol", "fn", "ctx", "fn-c-type", "values", "nullable"})


def _in_c(cls, ref: RawTypeRef) -> RawTypeRef:
    """The C type that `ref` names once all its typedefs are followed: a structure or a union by its tag, if any."""
    ref = br.resolve_alias(ref, cls.unit, replace(cls.conv, type_maps={}), lambda *_: False)
    known = None if ref.c_tag else cls.unit.types.get(ref.base)
    if known is None or not known.c_tag or known.kind not in RECORD_KINDS:
        return ref
    word = cls.conv.first_token("struct_kw" if known.kind == "aggregate" else "union_kw")
    return replace(ref, raw=ref.raw.replace(ref.base, known.c_tag), base=known.c_tag, c_tag=word)


def c_name(cls, ref: RawTypeRef) -> str:
    """The name of a C type, one name for two spellings of a type and for all objects of Objective-C."""
    if ref.pointers == 1 and ref.base in cls.unit.classes:
        return cls.conv.first_token("objc_id")
    if ref.base == cls.conv.first_token("objc_id") and not ref.pointers:
        return ref.base
    ref = _in_c(cls, ref)
    same = cls.conv.type_maps.get(ref.base, {}).get("same", ref.base)
    return re.sub(cls.conv.syntax["implied"][0], "", cls._c_abi(replace(ref, raw=ref.raw.replace(ref.base, same))))


def _fields_of(cls, record: RawTypeRef) -> dict[str, RawTypeRef]:
    """The C type of each field of a record that the headers show, and as `in.x` those of a record inside it."""
    found = {}
    for each in br.fields_of(_in_c(cls, record), cls.unit):
        if each.bits is not None:
            continue
        ref = found[each.name] = cls._resolve_alias(each.type)
        if not ref.pointers and ref.array_len is None:
            found |= {f"{each.name}.{name}": inner for name, inner in _fields_of(cls, ref).items()}
    return found


def method_rules(entry: dict) -> list[dict[str, str]]:
    """What `[native.bindings.resources]` says of the functions of an object, a rule for each C type."""
    return [{"kind": "methods", "of": of, **said, "functions": said["functions"].replace("{type}", of)}
            for name, spec in entry.get("resources", {}).items() if (said := spec.get("methods"))
            for of in (each.replace("*", " ").split()[-1] for each in spec.get("types", [name]))]


def readings(rules: list[dict[str, str]], name: str):
    """Each way to read `name` as `<type>_<method>`, with the rule for that type."""
    for at in reversed([i for i, char in enumerate(name) if char == "_"]):
        yield name[:at], name[at + 1:], next((rule for rule in rules if rule["of"] == name[:at]), None)


def find_method(cls, name: str, stated: bool = False) -> RawFunc | None:
    """The function that `<type>_<method>` names: one in the table that an object of the C type `type` leads to.

    The object's first field points to the table, as in COM, or the object does itself, as in Apple's plugins, or the
    manifest says how to get there. Only the last counts if `stated`, before a function of that name in the header."""
    field = cls.conv.first_token("field_of")
    for of, method, rule in readings(cls.conv.rules_of("methods"), name):
        own = RawTypeRef(f"{of} *", of, 1, c_tag="" if of in cls.unit.types else cls.conv.first_token("struct_kw"))
        if rule:
            check_bind(not all(map(brec.C_FIELD_RE.match, (rule["table"], rule["first"]))),
                       f"the methods of '{of}' have an invalid 'table' or 'first'")
            table = parse_variadic_types([rule["functions"]], cls.conv)[0].type
            where = f"{rule['record']} *", f"{field}{rule['table']}", f"{field}{rule['first']}"
        elif stated:
            continue
        elif method in (fields := _fields_of(cls, own)):
            table, own = own, replace(own, raw=f"{of} **", pointers=2)
            where = cls._c_abi(own), cls.conv.first_token("pointed"), ""
        elif fields:
            table, where = next(iter(fields.values())), (cls._c_abi(own), f"{field}{next(iter(fields))}", "")
        else:
            continue
        found = _fields_of(cls, table).get(method)
        if found is not None and (fn := br.function_of(found, cls.unit)) and fn.params:
            _, *params = fn.params
            if params and params[0].name in cls.conv.syntax_set("result_address"):
                fn, params = replace(fn, result=replace(fn.result, raw=fn.result.base, pointers=0)), params[1:]
            return replace(fn, name=name, params=[replace(fn.params[0], type=own), *params], method=dict(zip(
                ("object", "table", "first", "functions", "entry"),
                (*where, br.format_c_abi(table.base, table.c_tag, ""), method))))
    return None


def starts_with(cls, own: RawTypeRef, ref: RawTypeRef) -> bool:
    """Whether C code can have the address of an `own` as a `ref`: that goes to numbers, or to the struct that is the
    first field, or that has the same fields up to its last one, as a `sockaddr` and a `sockaddr_in` do."""
    place = lambda each: cls.conv.type_maps.get(c := c_name(cls, each), {}).get("to", c).lstrip("iu")
    here, there = ([place(each) for name, each in _fields_of(cls, one).items() if "." not in name]
                   for one in (own, ref))
    first = next(iter(_fields_of(cls, own).values()), None)
    return ref.pointers == 1 and here != [] and (
        cls._buf_elem(ref) is not None if not there else here[:len(there) - 1] == there[:-1] != []
        or first is not None and not first.pointers and (
            c_name(cls, replace(first, raw=f"{first.raw} *", pointers=1)) == c_name(cls, replace(ref, is_const=False))
            or starts_with(cls, first, ref)))


def stands_for(cls, name: str, ref: RawTypeRef) -> bool:
    """Whether an object of the C type `name` is one of the type of `ref` too: its functions begin with the other's.
    The class `name` of a struct is, if C code can have the address of the struct for `ref`."""
    known = next((spec["cType"] for spec in cls.conv.handles if spec.get("name") == name and "cType" in spec), "")
    if known and starts_with(cls, replace(parse_variadic_types([known], cls.conv)[0].type, pointers=0), ref):
        return True
    base, own = (list(_fields_of(cls, next(iter(_fields_of(cls, each).values()), RawTypeRef("", ""))))
                 for each in (ref, RawTypeRef(f"{name} *", name, 1)))
    return ref.pointers == 1 and base != [] and own[:len(base)] == base


def type_fields(cls, records: list[dict]) -> None:
    """Gives each scalar field of a manifest's records that has no type the one that the header says."""
    for record in records:
        known, fields = None, record.get("fields")
        for field in fields if isinstance(fields, list) else ():
            if not isinstance(field, dict) or "type" in field or field.get("kind", "scalar") != "scalar":
                continue
            if known is None:
                known = _fields_of(cls, parse_variadic_types([record["c-type"]], cls.conv)[0].type)
            ref = known.get(field.get("name"))
            if ref is not None and ref.array_len is None:
                found = type_map_for(cls.conv, ref) or {}
                field["type"] = found.get("to") or br.enum_scalar(ref, cls.conv, cls.unit)


def _check_types(cls, what: str, fn: RawFunc, cb: dict) -> None:
    """Refuses the callback `cb` for `what`, the function `fn` of a header, unless both have the same C types."""
    check_bind(fn.variadic, f"{what} takes any number of arguments, which no callback does")
    named = br.function_named(cb.get("sig-type", ""), cls.unit)
    own = [named.result, *(p.type for p in named.params)] if named else [p.type for p in parse_variadic_types(
        [cb.get("c-result", "") or cls._mp("rawVoid"), *(p.get("c-type", "") for p in cb.get("params", ()))], cls.conv)]
    names = [[c_name(cls, each) for each in refs] for refs in ([fn.result, *(p.type for p in fn.params)], own)]
    (gives, *takes), (result, *params) = names
    check_bind(gives != result, f"{what} gives {gives}, not {result}")
    check_bind(takes != params, f"{what} takes ({', '.join(takes)}), not ({', '.join(params)})")


def _record_with(cls, cb: dict, call: dict, points: RawTypeRef, param_name: str) -> tuple[str, str]:
    """The btrc for the address of a constant C record with the callback in one field, and what the report says of it.
    The binder writes the record, so it lasts as long as the program, and no program puts another callback in it. If
    the record has the callback's own value too, it's made for the one call, and C copies it."""
    param, _, field = call["fn"].partition(".")
    own = call.get("ctx", "").partition(".")[2]
    ref, unit, empty = points, cls.unit, cls.surf.part("host", "leftOut")
    if "fn-c-type" in call:
        ref = cls._resolve_alias(parse_variadic_types([call["fn-c-type"]], cls.conv)[0].type)
    record, values, fields = br.format_c_abi(ref.base, ref.c_tag, ""), call.get("values", {}), _fields_of(cls, ref)
    check_bind(not fields, f"'{call['fn']}' of '{call['symbol']}' is in no record '{record}' that the headers show")
    check_bind(points.pointers != 1 or not points.is_const, f"C can write to '{param}' of '{call['symbol']}'")
    for each in filter(None, (field, own, *values)):
        check_bind(each not in fields, f"'{record}' has no field '{each}'")
    room = parse_variadic_types([cls.surf.part("cb", "cVoidPtr")], cls.conv)[0].type
    check_bind(own in values or bool(own) and c_name(cls, fields[own]) != c_name(cls, room),
               f"'{own}' of '{record}' has no room for the callback's own value")
    given = fields[field]
    fn = br.function_of(given, unit)
    check_bind(fn is None or given.array_len is not None or not given.fn_ptr and given.pointers > 0,
               f"'{field}' of '{record}' is no function")
    _check_types(cls, f"'{field}' of '{record}'", fn, cb)
    silent = [name for name, each in fields.items()  # what no rule can read has a "(", and may be a function
              if name != field and (br.function_of(each, unit) or "(" in each.base)]
    unnamed = ", ".join(f'{name} = "{empty}"' for name in silent if values.get(name) != empty)
    check_bind(bool(unnamed), f"nothing sets the other functions of '{record}', which C may call: 'values' has to say "
                              f"{unnamed}")
    rest = ""
    for name, value in values.items():
        if name in silent:
            continue
        limits = cls.type_ranges.get(cls.conv.type_maps.get(fields[name].raw, {}).get("to"))
        check_bind(limits is None, f"'{name}' of '{record}' is no number")
        known = unit.consts.get(str(value))
        number = value if type(value) is int else parse_const_int(known.value if known else "")
        check_bind(number is None, f"'{value}' is no whole number that the headers define")
        check_bind(not limits[0] <= number <= limits[1], f"{value} doesn't fit in '{name}' of '{record}'")
        rest += f", .{name} = {c_number(cls.surf, number)}"
    return cls.surf.part("cb", "structArg" if own else "recordArg").format(
        c_type=record, field=field, rest=rest, name=call.get("name", call["symbol"]), callback=cb["name"], own=own,
        param=param_name,
    ), f"{record} {{ .{field}{f', .{own}' if own else ''}{rest}{''.join(f', .{name} = {empty}' for name in silent)} }}"


def classify_callback_fn(cls, pname: str, p: RawParam, ref: RawTypeRef, call: dict | None, cbn: str, sym_key: str,
                         idx: int) -> BoundParam:
    """Classifies what a function takes the declared callback `cbn` in: a function pointer, a block or a record. An
    override has no `call` to say where the context goes, so there it's a block, which has its own."""
    cb, call = next((c for c in cls.callbacks if c["name"] == cbn), None), call or {}
    check_bind(cb is None or not call and cb.get("mode", "c") == "c", f"'{pname}' of '{sym_key}' takes a callback "
               f"that the binding declares with mode = \"objcBlock\", not '{cbn}'")
    c_type = p.type.raw
    if (fn := br.function_of(p.type, cls.unit)) is not None:
        _check_types(cls, f"'{pname}' of '{sym_key}'", fn, cb)
        if p.type.fn_ptr is not None:  # no typedef names it
            gives, *takes = (br.format_declared(each, cls.conv.first_token("const_tok"))
                             for each in (fn.result, *(each.type for each in fn.params)))
            c_type = f"{gives} (*)({', '.join(takes) or cls._mp('rawVoid')})"
    c_type = " ".join(call.get("fn-c-type", c_type).split())
    raw, abi, arg = cls._mp("rawPtr"), cls.surf.part("cb", "cVoidPtr"), ""
    if "." in call.get("fn", ""):
        abi, (arg, c_type) = cls._c_abi(ref), _record_with(cls, cb, call, ref, pname)
    elif cb.get("mode", "c") == "c":
        check_bind(not brec.valid_fnptr(c_type), f"callback call '{sym_key}' has unsafe fn C type '{c_type}'")
        raw, abi = cls.surf.part("cb", "foreignFn"), c_type
    return BoundParam(pname, "callback_fn", cbn, raw, abi, c_type, "manifest", handle=cbn, check=arg, orig_idx=idx)


def classify_call(cls, cb: dict, call: dict) -> BoundFunc:
    """The C function of an entry in a callback's `calls`: its `fn` and `ctx` take that callback, which comes first."""
    name, fn_only = cb["name"], not brep.takes_context(cb)
    check_bind(not isinstance(call, dict) or bool(set(call) - CALL_KEYS), f"callback '{name}' call entry is invalid")
    sym, nulls, ctx = call.get("symbol", ""), call.get("nullable", ()), call.get("ctx", "")
    check_bind(not isinstance(nulls, (list, tuple)) or not all(isinstance(x, str) for x in nulls),
               f"callback '{name}' call 'nullable' must be string list")
    check_bind(fn_only and bool(ctx), f"callback '{name}' has no context, so its call cannot specify 'ctx'")
    param, _, field = str(call.get("fn", "")).partition(".")
    owner, _, own = str(ctx).partition(".")
    check_bind(bool(own) and (owner != param or not field),
               f"callback '{name}' call '{sym}': 'ctx' is no field of the record that has 'fn'")
    unfit = not param or not (ctx or fn_only and not field)
    check_bind(unfit, f"callback '{name}' call '{sym}' names no 'fn' or 'ctx'")
    check_bind(not isinstance(call.get("values", {}), dict) or not field and "values" in call,
               f"callback '{name}' call '{sym}': 'values' are for the other fields of a record that 'fn' names")
    brec.check_c_helper(sym, f"callback '{name}' call", cls.unit)
    out = call.get("name", sym)
    check_bind(not brec.is_id(out) or out in cls.reserved or out in cls.used_fns,
               f"invalid or colliding callback call name '{out}'")
    fn = cls.classify_func(cls.unit.functions[sym], sym, out, {
        **{x: "nullable" for x in nulls}, param: f"callback_fn:{name}",
        **({ctx: f"callback_ctx:{name}"} if ctx and not own else {})}, call)
    fn.params.sort(key=lambda p: ("callback_ctx", "callback_fn", p.role).index(p.role))
    if ctx and not own:
        fn.params[1].elem_type = fn.params[0].name
    return fn
