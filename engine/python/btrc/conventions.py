"""Loader for declarative binding conventions (`spec/conventions/*.btrd`) and `@surface` templates.

Resolves `@extends` inheritance with cycle rejection (`E0003`), validates `@reader` selection,
merges syntax/typeMap/handle/rule tables from parent to child, and supports package-local custom
convention `.btrd` files. Knows no foreign keywords, C types, or btrc syntax.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from pathlib import Path

from .bind_report import C_ABI_RE, STATUS, BindingError, MissingHeader, finalize_report  # noqa: F401
from .reader import Annotation, Bare, Declaration, LanguageError, read


@dataclass
class HandleSpec:
    name: str
    ownership: str
    raw_type: str
    c_type: str
    retain: str = ""
    release: str = ""
    closes: bool = False
    nullable: bool = False
    out_retain: bool = False
    explicit_c_type: bool = False
    abi_type: str = ""
    memory: str = ""
    sig: tuple[str, str, str] = ("", "", "")
    is_synthetic: bool = False
    send: bool = False
    is_ptr: bool = True


@dataclass
class BoundParam:
    name: str
    role: str
    btrc_type: str
    raw_type: str
    c_type: str
    raw_c: str
    tier: str
    nullable: bool = False
    ownership: str = ""
    handle: str = ""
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
    ret_tier: str
    status: dict[str, str]
    params: list[BoundParam] = field(default_factory=list)
    thread: str = ""
    blocking: str = ""
    availability: str = ""
    header: str = ""
    safe_name: str = ""
    emitted_result: str = ""
    realtime: bool = False
    length: str = ""  # how long the memory of the result is: a name from the manifest, then the text that gives it
    method: dict[str, str] = field(default_factory=dict)  # where an object has it, as `@externMethodFn` says it
    table: str = ""  # the class that has this function as a method and calls it through a pointer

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
    load: list[str] = field(default_factory=list)  # the files that the library of the functions can have
    tables: list[tuple[dict, list[BoundFunc]]] = field(default_factory=list)  # each with its methods
    link_flags: list[str] = field(default_factory=list)
    used_views: set[str] = field(default_factory=set)
    report: dict = field(default_factory=dict)
    report_json: str = ""


@dataclass
class RawTypeRef:
    """Unified foreign type reference emitted by all 4 declaration readers."""

    raw: str
    base: str
    pointers: int = 0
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


@dataclass
class RawParam:
    """One foreign function or method parameter."""

    name: str
    type: RawTypeRef
    optional: bool = False


@dataclass
class RawFunc:
    """One foreign function, Objective-C method, JVM method, or Web IDL operation."""

    name: str
    result: RawTypeRef
    params: list[RawParam] = field(default_factory=list)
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


@dataclass
class RawType:
    """One foreign typedef/alias, struct/dictionary, enum, or interface declaration."""

    name: str
    kind: str
    target: RawTypeRef | None = None
    fields: list[RawParam] = field(default_factory=list)
    variants: list[tuple[str, int]] = field(default_factory=list)
    underlying: str = ""
    closeable: bool = False
    eval_failed: bool = False
    header: str = ""
    c_tag: str = ""


@dataclass
class RawUnit:
    """All declarations parsed from a set of foreign SDK headers, classfiles, or IDL files."""

    functions: dict[str, RawFunc] = field(default_factory=dict)
    types: dict[str, RawType] = field(default_factory=dict)
    tags: dict[str, RawType] = field(default_factory=dict)
    consts: dict[str, RawConst] = field(default_factory=dict)
    objc_headers: set[tuple[str, bool]] = field(default_factory=set)  # the ones that the C file doesn't include
    c_included_paths: set[Path] = field(default_factory=set)
    protocols: set[str] = field(default_factory=set)
    extends: dict[str, list[str]] = field(default_factory=dict)  # a class's protocols, and its superclass at the end
    sized: dict[str, RawConst] = field(default_factory=dict)  # macros whose value only the C compiler knows
    macros: frozenset[str] = frozenset()
    objc_types: set[str] = field(default_factory=set)  # the types and tags that only Objective-C headers declare
    classes: set[str] = field(default_factory=set)  # and the names of its classes and protocols
    declared: list[str] = field(default_factory=list)  # the declarations that a package's own file has
    # The tokens of the declaration of each name, `struct x` for a tag, for those who ask with an empty dict.
    statements: dict[str, list[str]] | None = None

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
            if not kind and f"+{key}" in self.functions:
                raise BindingError("E0144", f"the class and its objects both have a method '{name}': "
                                            f"bind '+{name}' or '-{name}'")
            own = replace(fn.result, raw=f"{owner} *", base=owner) if fn.returns_own else fn.result
            return replace(fn, owner=owner, result=own)
        return None


def _macros(row: Annotation) -> list[str]:
    if wrong := [value for value in row.values if type(value) is not str or not MACRO_RE.match(value)]:
        raise BindingError("E0144", f"{row.where}: @predefined takes macros as `-D` does, not '{wrong[0]}'")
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
    char_unsigned: bool = False  # whether a plain `char` has no sign
    _sets: dict[str, frozenset[str]] = field(default_factory=dict, repr=False, compare=False)

    def __post_init__(self) -> None:
        self._sets = {k: frozenset(v) for k, v in self.syntax.items()}

    def compiled_for(self, targets: dict, system: str, flags: list[str], foreign="", processor="") -> Convention:
        """The convention with the macros that a compiler for `system` has before the first line, and a command that
        gives them to the compiler of this computer. It's `foreign` if the program is for another system. Without a
        `processor` it's for the first one that the target names."""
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

    def with_char(self, unsigned: bool) -> Convention:
        """The convention where a plain `char` has no sign, or has one."""
        maps = {k: {**each, "to": each.get("unsigned", each["to"])} for k, each in self.type_maps.items()}
        return replace(self, type_maps=maps, char_unsigned=True) if unsigned else self

    def element_type(self, base: str) -> str:
        """The type that a buffer of this C type has in btrc, or none if a scalar can't have that type."""
        entry = self.type_maps.get(base, {})
        return "" if entry.get("valueRecord") else entry.get("element") or entry.get("to", "")

    def syntax_set(self, role: str) -> frozenset[str]:
        return self._sets.get(role, frozenset())

    def syntax_union(self, *roles: str) -> frozenset[str]:
        return frozenset().union(*(self._sets.get(r, ()) for r in roles))

    def first_token(self, role: str) -> str:
        return self.syntax[role][0] if self.syntax.get(role) else ""

    def rules_of(self, kind: str) -> list[dict[str, str]]:
        return [r for r in self.rules if r.get("kind") == kind]


@dataclass
class Surface:
    """Loaded `@surface` safe-source generation templates from `spec/language/bindings.btrd`."""

    templates: dict[str, tuple[str, dict[str, str]]] = field(default_factory=dict)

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
    return Surface(out)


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


ANON_TAG = "__anon_"  # starts the tag that the readers give a record or enum that has none
BTRC_TYPE_RE = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]*(?:<[A-Za-z_][A-Za-z0-9_]*>)?\Z")
DEC_INT_RE = re.compile(r"\A-?(?:0|[1-9][0-9]*)\Z")
LINK_LIB_RE = re.compile(r"\A-l[A-Za-z0-9_][A-Za-z0-9_.+-]*\Z")
FW_NAME_RE = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]*\Z")
MACRO_RE = re.compile(r"\A([A-Za-z_]\w*)(?:\([\w, .]*\))?(?:=.*)?\Z")
SDK_PAT_RE = re.compile(r"\A(?:[^{}]|\{(?:name|head|rest)\})+\Z")
OWN_KINDS = frozenset({"rc", "unique", "borrowed"})
MEMORY_KINDS = frozenset({"", "readOnly", "readWrite"})


def _valid_link_flags(raw: str) -> bool:
    toks, i = [x.strip() for x in raw.split(",") if x.strip()], 0
    while i < len(toks):
        if toks[i] == "-framework" and i + 1 < len(toks) and FW_NAME_RE.match(toks[i + 1]):
            i += 2
        elif LINK_LIB_RE.match(toks[i]):
            i += 1
        else:
            return False
    return True


def _extract_raw(head: Declaration, items: list[Declaration],
                 local_ids: frozenset[int] = frozenset()) -> tuple[str, str, dict, dict, list, list]:
    """Extracts one convention's own (unmerged) reader, parent, syntax, type_maps, handles, rules."""
    if len(reader_anns := head.all("reader")) > 1:
        raise LanguageError(f"{reader_anns[1].where}: convention '{head.name}' already has @reader")
    reader_kind = next(iter(reader_anns[0].words()), "") if reader_anns else ""
    parent = ""
    if ext_anns := head.all("extends"):
        if len(ext_anns) > 1 or len(ext_anns[0].values) != 1 or not isinstance(ext_anns[0].values[0], Bare):
            raise LanguageError(f"{ext_anns[0].where}: @extends on convention '{head.name}' names one parent")
        parent = str(ext_anns[0].values[0])
    syntax, type_maps, handles, rules = {}, {}, [], []
    is_id = lambda s: s.isascii() and s.isidentifier()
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
            if kw == "typeMap":
                if "foreign" not in entry or "to" not in entry or not all(
                        BTRC_TYPE_RE.match(entry[k]) for k in ("to", "unsigned", "element") if k in entry):
                    raise LanguageError(f"{item.where}: typeMap '{item.name}' requires `foreign` and valid `to`")
                type_maps[entry["foreign"]] = entry
            elif kw == "handle":
                if "pattern" not in entry or entry.get("ownership") not in OWN_KINDS:
                    raise LanguageError(f"{item.where}: handle '{item.name}' requires `pattern` and valid `ownership`")
                try:
                    re.compile(entry["pattern"])
                except re.error as err:
                    raise LanguageError(f"{item.where}: handle '{item.name}' has invalid regex: {err}") from None
                if ("name" in entry and not is_id(entry["name"])) or (
                        "rawType" in entry and not BTRC_TYPE_RE.match(entry["rawType"])):
                    raise LanguageError(f"{item.where}: handle '{item.name}' has invalid `name` or `rawType`")
                if (any(entry.get(k) and not is_id(entry[k]) for k in ("retain", "release"))
                        or any(entry.get(k) and not C_ABI_RE.match(entry[k]) for k in ("cType", "abiType"))
                        or entry.get("memory", "") not in MEMORY_KINDS):
                    raise LanguageError(f"{item.where}: handle '{item.name}' has unsafe helper, memory, or C ABI attr")
                handles.append(entry)
            else:
                rk = entry.get("kind", "")
                if not rk:
                    raise LanguageError(f"{item.where}: rule '{item.name}' requires `kind`")
                if rk in ("runtime_prelude", "sdk_path") and id(item) in local_ids:
                    raise LanguageError(f"{item.where}: local convention cannot declare `{rk}`")
                if rk == "runtime_prelude" and any(
                        not is_id(s.strip()) for s in entry.get("symbols", "").split(",") if s.strip()):
                    raise LanguageError(f"{item.where}: invalid symbol in `runtime_prelude`")
                if rk == "sdk_path" and (entry.get("root") not in ("sdk", "abs", "inside")
                                         or not SDK_PAT_RE.match(entry.get("pattern", ""))):
                    raise LanguageError(f"{item.where}: rule '{item.name}' has invalid `sdk_path`")
                names = [entry.get(k, "") for k in ("alias", "tag")]
                if rk == "handle_macro" and not (all(map(is_id, entry.get("macros", "").split(","))) and all(
                        "{name}" in n and is_id(n.replace("{name}", "x")) for n in names)):
                    raise LanguageError(f"{item.where}: rule '{item.name}' has invalid `macros`, `alias` or `tag`")
                if rk == "spelling" and not (is_id(entry.get("word", "")) and all(
                        map(is_id, entry.get("words", "").split(",")))):
                    raise LanguageError(f"{item.where}: rule '{item.name}' has invalid `words` or `word`")
                if rk == "link_flags" and not _valid_link_flags(entry.get("flags", "")):
                    raise LanguageError(f"{item.where}: rule '{item.name}' has unsafe `link_flags`")
                if rk == "status" and ((entry.get("check") or "errno") not in STATUS - {"none"} or any(
                        k in entry and not DEC_INT_RE.match(entry[k]) for k in ("ok", "fail"))):
                    raise LanguageError(f"{item.where}: rule '{item.name}' has invalid status `check`/`ok`/`fail`")
                if rk == "enum_scalar" and (not entry.get("foreign") or not BTRC_TYPE_RE.match(entry.get("to", ""))):
                    raise LanguageError(f"{item.where}: rule '{item.name}' has invalid `enum_scalar`")
                rules.append(entry)
    return reader_kind, parent, {k: tuple(v) for k, v in syntax.items()}, type_maps, handles, rules


def resolve_conventions(declarations: list[Declaration],
                        local_ids: frozenset[int] = frozenset()) -> dict[str, Convention]:
    """Resolves all conventions and their `@extends` inheritance chains with cycle rejection."""
    grouped = _group_declarations(declarations, local_ids)
    raw = {name: _extract_raw(head, items, local_ids) for name, (head, items) in grouped.items()}
    resolved: dict[str, Convention] = {}

    def build_one(name: str, trail: list[str]) -> Convention:
        if name in resolved:
            return resolved[name]
        if name in trail:
            cycle = " => ".join([*trail[trail.index(name):], name])
            raise LanguageError(f"{grouped[name][0].where}: convention inheritance cycle: {cycle}")
        if name not in raw:
            raise LanguageError(f"unknown convention '{name}'")
        reader_kind, parent, syntax, type_maps, handles, rules = raw[name]
        if parent:
            if parent not in raw:
                raise LanguageError(f"{grouped[name][0].where}: convention '{name}' extends unknown '{parent}'")
            base = build_one(parent, [*trail, name])
            merged_reader = reader_kind or base.reader
            if reader_kind and base.reader and reader_kind != base.reader:
                raise LanguageError(f"{grouped[name][0].where}: convention '{name}' reader '{reader_kind}' "
                                    f"conflicts with parent '{parent}' reader '{base.reader}'")
            merged_syntax = {k: list(v) for k, v in base.syntax.items()}
            for role, toks in syntax.items():
                dest = merged_syntax.setdefault(role, [])
                for t in toks:
                    if t not in dest:
                        dest.append(t)
            merged_maps = {**base.type_maps, **type_maps}
            # Child handles and rules take precedence over parent handles/rules.
            merged_handles = [*handles, *base.handles]
            merged_rules = [*rules, *base.rules]
            conv = Convention(name, merged_reader, parent, {k: tuple(v) for k, v in merged_syntax.items()},
                              merged_maps, merged_handles, merged_rules)
        else:
            if not reader_kind:
                raise LanguageError(f"{grouped[name][0].where}: convention '{name}' must declare @reader")
            conv = Convention(name, reader_kind, "", syntax, type_maps, handles, rules)
        resolved[name] = conv
        return conv

    for name in sorted(raw):
        build_one(name, [])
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
    return resolve_conventions(decls, frozenset(local_ids))
