"""What spec/schema.btrd declares: every annotation and every kind of parameter that a language's
files can use. The loader checks each annotation it reads against this, so a language can use only
what the compiler reads.
"""

from __future__ import annotations

from pathlib import Path

from .reader import Annotation, Declaration, LanguageError, read

META = Path(__file__).resolve().parents[3] / "spec" / "schema.btrd"
ANY = "any"


class Meta:
    """What schema.btrd declares: where each annotation may be written, the values it takes, and the
    built-in kinds of parameter."""

    def __init__(self, parsed: list | None = None) -> None:
        declared = [each for each in (read(META, META.name) if parsed is None else parsed)
                    if isinstance(each, Declaration)]
        self.kinds = {declaration.name for declaration in declared if declaration.keyword == "kind"}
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
