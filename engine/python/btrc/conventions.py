"""Loader for declarative binding conventions (`spec/conventions/*.btrd`) and `@surface` templates.

Resolves `@extends` inheritance with cycle rejection (`E0003`), validates `@reader` selection,
merges syntax/typeMap/handle/rule tables from parent to child, and supports package-local custom
convention `.btrd` files. Knows no foreign keywords, C types, or btrc syntax.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from .reader import Bare, Declaration, LanguageError, read


class BindingError(RuntimeError):
    """Error raised when a binding symbol cannot be classified (`E0144`) or lock drifts (`E0145`)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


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
    jni_sig: str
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
    link_flags: list[str] = field(default_factory=list)
    report: dict = field(default_factory=dict)
    report_json: str = ""
    digest: str = ""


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


@dataclass
class RawUnit:
    """All declarations parsed from a set of foreign SDK headers, classfiles, or IDL files."""

    functions: dict[str, RawFunc] = field(default_factory=dict)
    types: dict[str, RawType] = field(default_factory=dict)
    tags: dict[str, RawType] = field(default_factory=dict)
    consts: dict[str, RawConst] = field(default_factory=dict)
    files_read: list[Path] = field(default_factory=list)
    objc_headers: set[tuple[str, bool]] = field(default_factory=set)
    objc_paths: set[Path] = field(default_factory=set)
    c_included_paths: set[Path] = field(default_factory=set)
    protocols: dict[str, dict[str, RawFunc]] = field(default_factory=dict)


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
    _sets: dict[str, frozenset[str]] = field(default_factory=dict, repr=False, compare=False)

    def __post_init__(self) -> None:
        self._sets = {k: frozenset(v) for k, v in self.syntax.items()}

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


C_ABI_RE = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]*(?:(?: +| *\*+ *)[A-Za-z_][A-Za-z0-9_]*)*(?: *\*)*\Z")
BTRC_TYPE_RE = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]*(?:<[A-Za-z_][A-Za-z0-9_]*>)?\Z")
DEC_INT_RE = re.compile(r"\A-?(?:0|[1-9][0-9]*)\Z")
LINK_LIB_RE = re.compile(r"\A-l[A-Za-z0-9_][A-Za-z0-9_+-]*\Z")
FW_NAME_RE = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]*\Z")
SDK_PAT_RE = re.compile(r"\A(?:[^{}]|\{(?:name|head|rest)\})+\Z")
OWN_KINDS = frozenset({"rc", "unique", "borrowed"})
STATUS_CHECKS = frozenset({"errno", "nonZero", "negative", "winBool", "nullErrno", "jniException",
                           "wsa", "nullWin", "invalidWin"})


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
                if "foreign" not in entry or "to" not in entry or not BTRC_TYPE_RE.match(entry["to"]):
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
                        or any(entry.get(k) and not C_ABI_RE.match(entry[k]) for k in ("cType", "abiType"))):
                    raise LanguageError(f"{item.where}: handle '{item.name}' has unsafe helper or C ABI attribute")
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
                if rk == "sdk_path" and (entry.get("root") not in ("sdk", "abs")
                                         or not SDK_PAT_RE.match(entry.get("pattern", ""))):
                    raise LanguageError(f"{item.where}: rule '{item.name}' has invalid `sdk_path`")
                if rk == "link_flags" and not _valid_link_flags(entry.get("flags", "")):
                    raise LanguageError(f"{item.where}: rule '{item.name}' has unsafe `link_flags`")
                if rk == "status" and ((entry.get("check") and entry["check"] not in STATUS_CHECKS) or any(
                        k in entry and not DEC_INT_RE.match(entry[k]) for k in ("ok", "fail"))):
                    raise LanguageError(f"{item.where}: rule '{item.name}' has invalid status `check`/`ok`/`fail`")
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


def collect_link_flags(conv: Convention, headers: list[tuple[str, bool]]) -> list[str]:
    """Derives deduplicated linker flags from declarative `link_flags` convention rules."""
    out, seen_pairs = [], set()
    for h_name, _ in headers:
        for r in conv.rules_of("link_flags"):
            if h_name.startswith(r.get("prefix", "")):
                toks, i = [x.strip() for x in r.get("flags", "").split(",") if x.strip()], 0
                while i < len(toks):
                    two = i + 1 < len(toks) and not toks[i + 1].startswith("-")
                    pair = (toks[i], toks[i + 1]) if two else (toks[i],)
                    if pair not in seen_pairs:
                        seen_pairs.add(pair)
                        out.extend(pair)
                    i += len(pair)
    return out


def finalize_report(mod, conv: Convention, overrides: dict[str, dict], extra: dict | None = None) -> None:
    """Attaches declarative link flags, canonical path-free JSON report, and SHA-256 digest."""
    mod.link_flags = collect_link_flags(conv, mod.headers)
    mod.report = {
        "convention": mod.convention, "module": mod.module, "reader": mod.reader,
        "headers": [h for h, _ in mod.headers],
        "handles": [{"name": h.name, "ownership": h.ownership, "raw_type": h.raw_type,
                     "retain": h.retain, "release": h.release, "closes": h.closes}
                    for h in sorted(mod.handles.values(), key=lambda x: x.name)],
        "functions": [{
            "name": f.sym_key, "kind": f.kind, "result": f.emitted_result or f.ret_type, "result_role": f.ret_role,
            "result_raw": f.c_result, "result_ownership": f.ret_ownership, "result_tier": f.ret_tier,
            "status": f.status.get("check", ""), "thread": f.thread, "blocking": f.blocking,
            "availability": f.availability,
            "params": [{"name": p.name, "role": p.role, "type": p.btrc_type, "raw": p.raw_c,
                        "nullable": p.nullable, "ownership": p.ownership, "tier": p.tier} for p in f.params],
        } for f in mod.functions],
        "constants": [{"name": c.name, "kind": c.kind, "type": c.btrc_type} for c in mod.consts],
        "enums": [{"name": n, "underlying": u, "variants": [[vn, vv] for vn, vv in vs]} for n, u, vs in mod.enums],
        "overrides": {k: overrides[k] for k in sorted(overrides)},
        "link_flags": list(mod.link_flags),
        **(extra or {}),
    }
    mod.report_json = json.dumps(mod.report, sort_keys=True, indent=2) + "\n"
    mod.digest = hashlib.sha256(mod.report_json.encode("utf-8")).hexdigest()


ENTRY_KEYS = frozenset({"module", "conventions", "conventions-file", "os", "sdk-header", "header",
                        "jar", "idl", "include-dirs", "symbols", "overrides",
                        "records", "callbacks", "delegates", "com-sinks", "com-calls"})
