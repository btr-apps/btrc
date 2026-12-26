"""Loader for declarative binding conventions (`spec/conventions/*.btrd`) and `@surface` templates.

Resolves `@extends` inheritance with cycle rejection (`E0003`), validates `@reader` selection,
merges syntax/typeMap/handle/rule tables from parent to child, and supports package-local custom
convention `.btrd` files. Knows no foreign keywords, C types, or btrc syntax.
"""

import re
from dataclasses import KW_ONLY, dataclass, field, replace
from functools import cached_property
from pathlib import Path

from .bind_shared import C_ABI_RE, BindingError, MissingHeader, check_bind, finalize_flags  # noqa: F401
from .meta import extended, optional_only
from .reader import Annotation, Declaration, LanguageError, read


@dataclass
class HandleSpec:
    name: str
    ownership: str
    raw_type: str
    c_type: str
    _: KW_ONLY  # what comes after it is given by name, here and below, so that a new field moves no other
    retain: str = ""
    release: str = ""
    closes: bool = False  # the program has to close it on every path
    closer: str = ""  # what closes the object itself, before `release` gives back the reference to it
    nullable: bool = False
    out_retain: bool = False
    explicit_c_type: bool = False
    abi_type: str = ""
    memory: str = ""
    sig: tuple[str, str, str] = ("", "", "")
    is_synthetic: bool = False
    send: bool = False
    is_ptr: bool = True
    module: str = ""  # the other binding that has the class
    lent: bool = False  # the view of a struct, which realtime code can have
    holds: tuple[str, ...] = ()  # what the class of an array has besides: its interface, and its methods
    element: str = ""  # the class of the elements, if they are objects
    lends: str = ""  # what takes away the owner that an object gets when a closure gives it to C


@dataclass
class BoundParam:
    name: str
    role: str
    btrc_type: str
    raw_type: str
    c_type: str
    nullable: bool = False
    ownership: str = ""
    handle: str = ""
    _: KW_ONLY
    elem_type: str = ""
    count: int = 0
    check: str = ""
    paired_idx: int = -1
    orig_idx: int = -1
    len_type: str = ""
    len_c_type: str = ""


@dataclass
class BoundFunc:
    name: str
    sym_key: str
    kind: str
    owner: str
    is_static: bool
    jni_sig: str  # or a COM method's slot
    raw_result: str
    c_result: str
    ret_role: str
    ret_type: str
    ret_nullable: bool
    ret_ownership: str
    ret_handle: str
    status: dict[str, str]
    params: list[BoundParam] = field(default_factory=list)
    _: KW_ONLY
    thread: str = ""
    blocking: str = ""
    header: str = ""
    safe_name: str = ""
    emitted_result: str = ""
    realtime: bool = False
    length: str = ""  # how long the memory of the result is: a name from the manifest, then the text that gives it
    method: dict[str, str] = field(default_factory=dict)  # where an object has it, as `@externMethodFn` says it
    table: str = ""  # the class that has this function as a method and calls it through a pointer
    newer: str = ""  # the system that it needs, if a program can run on an older one

    @property
    def raw_name(self) -> str:
        return "_".join(filter(None, ("raw", self.table, self.safe_name)))


@dataclass
class BoundConst:
    name: str
    symbol: str
    kind: str
    btrc_type: str
    handle: str = ""
    nullable: bool = False
    _: KW_ONLY
    value: str = ""


@dataclass
class ClassifiedModule:
    module: str
    convention: str
    reader: str
    headers: list[tuple[str, bool]] = field(default_factory=list)
    handles: dict[str, HandleSpec] = field(default_factory=dict)
    functions: list[BoundFunc] = field(default_factory=list)
    consts: list[BoundConst] = field(default_factory=list)
    enums: list[tuple[str, str, list[tuple[str, int]]]] = field(default_factory=list)
    _: KW_ONLY
    load: list[str] = field(default_factory=list)  # the files that the library of the functions can have
    tables: list[tuple[dict, list[BoundFunc]]] = field(default_factory=list)  # each with its methods
    link_flags: list[str] = field(default_factory=list)
    used_views: set[str] = field(default_factory=set)
    waits: dict[str, str] = field(default_factory=dict)  # each function that can wait, with the kind of its work


@dataclass
class RawTypeRef:
    """Unified foreign type reference emitted by all 4 declaration readers."""

    raw: str
    base: str
    pointers: int = 0
    _: KW_ONLY
    is_const: bool = False
    nullable: bool | None = None
    array_len: int | None = None
    fn_ptr: RawFunc | None = None
    sal_dir: str = ""
    sal_count: str = ""
    ownership_attr: str = ""
    is_promise: bool = False
    seq_elem: str = ""
    in_nonnull_region: bool = False
    sal_bytes: bool = False
    inner_null: bool | None = None
    c_tag: str = ""
    top_const: bool = False
    mid_const: bool = False
    dims: tuple[int, ...] = ()  # the length of each dimension of an array, and 0 for one that the reader doesn't know

    @property
    def can_be_null(self) -> bool:
        """Whether it can be null: the header says so, or it says nothing about it."""
        return self.nullable is True or self.nullable is None and not self.in_nonnull_region


@dataclass
class RawParam:
    """One foreign function or method parameter, or a field of a struct."""

    name: str
    type: RawTypeRef
    _: KW_ONLY
    optional: bool = False
    bits: int | None = None  # the width of a bit field, which has no address


@dataclass
class RawFunc:
    """One foreign function, Objective-C method, JVM method, or Web IDL operation."""

    name: str
    result: RawTypeRef
    params: list[RawParam] = field(default_factory=list)
    _: KW_ONLY
    variadic: bool = False
    kind: str = "c_fn"
    owner: str = ""
    is_static: bool = False
    jni_sig: str = ""
    thread: str = ""
    availability: str = ""
    header: str = ""
    header_path: Path | None = None
    never_null: frozenset[int] = frozenset()
    symbol: str = ""  # its name in the library, where a macro gives it another one
    returns_own: bool = False  # `instancetype`: its result is of the class that gets the message
    consumes_self: bool = False  # it ends a reference to the object that gets the message
    method: dict[str, str] = field(default_factory=dict)  # where an object has it, as `@externMethodFn` says it


@dataclass
class RawConst:
    """One foreign macro, enum value, or global constant."""

    name: str
    value: str
    type_hint: str = ""
    header: str = ""
    nullable: bool | None = None
    is_macro: bool = False
    c_tag: str = ""
    in_nonnull: bool = False
    header_path: Path | None = None
    is_variable: bool = False
    availability: str = ""


@dataclass
class RawType:
    """One foreign typedef/alias, struct/dictionary, enum, or interface declaration."""

    name: str
    kind: str
    target: RawTypeRef | None = None
    fields: list[RawParam] = field(default_factory=list)
    variants: list[list] = field(default_factory=list)  # each name with its value
    underlying: str = ""
    closeable: bool = False
    eval_failed: bool = False
    header: str = ""
    c_tag: str = ""
    pack: int = 0  # what the address of a field is at most a multiple of, if the header has a limit


@dataclass
class RawUnit:
    """All declarations parsed from a set of foreign SDK headers, classfiles, or IDL files."""

    functions: dict[str, RawFunc] = field(default_factory=dict)
    types: dict[str, RawType] = field(default_factory=dict)
    tags: dict[str, RawType] = field(default_factory=dict)
    consts: dict[str, RawConst] = field(default_factory=dict)
    sized: dict[str, RawConst] = field(default_factory=dict)  # macros whose value only the C compiler knows
    objc_headers: set[tuple[str, bool]] = field(default_factory=set)  # the ones that the C file doesn't include
    c_included_paths: set[Path] = field(default_factory=set)
    protocols: set[str] = field(default_factory=set)
    extends: dict[str, list[str]] = field(default_factory=dict)  # a class's protocols, and its superclass at the end
    macros: frozenset[str] = frozenset()
    objc_types: set[str] = field(default_factory=set)  # the types and tags that only Objective-C headers declare
    classes: set[str] = field(default_factory=set)  # and the names of its classes and protocols
    declared: list[str] = field(default_factory=list)  # the declarations that a package's own file has

    def not_in_c(self, path: Path | None) -> bool:
        """Whether the C file of a binding has nothing from the header at `path`. Without headers nothing is known."""
        return bool(self.c_included_paths or self.objc_headers) and path not in self.c_included_paths

    def family(self, name: str) -> list[str]:
        """A class, then its protocols and superclasses, in the order in which it takes a method from them."""
        ask, found = [name], {}
        while ask:
            if (each := ask.pop()) not in found:
                found[each] = None
                ask += reversed(self.extends.get(each, ()))
        return list(found)

    def message(self, name: str) -> RawFunc | None:
        """The method `Class.selector` as that class has it: its own, or the one of a protocol or a superclass. A class
        and its objects can each have one by the same name, which are `+Class.selector` and `-Class.selector`."""
        kind = name[:1] if name[:1] in ("+", "-") else ""
        owner, _, selector = name.removeprefix(kind).partition(".")
        for each in self.family(owner):
            key = f"{each}.{selector}"
            fn = self.functions.get(kind + key) or self.functions.get(key)
            if fn is None or kind and fn.is_static != (kind == "+"):
                continue
            check_bind(not kind and f"+{key}" in self.functions,
                       f"'{owner}' itself and its objects both have '{selector}': bind '+{name}' or '-{name}'")
            own = replace(fn.result, raw=f"{owner} *", base=owner) if fn.returns_own else fn.result
            return replace(fn, owner=owner, result=own)
        return None


def _macros(row: Annotation) -> list[str]:
    if wrong := [value for value in row.values if type(value) is not str or not MACRO_RE.match(value)]:
        raise BindingError(f"{row.where}: @predefined takes macros as `-D` does, not '{wrong[0]}'")
    return row.texts()


@dataclass
class Convention:
    """Resolved foreign SDK convention family (after `@extends` inheritance merge)."""

    name: str
    reader: str
    parent: str = ""
    syntax: dict[str, tuple[str, ...]] = field(default_factory=dict)
    type_maps: dict[str, dict[str, str]] = field(default_factory=dict)
    handles: list[dict[str, str]] = field(default_factory=list)
    rules: list[dict[str, str]] = field(default_factory=list)
    foreign: str = ""
    command: tuple[str, ...] = ("cc", "-std=c11", "-w")  # the C compiler, and what it always gets
    store: str = ""  # the one that has the tools that read declarations
    system: dict[str, str] = field(default_factory=dict)  # the target's row of `system`, with its oldest version

    def compiled_for(self, targets: dict, system: str, flags: list[str], foreign="", processor="") -> Convention:
        """The convention with the macros that a compiler for `system` has before the first line, and a command that
        gives them to the compiler of this computer, whose own target is one of `targets` too. It's `foreign` if the
        program is for another system. Without a `processor` it's for the first one that the target names."""
        tables = [(name, row.named.get("processor", ""), _macros(row))
                  for name, each in targets.items() for row in each.target.all("predefined")]
        processor = processor or next((own for name, own, _ in tables if name == system and own), "")
        given = [macro for name, own, macros in tables if name == system and own in ("", processor) for macro in macros]
        given += [flag[2:] for flag in flags if flag.startswith("-D")]
        names = {MACRO_RE.match(macro)[1] for macro in given}
        other = sorted({MACRO_RE.match(macro)[1] for *_, macros in tables for macro in macros} - names)
        sign = "-funsigned-char" if "__CHAR_UNSIGNED__" in names else "-fsigned-char"
        folders = tuple(each.format(processor=processor) for each in self.syntax.get("sdk_folders", ()))
        return replace(self, syntax={**self.syntax, "predefined": tuple(given), "sdk_folders": folders},
                       foreign=foreign, command=("cc", "-std=c11", "-w", "-nostdinc", sign, *(
                           f"-U{name}" for name in other), *(f"-D{each}" for each in given)))

    def with_macros(self, macros: list[str]) -> Convention:
        """The convention with the types that a compiler has: one with this macro in `when` is `then` there."""
        maps = {name: {**each, "to": each["then"]} if each.get("when") in macros else each
                for name, each in self.type_maps.items()}
        return replace(self, type_maps=maps)

    def element_type(self, base: str) -> str:
        """The type that a buffer of this C type has in btrc, or none if a scalar can't have that type."""
        entry = self.type_maps.get(base, {})
        return "" if entry.get("value") else entry.get("element") or entry.get("to", "")

    def syntax_union(self, *roles: str) -> frozenset[str]:
        return frozenset().union(*(self.syntax.get(role, ()) for role in roles))

    def first_token(self, role: str) -> str:
        return self.syntax[role][0] if self.syntax.get(role) else ""

    def rules_of(self, kind: str) -> list[dict[str, str]]:
        return [r for r in self.rules if r.get("kind") == kind]


class Surface:
    """What the binder takes from the language: the `@surface` templates of `spec/language/bindings.btrd`, the types of
    its numbers, and its names."""

    def __init__(self, templates: dict[str, tuple[str, dict[str, str]]], language) -> None:
        self.templates, self.language, types = templates, language, language.types.items()
        self.ranges = {name: (t.lowest, t.highest) for name, t in types
                       if t.lowest is not None and t.highest is not None and t.mantissa is None}
        self.signed = frozenset(name for name, (low, _) in self.ranges.items() if low < 0)
        self.bytes = frozenset(name for name, (low, high) in self.ranges.items() if low >= -128 and high <= 255)
        self.floats = frozenset(name for name, t in types if t.mantissa is not None)
        self.scalars = frozenset(name for name, t in types if name in self.ranges or (t.mantissa or 0) >= 24)
        self.layouts = {name: t.layout[:2] for name, t in types if t.layout is not None}

    @cached_property
    def names(self) -> frozenset[str]:
        """What nothing in a binding can be called. The language's files are all read when something first asks."""
        own = self.language
        return frozenset(own.keywords | {*own.types, *own.aliases, *own.prelude, *own.generic})

    @cached_property
    def views(self) -> dict[str, str]:
        """The structs that show memory of C's: one can only read it."""
        return {self.part("cb", "readViewName"): "ro", self.part("cb", "writeViewName"): "rw"}

    def main(self, role: str) -> str:
        return self.templates[role][0]

    def part(self, role: str, name: str) -> str:
        return self.templates[role][1][name]

    def has_part(self, role: str, name: str) -> bool:
        return role in self.templates and name in self.templates[role][1]


def load_surface(language) -> Surface:
    """Extracts `@surface` templates declared on `language`."""
    if language.surface_cache is not None:
        return language.surface_cache
    out: dict[str, tuple[str, dict[str, str]]] = {}
    for name, decl in language.surfaces.items():
        if len(anns := decl.all("surface")) != 1:
            raise LanguageError(f"{decl.where}: surface '{name}' must have one @surface annotation")
        out[name] = (anns[0].text(), {k: str(v) for k, v in anns[0].named.items()})
    return Surface(out, language)


def _group_declarations(declarations: list[Declaration],
                        local_ids: frozenset[int] = frozenset()) -> dict[str, tuple[Declaration, list[Declaration]]]:
    """Groups flat `convention`/`syntax`/`typeMap`/`handle`/`rule` declarations by file & convention."""
    by_file: dict[tuple[bool, str], list[Declaration]] = {}
    for decl in declarations:
        by_file.setdefault((id(decl) in local_ids, decl.where.rsplit(":", 1)[0]), []).append(decl)
    grouped: dict[str, tuple[Declaration, list[Declaration]]] = {}
    for (_, origin), items in by_file.items():
        heads = [d for d in items if d.keyword == "convention"]
        if len(heads) != 1:
            wh = items[0].where if items else origin
            raise LanguageError(f"{wh}: each convention file must declare one `convention`")
        head = heads[0]
        if head.name in grouped:
            raise LanguageError(f"{head.where}: convention '{head.name}' is already declared")
        grouped[head.name] = (head, [d for d in items if d is not head])
    return grouped


NULL_CHECKS = ("nullErrno", "nullWin")  # the status checks for which null is the error
ANON_TAG = "__anon_"  # starts the tag that the readers give a struct or enum that has none
MACRO_RE = re.compile(r"\A([A-Za-z_]\w*)(?:\([\w, .]*\))?(?:=.*)?\Z")


def _check_map(surf: Surface, kind: str, item: Declaration, entry: dict[str, str]) -> None:
    """Refuses a map without a field that it needs, or with one that can't have its value, as `surface <kind>Fields`
    says. A kind of rule that needs none is in `surface ruleKinds`."""
    if f"{kind}Fields" not in surf.templates:
        if kind not in surf.main("ruleKinds").split():
            raise LanguageError(f"{item.where}: rule '{item.name}' needs a `kind` that exists, not '{kind}'")
        return
    needed, patterns = surf.templates[f"{kind}Fields"]
    what = f"{item.where}: {item.keyword} '{item.name}' " + (f"has invalid `{kind}`: it " * (kind != item.keyword))
    if missing := [f"`{key}`" for key in needed.split() if not entry.get(key)]:
        raise LanguageError(f"{what}requires {' and '.join(missing)}")
    for key, pattern in patterns.items():
        if key in entry and not re.fullmatch(pattern, entry[key], re.ASCII):
            raise LanguageError(f"{what}can't have the `{key}` {entry[key]!r}")


def _extract_raw(surf: Surface, head: Declaration, items: list[Declaration],
                 local_ids: frozenset[int] = frozenset()) -> tuple[str, dict, dict, list, list]:
    """Extracts one convention's own (unmerged) reader, syntax, type_maps, handles, rules."""
    said = optional_only(head, "reader")
    reader_kind = next(iter(said.words()), "") if said else ""
    syntax, type_maps, handles, rules = {}, {}, [], []
    for item in items:
        kw = item.keyword
        if kw == "syntax":
            if not (anns := item.all("syntax")):
                raise LanguageError(f"{item.where}: syntax '{item.name}' needs @syntax")
            bucket = syntax.setdefault(item.name, [])
            for ann in anns:
                if len(ann.texts()) != len(ann.values):
                    raise LanguageError(f"{ann.where}: @syntax values must be strings")
                for txt in ann.texts():
                    if item.name in ("objc_id", "objc_sel") and not C_ABI_RE.match(txt):
                        raise LanguageError(f"{ann.where}: invalid C ABI token '{txt}' for syntax '{item.name}'")
                    if txt not in bucket:
                        bucket.append(txt)
        elif kw in ("typeMap", "handle", "rule"):
            if len(anns := item.all("map")) != 1:
                raise LanguageError(f"{item.where}: {kw} '{item.name}' needs one @map")
            entry = {**{k: str(v) for k, v in anns[0].named.items()}, "_id": item.name, "_where": item.where}
            kind = entry.get("kind", "") if kw == "rule" else kw
            if kind == "runtime_prelude" and id(item) in local_ids:
                raise LanguageError(f"{item.where}: local convention cannot declare `{kind}`")
            _check_map(surf, kind, item, entry)
            if kw == "typeMap":
                type_maps[entry["foreign"]] = entry
                continue
            try:
                re.compile(entry.get("pattern", ""))
            except re.error as err:
                raise LanguageError(f"{item.where}: {kw} '{item.name}' has invalid regex: {err}") from None
            (handles if kw == "handle" else rules).append(entry)
    return reader_kind, {k: tuple(v) for k, v in syntax.items()}, type_maps, handles, rules


def resolve_conventions(surf: Surface, declarations: list[Declaration],
                        local_ids: frozenset[int] = frozenset()) -> dict[str, Convention]:
    """Resolves all conventions and their `@extends` inheritance chains with cycle rejection."""
    grouped = _group_declarations(declarations, local_ids)
    raw = {name: _extract_raw(surf, head, items, local_ids) for name, (head, items) in grouped.items()}
    parents = dict(extended("convention", {name: head for name, (head, _) in grouped.items()}))
    resolved: dict[str, Convention] = {}
    for name in [*(each for each in raw if each not in parents), *parents]:
        reader_kind, syntax, type_maps, handles, rules = raw[name]
        if parent := parents.get(name, ""):
            base = resolved[parent]
            if reader_kind and base.reader and reader_kind != base.reader:
                raise LanguageError(f"{grouped[name][0].where}: convention '{name}' reader '{reader_kind}' "
                                    f"conflicts with parent '{parent}' reader '{base.reader}'")
            reader_kind, type_maps = reader_kind or base.reader, {**base.type_maps, **type_maps}
            syntax = {role: tuple(dict.fromkeys((*base.syntax.get(role, ()), *syntax.get(role, ()))))
                      for role in {**base.syntax, **syntax}}
            handles, rules = [*handles, *base.handles], [*rules, *base.rules]  # the child's come first
        elif not reader_kind:
            raise LanguageError(f"{grouped[name][0].where}: convention '{name}' must declare @reader")
        resolved[name] = Convention(name, reader_kind, parent, syntax, type_maps, handles, rules)
    return resolved


def load_conventions(language, extra_files: list[Path | tuple[str, Path]] = ()) -> dict[str, Convention]:
    """Loads built-in conventions from `language` plus optional package-local `.btrd` convention files."""
    if not extra_files and language.conventions_cache is not None:
        return dict(language.conventions_cache)
    decls, local_ids = list(language.conventions_raw), set()
    meta = language.meta
    for spec in extra_files:
        label, path = spec if isinstance(spec, tuple) else (spec.name, spec)
        for item in read(path, label):
            if not isinstance(item, Declaration):
                raise LanguageError(f"{item.where}: convention files declare no features")
            if item.keyword not in ("convention", "syntax", "typeMap", "handle", "rule"):
                raise LanguageError(f"{item.where}: unexpected `{item.keyword}` in convention file")
            meta.check(item.annotations, item.keyword)
            local_ids.add(id(item))
            decls.append(item)
    return resolve_conventions(load_surface(language), decls, frozenset(local_ids))
