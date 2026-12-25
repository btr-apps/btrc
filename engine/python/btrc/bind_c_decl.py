"""C's grammar for declarations, over the tokens of a text that a C compiler has preprocessed and accepts.

A declaration has a base type and then names, and each name's type is what C writes around it, from the name outwards:
`*`, `[` or `(`. The words of the language come from the `syntax` tables in spec/conventions.
"""

from collections.abc import Iterator
from dataclasses import dataclass, field, replace

from .bind_eval import C_TOKEN
from .bind_scan import BRACKET_PAIR, matched_close, skip_angle
from .conventions import (ANON_TAG, BindingError, Convention, RawFunc, RawParam, RawType, RawTypeRef,
                          RawUnit)

OWNERS = {"retained": "returns_retained", "not_retained": "returns_not_retained", "consumed": "consumed"}
EVERY = -1  # among the parameters that are never null: all of them


class Unreadable(Exception):
    """The grammar has no rule for the next token. The declaration is left out, so a binding can't use its names."""


@dataclass
class Base:
    """The type that a declaration starts with. `made` is the struct or enum whose body it has."""

    words: list[str] = field(default_factory=list)
    const: bool = False
    tag: str = ""
    made: RawType | None = None
    at: tuple[int, int] = (0, 0)


@dataclass
class Named:
    """A name of a declaration: `shape` is its type from the name outwards, and `said` what the words around it say."""

    name: str
    shape: list[tuple]
    said: dict
    at: tuple[int, int]
    value: list[str] | None = None
    bits: int | None = None


def facts(conv: Convention) -> dict[str, dict]:
    """What each word says that can stand in a declaration and isn't part of the type."""
    role = conv.syntax_set
    found = {word: {} for word in conv.syntax_union("attribute_list", "ignored", "bare_ignored", "objc_skip")}
    found |= {word: {"stored": True} for word in role("storage")}
    found |= {word: {"named": True} for word in role("type_decl")}
    for direction, roles in (("inp", ("sal_in", "sal_in_reads")), ("out", ("sal_out", "sal_out_writes"))):
        for word in conv.syntax_union(*roles):
            found[word] = {"sal_dir": direction, **({"sal_bytes": True} if word in role("sal_bytes") else {}),
                           **({"nullable": True} if word in role("sal_opt") else {}),
                           **({"inner_null": True} if word in role("sal_opt") & role("sal_out") else {})}
    for said, name in ((True, "nullable"), (False, "nonnull")):
        for word in role(name):
            found[word] = {"inner_null": said, "sal_dir": "out"} if word in role("sal_out") else {"nullable": said}
    return found


def declared_again(was: RawFunc | None, now: RawFunc) -> RawFunc:
    """A function with what each of its declarations says of ownership and null: a later one needn't repeat it."""
    def both(old: RawTypeRef, new: RawTypeRef) -> RawTypeRef:
        return replace(new, ownership_attr=new.ownership_attr or old.ownership_attr,
                       nullable=old.nullable if new.nullable is None else new.nullable,
                       inner_null=old.inner_null if new.inner_null is None else new.inner_null,
                       in_nonnull_region=new.in_nonnull_region or old.in_nonnull_region)

    if was is None or len(was.params) != len(now.params):
        return now
    return replace(now, result=both(was.result, now.result), availability=now.availability or was.availability,
                   params=[replace(new, type=both(old.type, new.type)) for old, new in zip(was.params, now.params)],
                   never_null=was.never_null | now.never_null)


class Grammar:
    """Reads the declaration at `pos` in `toks`. A subclass keeps what a name stands for."""

    def __init__(self, conv: Convention):
        role = conv.syntax_set
        self.conv, self.unit, self.toks, self.pos, self.nonnull = conv, RawUnit(), [], 0, False
        self.header, self.real, self.packs = "", None, [(0, 0)]  # the limits of `#pragma pack`
        self.facts, self.dropped = facts(conv), set()  # and the places of the tokens that aren't part of a type
        self.pointers, self.objc_types = {"*"} | role("block_op"), set(conv.syntax_union("objc_id", "objc_sel",
                                                                                      "objc_instancetype"))
        self.objc_words = {
            **{word: {} for word in role("objc_direction")},
            **{word: {"nullable": True} for word in role("objc_nullable")},
            **{word: {"nullable": False} for word in role("objc_nonnull")}}
        words = role("c_type_kw")
        self.kinds = {
            **{word: "qualifier" for word in role("qualifiers") - words}, **{word: "word" for word in words},
            **{word: "dropped" for word in role("ptr_drop_qual")},
            **{word: "readOnly" for word in conv.syntax_union("const_tok", "const_kw")},
            **{word: "tag" for word in conv.syntax_union("struct_kw", "union_kw", "enum_kw")},
            **{word: "wrapper" for word in conv.syntax_union("typeof_kw", "atomic_kw")},
            **{word: "namedEnum" for word in role("cf_enum")}}
        self.notes = {
            **{word: ("own", own) for own, name in OWNERS.items() for word in role(name)},
            **{word: ("avail", "") for word in role("availability")},
            **{word: ("mode", "") for word in role("attribute_mode")},
            **{word: ("kind", word) for word in role("attribute_type")},
            **{word: ("first", True) for word in role("transparent_union_attr")},
            **{word: ("pack", 1) for word in role("packed_attr")},
            **{word: ("never", "") for word in role("never_null")}}
        self.attributes = role("attribute_list")
        self.grouped = self.attributes | conv.syntax_union("ignored", "sal_in_reads", "sal_out_writes")
        self.spelled = {tuple(sorted(name.split())): name for name in conv.type_maps if " " in name}
        self.const, self.anonymous = conv.first_token("const_tok"), 0

    def know(self, table: dict, name: str, what: object, tag: str = "") -> None:
        table[name] = what

    def value(self, toks: list[str]) -> int | None:
        """What a constant expression is worth, if this reader knows."""
        return None

    def variants(self, name: str, under: RawTypeRef | None) -> RawType:
        raise Unreadable

    def close(self) -> int:
        """The place after the bracket that closes the one at `pos`."""
        tok = self.toks[self.pos]
        if (end := matched_close(self.toks, self.pos, tok, BRACKET_PAIR[tok])) < 0:
            raise Unreadable
        return end

    def take(self, *wanted: str) -> str:
        tok = self.toks[self.pos]
        if tok not in wanted:
            raise Unreadable
        self.pos += 1
        return tok

    def until(self, *ends: str) -> list[str]:
        """The tokens before the next of `ends` that isn't between brackets."""
        start = self.pos
        while (tok := self.toks[self.pos]) not in ends:
            if not tok:
                raise Unreadable
            self.pos = self.close() if tok in BRACKET_PAIR else self.pos + 1
        return self.toks[start:self.pos]

    def text(self, *spans: tuple[int, int]) -> str:
        return " ".join(self.toks[at] for span in spans for at in range(*span) if at not in self.dropped)

    def says(self, said: dict) -> bool:
        """Takes a word that isn't part of the type, and puts what it says into `said`. Returns if there was one."""
        start, tok = self.pos, self.toks[self.pos]
        if (fact := self.facts.get(tok)) is None:
            return False
        self.pos += 1
        if tok in self.grouped and self.toks[self.pos] == "(":
            self.pos = self.close()
            if "sal_dir" in fact:
                said["sal_count"] = "".join(self.toks[start + 2:self.pos - 1])
            elif tok in self.attributes:
                self._attributes(start + 1, said)
        said.update(fact)
        self.dropped.update(range(start, self.pos))
        return True

    def _attributes(self, start: int, said: dict) -> None:
        """Only the names in the double parentheses are attributes. Their arguments can use the same names."""
        toks, depth = self.toks, 0
        for at in range(start, self.pos):
            depth += (toks[at] == "(") - (toks[at] == ")")
            if depth != 2 or (note := self.notes.get(toks[at])) is None:
                continue
            key, what = note
            inside = toks[at + 2:matched_close(toks, at + 1, "(", ")") - 1] if toks[at + 1] == "(" else []
            if key == "avail":
                said[key] = "; ".join(filter(None, (said.get(key, ""), " ".join(inside))))
            elif key == "never":
                said[key] = said.get(key, frozenset()) | {int(each) - 1 for each in inside if each.isdecimal()} | (
                    set() if inside else {EVERY})
            elif key != "mode":
                said[key] = what
            elif inside:
                said["kind"] = inside[0]

    def angle(self) -> list[str]:
        """Takes what Objective-C has in angle brackets after a type."""
        if self.toks[self.pos] != "<" or (found := skip_angle(self.toks, self.pos)) is None:
            return []
        self.dropped.update(range(self.pos, found[0]))
        self.pos = found[0]
        return found[1]

    def base(self, said: dict) -> Base:
        """The type at the start of a declaration, among the words that C allows there in any order."""
        found, after, typed = Base(at=(self.pos, 0)), {}, False
        while True:
            tok = self.toks[self.pos]
            if tok in self.facts:
                self.says(after if typed else said)
                continue
            kind = self.kinds.get(tok)
            if kind == "tag" and not typed:
                self._tag(found, said)
                typed = True
                continue
            if kind == "namedEnum" and not typed:
                self._named_enum(found)
                typed = True
                continue
            if kind == "wrapper" and self.toks[self.pos + 1] == "(":
                start, self.pos = self.pos, self.pos + 1
                self.pos, typed = self.close(), True
                found.words += self.toks[start:self.pos]
                continue
            if kind == "readOnly":
                found.const = True
            elif kind in ("word", "qualifier", "wrapper"):
                found.words.append(tok)
                typed = typed or kind == "word"
            elif kind is None and not typed and tok.isidentifier():
                found.words.append(tok)
                typed = True
            elif kind != "dropped":
                break
            self.pos += 1
            self.angle()
        if not typed:
            raise Unreadable
        if "nullable" in after:
            said["base_null"] = after.pop("nullable")
        said.update(after)
        found.at = found.at[0], self.pos
        return found

    def _tag(self, found: Base, said: dict) -> None:
        """A `struct x`, with its body if there is one."""
        conv, word, inner = self.conv, self.toks[self.pos], {}
        is_enum, is_union = word in conv.syntax_set("enum_kw"), word in conv.syntax_set("union_kw")
        found.tag = word if is_enum or is_union else conv.first_token("struct_kw")
        self.pos += 1
        while self.says(inner):
            pass
        name = self.toks[self.pos] if self.toks[self.pos].isidentifier() else ""
        self.pos += bool(name)
        while self.says(inner):
            pass
        under = None
        if is_enum and self.toks[self.pos] == ":" and not self.toks[self.pos + 1].isdecimal():
            self.pos += 1
            under = self.type_of(self.base({}), Named("", [], {}, (0, 0)))
        self.anonymous += not name
        tag = name or f"{ANON_TAG}{self.anonymous}"
        found.words.append(tag)
        if self.toks[self.pos] == "{":
            made = self.variants(name, under) if is_enum else self._struct(name, is_union, inner, said)
            found.made, named = replace(made, name=tag), self.unit.types.get(name)
            self.know(self.unit.tags, tag, found.made, found.tag)
            if under is not None and named is not None and named.target is not None and named.target.c_tag == word:
                self.know(self.unit.types, name, made)  # `typedef enum E : T E;` came before
        said.update({key: inner[key] for key in ("first",) if key in inner})

    def _struct(self, name: str, is_union: bool, before: dict, said: dict) -> RawType:
        """The body of a struct or union. What the words after it say of the declaration goes into `said`."""
        limit, after = next(limit for at, limit in reversed(self.packs) if at <= self.pos), {}
        fields = self._fields()
        while self.says(after):
            pass
        limit = after.pop("pack", before.get("pack", limit))
        said.update(after)
        return RawType(name, "union_agg" if is_union else "aggregate", fields=fields, header=self.header, c_tag=name,
                       pack=limit)

    def _named_enum(self, found: Base) -> None:
        """What Apple's `CF_ENUM(type, name) { ... }` declares: an enum of that type, by that name if it has one."""
        self.pos += 1
        self.take("(")
        under = self.type_of(self.base({}), Named("", [], {}, (0, 0)))
        name = self.toks[self.pos + 1] if self.take(",", ")") == "," else ""
        if name:
            name = self.toks[self.pos]
            self.pos += 1
            self.take(")")
        self.anonymous += not name
        found.words = [name or f"{ANON_TAG}{self.anonymous}"]
        if self.toks[self.pos] == "{":
            made = self.variants(name, under)
            if name:
                self.know(self.unit.types, name, made)

    def _fields(self) -> list[RawParam]:
        self.take("{")
        fields = []
        while self.toks[self.pos] != "}":
            said = {}
            while self.says(said):
                pass
            if self.toks[self.pos] == ";":
                self.pos += 1
                continue
            base = self.base(said)
            names = [*self.names(base, said)]
            self.take(";")
            if base.made is not None and base.made.kind != "choice_set" and not names:
                names = [Named("", [], said, (0, 0))]  # `union { int a; };`, whose fields bind_rules.fields_of has
            fields += [RawParam(each.name, self.type_of(base, each), bits=each.bits) for each in names]
        self.pos += 1
        return fields

    def names(self, base: Base, said: dict) -> Iterator[Named]:
        """The names of a declaration, up to what ends it. Each one can be known before the next is read."""
        while self.toks[self.pos] not in (";", "{", "}"):
            start, own = self.pos, dict(said)
            name, shape = self.declarator(own, True)
            each = Named(name, shape, own, (start, self.pos))
            if self.toks[self.pos] == ":":
                self.pos += 1
                width = self.value(self.until(",", ";"))
                each.bits = -1 if width is None else width
            if self.toks[self.pos] == "=":
                self.pos += 1
                each.value = self.until(",", ";")
            if self.toks[self.pos] not in (",", ";", "{"):  # something else about this name
                self.take(";")
            yield each
            if self.toks[self.pos] != ",":
                break
            self.pos += 1

    def _is_type(self, name: str) -> bool:
        return name in self.kinds or name in self.conv.type_maps or name in self.unit.types or name in self.objc_types

    def _nests(self, needed: bool) -> bool:
        """Whether the parenthesis at `pos` is around a name, and not around parameters. Where a name is `needed`,
        that of a type is declared again."""
        at = self.pos + 1
        while self.toks[at] in self.facts:
            at += 1
            if self.toks[at] == "(" and self.toks[at - 1] in self.grouped:
                at = matched_close(self.toks, at, "(", ")")
        tok = self.toks[at]
        return tok in self.pointers or tok in ("(", "[") or tok.isidentifier() and not (
            tok in self.kinds if needed else self._is_type(tok))

    def declarator(self, said: dict, needed: bool = False) -> tuple[str, list[tuple]]:
        """A name, or "" without one if it isn't `needed`, and the shape of its type from the name outwards:
        `("*", is const, is nullable)`, `("[", length, is nullable)` and `("(", parameters, is variadic)`."""
        name, shape, stars, own = "", [], [], {}
        while True:
            tok = self.toks[self.pos]
            if tok in self.pointers:
                stars.append([tok, False, None])
            elif tok in self.facts:
                self.says(own)
                if stars and "nullable" in own:
                    stars[-1][2] = own.pop("nullable")
                continue
            elif stars and self.kinds.get(tok) in ("readOnly", "dropped", "qualifier"):
                stars[-1][1] = stars[-1][1] or self.kinds[tok] == "readOnly"
            elif stars and self.kinds.get(tok) == "wrapper" and self.toks[self.pos + 1] != "(":
                own["kind"] = tok  # an atomic pointer
            else:
                break
            self.pos += 1
        if tok == "(" and self._nests(needed):
            self.pos += 1
            name, shape = self.declarator(said, needed)
            self.take(")")
        elif tok.isidentifier() and tok not in self.kinds:
            name = tok
            self.pos += 1
        while (tok := self.toks[self.pos]) in ("(", "[") or tok in self.facts:
            if tok == "(":
                shape.append(("(", *self._parameters()))
            elif tok == "[":
                shape.append(self._dimension())
            else:
                self.says(own)
        said.update(own)
        return name, shape + [tuple(star) for star in reversed(stars)]

    def _dimension(self) -> tuple:
        """The length of an array: None if there is none, and 0 if only the C compiler knows it."""
        self.pos, end = self.pos + 1, self.close()
        said = {}
        while self.says(said) or self.toks[self.pos] in self.kinds:
            if self.toks[self.pos] in self.kinds:
                self.pos += 1
        toks, self.pos = self.toks[self.pos:end - 1], end
        return "[", max(self.value(toks) or 0, 0) if toks else None, said.get("nullable")

    def _parameters(self) -> tuple[list[RawParam], bool]:
        self.take("(")
        params, variadic = [], False
        if self.toks[self.pos] in self.conv.syntax_set("void_tok") and self.toks[self.pos + 1] == ")":
            self.pos += 1
        while self.toks[self.pos] != ")":
            if self.toks[self.pos] in self.conv.syntax_set("varargs"):
                variadic, self.pos = True, self.pos + 1
            else:
                params.append(self.parameter())
            if self.toks[self.pos] != ")":
                self.take(",")
        self.pos += 1
        return params, variadic

    def parameter(self) -> RawParam:
        base, start = self.base(said := {}), self.pos
        name, shape = self.declarator(said)
        if shape and shape[0][0] == "(":
            shape = [("*", False, None), *shape]  # a function is given by its address
        elif shape and shape[0][0] == "[" and shape[0][1] is None:
            shape = [("*", False, shape[0][2]), *shape[1:]]
        return RawParam(name, self.type_of(base, Named(name, shape, said, (start, self.pos))))

    def type_of(self, base: Base, named: Named, skip: int = 0) -> RawTypeRef:
        """The type of a name. With `skip`, the one that its shape has after so many parts."""
        shape, said, dims = named.shape[skip:], named.said, ()
        while shape and shape[0][0] == "[":
            dims, shape = (*dims, shape[0][1] or 0), shape[1:]
        if any(part[0] not in self.pointers for part in shape) or shape and shape[0][0] != "*":
            return self._type_of_function(base, named, shape, dims)
        words, kind = base.words, said.get("kind")
        if kind:  # another type than its words say, and none that is known if no rule has it
            of, to = next(((each["of"], each["to"]) for each in self.conv.rules_of("mode")
                           if kind in each["names"].split(",")), ("", ""))
            words = [*([] if of in words else [kind]), *(to if tok == of else tok for tok in words)]
        name, count, const = " ".join(words), len(shape), self.const
        if len(words) > 1 and name not in self.conv.type_maps:
            name = self.spelled.get(tuple(sorted(words)), name)
        middle = count == 2 and shape[1][1]
        is_const = base.const or any(star[1] for star in shape[1:])
        raw = f"{const} {name}" if (base.const if middle else is_const) and (count or dims) else name
        raw += f" * {const} *" if middle else f" {'*' * count}" if count else ""
        if dims:
            raw += f" {const} " * bool(shape and shape[0][1]) or " "
            raw += "".join(f"[{length or ''}]" for length in dims)
        said_inner = shape[1][2] if count > 1 and shape[1][2] is not None else said.get("base_null")
        inner, near = said.get("inner_null", said_inner if count else None), self.nonnull and "named" not in said
        nullable = shape[0][2] if shape and shape[0][2] is not None else said.get("nullable")
        if nullable is None and count < 2:
            nullable = inner if count else said_inner
        return RawTypeRef(
            raw, name, count, is_const, False if nullable is None and near and count == 1 else nullable,
            None if not dims else dims[0] if len(dims) == 1 else 0, None, said.get("sal_dir", ""),
            said.get("sal_count", ""), said.get("own", ""), in_nonnull_region=near, dims=dims, c_tag=base.tag,
            sal_bytes=said.get("sal_bytes", False), inner_null=inner, top_const=bool(shape and shape[0][1]),
            mid_const=bool(middle))

    def _type_of_function(self, base: Base, named: Named, shape: list[tuple], dims: tuple) -> RawTypeRef:
        """The type of a pointer to a function, or of what isn't that, a number, a struct or a pointer to one. No
        binding can use the last ones: they have no `fn_ptr`, and no name of a type."""
        text, fn = self.text(base.at, named.at), None
        if len(shape) > 1 and shape[0][0] in self.pointers and shape[1][0] == "(" and all(
                part[0] == "*" for part in shape[2:]):
            result = self.type_of(base, Named("", shape[2:], {}, named.at))
            fn = RawFunc(named.name, result, *shape[1][1:], "c_fn")
        null = shape[0][2] if shape[0][0] in self.pointers and shape[0][2] is not None else named.said.get("nullable")
        near = self.nonnull and "named" not in named.said
        return RawTypeRef(text, text, 1, fn_ptr=fn, nullable=False if null is None and near else null, dims=dims,
                          in_nonnull_region=near, array_len=0 if dims or fn is None else None)

    def function(self, base: Base, named: Named) -> RawFunc:
        params, variadic, never = *named.shape[0][1:], named.said.get("never", frozenset())
        return RawFunc(named.name, self.type_of(base, named, 1), params, variadic, "c_fn",
                       availability=named.said.get("avail", ""), header=self.header, header_path=self.real,
                       never_null=frozenset(range(len(params))) if EVERY in never else frozenset(never))


def parse_variadic_types(c_types: list[str], conv: Convention) -> list[RawParam]:
    """The types that a manifest gives for the arguments in place of `...`."""
    grammar, found = Grammar(conv), []
    for at, text in enumerate(c_types):
        grammar.toks, grammar.pos = [*(toks := C_TOKEN.findall(text)), "", "", ""], 0
        try:
            found.append(replace(grammar.parameter(), name=f"varg{at}"))
        except Unreadable:
            grammar.pos = -1
        if grammar.pos != len(toks):
            raise BindingError("E0144", f"'{text}' isn't the name of a C type")
    return found
