"""Where a program uses a name, what has to change to give it another one, and what kind of thing each name is.

The check of a declaration says what its tokens mean, and the name of what they mean is a use of it. Only the
declarations that have the word in their trees are checked.
"""

import json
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

    def lines(self, member: str, paths: Iterable[str]) -> Iterator[tuple[tuple, set[tuple]]]:
        """Each type in some files that has a member, or without one each type, with itself and all that it inherits
        from."""
        table = self.query(("table",))
        for path in paths:
            for word, shape in self.types(table["modules"][path]).items():
                if member and member not in {*shape["functions"], *(
                        each[0] for each in [*shape["fields"], *shape.get("static_fields", ())])}:
                    continue
                found = [(table["modules"][path], word)]
                for module, type in found:  # which grows
                    visible, shape = self.query(("types", table["names"][module])), self.types(module)[type]
                    bases = [split(base)[0] for base in (shape["extends"], *shape["implements"]) if base]
                    found += {(visible[base][1], base) for base in bases if base in visible}.difference(found)
                yield found[0], set(found)

    def family(self, means: tuple) -> set[tuple]:
        """A member, and those that override it or that it overrides, also where a type inherits both."""
        scope, module, label = means
        type, _, member = label.rpartition(".")
        if scope != "global" or not type:
            return {means}
        found, paths, inside = {(module, type)}, self.sources(member), False
        while True:
            lines = [{(each, name) for each, name in line if member in self.types(each)[name]["functions"]}
                     for _, line in self.lines(member * (not inside), paths)]
            while (wider := found.union(*(each for each in lines if each & found))) != found:
                found = wider
            if inside or not any(one.get("abstract") for each, name in set().union(*lines)
                                 for one in self.types(each)[name]["functions"][member]):
                return {(scope, each, f"{name}.{member}") for each, name in found}
            paths, inside = self.sources(""), True  # a type can get it from one and need it for another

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

    def reach(self, family: set[tuple], word: str, alone: bool = True) -> list[str]:
        """The files that have a word and can name a member or what else a file declares. With `alone`, what is private
        to a type is only in the type's own file."""
        names = self.query(("table",))["names"]
        declaring = {names[module] for _, module, _ in family}
        if alone and all("." in label and self.query(("has private", names[module], *label.rpartition(".")[::2]))
                         for _, module, label in family):
            return sorted(declaring)
        return sorted(self.users(declaring).intersection(self.sources(word)))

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

    def counted(self, text: str, each: list) -> Iterator:
        """Goes through all that a question has to look at, and says how far it is."""
        for number, one in enumerate(each, 1):
            self.say(text.format(number, len(each)))
            yield one

    def places(self, name: Name, path: str, declared: dict) -> tuple[list[tuple], list[tuple]]:
        """Where a program names something: the file, the start, and whether it's declared there. And the declarations
        that do, or have the word where the check says nothing about it, as where a call names an argument."""
        means = meaning(name.place)
        family, word, places, having = self.family(means), last_of(means[2]), set(), []
        files = self.reach(family, word) if means[0] == "global" else [path]
        for each, one, count in self.having(self.counted("reads file {} of {}", files), word):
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
        if not name.isidentifier() or name in self.prog.language.keywords or (
                self.prog.target.unwritable.search(json.dumps(name))):
            return {"why": f"'{name}' can't be a name"}
        if why := self.differs(*found[1:], family, places, having, old, name):
            return {"why": why}
        others = [each for each in self.files() if each not in table["modules"]] if declaring else ()
        return {"old": old, "places": [self.place(each, start, old) | {"declares": declares}
                                       for each, start, declares in places],
                # Files for other systems, which nobody has checked.
                "unknown": [self.prog.display(each) for each in others if old in (text := self.prog.read(each))
                            and old in lex(text, self.prog.language.symbols).words]}

    def meets(self, family: set[tuple], old: str, name: str) -> bool:
        """Whether something can be hidden by what gets a name, or hide it. A member only meets one of a type that its
        own inherits from or that inherits from it."""
        types = {(module, label.rpartition(".")[0]) for _, module, label in family}
        if any(not type or label in self.types(module) for _, module, label in family
               for type in (label.rpartition(".")[0],)):
            return True
        above = set().union(*(line for type, line in self.lines(old, self.sources(old)) if type in types))
        return any(type in above or line & types for type, line in self.lines(name, self.sources(name)))

    def differs(self, path: str, declared: dict, family: set[tuple], places: list[tuple], having: list[tuple],
                old: str, name: str) -> str:
        """What a new name breaks: the first error that the program gets, wherever it is, or else the first place that
        means something else then. That can be one that gets the name, or one that has had it before. Nothing else can
        change, so only the declarations with one of these places are checked."""
        texts, before, named, errors, other = {}, {}, [], [], ""
        for each, start, _ in reversed(places):
            text = texts.get(each) or self.prog.read(each)
            texts[each] = text[:start] + name + text[start + len(old):]
        if all(scope == "global" for scope, *_ in family):
            if self.meets(family, old, name):
                having = [*having, *(each[:2] for each in self.having(self.reach(family, name, alone=False), name))]
        elif f'"{old}"' in json.dumps(declared["declares"]):  # a call can name a parameter
            whole = {("global", self.query(("module", path)), declared["label"])}
            named = [(*each[:2], ()) for each in self.having(self.reach(whole, old), old)
                     if "Arguments" in each[1]["mentions"]]
        for each, one, words in self.counted("checks declaration {} of {}", [
                *named, *((*each, (old, name)) for each in having)]):
            wrong, said = self.told(each, one, words)
            meant = [(*of, label[:-len(old)] + name if (*of, label) in family else label)
                     for *of, label in said.values()]
            number = self.query(("parse", each))["declarations"].index(one)
            before[each, number] = words, [error[:2] for error in wrong], meant
        alone = {tuple(error[:2]) for each in texts for error in self.query(("diagnostics", each, True))}
        with self.prog.instead(texts):
            for each in sorted(texts):
                errors += [error for error in self.query(("diagnostics", each, True)) if tuple(error[:2]) not in alone]
            for (each, number), (words, wrong, meant) in self.counted(
                    "checks declaration {} of {} with the new name", sorted(before.items()) if not errors else []):
                one = (parsed := self.query(("parse", each)))["declarations"][number]
                found, said = self.told(each, one, words)
                errors += self.prog.format_diags(each, parsed, [
                    (one["label"], one["n"], *error) for error in found if error[:2] not in wrong])
                for (start, place), was in zip(said.items(), meant):
                    if place != was and not other:
                        at = self.place(each, start, name)
                        new, last = (self.whose(each, one, what) for what in (place, was))
                        other = f"{at['path']}:{at['line']}: '{name}' would mean {new} and not {last}"
        return next((f"{file}:{line}: {message}" for file, line, _, _, message in errors), other)

    def told(self, path: str, declared: dict, words: tuple) -> tuple[list, dict[int, tuple]]:
        """The errors of a declaration, and what it means by some words, by where they start."""
        facts = self.decl_facts(path, declared)
        return facts["errors"], {each.start: meaning(each.place) for each in sorted(self.names(path, declared, facts))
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
