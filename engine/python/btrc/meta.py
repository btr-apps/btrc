"""What spec/schema.btrd declares: every annotation and every kind of parameter that a language's
files can use. The loader checks each annotation it reads against this, so a language can use only
what the compiler reads.
"""

from __future__ import annotations

import re
from pathlib import Path

from .reader import COMMENTS, Annotation, Bare, Declaration, LanguageError, read

META = Path(__file__).resolve().parents[3] / "spec" / "schema.btrd"
ANY = "any"
TARGET_DECL = re.compile(rb"(?:^|[;})\s])target\s+([A-Za-z_]\w*)\s*;")
DEFAULT_ANN = re.compile(rb"@default\b")
EXTENDS_ANN = re.compile(rb"@extends\s*\(\s*([A-Za-z_]\w*)\s*\)")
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

    def stdlib_packages(self) -> dict[str, str]:
        """Maps declared package names under `stdlib/` to their resolved folder paths."""
        root, found = META.parents[1] / "stdlib", {}
        if not root.is_dir():
            return found
        for pkg_file in sorted(root.rglob("package.btrd")):
            if "build" in pkg_file.relative_to(root).parts:
                continue
            try:
                decls = read(pkg_file, str(pkg_file))
                if decls and isinstance(decls[0], Declaration) and decls[0].keyword == "package":
                    found[decls[0].name] = str(pkg_file.parent.resolve())
            except LanguageError:
                pass
        return found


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


def resolve_scan(directory: Path, selected: list[Path] | None) -> tuple[list[Path], bool]:
    """Returns `(files_to_read, pruned_targets)` for full or selectively pruned `.btrd` loads."""
    all_btrd = [p for p in sorted(directory.rglob("*.btrd")) if str(p.relative_to(directory)) != META.name]
    return (selected, len(selected) < len(all_btrd)) if selected is not None else (all_btrd, False)


def select_btrd_files(directory: Path, requested: str = "") -> tuple[str, list[Path]] | None:
    """Finds the `.btrd` files needed for one target without parsing unselected targets. Returns
    `(target_name, paths)`, or None when errors/ambiguity require loading every file."""
    paths = [p for p in sorted(directory.rglob("*.btrd")) if str(p.relative_to(directory)) != META.name]
    targets: dict[str, tuple[Path, Path, bool, str]] = {}
    for p in paths:
        raw = p.read_bytes()
        if b"target" not in raw:
            continue
        clean = strip_braces(COMMENTS.sub(lambda m: b'""' if m.group(1) else b"", raw))
        found = list(TARGET_DECL.finditer(clean))
        if len(found) > 1:
            return None
        if len(found) == 1:
            name = found[0].group(1).decode("ascii")
            if name in targets:
                return None
            prev = max(clean.rfind(b";", 0, found[0].start()), clean.rfind(b"}", 0, found[0].start()))
            head = clean[prev + 1:found[0].start()]
            is_def = bool(DEFAULT_ANN.search(head))
            em = EXTENDS_ANN.search(head)
            par = em.group(1).decode("ascii") if em else ""
            targets[name] = (p, p.relative_to(directory).parent / name, is_def, par)
    if not targets:
        return None
    if requested:
        if requested not in targets:
            return None
        chosen = requested
    elif len(targets) == 1:
        chosen = next(iter(targets))
    else:
        defs = [name for name, (*_, is_def, _) in targets.items() if is_def]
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


def byte_escapes(declaration: Declaration, name: str, cores: dict) -> tuple[str, ...] | None:
    """How a target writes each of the 256 byte values in a `String` parameter."""
    escapes = declaration.all("escape")
    if len(escapes) > 1:
        raise LanguageError(f"{escapes[1].where}: {name} already has @escape")
    if not escapes:
        if any(parameter.takes == "String" for feature in cores.values() for parameter in feature.parameters):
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


def parse_flags(declaration: Declaration) -> tuple[list[str], dict[str, list[str]], list[str], dict[str, list[str]],
                                                   frozenset[str]]:
    """Splits a target's `@flags` into compile/link base and per-profile flags plus line-emitting profiles."""
    c_base, c_prof, l_base, l_prof, line_profiles = [], {}, [], {}, set()
    for each in declaration.all("flags"):
        stage = str(each.named.get("stage", "compile"))
        if stage not in ("compile", "link"):
            raise LanguageError(f"{each.where}: @flags `stage` must be `compile` or `link`, not `{stage}`")
        words, texts = each.words(), each.texts()
        is_rep, has_lines = "replace" in words, "lines" in words
        if stage == "link" and has_lines:
            raise LanguageError(f"{each.where}: @flags `lines` is only valid for `stage = compile`")
        if not texts and not is_rep and not has_lines:
            raise LanguageError(f"{each.where}: @flags needs at least one flag or `replace`")
        base, by_prof = (c_base, c_prof) if stage == "compile" else (l_base, l_prof)
        prof = each.named.get("profile")
        if prof is None:
            if is_rep:
                base.clear()
                if stage == "compile":
                    line_profiles.discard("*")
            base.extend(texts)
            if has_lines:
                line_profiles.add("*")
        else:
            name = str(prof)
            if not name:
                raise LanguageError(f"{each.where}: @flags `profile` must be a non-empty name")
            if is_rep:
                by_prof[name] = list(texts)
                if stage == "compile":
                    line_profiles.discard(name)
            else:
                by_prof.setdefault(name, []).extend(texts)
            if has_lines:
                line_profiles.add(name)
    return c_base, c_prof, l_base, l_prof, frozenset(line_profiles)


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
