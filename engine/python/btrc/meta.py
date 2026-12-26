"""What spec/schema.btrd declares: every annotation and every kind of parameter that a language's
files can use. The loader checks each annotation it reads against this, so a language can use only
what the compiler reads.
"""

import os
import re
from pathlib import Path

from .reader import LENGTH, Annotation, Bare, Declaration, LanguageError, Reader, read

META = Path(__file__).resolve().parents[3] / "spec" / "schema.btrd"  # the folder spec/schema/ has more of it
ANY = "any"
# A target's declaration, which isn't in a comment or a string.
TARGET_DECL = re.compile(r"target(?:\s|//.*\n)+\w+(?:\s|//.*\n)*;")
BEFORE_DECL = re.compile(r'(?:[^"/\n]|"(?:[^"\\\n]|\\.)*")*(?<!\w)')  # what can be before it in its line: no comment
FLAG_STAGES = ("compile", "link", "source", "system", "framework", "beside", "library", "archive", "name")
SINGLE_TARGET_ANN = frozenset({"separator", "probe", "file", "header", "escape", "format"})


def schema() -> list:
    """The declarations of schema.btrd and of the files in the folder beside it."""
    return [each for path in (META, *sorted(META.with_suffix("").glob("*.btrd"))) for each in read(path, path.name)]


class Meta:
    """What schema.btrd declares: where each annotation may be written, the values it takes, and the
    built-in kinds of parameter. A language that this engine has `checked` before isn't checked again."""

    def __init__(self, parsed: list | None = None, checked: bool = False) -> None:
        self.checked = checked
        declared = [each for each in (schema() if parsed is None else parsed)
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
        for annotation in () if self.checked else annotations:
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
            language.conventions_cache = conventions.resolve_conventions(
                language.surface_cache, language.conventions_raw)
    resolve_targets(language)


def resolve_targets(language) -> None:
    """Gives each target what the one that it extends has: annotations and templates."""
    files = {name: each for name, each in language.targets.items() if each.target is not None}
    for name, parent in extended("target", {name: each.target for name, each in files.items()}):
        pfile, cfile = files[parent], files[name]
        pdecl, cdecl = pfile.target, cfile.target
        c_single = {a.name for a in cdecl.annotations if a.name in SINGLE_TARGET_ANN}
        inherited = [a for a in pdecl.annotations if a.name not in ("default", "extends", "partial")
                     and a.name not in c_single]
        cdecl.annotations = inherited + cdecl.annotations
        for group, theirs in pfile.templates.items():  # each template of its own goes before the inherited one after it
            own, merged = cfile.templates[group], {}
            for each in theirs:
                before = list(own)[:list(own).index(each)] if each in own else []
                merged.update({key: own[key] for key in before if key not in theirs})
                merged[each] = own.get(each, theirs[each])
            cfile.templates[group] = {**merged, **own}


def extended(kind: str, declared: dict[str, Declaration]) -> list[tuple[str, str]]:
    """Each declaration that extends another one, with that one's name. What it extends comes before it."""
    found, trail = {}, []

    def add(name: str) -> None:
        if name in trail:
            cycle = " => ".join([*trail[trail.index(name):], name])
            raise LanguageError(f"{declared[name].where}: {kind} '{name}' has a cyclic @extends chain. The cycle is "
                                f"{cycle}")
        if name in found or (said := optional_only(declared[name], "extends")) is None:
            return
        if len(said.values) != 1 or not said.words():
            raise LanguageError(f"{said.where}: @extends on {kind} '{name}' names one parent {kind}")
        if (parent := str(said.values[0])) not in declared:
            raise LanguageError(f"{said.where}: {kind} '{name}' extends unknown {kind} '{parent}'")
        trail.append(name)
        add(parent)
        found[trail.pop()] = parent

    for name in declared:
        add(name)
    return [*found.items()]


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


def system() -> str:
    """What the operating system of this computer calls itself."""
    return os.environ.get("OS", "") if os.name == "nt" else os.uname().sysname


def defaults(said: dict[str, str | None]) -> list[str]:
    """The targets that a build without `--target` can mean, by the system in each one's @default: "" without a system
    in it, and None without @default. Those that name this computer's system come before the ones that name none."""
    here = system() if system() in said.values() else ""
    return [name for name, each in said.items() if each == here]


def files_of(directory: Path) -> list[Path]:
    """A language's files, without the schema, which is beside them."""
    return [p for p in sorted(directory.rglob("*.btrd"))
            if p.relative_to(directory).parts[0] not in (META.name, META.stem)]


def default_of(target: Declaration) -> str | None:
    """The system that a target's @default names, "" if it names none, and None without @default."""
    said = optional_only(target, "default")
    return None if said is None else str(said.named.get("system", ""))


def targets_of(path: Path, file: str) -> list[Declaration]:
    """The targets that a file declares, without reading what comes after the last one."""
    text = path.read_text()
    end = max((found.end() for found in TARGET_DECL.finditer(text) if BEFORE_DECL.fullmatch(
        text, text.rfind("\n", 0, found.start()) + 1, found.start())), default=0)
    try:
        declared = Reader(text[:end], file).declarations()
    except LanguageError:  # what looks like the last one is in the body of a feature
        declared = Reader(text, file).declarations()
    return [each for each in declared if isinstance(each, Declaration) and each.keyword == "target"]


def select_btrd_files(directory: Path, requested: str = "") -> tuple[str, list[Path]] | None:
    """Finds the `.btrd` files needed for one target without reading the templates of the others. Returns
    `(target_name, paths)`, or None when errors/ambiguity require loading every file."""
    paths = files_of(directory)
    declared = [(path, each) for path in paths for each in targets_of(path, str(path.relative_to(directory)))]
    targets = {each.name: each for _, each in declared}
    files = {each.name: path for path, each in declared}
    if len({*files.values()}) != len(declared) or len(targets) != len(declared):
        return None
    chosen = [requested] if requested else [*targets] if len(targets) == 1 else defaults(
        {name: default_of(each) for name, each in targets.items()})
    if len(chosen) != 1:
        return None
    keep = []
    while chosen:
        if chosen[0] not in targets or chosen[0] in keep:
            return None
        keep += chosen
        chosen = [str(value) for each in targets[keep[-1]].all("extends") for value in each.values]
    skipped = {files[name] for name in targets if name not in keep} | {
        files[name].parent / name for name in targets if name not in keep}
    return keep[0], [path for path in paths if path not in skipped and path.parent not in skipped]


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
    """How a target writes each byte value in a `String` parameter. One that writes none needs no `@escape`."""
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
        self.pending, self.build = pending, build

    def __contains__(self, key: object) -> bool:
        return super().__contains__(key) or key in self.pending

    def __missing__(self, key: str):
        if key in self.pending:
            val = self.build(*self.pending.pop(key))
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


def conditions(written: Declaration) -> tuple[dict[str, list[list[str]]], dict[str, int]]:
    """What a template is for: the types and categories of type parameters, and the least that number parameters are."""
    when, least = {}, {}
    for name, *values in (each.values for each in written.all("when")):
        if isinstance(values[0], int):
            least[str(name)] = values[0]
        else:
            when.setdefault(str(name), []).append([str(each) for each in values])
    return when, least


def includes(written: Declaration) -> list[str]:
    return [text for each in written.all("include") for text in each.texts()]


def parse_flags(declaration: Declaration) -> tuple[dict[tuple[str, str], list[str]], frozenset[str]]:
    """A target's `@flags` by stage and by profile or processor, or "*", and the profiles that name source lines."""
    flags, lines = {}, set()
    for each in declaration.all("flags"):
        stage, whose = each.named.get("stage", "compile"), each.named.get("profile", each.named.get("processor", "*"))
        words, texts, profile = each.words(), each.texts(), str(whose)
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
    """Parses `@derives(cat..., [minFields = N], [grant = G], [makes = M])` into `(req_cats, grant_cat, min_fields,
    makes)`."""
    out: list[tuple[tuple[str, ...], str, int, str]] = []
    for a in anns:
        mf = a.number("minFields") or 0
        grant = a.named.get("grant")
        if len(a.words()) != len(a.values) or mf < 0 or (grant is not None and not isinstance(grant, Bare)):
            raise LanguageError(f"{where}: @derives takes category names, non-negative `minFields`, and `grant`")
        for needed in [a.values] if grant is not None else [(v,) for v in a.values]:
            out.append((tuple(str(v) for v in needed), str(needed[0] if grant is None else grant), mf,
                        str(a.named.get("makes", ""))))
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
