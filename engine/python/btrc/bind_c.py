"""Reads what C and Objective-C headers declare: functions, types, structs, enums, variables and macros.

The text is what the C compiler of the program makes of the headers (bind_pp.py), and bind_c_decl.py has the grammar.
"""

import re
from dataclasses import replace
from functools import partial

from . import bind_eval, bind_objc, bind_pp, bind_scan
from .bind_c_decl import Base, Grammar, Named, Unreadable
from .bind_shared import check_bind
from .conventions import ANON_TAG, BindingError, Convention, MissingHeader, RawConst, RawFunc, RawType, RawTypeRef

MISSING = re.compile(r"file not found|No such file or directory")
OBJC = "objc_interface", "objc_protocol", "objc_class_fwd"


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


class CReader(Grammar):
    """Reads headers into `unit`, one declaration after the other."""

    def __init__(self, conv: Convention, type_ranges: dict[str, tuple[int, int]] | None = None, bool_type: str = ""):
        super().__init__(conv)
        self.bool_type, self.enum_vals, self.consts = bool_type, {}, {}
        words, self.cast_ranges, drop = bind_eval.cast_spec(conv, type_ranges)
        self.cast_words, self.local = set(words), set()
        self._casts = self.cast_words, self.cast_ranges, drop, conv.syntax_set("size_op"), conv.char_unsigned
        self._const_macros = {rule["macro"]: rule["type"] for rule in conv.rules_of("const_macro")}

    def read(self, source: bind_pp.Source, logical: str = "") -> CReader:
        if source.error:
            raise (MissingHeader if MISSING.search(source.error) else BindingError)(source.error)
        self.source, self.unit.c_included_paths = source, source.files | {None} if logical else source.files
        self.toks, self.pos, self.header, end = [*source.toks, "", "", ""], 0, logical, len(source.toks)
        self.packs = source.packs
        marks, outer = source.marks[::-1], []
        while self.pos < end or marks:
            if marks and (marks[-1][0] <= self.pos or self.pos >= end):
                _, kind, place = marks.pop()
                if kind == "enter":
                    outer.append((self.header, self.real, self.nonnull))
                self.header, self.real, self.nonnull = (*place, False) if kind == "enter" else outer.pop()
            elif not self.region():
                self._statement()
        self._record_macros()
        return self

    def region(self) -> bool:
        """Takes a mark of where pointers start or end to be never null, or a stray `;`."""
        tok = self.toks[self.pos]
        begins = tok in self.conv.syntax_set("assume_nonnull_begin")
        if begins or tok in self.conv.syntax_set("assume_nonnull_end"):
            self.nonnull = begins
        elif tok not in (";", "}"):
            return False
        self.pos += 1
        return True

    def _statement(self) -> None:
        start, limit, kept, said, self.stated = self.pos, self.packing(), self.unit.statements, {}, []
        self.dropped.clear()
        try:
            self.says(said)
            if self.toks[self.pos] in self.conv.syntax_union(*OBJC):
                bind_objc.read_class(self)
            else:
                self._declaration(said)
        except (Unreadable, RecursionError):
            self.pos = start
            self.skip()
        if kept is None:
            return
        words = self.toks[start:self.pos - (self.toks[self.pos - 1] == ";")]
        if limit and "{" in words:
            words = [f'_Pragma("pack(push, {limit})")', *words]
        for name in (each for each in self.stated if kept.get(each) != words):  # what is said again keeps its place
            kept.pop(name, None)  # a struct has its place where it says its fields
            kept[name] = words
        if len(words) == 2 and self.kinds.get(words[0]) == "tag":
            kept.setdefault(" ".join(words), words)  # `struct x;`

    def skip(self) -> None:
        """Goes past a declaration that the grammar doesn't have."""
        called = False
        while (tok := self.toks[self.pos]) not in (";", ""):
            if tok in bind_scan.BRACKET_PAIR:
                end = bind_scan.matched_close(self.toks, self.pos, tok, bind_scan.BRACKET_PAIR[tok])
                self.pos = end if end > 0 else len(self.toks) - 1
                if tok == "{" and called:  # a function's body
                    return
                called = called or tok == "("
            else:
                self.pos += 1
        self.pos += tok == ";"

    def _declaration(self, said: dict) -> None:
        if self.toks[self.pos] == ";":  # `_Static_assert(...);`
            return
        base, each = self.base(said), None
        for each in self.names(said):
            if "local" in each.said:
                self.local.add(each.name)
            if "named" in each.said:
                self._name_type(base, each)
            elif each.shape and each.shape[0][0] == "(":
                functions = self.unit.functions
                self.know(functions, each.name, declared_again(functions.get(each.name), self.function(base, each)))
            elif all(part[0] == "*" for part in each.shape):
                self._variable(base, each)
        if self.toks[self.pos] == "{" and each is not None and each.shape and each.shape[0][0] == "(":
            self.pos = self.close()
        else:
            self.take(";")

    def know(self, table: dict, name: str, what: object, tag: str = "") -> None:
        if table.get(name) != what:
            if self.unit.statements is not None and ANON_TAG not in name:
                self.stated.append(f"{tag} {name}" if tag else name)
            table[name] = what
        if table is self.unit.types:  # a cast to it is one to the number that it stands for, if it is one
            base = what.target.raw if what.kind == "type_alias" else what.underlying
            if base in self.cast_ranges:
                self.cast_ranges[name] = self.cast_ranges[base]
                self.cast_words.add(name)
            elif base not in self.cast_words:
                self.cast_ranges.pop(name, None)
                self.cast_words.discard(name)

    def _name_type(self, base: Base, each: Named) -> None:
        types, made = self.unit.types, base.made
        if made is not None and not each.shape and not base.const:
            if "first" in each.said and made.kind == "union_agg" and made.fields and all(
                    field.type.pointers and field.type.fn_ptr is None for field in made.fields):
                made.kind = "ptr_union"
            self.know(types, each.name, replace(made, name=each.name))
            if base.words[0].startswith(ANON_TAG):
                base.words, base.tag = [each.name], ""
            return
        if (known := types.get(each.name)) is None:
            known = RawType(each.name, "callable_sig" if any(part[0] == "(" for part in each.shape) else "type_alias",
                            target=self.type_of(base, each))
        self.know(types, each.name, replace(known, header=self.header))  # a second one is the same type

    def _variable(self, base: Base, each: Named) -> None:
        ref = self.type_of(base, each)
        fixed = ref.is_const or ref.top_const  # else it's worth what C last wrote to it
        if not fixed and "stored" not in each.said:
            return
        found, number = self.eval_typed(each.value) if fixed and each.value else None, self._scalar(ref)
        kind = self.conv.type_maps.get(number)
        value = None if found is None or kind is None else bind_eval.convert_c_const(
            found[0], self.cast_ranges.get(number), bool(self.bool_type) and kind["to"] == self.bool_type)
        const = RawConst(each.name, each.name, ref.raw, self.header, True if found and not found[0] else ref.nullable,
                         False, ref.c_tag, self.nonnull, self.real, True)
        if value is not None:
            self.enum_vals[each.name] = value
            const = replace(const, value=str(value[0]), nullable=False, is_macro=True, in_nonnull=False)
        self.know(self.consts, each.name, const)

    def _scalar(self, ref: RawTypeRef) -> str:
        """The number type that a type stands for, or "" if it is none."""
        first, seen = ref.base, set()
        while not (ref.c_tag or ref.pointers or ref.array_len is not None or ref.base in seen):
            if (known := self.unit.types.get(ref.base)) is None:
                return first if ref.base not in self.conv.type_maps and first in self.cast_ranges else ref.base
            if known.kind != "type_alias":
                break
            seen.add(ref.base)
            ref = known.target
        return ""

    def variants(self, name: str, under: RawTypeRef | None) -> RawType:
        self.take("{")
        items = []
        while (each := self.toks[self.pos]) != "}":
            if not each.isidentifier():
                raise Unreadable
            self.pos += 1
            self.says({})
            given = self.toks[self.pos] == "="
            self.pos += given
            items.append((each, self.until(",", "}") if given else None))
            self.pos += self.toks[self.pos] == ","
        self.pos += 1
        spelled = "" if under is None else f"{under.c_tag} {under.raw}".strip()
        limits = None if under is None else self.cast_ranges.get(self._scalar(under))
        found, failed = [], True
        if limits or under is None or not self.cast_ranges:
            found, failed = bind_eval.enum_values(items, limits, self.enum_vals, self.eval_typed)
        for each, value in found:
            if each in self.enum_vals:
                self.know(self.consts, each, RawConst(
                    each, str(value), spelled or "<int_lit>", self.header, False, True, header_path=self.real))
        return RawType(name, "choice_set", variants=found, underlying=spelled, eval_failed=failed, header=self.header)

    def eval_typed(self, toks: list[str]) -> tuple[int, int] | None:
        found = bind_eval.eval_int_typed(toks, self.enum_vals, *self._casts)
        return None if found is None or found[0] is None else found

    def value(self, toks: list[str]) -> int | None:
        return None if (found := self.eval_typed(toks)) is None else found[0]

    def _record_macros(self) -> None:
        """Works out what each macro is worth after the last line, where a program uses it."""
        unit = self.unit
        unit.consts, unit.sized, unit.macros = dict(self.consts), {}, frozenset(self.source.macros)
        for name, toks in self.source.values.items():
            if toks == [name] or name not in self.source.macros or self.source.macros[name][2] is None:
                continue
            _, body, header, real = self.source.macros[name]
            const = partial(RawConst, name, header=header, nullable=False, is_macro=True, header_path=real)
            unit.consts.pop(name, None)
            alias = toks[0] if len(toks) == 1 else None
            if alias in self.local:
                self.local.add(name)
            found = bind_eval.eval_int_typed(toks, self.enum_vals, *self._casts)
            if len(toks) > bind_eval.MAX_TOKENS:
                unit.consts[name] = const("", f"a macro has more than {bind_eval.MAX_TOKENS} tokens")
            elif found is not None:
                if found[0] is None:
                    unit.sized[name] = const(body, self.conv.syntax["wide_int"][found[1] == 3])
                else:
                    unit.consts[name] = const(str(found[0]), "<int_lit>")
            elif hit := bind_eval.match_str_macro(toks, bind_scan.matched_close, self._const_macros):
                unit.consts[name] = const(*hit)
            elif alias in self.consts:
                unit.consts[name] = replace(self.consts[alias], name=name, header=header, header_path=real)
            elif alias in unit.functions:
                unit.functions[name] = replace(unit.functions[alias], name=name, symbol=alias)


def read_files(conv: Convention, files: list[tuple[str, bool, str]], wanted: set[str], named: set[str],
               seen: list[bind_pp.Source], type_ranges: dict, bool_type: str,
               statements: dict | None = None) -> CReader:
    """Reads the headers of a binding as its C file includes them. If one isn't C, or doesn't have what is `wanted`, all
    are read as Objective-C too. `named` are macros that a value may be. `seen` gets the sources that were read, and
    `statements` the tokens of each name's declaration."""
    def source(left: list, language: str = "c") -> bind_pp.Source:
        made = bind_pp.Source(conv, bind_pp.includes(conv, left),
                              [name for name in wanted | named if name.isidentifier()], language)
        seen.append(made)
        return made

    left, others, text = list(files), [], source(files)
    words = conv.syntax_union(*OBJC) if not any(path for *_, path in files) else frozenset()  # declarations are C
    while found := text.having(words) or words and text.error and set(range(1, len(left) + 1)):
        others += [each for line, each in enumerate(left, 1) if line in found]
        left = [each for line, each in enumerate(left, 1) if line not in found]
        text = source(left)
    conv = replace(conv, syntax={**conv.syntax, "predefined": tuple(text.macros)})  # what the compiler really has
    reader = partial(CReader, conv.with_char("__CHAR_UNSIGNED__" in text.macros), type_ranges, bool_type)
    plain = reader()
    plain.unit.statements = statements
    unit = plain.read(text).unit
    if not words:  # the declarations stand in no header
        unit.c_included_paths = {*unit.c_included_paths, None}
    if others or words and wanted.difference(unit.functions, unit.consts, unit.sized, unit.types, unit.tags):
        objc = reader()
        objc.unit.statements = None if statements is None else {}
        unit.classes = objc.objc_types
        full = objc.read(source(files, "objective-c")).unit
        # A declaration in the C file can't make a file-local definition visible. A known number can still be inlined.
        for name in sorted(objc.local - unit.functions.keys()):
            check_bind(full.functions.pop(name, None) and name in wanted, f"'{name}' is local to an Objective-C header")
            if (value := full.consts.get(name)) and value.is_variable:
                full.consts[name] = replace(value, is_variable=False)
        for name, tokens in (full.statements or {}).items():
            statements.setdefault(name, tokens)
        for here, there in ((unit.functions, full.functions), (unit.consts, full.consts), (unit.sized, full.sized)):
            here.update({name: replace(each, header_path=None) for name, each in there.items() if name not in here})
        for here, there in ((unit.types, full.types), (unit.tags, full.tags)):
            unit.objc_types |= (added := there.keys() - here.keys())
            here.update({name: there[name] for name in added})
        unit.extends, unit.objc_headers = full.extends, {(name, is_sdk) for name, is_sdk, _ in others}
        unit.functions |= {name: fn for name in wanted if "." in name and (fn := unit.message(name)) is not None}
    return plain
