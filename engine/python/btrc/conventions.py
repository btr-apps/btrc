"""Loader for declarative binding conventions (`spec/conventions/*.btrd`) and `@surface` templates.

Resolves `@extends` inheritance with cycle rejection (`E0003`), validates `@reader` selection,
merges syntax/typeMap/handle/rule tables from parent to child, and supports package-local custom
convention `.btrd` files. Knows no foreign keywords, C types, or btrc syntax.
"""

import re
from dataclasses import dataclass, field, replace
from functools import cached_property
from pathlib import Path

from .features import check_declaration
from .meta import extended, optional_only
from .reader import Annotation, Declaration, LanguageError, read


class BindingError(RuntimeError):
    """What keeps a binding from being made. `at` is the part of the binding in btrc.toml that is wrong, if it's known."""

    code, at = "E0144", ()


class MissingHeader(BindingError):
    """An `#include` names a header that isn't there."""


C_ABI_RE = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]*(?:(?: +| *\*+ *)[A-Za-z_][A-Za-z0-9_]*)*(?: *\*)*\Z")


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
    command: tuple[str, ...] = ("cc", "-std=c11", "-w")  # the C compiler, and what it always gets
    store: str = ""  # the one that has the tools that read declarations
    system: dict[str, str] = field(default_factory=dict)  # the target's row of `system`, with its oldest version

    def compiled_for(self, targets: dict, system: str, flags: list[str], processor="") -> Convention:
        """The convention with the macros that a compiler for `system` has before the first line, and a command that
        gives them to the compiler of this computer, whose own target is one of `targets` too. Without a `processor`
        it's for the first one that the target names."""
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
                       command=("cc", "-std=c11", "-w", "-nostdinc", sign, *(
                           f"-U{name}" for name in other), *(f"-D{each}" for each in given)))

    def syntax_union(self, *roles: str) -> frozenset[str]:
        return frozenset().union(*(self.syntax.get(role, ()) for role in roles))

    def on_system(self, target: str, given: list[str]) -> Convention:
        """The convention with the oldest version of the system that a program runs on, which the target's flags or
        macros say."""
        found = [{**row, "least": each.removeprefix(row["least"])} for row in self.rules_of("system")
                 for each in given if target in row["systems"].split(",") and each.startswith(row["least"])]
        return replace(self, system=found[0]) if found else self

    def rules_of(self, kind: str) -> list[dict[str, str]]:
        return [r for r in self.rules if r.get("kind") == kind]


class Surface:
    """What the binder takes from the language: the `@surface` templates of `spec/language/bindings.btrd`, the types of
    its numbers, and its names."""

    def __init__(self, templates: dict[str, tuple[str, dict[str, str]]], language) -> None:
        self.templates, self.language, types = templates, language, language.types.items()
        self.ranges = {name: (t.lowest, t.highest) for name, t in types
                       if t.lowest is not None and t.highest is not None and t.mantissa is None}
        self.floats = frozenset(name for name, t in types if t.mantissa is not None)
        self.scalars = frozenset(name for name, t in types if name in self.ranges or (t.mantissa or 0) >= 24)
        self.layouts = {name: t.layout[:2] for name, t in types if t.layout is not None}

    @cached_property
    def names(self) -> frozenset[str]:
        """What nothing in a binding can be called. The language's files are all read when something first asks."""
        own = self.language
        return frozenset(own.keywords | {*own.types, *own.aliases, *own.prelude, *own.generic})

    @cached_property
    def said(self) -> dict:
        """All of it as tools/binder gets it. The limits of the types are texts: some have more than 64 bits."""
        texts = lambda pairs: {name: [*map(str, both)] for name, both in pairs.items()}
        return {"surfaces": self.templates, "ranges": texts(self.ranges), "layouts": texts(self.layouts),
                "highest": {name: str(high) for name, (_, high) in self.ranges.items()},
                "floats": sorted(self.floats), "scalars": sorted(self.scalars), "names": sorted(self.names)}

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
    return Surface({name: (said.text(), {key: str(value) for key, value in said.named.items()})
                    for name, each in language.surfaces.items() for said in each.all("surface")}, language)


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
            for text in (text for each in item.all("syntax") for text in each.texts()):
                if item.name in ("objc_id", "objc_sel") and not C_ABI_RE.match(text):
                    raise LanguageError(f"{item.where}: invalid C ABI token '{text}' for syntax '{item.name}'")
                syntax.setdefault(item.name, {})[text] = None
        else:
            entry = {**{k: str(v) for k, v in item.only("map").named.items()}, "_id": item.name, "_where": item.where}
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
    language.meta.checked = False  # the language's own files were checked before, and these weren't
    for spec in extra_files:
        label, path = spec if isinstance(spec, tuple) else (spec.name, spec)
        for item in read(path, label):
            if not isinstance(item, Declaration):
                raise LanguageError(f"{item.where}: convention files declare no features")
            if item.keyword not in ("convention", "syntax", "typeMap", "handle", "rule"):
                raise LanguageError(f"{item.where}: unexpected `{item.keyword}` in convention file")
            language.meta.check(item.annotations, item.keyword)
            check_declaration(item)
            local_ids.add(id(item))
            decls.append(item)
    return resolve_conventions(load_surface(language), decls, frozenset(local_ids))
