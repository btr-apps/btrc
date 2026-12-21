"""What compiler/meta.btrd declares: every annotation and every kind of parameter that a language's
files can use. The loader checks each annotation it reads against this, so a language can use only
what the compiler reads.
"""

from __future__ import annotations

from pathlib import Path

from .reader import Annotation, Declaration, LanguageError, read

META = Path(__file__).resolve().parents[2] / "meta.btrd"
ANY = "any"


class Meta:
    """What meta.btrd declares: where each annotation may be written, the values it takes, and the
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
