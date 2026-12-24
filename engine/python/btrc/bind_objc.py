"""Reads the classes and protocols of Objective-C: their methods, their properties, and what they inherit."""

from __future__ import annotations

from .bind_c_decl import Base, Named, Unreadable
from .conventions import RawFunc, RawParam, RawTypeRef

POINTER = "*", False, None


def _keep(reader, fn: RawFunc, name: str = "") -> None:
    """Takes a method. A property goes by its `name` too, where nothing else has that. If a class and its objects each
    have a method by the same name, both are kept."""
    functions, key = reader.unit.functions, f"{fn.owner}.{fn.name}"
    known = functions.get(key)
    if known is not None and known.name == fn.name and known.is_static != fn.is_static:
        functions["-+"[known.is_static] + key], functions["-+"[fn.is_static] + key] = known, fn
    reader.know(functions, key, fn)
    if name:
        functions.setdefault(f"{fn.owner}.{name}", fn)


def read_class(reader) -> None:
    """Reads what is at the reader's place: an interface or a protocol up to its end, or the names of some."""
    role, toks, names, words = reader.conv.syntax_set, reader.toks, [], []
    is_protocol = toks[reader.pos] in role("objc_protocol")
    reader.pos += 1
    while toks[reader.pos].isidentifier():
        names.append(toks[reader.pos])
        reader.pos += 1
        words = reader.angle()
        reader.pos += toks[reader.pos] == ","
    reader.objc_types.update(names)
    if not names or toks[reader.pos] == ";":
        return reader.skip()
    owner, extends = names[0], reader.unit.extends.setdefault(names[0], [])
    end = next((at for at in range(reader.pos, len(toks)) if toks[at] in role("objc_end")), len(toks) - 1)
    if not is_protocol:  # every object is an `id` for a parameter of a class, as in `NSArray<ObjectType>`
        stands = {name for name, after in zip(words, [*words[1:], ","]) if name.isidentifier() and after in (",", ":")
                  and name not in reader.objc_types}
        toks[reader.pos:end] = [reader.conv.first_token("objc_id") if tok in stands else tok
                                for tok in toks[reader.pos:end]] if stands else toks[reader.pos:end]
    if toks[reader.pos] == ":":
        extends.append(toks[reader.pos + 1])
        reader.pos += 2
    reader.pos = reader.close() if toks[reader.pos] == "(" else reader.pos
    while found := reader.angle():
        words += found
    extends[:0] = [each for each in words if each in reader.unit.protocols and each not in extends]
    reader.unit.protocols |= {owner} if is_protocol else set()
    while reader.pos < end:
        tok, start = toks[reader.pos], reader.pos
        try:
            if tok in ("-", "+"):
                _read_method(reader, owner, tok == "+")
            elif tok in role("objc_property"):
                _read_property(reader, owner)
            elif tok == "{":
                reader.pos = reader.close()
            elif not reader.region():
                reader.pos += 1
        except Unreadable:
            reader.pos = start
            reader.skip()
    reader.pos = end + 1


def _read_property(reader, owner: str) -> None:
    """A property has a method that gives its value, and one that sets it."""
    role, given, said, void = reader.conv.syntax_set, [], {}, reader.conv.first_token("void_tok")
    reader.pos += 1
    if reader.toks[reader.pos] == "(":
        start, reader.pos = reader.pos, reader.close()
        given = reader.toks[start + 1:reader.pos - 1]
    for word in given:
        said |= reader.facts[word] if word in role("nullable") | role("nonnull") else {}
    base = reader.base(said)
    for each in reader.names(base, said):
        is_static = not role("objc_class_prop").isdisjoint(given)
        getter, setter = (next((given[at + 2] for at, word in enumerate(given[:-2]) if word in role(name)), "")
                          for name in ("objc_getter", "objc_setter"))
        ref, said = reader.type_of(base, each), {"avail": each.said.get("avail", "")}
        _keep(reader, _method(reader, owner, getter or each.name, ref, [], said, is_static=is_static), each.name)
        setter = f"{setter or 'set' + each.name[:1].upper() + each.name[1:]}:"
        known = reader.unit.functions.get(f"{owner}.{setter}")
        if role("objc_readonly").isdisjoint(given) and (known is None or known.is_static != is_static):
            _keep(reader, _method(reader, owner, setter, RawTypeRef(void, void), [RawParam(each.name, ref)], said,
                                  is_static=is_static))
    reader.take(";")


def _method(reader, owner: str, selector: str, result: RawTypeRef, params: list[RawParam], said: dict, **more) -> RawFunc:
    return RawFunc(selector, result, params, kind="objc_msg", owner=owner, header=reader.header, header_path=reader.real,
                   availability=said.get("avail", ""), **more)


def _type(reader, said: dict, owner: str = "") -> tuple[Base, Named]:
    """The type between parentheses, which is `id` without them. For `instancetype` it's a pointer to `owner`."""
    if reader.toks[reader.pos] != "(":
        return Base([reader.conv.first_token("objc_id")]), Named("", [], said, (0, 0))
    reader.pos += 1
    while reader.toks[reader.pos] in reader.conv.syntax_set("objc_direction"):
        reader.pos += 1
    base, start = reader.base(said), reader.pos
    shape, end = reader.declarator(said)[1], reader.pos
    reader.take(")")
    while reader.says(said):
        pass
    if owner and base.words[0] in reader.conv.syntax_set("objc_instancetype"):
        base, shape = Base([owner]), [POINTER]
    return base, Named("", shape, said, (start, end))


def _read_method(reader, owner: str, is_static: bool) -> None:
    toks, params, selector, variadic, said = reader.toks, [], "", False, {}
    reader.pos += 1
    start = reader.pos
    result = _type(reader, said, owner)
    is_own = not reader.conv.syntax_set("objc_instancetype").isdisjoint(toks[start:reader.pos])
    while (tok := toks[reader.pos]) not in (";", "{"):
        if reader.says(said):
            continue
        reader.pos += 1
        if tok == ":" or tok.isidentifier() and toks[reader.pos] == ":":
            selector += tok.rstrip(":") + ":"
            reader.pos += tok != ":"
            kind = _type(reader, {})
            has_name = toks[reader.pos].isidentifier() and toks[reader.pos + 1] != ":"
            params.append(RawParam(toks[reader.pos] if has_name else f"arg{len(params)}", reader.type_of(*kind)))
            reader.pos += has_name
        elif tok in reader.conv.syntax_set("varargs"):
            variadic = True
        elif not selector and tok.isidentifier():
            selector = tok
        elif tok != ",":
            raise Unreadable
    reader.pos += tok == ";"
    if selector:
        _keep(reader, _method(reader, owner, selector, reader.type_of(*result), params, said, variadic=variadic,
                              is_static=is_static, returns_own=is_own))
