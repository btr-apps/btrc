"""Where a program uses a name, what has to change to give it another one, and what kind of thing each name is.

The check of a declaration says what its tokens mean, and the name of what they mean is a use of it. Only the
declarations that have the word in their trees are checked.
"""

from collections.abc import Iterable, Iterator

from .lexer import lex, location
from .loader import split
from .places import Name, Places, last_of
from .recovery import offset_of, tok_span


def meaning(place: tuple) -> tuple[str, str | int, str]:
    """What all uses of something have as its place: the constructor of a type is that type."""
    scope, of, label = place
    type, _, last = label.rpartition(".")
    return scope, of, type if type == last else label


class Uses(Places):
    """The part of the workspace that answers questions about all places of a name."""

    def meant(self, path: str, line: int, column: int) -> tuple[Name, str, dict] | None:
        """The name at a place, and the file and the declaration that it's in."""
        real, _, declared, names = self.here(path, line, column) or (None, None, None, ())
        return next(((each, real, declared) for each in names if each.written), None)

    def types(self, module: str) -> dict:
        names = self.query(("table",))["names"]
        return (self.query(("signatures", names[module])) or {"types": {}})["types"]

    def lines(self, member: str) -> Iterator[tuple[tuple, set[tuple]]]:
        """Each type that has a member, with itself and all that it inherits from."""
        table = self.query(("table",))
        for path in self.sources(member):
            for word, shape in self.types(table["modules"][path]).items():
                if member not in {*shape["functions"], *(
                        each[0] for each in [*shape["fields"], *shape.get("static_fields", ())])}:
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

    def users(self, declaring: Iterable[str]) -> set[str]:
        """The files that can come to what some files declare: those, and each that imports one that can. For a value
        needs no import of its type."""
        seen, found = {path: {*(self.query(("scope", path)) or {"visible": ()})["visible"]}
                       for path in self.query(("table",))["modules"]}, {*declaring}
        while more := {path for path in seen.keys() - found if not found.isdisjoint(seen[path])}:
            found |= more
        return found

    def having(self, paths: Iterable[str], *words: str) -> Iterator[tuple[str, dict, int]]:
        """The declarations in some files that have all of some words, and how often each has the first one."""
        for path in paths:
            parsed = self.query(("parse", path)) or {"declarations": ()}
            trees = self.prog.trees_of(path, parsed.get("key", ""))
            for each in parsed["declarations"]:
                self.prog.engine.pause()
                counts = [trees[each["label"], each["n"]].count(f'"{word}"') for word in words]
                if all(counts) and not each["declares"].get("derived") and "memberwise" not in each["declares"]:
                    yield path, each, counts[0]

    def places(self, name: Name, path: str, declared: dict) -> tuple[list[tuple], list[tuple]]:
        """Where a program names something: the file, the start, and whether it's declared there. And the declarations
        that do, or have the word where the check says nothing about it, as where a call names an argument."""
        means = meaning(name.place)
        family, word, places, having = self.family(means), last_of(means[2]), set(), []
        names, files = self.query(("table",))["names"], [path]
        if means[0] == "global":
            files = {*self.sources(word)}.intersection(self.users({names[module] for _, module, _ in family}))
        for each, one, count in self.having(sorted(files), word):
            if means[0] == "global" or (one["label"], one["n"]) == (declared["label"], declared["n"]):
                found = [use for use in self.names(each, one) if use.written and last_of(use.place[2]) == word]
                uses = {(each, use.start, use.declares) for use in found if meaning(use.place) in family}
                places |= uses
                having += [(each, one)] if uses or len({use.start for use in found}) < count else []
        return sorted(places), having

    def uses(self, path: str, line: int, column: int) -> list[dict]:
        found = self.meant(path, line, column)
        return [self.place(each, start, last_of(found[0].place[2])) | {"declares": declares}
                for each, start, declares in self.places(*found)[0]] if found else []

    def rename(self, path: str, line: int, column: int, name: str = "") -> dict:
        """The places that get another name, or why that can't be. Without a name it says whether there is something to
        rename. The program has to mean the same afterwards."""
        if (found := self.meant(path, line, column)) is None:
            return {"why": "there is no name to change here"}
        old, table, family = last_of(found[0].place[2]), self.query(("table",)), self.family(meaning(found[0].place))
        declaring = [table["names"][module] for scope, module, _ in family if scope == "global"]
        places, having = self.places(*found) if all(map(self.can_change, declaring)) else ([], [])
        for each in [*declaring, *(each for each, *_ in places)]:
            if not self.can_change(each):
                return {"why": f"'{old}' is also in {self.prog.display(each)}, which isn't yours to change"}
        if not name:
            return {"old": old, **self.place(found[1], found[0].start, old)}
        if not name.isidentifier() or name in self.prog.language.keywords:
            return {"why": f"'{name}' can't be a name"}
        if why := self.differs(family, places, having, old, name):
            return {"why": why}
        return {"old": old, "places": [self.place(each, start, old) | {"declares": declares}
                                       for each, start, declares in places],
                # Files for other systems, which nobody has checked.
                "unknown": [self.prog.display(each) for each in self.files()
                            if each not in table["modules"] and old in (text := self.prog.read(each))
                            and old in lex(text, self.prog.language.symbols).words]}

    def differs(self, family: set[tuple], places: list[tuple], having: list[tuple], old: str, name: str) -> str:
        """What a new name breaks: the first error that the program gets, wherever it is, or else the first place that
        means something else then. That can be one that gets the name, or one that has had it before."""
        before, texts, errors, other = {}, {}, [], ""
        if any(scope == "global" for scope, *_ in family):
            files = self.users(each for each, *_ in places).intersection(self.sources(name))
            having = [*having, *(found[:2] for found in self.having(files, name))]
        for each, one in having:
            number = self.query(("parse", each))["declarations"].index(one)
            before[each, number] = [(*of, label[:-len(old)] + name if (*of, label) in family else label)
                                    for *of, label in map(meaning, self.said(each, one, old, name).values())]
        for each, start, _ in reversed(places):
            text = texts.get(each) or self.prog.read(each)
            texts[each] = text[:start] + name + text[start + len(old):]
        signatures = {each: self.query(("signatures", each)) for each in texts}
        opened, readings = {each: self.overlays.get(each) for each in texts}, {**self.prog.readings}
        try:
            for each, text in texts.items():
                self.set_buffer(each, text)
            changed = {each for each in texts if self.query(("signatures", each)) != signatures[each]}
            for each in sorted(self.users(changed).union(texts), key=lambda each: (each not in texts, each)):
                errors += [(each, *error) for error in self.query(("diagnostics", each))]
            for (each, number), meant in sorted(before.items(), reverse=True):
                declared = self.query(("parse", each))["declarations"][number]
                said = self.said(each, declared, old, name)
                for (start, place), was in zip(reversed(said.items()), reversed(meant)):
                    if (now := meaning(place)) != was:
                        at = self.place(each, start, name)
                        one, two = (self.whose(each, declared, place) for place in (now, was))
                        other = f"{at['path']}:{at['line']}: '{name}' would mean {one} and not {two}"
        finally:
            for each, text in opened.items():
                self.set_buffer(each, text)
            self.prog.readings.update({each: readings[each] for each in opened if each in readings})
        was = {(file, line, code) for each in {each for each, *_ in errors}
               for file, line, _, code, _ in self.query(("diagnostics", each))}
        return next((f"{file}:{line}: {message}" for _, file, line, _, code, message in errors
                     if (file, line, code) not in was), other)

    def said(self, path: str, declared: dict, *words: str) -> dict[int, tuple]:
        """What a declaration means by some words, by where they start."""
        return {each.start: each.place for each in sorted(self.names(path, declared))
                if each.written and last_of(each.place[2]) in words}

    def whose(self, path: str, declared: dict, place: tuple) -> str:
        """What a message calls something that a declaration names."""
        scope, of, label = place
        if scope == "global":
            return f"{of}.{label}"
        start, _ = tok_span(declared, self.prog.tokens(path), of)
        return f"the '{label}' of line {location(self.prog.read(path), start)[0]}"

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
                found |= {name.start: (name.end - name.start, name.kind) for name in self.names(real, each)
                          if name.written and begin <= name.start < end and last_of(name.place[2]) not in keywords}
        return [(*location(reading.source, start), *rest) for start, rest in sorted(found.items())]
