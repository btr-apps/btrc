"""The methods of C objects by their names in the headers, and the C functions that take a declared callback."""

from __future__ import annotations

import re
from dataclasses import replace

from . import bind_rec as brec, bind_report as brep, bind_rules as br
from .bind_c_decl import parse_variadic_types
from .bind_const import c_number
from .bind_eval import parse_const_int
from .bind_report import check_bind
from .bind_valrec import type_map_for
from .conventions import BoundFunc, BoundParam, RawFunc, RawParam, RawTypeRef

CALL_KEYS = frozenset({"name", "symbol", "fn", "ctx", "fn-c-type", "values", "nullable"})


def _in_c(cls, ref: RawTypeRef) -> RawTypeRef:
    """The C type that `ref` names once all its typedefs are followed."""
    return br.resolve_alias(ref, cls.unit, replace(cls.conv, type_maps={}), lambda *_: False)


def _c_name(cls, ref: RawTypeRef) -> str:
    """The name of a C type, one name for two spellings of a type."""
    return re.sub(cls.conv.syntax["implied"][0], "", cls._c_abi(_in_c(cls, ref)))


def _fields_of(cls, record: RawTypeRef) -> dict[str, RawTypeRef]:
    """The C type of each field of a record that the headers show."""
    record = _in_c(cls, record)
    known = (cls.unit.tags if record.c_tag else cls.unit.types).get(record.base)
    return {p.name: cls._resolve_alias(p.type) for p in (known.fields if known else ())}


def method_rules(entry: dict) -> list[dict[str, str]]:
    """What `[native.bindings.resources]` says of the functions of an object, a rule for each C type."""
    return [{"kind": "methods", "of": of, **spec["methods"], "functions": spec["methods"]["functions"].replace("{type}", of)}
            for name, spec in entry.get("resources", {}).items() if "methods" in spec
            for of in (each.replace("*", " ").split()[-1] for each in spec.get("types", [name]))]


def readings(rules: list[dict[str, str]], name: str):
    """Each way to read `name` as `<type>_<method>`, with the rule for that type."""
    for at in reversed([i for i, char in enumerate(name) if char == "_"]):
        yield name[:at], name[at + 1:], next((rule for rule in rules if rule["of"] == name[:at]), None)


def find_method(cls, name: str, stated: bool = False) -> RawFunc | None:
    """The function that `<type>_<method>` names: one of those in the table that an object of the C type `type` leads to.

    The object's first field points to the table, as in COM, or the object does itself, as in Apple's plugins, or the
    manifest says how to get there. Only the last counts if `stated`, before a function of the same name in the header."""
    for of, method, rule in readings(cls.conv.rules_of("methods"), name):
        own = RawTypeRef(f"{of} *", of, 1, c_tag="" if of in cls.unit.types else cls.conv.first_token("struct_kw"))
        if rule:
            check_bind(not all(map(brec.C_FIELD_RE.match, (rule["table"], rule["first"]))),
                       f"the methods of '{of}' have an invalid 'table' or 'first'")
            table = parse_variadic_types([rule["functions"]], cls.conv)[0].type
            where = f"{rule['record']} *", f"->{rule['table']}", f"->{rule['first']}"
        elif stated:
            continue
        elif method in (fields := _fields_of(cls, own)):
            table, own = own, replace(own, raw=f"{of} **", pointers=2)
            where = cls._c_abi(own), "[0]", ""
        elif fields:
            table, where = next(iter(fields.values())), (cls._c_abi(own), f"->{next(iter(fields))}", "")
        else:
            continue
        found = _fields_of(cls, table).get(method)
        if found is not None and (fn := br.function_of(found, cls.unit)) and fn.params:
            _, *params = fn.params
            if params and params[0].name in cls.conv.syntax_set("result_address"):
                fn, params = replace(fn, result=replace(fn.result, raw=fn.result.base, pointers=0)), params[1:]
            return replace(fn, name=name, params=[replace(fn.params[0], type=own), *params], method=dict(zip(
                ("object", "table", "first", "functions", "method"),
                (*where, br.format_c_abi(table.base, table.c_tag, ""), method))))
    return None


def stands_for(cls, name: str, ref: RawTypeRef) -> bool:
    """Whether an object of the C type `name` is one of the type of `ref` too: its functions begin with the other's."""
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


def _record_with(cls, cb: dict, call: dict, points: RawTypeRef) -> tuple[str, str]:
    """The btrc for the address of a constant C record with the callback in one field, and what the report says of it.
    The binder writes the record, so it lasts as long as the program, and no program puts another callback in it."""
    param, _, field = call["fn"].partition(".")
    ref, unit, empty = points, cls.unit, cls.surf.part("host", "leftOut")
    if "fn-c-type" in call:
        ref = cls._resolve_alias(parse_variadic_types([call["fn-c-type"]], cls.conv)[0].type)
    record, values, fields = br.format_c_abi(ref.base, ref.c_tag, ""), call.get("values", {}), _fields_of(cls, ref)
    check_bind(not fields, f"'{call['fn']}' of '{call['symbol']}' is in no record '{record}' that the headers show")
    check_bind(points.pointers != 1 or not points.is_const, f"C can write to '{param}' of '{call['symbol']}'")
    for name in (field, *values):
        check_bind(name not in fields, f"'{record}' has no field '{name}'")
    given = fields[field]
    fn, named = br.function_of(given, unit), br.function_of(RawTypeRef("", cb.get("sig-type", "")), unit)
    check_bind(fn is None or given.array_len is not None or not given.fn_ptr and given.pointers > 0,
               f"'{field}' of '{record}' is no function")
    check_bind(fn.variadic, f"'{field}' of '{record}' takes any number of arguments, which no callback does")
    own = [named.result, *(p.type for p in named.params)] if named else [p.type for p in parse_variadic_types(
        [cb.get("c-result", "") or cls._mp("rawVoid"), *(p.get("c-type", "") for p in cb.get("params", ()))], cls.conv)]
    names = [[_c_name(cls, each) for each in refs] for refs in ([fn.result, *(p.type for p in fn.params)], own)]
    (gives, *takes), (result, *params) = names
    check_bind(gives != result, f"'{field}' of '{record}' gives {gives}, not {result}")
    check_bind(takes != params, f"'{field}' of '{record}' takes ({', '.join(takes)}), not ({', '.join(params)})")
    silent = [name for name, each in fields.items() if name != field and br.function_of(each, unit)]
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
    return cls.surf.part("cb", "recordArg").format(
        c_type=record, field=field, rest=rest, name=call.get("name", call["symbol"]), callback=cb["name"],
    ), f"{record} {{ .{field}{rest}{''.join(f', .{name} = {empty}' for name in silent)} }}"


def classify_callback_fn(cls, pname: str, p: RawParam, ref: RawTypeRef, call: dict, cbn: str, sym_key: str,
                         idx: int) -> BoundParam:
    """Classifies what a C function takes the declared callback `cbn` in: a function pointer, a block or a record."""
    cb = next(c for c in cls.callbacks if c["name"] == cbn)
    c_type = " ".join((call.get("fn-c-type") or p.type.raw).split())
    raw, abi, arg = cls._mp("rawPtr"), cls.surf.part("cb", "cVoidPtr"), ""
    if "." in call["fn"]:
        abi, (arg, c_type) = cls._c_abi(ref), _record_with(cls, cb, call, ref)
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
        **({ctx: f"callback_ctx:{name}"} if ctx else {})}, call)
    fn.params.sort(key=lambda p: ("callback_ctx", "callback_fn", p.role).index(p.role))
    if ctx:
        fn.params[1].elem_type = fn.params[0].name
    return fn
