"""Where a program uses a name, what has to change to give it another one, and what kind of thing each name is.

The check of a declaration says what its tokens mean. Those whose text is the name itself are its uses, since the
checker also notes what a symbol calls. Only the declarations that have the word are checked.
"""

from collections.abc import Iterable, Iterator

from .lexer import lex, location
from .loader import split
from .places import Places
from .recovery import offset_of, tok_span


def meaning(scope: str, at: str | int, owner: str, name: str = "") -> tuple[str, str | int, str]:
    """What a fact points to, as all uses of it have it: the constructor of a type is that type."""
    label = name if "." in name else f"{owner}.{name}" if name not in ("", owner) else owner
    type, _, last = label.rpartition(".")
    return scope, at, type if type.rpartition(".")[2] == last else label


def word_of(means: tuple) -> str:
    return means[2].rpartition(".")[2]


class Uses(Places):
    """The part of the workspace that answers questions about all places of a name."""

    def names(self, path: str, declared: dict) -> Iterator[tuple]:
        """Each name in a declaration: where it starts and ends, what it means, whether that is declared there, and
        its kind. A variable that nobody has written down, as an object's own, isn't one."""
        made, tokens, label = declared["declares"], self.prog.tokens(path), declared["label"]
        at = made.get("token") if made["name"] else None
        if made.get("derived") or declared.get("implicit"):
            return
        own = [(at, ("global", self.query(("module", path)), label), made["kind"])] if at is not None else []
        for token, target, kind in own + self.decl_facts(path, declared)["defs"]:
            means, span = meaning(*target), tok_span(declared, tokens, token)
            origin = tok_span(declared, tokens, means[1]) if means[0] == "local" else span
            if span and origin and tokens.source[slice(*span)] == tokens.source[slice(*origin)] == word_of(means):
                yield *span, means, token in (means[1], at) or (
                    made.get("kind") == "TypeName" and means[2].rpartition(".")[0] == label), kind

    def meant(self, path: str, line: int, column: int) -> tuple | None:
        """What the name at a place means, and the file and the declaration that it's in."""
        if (found := self.declared_at(path, line, column)) is None:
            return None
        real, _, offset, declared = found
        return next(((means, real, declared) for start, end, means, *_ in self.names(real, declared)
                     if start <= offset <= end), None)

    def family(self, means: tuple) -> set[tuple]:
        """A member, and those that override it or that it overrides."""
        scope, module, label = means
        type, _, member = label.rpartition(".")
        if scope != "global" or not type:
            return {means}
        names = self.query(("table",))["names"]

        def types(module: str) -> dict:
            return (self.query(("signatures", names[module])) or {"types": {}})["types"]

        def line(name: tuple) -> set[tuple]:
            """The type and all that it inherits from, where they have the member."""
            found = [name]
            for each, type in found:  # which grows
                visible, shape = self.query(("types", names[each])), types(each)[type]
                bases = [split(base)[0] for base in (shape["extends"], *shape["implements"]) if base]
                found += {(visible[base][1], base) for base in bases if base in visible}.difference(found)
            return {(each, type) for each, type in found if member in types(each)[type]["functions"]}

        lines = [line((each, name)) for each, path in names.items() if member in self.prog.read(path)
                 for name, shape in types(each).items() if member in shape["functions"]]
        found = {(module, type)}
        while (wider := found.union(*(each for each in lines if each & found))) != found:
            found = wider
        return {(scope, each, f"{name}.{member}") for each, name in found}

    def places(self, means: tuple, path: str, declared: dict) -> list[tuple]:
        """Where a program names something: the file, the start, and whether it's declared there."""
        if means[0] != "global":
            having = [(path, None, [declared])]
        else:
            having = self.having(sorted(self.query(("table",))["names"].values()), word_of(means))
        family = self.family(means)
        return sorted({(each, start, declares) for each, _, made in having for one in made
                       for start, _, known, declares, _ in self.names(each, one) if known in family})

    def having(self, paths: Iterable[str], *words: str) -> Iterator[tuple[str, dict, list[dict]]]:
        """The files that have one of some words, each with its parse and the declarations that have the word."""
        for path in paths:
            if any(word in self.prog.read(path) for word in words) and (parsed := self.query(("parse", path))):
                made = [each for each in parsed["declarations"] if not each.get("implicit")]
                # The declaration that starts last before the word has it, or the type that this one is in.
                starts = [(each["first"], each["label"]) for each in made]
                near = {max((each for each in starts if each[0] <= at), default=(0, ""))[1]
                        for at, text in enumerate(self.prog.tokens(path).words) if text in words}
                near |= {label.rpartition(".")[0] for label in near}
                self.prog.engine.pause()
                yield path, parsed, [each for each in made if each["label"] in near]

    def uses(self, path: str, line: int, column: int) -> list[dict]:
        found = self.meant(path, line, column)
        return [self.place(each, self.prog.read(each), start, word_of(found[0])) | {"declares": declares}
                for each, start, declares in self.places(*found)] if found else []

    def rename(self, path: str, line: int, column: int, name: str = "") -> dict:
        """The places that get another name, or why that can't be. Without a name it says whether there is something to
        rename. The new program may have no error that the old one didn't have, and has to mean the same."""
        if (found := self.meant(path, line, column)) is None:
            return {"why": "there is no name to change here"}
        old, names = word_of(found[0]), self.query(("table",))["names"]
        declaring = [names[module] for scope, module, _ in self.family(found[0]) if scope == "global"]
        places = self.places(*found) if all(map(self.can_change, declaring)) else []
        for each in [*declaring, *(each for each, *_ in places)]:
            if not self.can_change(each):
                return {"why": f"'{old}' is also in {self.prog.display(each)}, which isn't yours to change"}
        if not name:
            real, _, offset, _ = self.declared_at(path, line, column)
            start = max(start for each, start, _ in places if each == real and start <= offset)
            return {"old": old, **self.place(real, self.prog.read(real), start, old)}
        if not name.isidentifier() or name in self.prog.language.keywords:
            return {"why": f"'{name}' can't be a name"}
        scope, module, label = found[0]
        if label == old and scope == "global" and name in self.query(("scope", names[module]))["inside"]:
            return {"why": f"{module}.{name} is a module"}
        files, before = {}, self.errors(found, old, name)
        for each, start, _ in reversed(places):
            text = files.get(each) or self.prog.read(each)
            files[each] = text[:start] + name + text[start + len(old):]
        opened, readings = {each: self.overlays.get(each) for each in files}, {**self.prog.readings}
        try:
            for each, text in files.items():
                self.set_buffer(each, text)
            new = [each for each in self.errors(found, old, name) if each not in before]
            if new:
                return {"why": "{0}:{1}: {3}".format(*new[0])}
            first, start, _ = places[0]  # the only one that is sure to be where it was
            after = self.meant(first, *location(files[first], start))
            if not after or len(self.places(*after)) != len(places):
                return {"why": f"there is another '{name}' already, which some of these places would mean then"}
        finally:
            for each, text in opened.items():
                self.set_buffer(each, text)
            self.prog.readings.update({each: readings[each] for each in opened if each in readings})
        checked = self.query(("table",))["modules"]
        return {"old": old, "places": [self.place(each, self.prog.read(each), start, old) | {"declares": declares}
                                       for each, start, declares in places],
                # Files for other systems, which nobody has checked.
                "unknown": [self.prog.display(each) for each in self.files() if each not in checked
                            and old in lex(self.prog.read(each), self.prog.language.symbols).words]}

    def errors(self, found: tuple, *words: str) -> list[tuple]:
        """The errors that another name can bring or take away: those in the declarations that have one of the words."""
        means, path, _ = found
        paths = [path] if means[0] != "global" else filter(
            self.can_change, sorted(self.query(("table",))["names"].values()))
        errors = []
        for each, parsed, made in self.having(paths, *words):
            reports = [(one["label"], one["n"], *report) for one in made for report in (
                self.query(("check", each, one["label"], one["n"])) or {"diagnostics": ()})["diagnostics"]]
            errors += self.prog.format_diags(each, parsed, reports) if reports else []
        return [(path, line, code, message) for path, line, _, code, message in errors]

    def kinds(self, path: str, first: int, last: int) -> list[tuple]:
        """Each name between two lines: its line, its column, how long it is, and its kind."""
        real, found = self.norm(path), {}
        if not (self.query(("module", real)) and self.query(("parse", real))):
            return []
        reading, keywords = self.prog.reading(real), self.prog.language.keywords
        starts, ends = reading.tokens.starts, reading.tokens.ends
        begin, end = offset_of(reading.source, first, 1), offset_of(reading.source, last + 1, 1)
        for each in reading.declarations:
            if starts[each["first"]] < end and ends[max(each["first"], each["end"] - 1)] >= begin:
                self.prog.engine.pause()
                found |= {start: (stop - start, kind) for start, stop, _, _, kind in self.names(real, each)
                          if begin <= start < end and reading.source[start:stop] not in keywords}
        return [(*location(reading.source, start), *rest) for start, rest in sorted(found.items())]
