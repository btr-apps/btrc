"""Where a program uses a name, what has to change to give it another one, and what kind of thing each name is.

The check of a declaration says what its tokens mean. Those whose text is the name itself are its uses, since the
checker also notes what a symbol calls. Only the declarations that have the word are checked.
"""

from collections.abc import Iterable, Iterator

from .lexer import lex, location
from .loader import split
from .places import Places
from .recovery import offset_of, tok_span
from .symbol_table import usable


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

    def types(self, module: str) -> dict:
        names = self.query(("table",))["names"]
        return (self.query(("signatures", names[module])) or {"types": {}})["types"]

    def lines(self, member: str) -> Iterator[tuple[tuple, set[tuple]]]:
        """Each type that has a member, with itself and all that it inherits from."""
        table = self.query(("table",))
        for path in self.sources(member):
            for word, shape in self.types(table["modules"][path]).items():
                if member not in {*shape["functions"], *(each[0] for each in [
                        *shape["fields"], *shape.get("static_fields", ())])}:
                    continue
                found = [(table["modules"][path], word)]
                for module, type in found:  # which grows
                    visible, shape = self.query(("types", table["names"][module])), self.types(module)[type]
                    bases = [split(base)[0] for base in (shape["extends"], *shape["implements"]) if base]
                    found += {(visible[base][1], base) for base in bases if base in visible}.difference(found)
                yield found[0], set(found)

    def family(self, means: tuple) -> set[tuple]:
        """A member, and those that override it or that it overrides."""
        scope, module, label = means
        type, _, member = label.rpartition(".")
        if scope != "global" or not type:
            return {means}
        lines = [{(each, name) for each, name in line if member in self.types(each)[name]["functions"]}
                 for _, line in self.lines(member)]
        found = {(module, type)}
        while (wider := found.union(*(each for each in lines if each & found))) != found:
            found = wider
        return {(scope, each, f"{name}.{member}") for each, name in found}

    def sources(self, *words: str) -> list[str]:
        """The program's files that have one of some words. Those that a build makes for C's functions use none of the
        others."""
        table = self.query(("table",))
        return sorted(path for path in table["modules"] if path not in table["generated"]
                      and any(word in self.prog.read(path) for word in words))

    def having(self, paths: Iterable[str], *words: str) -> Iterator[tuple[str, dict, list[int]]]:
        """The declarations in some files that have all of some words, with the tokens that are the first one."""
        for path in paths:
            if not (parsed := self.query(("parse", path))):
                continue
            made, found = [each for each in parsed["declarations"] if not each.get("implicit")], {}
            types = [(number, {each["first"] + at for at in each["tokens"]})
                     for number, each in enumerate(made) if each["tokens"]]
            for at, text in enumerate(self.prog.tokens(path).words):
                if text in words:  # a type has its own tokens, and any other declaration those up to the next
                    number = next((number for number, own in types if at in own), None) or max((
                        (each["first"], number) for number, each in enumerate(made) if each["first"] <= at),
                        default=(0, -1))[1]
                    found.setdefault(number, {}).setdefault(text, []).append(at)
            for number, has in sorted(found.items()):
                if number >= 0 and len(has) == len(words):
                    self.prog.engine.pause()
                    yield path, made[number], has[words[0]]

    def places(self, means: tuple, path: str, declared: dict) -> tuple[list[tuple], list[tuple]]:
        """Where a program names something: the file, the start, and whether it's declared there. And the declarations
        that have the word where the check says nothing about it, as where a call names an argument."""
        family, word, places, open = self.family(means), word_of(means), set(), []
        for each, one, tokens in self.having(self.sources(word) if means[0] == "global" else [path], word):
            if means[0] == "global" or (one["label"], one["n"]) == (declared["label"], declared["n"]):
                places |= {(each, start, declares) for start, _, known, declares, _ in self.names(each, one)
                           if known in family}
                open += [(each, one)] if self.is_open(each, one, tokens) else []
        return sorted(places), open

    def is_open(self, path: str, declared: dict, tokens: list[int]) -> bool:
        """Whether a check says nothing about one of these tokens."""
        known, starts = {start for start, *_ in self.names(path, declared)}, self.prog.starts(path)
        return any(starts[at] not in known for at in tokens)

    def uses(self, path: str, line: int, column: int) -> list[dict]:
        found = self.meant(path, line, column)
        return [self.place(each, self.prog.read(each), start, word_of(found[0])) | {"declares": declares}
                for each, start, declares in self.places(*found)[0]] if found else []

    def rename(self, path: str, line: int, column: int, name: str = "") -> dict:
        """The places that get another name, or why that can't be. Without a name it says whether there is something to
        rename. The program has to mean the same afterwards."""
        if (found := self.meant(path, line, column)) is None:
            return {"why": "there is no name to change here"}
        old, table = word_of(found[0]), self.query(("table",))
        declaring = [table["names"][module] for scope, module, _ in self.family(found[0]) if scope == "global"]
        places, open = self.places(*found) if all(map(self.can_change, declaring)) else ([], [])
        for each in [*declaring, *(each for each, *_ in places)]:
            if not self.can_change(each):
                return {"why": f"'{old}' is also in {self.prog.display(each)}, which isn't yours to change"}
        if not name:
            real, _, offset, _ = self.declared_at(path, line, column)
            start = max(start for each, start, _ in places if each == real and start <= offset)
            return {"old": old, **self.place(real, self.prog.read(real), start, old)}
        if not name.isidentifier() or name in self.prog.language.keywords:
            return {"why": f"'{name}' can't be a name"}
        if why := self.taken(found[0], declaring, name) or self.differs(found, declaring, places, open, name):
            return {"why": why}
        return {"old": old, "places": [self.place(each, self.prog.read(each), start, old) | {"declares": declares}
                                       for each, start, declares in places],
                # Files for other systems, which nobody has checked.
                "unknown": [self.prog.display(each) for each in self.files()
                            if each not in table["modules"] and old in (text := self.prog.read(each))
                            and old in lex(text, self.prog.language.symbols).words]}

    def taken(self, means: tuple, declaring: list[str], name: str) -> str:
        """What already has a name where something else would get it: a member of the same type, of one that it
        inherits from or of one that inherits from it, or what a file can name that can name this."""
        table, label = self.query(("table",)), means[2]
        if means[0] != "global":
            return ""
        if "." in label:
            own = {(module, label.rpartition(".")[0]) for _, module, label in self.family(means)}
            above = set().union(*(line for each, line in self.lines(word_of(means)) if each in own))
            return next((f"{each[1]} in {each[0]} has a '{name}' already" for each, line in self.lines(name)
                         if line & own or each in above), "")
        for path in self.sources(label, name):
            scope = self.query(("scope", path))
            if not {path, *scope["visible"]}.intersection(declaring):
                continue
            if name in scope["inside"]:
                return f"{table['modules'][path]}.{name} is a module"
            for other in [path, *scope["visible"]]:
                if other not in table["generated"] and name not in self.prog.read(other):
                    continue
                for kind in (self.query(("signatures", other)) or {}).values():
                    has = kind.get(name)
                    if has and usable(table, path, other, has[0] if isinstance(has, list) else has):
                        return f"there is another '{name}' already in {table['modules'][other]}"
        return ""

    def differs(self, found: tuple, declaring: list[str], places: list[tuple], open: list[tuple], name: str) -> str:
        """What a new name breaks. Only a declaration that has this name already can mean something else by it, and only
        one where a check says nothing about the old name can still need that."""
        means, path, declared = found
        old, family, changed = word_of(means), self.family(means), {}
        if means[0] != "global" and old in declared["declares"].get("labels", ()):  # calls can name the argument
            function = declared["label"].rpartition(".")[2]
            open = [*open, *((each, one) for each, one, tokens in self.having(self.sources(old), old, function)
                             if self.is_open(each, one, tokens))]
        doubtful = {(each, one["label"], one["n"]) for each, one in open}
        for each in dict.fromkeys(each for each, *_ in places):
            changing, starts = {start for other, start, _ in places if other == each}, self.prog.starts(each)
            doubtful |= {(each, one["label"], one["n"]) for _, one, tokens in self.having([each], old, name)
                         if any(starts[at] in changing for at in tokens)}
        if not doubtful:
            return ""

        def said(path: str, number: int) -> tuple[list, list]:
            """What a declaration means by both names, in their order, and its errors."""
            parsed = self.query(("parse", path))
            each = parsed["declarations"][number]
            reports = (self.query(("check", path, each["label"], each["n"])) or {"diagnostics": ()})["diagnostics"]
            return [[scope, token, label[:-len(old)] + name] if (scope, token, label) in family else
                    [scope, token, label] for _, _, (scope, token, label), *_ in sorted(self.names(path, each))
                    if word_of((scope, token, label)) in (old, name)], self.prog.format_diags(
                        path, parsed, [(each["label"], each["n"], *report) for report in reports]) if reports else []

        numbers = [(each, [(one["label"], one["n"]) for one in self.query(("parse", each))["declarations"]].index(
            (label, n))) for each, label, n in doubtful]
        before = {each: said(*each) for each in numbers}
        needed = {*(declaring or [path]), *(each for each, _ in numbers)}
        for each, start, _ in reversed(places):
            if each in needed:
                text = changed.get(each) or self.prog.read(each)
                changed[each] = text[:start] + name + text[start + len(old):]
        opened, readings = {each: self.overlays.get(each) for each in changed}, {**self.prog.readings}
        try:
            for each, text in changed.items():
                self.set_buffer(each, text)
            for each in numbers:
                meant, errors = said(*each)
                if new := [error for error in errors if error[3:] not in [known[3:] for known in before[each][1]]]:
                    return "{0}:{1}: {4}".format(*new[0])
                if meant != before[each][0]:
                    return f"{self.prog.display(each[0])} would mean something else by '{name}'"
        finally:
            for each, text in opened.items():
                self.set_buffer(each, text)
            self.prog.readings.update({each: readings[each] for each in opened if each in readings})
        return ""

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
