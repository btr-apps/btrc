"""What spec/schema.btrd declares: every annotation and every kind of parameter that a language's
files can use. The loader checks each annotation it reads against this, so a language can use only
what the compiler reads.
"""

import os
import re
from pathlib import Path

from .reader import COMMENTS, LENGTH, Annotation, Bare, Declaration, Feature, LanguageError, read

META = Path(__file__).resolve().parents[3] / "spec" / "schema.btrd"
ANY = "any"
TARGET_DECL = re.compile(rb"(?:^|[;})\s])target\s+([A-Za-z_]\w*)\s*;")
DEFAULT_ANN = re.compile(rb'@default\b(?:\s*\(\s*system\s*=\s*"([^"]*)"\s*\))?')
PLAIN = re.compile(rb'"[^"\\;{}]*"')  # a string that can't be read as code
EXTENDS_ANN = re.compile(rb"@extends\s*\(\s*([A-Za-z_]\w*)\s*\)")
FLAG_STAGES = ("compile", "link", "source", "system", "framework", "beside", "archive", "name")
SINGLE_TARGET_ANN = frozenset({"separator", "probe", "file", "header", "escape", "format"})


class Meta:
    """What schema.btrd declares: where each annotation may be written, the values it takes, and the
    built-in kinds of parameter."""

    def __init__(self, parsed: list | None = None) -> None:
        declared = [each for each in (read(META, META.name) if parsed is None else parsed)
                    if isinstance(each, Declaration)]
        self.kinds = {declaration.name for declaration in declared if declaration.keyword == "node"}
        # annotation -> (where it may be written, least, most, the names of its named values, its words)
        self.rules: dict[str, tuple] = {}
        for declaration in declared:
            if declaration.keyword == "annotation":
                on, takes, names, words = (declaration.all(name) for name in ("on", "takes", "named", "words"))
                least, most = (takes[0].values * 2)[:2] if takes else (0, 0)  # one number is both
                self.rules[declaration.name] = (on[0].values, least, most, names[0].values if names else [],
                                                words[0].values if words else None)
        for declaration in declared:
            self.check(declaration.annotations, declaration.keyword)

    def check(self, annotations: list[Annotation], on: str) -> None:
        """Reports an annotation that isn't declared, is written where it may not be, or has the
        wrong values. `on` is what the annotations are written on."""
        for annotation in annotations:
            name, where, count = annotation.name, annotation.where, len(annotation.values)
            if name not in self.rules:
                raise LanguageError(f"{where}: there's no annotation @{name}")
            allowed, least, most, names, words = self.rules[name]
            if on not in allowed:
                raise LanguageError(f"{where}: @{name} goes on {' or '.join(f'`{each}`' for each in allowed)}, not on "
                                    f"`{on}`")
            if count < least or (most != ANY and count > most):
                raise LanguageError(f"{where}: @{name} takes {least if least == most else f'{least} to {most}'} "
                                    f"values, and this has {count}")
            for key in annotation.named:
                if ANY not in names and key not in names:
                    raise LanguageError(f"{where}: @{name} has no value named `{key}`")
            for word in sorted(annotation.words() - set(words)) if words is not None else []:
                raise LanguageError(f"{where}: @{name} has no word `{word}`")


def declare_alias(language, declaration: Declaration) -> bool:
    """Handles `@alias("Target")` on a `type` declaration; returns True if it was an alias."""
    alias = declaration.all("alias")
    if not alias:
        return False
    texts = alias[0].texts()
    if len(declaration.annotations) > 1 or declaration.generics or len(texts) != 1 or not texts[0]:
        raise LanguageError(f"{declaration.where}: @alias on a type takes one type string and no other annotations")
    target = texts[0].replace(" ", "")
    language.aliases[declaration.name] = target
    language.alias_names.setdefault(target, declaration.name)
    language.alias_where[declaration.name] = declaration.where
    return True


def validate_aliases(language, split) -> None:
    """Verifies every `@alias` target names a valid declared type or constrained generic instance."""
    for name, target in language.aliases.items():
        where = language.alias_where[name]
        head, args = split(target)
        ok = (target not in language.aliases and not any(a in language.aliases for a in args)
              and language.typed(target, {}))
        if ok and args and (gen := language.generic.get(head)) is not None:
            cats = list(gen.generics.values())
            ok = all(cat is None or (arg in language.types and cat in language.types[arg].categories)
                     for arg, cat in zip(args, cats))
        if not ok:
            raise LanguageError(f"{where}: @alias target '{target}' isn't a valid declared type")
    if language.surfaces or language.conventions_raw:
        from . import conventions
        if language.surfaces:
            language.surface_cache = conventions.load_surface(language)
        if language.conventions_raw:
            language.conventions_cache = conventions.resolve_conventions(language.conventions_raw)
    resolve_targets(language)


def resolve_targets(language) -> None:
    """Resolves `@extends(parent)` inheritance across `language.targets`, merging annotations and templates."""
    parents: dict[str, tuple[str, str]] = {}
    for name, tfile in language.targets.items():
        if tfile.target is None:
            continue
        exts = tfile.target.all("extends")
        if len(exts) > 1:
            raise LanguageError(f"{exts[1].where}: target '{name}' already has @extends")
        if exts:
            vals = exts[0].values
            if len(vals) != 1 or not isinstance(vals[0], Bare):
                raise LanguageError(f"{exts[0].where}: @extends on target '{name}' names one parent target")
            pname = str(vals[0])
            if pname not in language.targets or language.targets[pname].target is None:
                raise LanguageError(f"{exts[0].where}: target '{name}' extends unknown target '{pname}'")
            parents[name] = (pname, exts[0].where)
    done, visiting = set(), set()

    def resolve_one(name: str) -> None:
        if name in done or name not in parents:
            done.add(name)
            return
        pname, where = parents[name]
        if name in visiting:
            raise LanguageError(f"{where}: target '{name}' has a cyclic @extends chain")
        visiting.add(name)
        resolve_one(pname)
        visiting.remove(name)
        pfile, cfile = language.targets[pname], language.targets[name]
        pdecl, cdecl = pfile.target, cfile.target
        c_single = {a.name for a in cdecl.annotations if a.name in SINGLE_TARGET_ANN}
        inherited = [a for a in pdecl.annotations if a.name not in ("default", "extends", "partial")
                     and a.name not in c_single]
        cfile.target = Declaration(cdecl.keyword, cdecl.name, inherited + list(cdecl.annotations),
                                   cdecl.generics, cdecl.variadic, cdecl.where)
        for group, pmap in pfile.templates.items():
            cmap = cfile.templates[group]
            if group == "helper":
                merged, done_c, c_keys = {}, set(), list(cmap)
                for pk, pv in pmap.items():
                    if pk in cmap:
                        for ck in c_keys[:c_keys.index(pk)]:
                            if ck not in done_c and ck not in pmap:
                                merged[ck] = list(cmap[ck])
                                done_c.add(ck)
                        merged[pk] = list(cmap[pk])
                        done_c.add(pk)
                    else:
                        merged[pk] = list(pv)
                for ck in c_keys:
                    if ck not in done_c:
                        merged[ck] = list(cmap[ck])
            else:
                merged = {k: list(v) for k, v in pmap.items()}
                for k, v in cmap.items():
                    merged[k] = list(v)
            cfile.templates[group] = merged
        done.add(name)

    for name in list(language.targets):
        resolve_one(name)


def type_components(declaration: Declaration) -> int:
    """Validates optional `@components(N)` on a generic `type` declaration."""
    comps = declaration.all("components")
    if not comps:
        return 0
    vals = comps[0].values
    if (len(comps) > 1 or len(declaration.generics) != 1 or declaration.variadic
            or len(vals) != 1 or type(vals[0]) is not int or vals[0] <= 0):
        raise LanguageError(f"{declaration.where}: @components on a type takes one positive whole number on a "
                            f"generic type")
    return vals[0]


def strip_braces(data: bytes) -> bytes:
    """Replaces brace-delimited `{ ... }` bodies with `{}` so reducible bodies never match top-level decls."""
    if b"{" not in data:
        return data
    out, depth = bytearray(), 0
    for b in data:
        if b == 123:
            if depth == 0:
                out.append(b)
            depth += 1
        elif b == 125 and depth > 0:
            depth -= 1
            if depth == 0:
                out.append(b)
        elif depth == 0:
            out.append(b)
    return bytes(out)


def system() -> str:
    """What the operating system of this computer calls itself."""
    return os.environ.get("OS", "") if os.name == "nt" else os.uname().sysname


def defaults(said: dict[str, str | None]) -> list[str]:
    """The targets that a build without `--target` can mean, by the system in each one's @default: "" without a system
    in it, and None without @default. Those that name this computer's system come before the ones that name none."""
    here = system() if system() in said.values() else ""
    return [name for name, each in said.items() if each == here]


def files_of(directory: Path) -> list[Path]:
    return [p for p in sorted(directory.rglob("*.btrd")) if str(p.relative_to(directory)) != META.name]


def select_btrd_files(directory: Path, requested: str = "") -> tuple[str, list[Path]] | None:
    """Finds the `.btrd` files needed for one target without parsing unselected targets. Returns
    `(target_name, paths)`, or None when errors/ambiguity require loading every file."""
    paths = files_of(directory)
    targets: dict[str, tuple[Path, Path, str | None, str]] = {}
    for p in paths:
        raw = p.read_bytes()
        if b"target" not in raw:
            continue
        clean = strip_braces(COMMENTS.sub(lambda m: (m[1] if PLAIN.fullmatch(m[1]) else b'""') if m[1] else b"", raw))
        found = list(TARGET_DECL.finditer(clean))
        if len(found) > 1:
            return None
        if len(found) == 1:
            name = found[0].group(1).decode("ascii")
            if name in targets:
                return None
            prev = max(clean.rfind(b";", 0, found[0].start()), clean.rfind(b"}", 0, found[0].start()))
            head = clean[prev + 1:found[0].start()]
            default = DEFAULT_ANN.search(head)
            em = EXTENDS_ANN.search(head)
            par = em.group(1).decode("ascii") if em else ""
            targets[name] = (p, p.relative_to(directory).parent / name,
                             default and (default[1] or b"").decode(), par)
    if not targets:
        return None
    if requested:
        if requested not in targets:
            return None
        chosen = requested
    elif len(targets) == 1:
        chosen = next(iter(targets))
    else:
        defs = defaults({name: default for name, (*_, default, _) in targets.items()})
        if len(defs) != 1:
            return None
        chosen = defs[0]
    keep, cur = {chosen}, chosen
    while parent := targets[cur][3]:
        if parent not in targets or parent in keep:
            return None
        keep.add(parent)
        cur = parent
    skip_files = {tp for n, (tp, *_) in targets.items() if n not in keep}
    skip_dirs = {td for n, (_, td, *_) in targets.items() if n not in keep}
    return chosen, [p for p in paths if p not in skip_files and p.relative_to(directory).parent not in skip_dirs]


def escape_byte(pattern: str, byte: int, where: str) -> str:
    """Writes one escaped byte by replacing `{octal}`, `{hex}` or `{decimal}` in `pattern`."""
    values = {"octal": f"{byte:03o}", "hex": f"{byte:02x}", "decimal": str(byte)}

    def replace(found: re.Match) -> str:
        if found.group(1) is None:
            return found.group()[0]
        if found.group(1) not in values:
            raise LanguageError(f"{where}: @escape knows `octal`, `hex` and `decimal`, not `{found.group(1)}`")
        return values[found.group(1)]

    return re.sub(r"\{\{|\}\}|\{(\w+)\}", replace, pattern)


def byte_escapes(declaration: Declaration, name: str, templates: dict) -> tuple[str, ...] | None:
    """How a target writes each of the 256 byte values in a `String` parameter. One that writes none needs no `@escape`."""
    escapes = declaration.all("escape")
    if len(escapes) > 1:
        raise LanguageError(f"{escapes[1].where}: {name} already has @escape")
    if not escapes:
        if any(parameter.takes == "String" and f"{{{parameter.name}" in text
               for feature, written in templates.values() for parameter in feature.parameters
               for each in written for emit in each.all("emit") for text in (emit.text(), *emit.named.values())):
            raise LanguageError(f"{declaration.where}: {name} needs @escape for `String` parameters")
        return None
    texts = escapes[0].texts()
    if len(texts) != 2:
        raise LanguageError(f"{escapes[0].where}: @escape takes two strings")
    try:
        plain = re.compile(texts[0], re.ASCII)
    except re.error as error:
        raise LanguageError(f"{escapes[0].where}: @escape regex: {error}") from None
    return tuple(chr(byte) if byte < 128 and plain.fullmatch(chr(byte))
                 else escape_byte(texts[1], byte, escapes[0].where) for byte in range(256))


class LazyMap(dict):
    """Compiles a feature's or generic type's Emit list on first lookup when a target loads lazily."""

    def __init__(self, pending: dict[str, tuple], build):
        super().__init__()
        self._pending, self._build = pending, build

    def __contains__(self, key: object) -> bool:
        return super().__contains__(key) or key in self._pending

    def __missing__(self, key: str):
        if key in self._pending:
            val = self._build(*self._pending.pop(key))
            self[key] = val
            return val
        raise KeyError(key)

    def get(self, key: str, default=None):
        return self[key] if key in self else default


def optional_only(declaration: Declaration, name: str) -> Annotation | None:
    found = declaration.all(name)
    if len(found) > 1:
        raise LanguageError(f"{found[1].where}: '{declaration.name}' already has @{name}")
    return found[0] if found else None


def includes(written: Declaration) -> list[str]:
    return [text for each in written.all("include") for text in each.texts()]


def parse_flags(declaration: Declaration) -> tuple[dict[tuple[str, str], list[str]], frozenset[str]]:
    """A target's `@flags` by stage and profile, with "*" for every profile, and the profiles that name source lines."""
    flags, lines = {}, set()
    for each in declaration.all("flags"):
        stage, profile = str(each.named.get("stage", "compile")), str(each.named.get("profile", "*"))
        words, texts = each.words(), each.texts()
        if stage not in FLAG_STAGES:
            raise LanguageError(f"{each.where}: @flags `stage` must be one of {', '.join(FLAG_STAGES)}, not `{stage}`")
        if stage != "compile" and "lines" in words:
            raise LanguageError(f"{each.where}: @flags `lines` is only valid for `stage = compile`")
        if not texts and "replace" not in words and "lines" not in words:
            raise LanguageError(f"{each.where}: @flags needs at least one flag or `replace`")
        if not profile:
            raise LanguageError(f"{each.where}: @flags `profile` must be a non-empty name")
        if "replace" in words:
            flags[stage, profile] = []
            if stage == "compile":
                lines.discard(profile)
        flags.setdefault((stage, profile), []).extend(texts)
        if "lines" in words:
            lines.add(profile)
    return flags, frozenset(lines)


def validate_line_template(layout: Annotation, name: str) -> str:
    """Validates an optional `@file(..., line = "...")` directive template with `{line}` and `{file}`."""
    raw = layout.named.get("line", "")
    if not raw:
        return ""
    if not isinstance(raw, str):
        raise LanguageError(f"{layout.where}: {name} @file `line` must be a string")
    found = set(re.findall(r"\{(\w+)\}", raw))
    bad = sorted(found - {"line", "file"})
    if bad or not {"line", "file"} <= found:
        raise LanguageError(f"{layout.where}: {name} @file `line` must use only `{{line}}` and `{{file}}`")
    return raw


def declare_extra(language, declaration: Declaration) -> bool:
    """Handles extra language-folder declarations (`surface` and binding `convention` items)."""
    kw, name, where = declaration.keyword, declaration.name, declaration.where
    if kw == "surface":
        if name in language.surfaces:
            raise LanguageError(f"{where}: surface '{name}' is already declared")
        language.surfaces[name] = declaration
        return True
    if kw in ("convention", "syntax", "typeMap", "handle", "rule"):
        language.conventions_raw.append(declaration)
        return True
    return False


def parse_derives(anns: list, where: str) -> tuple[tuple[tuple[str, ...], str, int, str], ...]:
    """Parses `@derives(cat..., [minFields = N], [grant = G], [member = M])` into `(req_cats, grant_cat, min_fields,
    member)`."""
    out: list[tuple[tuple[str, ...], str, int, str]] = []
    for a in anns:
        mf = a.number("minFields") or 0
        grant = a.named.get("grant")
        if len(a.words()) != len(a.values) or mf < 0 or (grant is not None and not isinstance(grant, Bare)):
            raise LanguageError(f"{where}: @derives takes category names, non-negative `minFields`, and `grant`")
        for needed in [a.values] if grant is not None else [(v,) for v in a.values]:
            out.append((tuple(str(v) for v in needed), str(needed[0] if grant is None else grant), mf,
                        str(a.named.get("member", ""))))
    return tuple(out)


def read_type_meta(declaration: Declaration, made, where: str) -> None:
    """Reads `@layout(size, align)` and `@derives(...)` on a built-in or generic `type`."""
    if lay := declaration.all("layout"):
        size, align = (*lay[0].values, 1)[:2]  # a type parameter as the only value is how many elements there are
        if size not in made.generics and (
                len(lay) > 1 or any(type(v) is not int or v <= 0 for v in (size, align)) or (align & (align - 1))
                or (made.generics and (len(made.generics) != 1 or made.variadic is not None))):
            raise LanguageError(f"{where}: @layout takes a positive size and power-of-two alignment, or a length")
        made.layout = (size, align, lay[0].number("most"), lay[0].number("local"))
    if der := declaration.all("derives"):
        if not made.generics:
            raise LanguageError(f"{where}: @derives on a type goes on a generic type")
        made.derives = parse_derives(der, where)


def read_feature_meta(feature: Feature, where: str) -> None:
    """Validates and stores `@derives`, `@align`, and `@mutating` metadata on a `Feature`."""
    wraps = any(p.kind == feature.kind for p in feature.parameters)
    if der := [a for a in feature.annotations if a.name == "derives"]:
        if not {"TypeName", "Field"} & set(feature.declares) and not wraps:
            raise LanguageError(f"{where}: @derives goes on a feature that declares a type or a field, or wraps one")
        feature.derives = parse_derives(der, where)
    if feature.annotation("align") is not None:
        if not wraps or [p.takes for p in feature.parameters].count("Number") != 1:
            raise LanguageError(f"{where}: @align wraps a declaration with one `Number` parameter")
        feature.align_wrap = True
    if feature.annotation("mutating") is not None:
        if not wraps:
            raise LanguageError(f"{where}: @mutating goes on a feature that wraps a member")
        feature.mutating_wrap = True


def register_categories(language, declared: list, op_cats: set[str], var_cats: set[str]) -> None:
    """Populates `language.categories`, `language.counted`, and `language.heap_categories`."""
    der = {c for t in language.generic.values() for reqs, gr, *_ in t.derives for c in (*reqs, gr)}
    for f in language.features:
        for a in f.annotations:
            if a.name == "derives":
                der.update(str(v) for v in (*a.values, a.named.get("grant")) if isinstance(v, Bare))
    language.categories |= {c for _, c in declared if c is not None} | op_cats | var_cats | der | {LENGTH}
    language.counted = ({c for f, c in declared if f.annotation("referenceCounted")} | op_cats
                        | {c for t in language.generic.values() if t.counted or t.heap for c in t.categories})
    non_heap = ({c for t in language.types.values() if not t.heap for c in t.categories}
                | {c for f, c in declared if not (rc := f.annotation("referenceCounted")) or rc.values})
    heap = ({c for f, c in declared if (rc := f.annotation("referenceCounted")) and not rc.values}
            | {c for t in language.generic.values() if t.heap for c in t.categories})
    language.heap_categories = frozenset(heap - non_heap - {None})


def resolve_derived(types, found, parts_fn, visiting: set[str] | None = None) -> None:
    """Adds transitively satisfied `@derives` categories onto a `UserType` or generic `Type`."""
    vis = set() if visiting is None else visiting
    if found.name in vis:
        return
    vis.add(found.name)
    custom_ops: set[str] = set()
    if found.shape is not None and found.instance_of is None:
        feat = types.language.by_name.get(found.feature)
        derives = (*(feat.derives if feat else ()), *(
            types.language.by_name[around].derives if (around := found.shape.get("layout")) else ()))
        parts = parts_fn(found)
        custom_ops = {cat for op, cat in types.language.operator_categories.items()
                      if any(not each.get("derived") for each in found.functions.get(op, ()))}
    elif found.instance_of is not None and (gen := types.generic.get(found.instance_of)):
        derives = gen.derives
        parts = [e for n, a in found.arguments.items() for e in (a if isinstance(a, tuple) else (a,))
                 if gen.generics.get(n) != LENGTH]
    else:
        return

    def has_cat(p: str, c: str, seen: set[str]) -> bool:
        if p in seen or (t := types.get(p)) is None:
            return False
        if c not in t.categories and (t.shape is not None or t.instance_of is not None):
            resolve_derived(types, t, parts_fn, seen)
        return c in t.categories

    blocked, granted = {reqs for reqs, gr, *_ in derives if gr in custom_ops}, set()
    for reqs, gr, mf, member in derives:
        if (reqs not in blocked and not (member and gr in granted) and len(parts) >= mf
                and all(all(has_cat(p, r, set(vis)) for r in reqs) for p in parts)):
            found.categories |= {gr}
            granted.add(gr)
        elif member:
            found.functions = {op: each for op, each in found.functions.items() if not each[0].get("derived")}
