"""What an editor shows at a place in a text: the type of what is there and where it is declared, what else can stand
there, and the parameters of the call around it.

All of it comes from the check of the one declaration that the place is in. What a check says about each token is kept
under the check's key, so it stays right when the declaration moves. For what can stand at the cursor, the name
there is replaced by one that nothing has. The checker looks that up like any other, and ends when it does: it then
knows the variables around it, or the type that it's looked for in.
"""

import json
import re
from collections.abc import Iterable, Iterator
from typing import NamedTuple

from . import bounds, ownership, rules
from .lexer import location
from .loader import TYPE, Type
from .lowering import located
from .parser import LEAF, MANY, NODE
from .reader import LITERAL
from .reading import Reading
from .recovery import collect_facts, described, extract_doc, fmt_sig, left_out, offset_of, tok_span
from .symbol_table import CheckError, Local, SymbolTable, Types, UserType, Word, usable
from .types import Checker

KEPT = 64  # the declarations of which it keeps what their checks say
SOUGHT = "sought__"  # the name at the cursor
TRIES = 9  # how many statements of a declaration are left out because of an error


class Reached(Exception):
    """The checker has come to the name at the cursor. It has the variables that there are, or for a member the table of
    the check, the type that has the member, and whether that type itself is named there and not a value of it."""


class Seeking(SymbolTable):
    def local(self, word: Word) -> Local | None:
        if word.text == SOUGHT:
            raise Reached([each for scope in reversed(self.scopes) for (_, number), each in scope.items()
                           if number == word.expansion.number])
        return super().local(word)


class Seeker(Checker):
    def member(self, core, parameter, word: Word):
        if word.text == SOUGHT:
            type, _, _, other, _ = self.owner_of(core, parameter, word)
            raise Reached(self.table, type, other is not None and other.takes == "TypeName")
        return super().member(core, parameter, word)


class Name(NamedTuple):
    """A part of a text that a check says something about: see collect_facts. `written` is whether it's the name of what
    it means, and not a symbol that calls that, and `declares` whether that is declared there."""
    start: int
    end: int
    type: str
    detail: str
    place: tuple
    kind: str
    written: bool
    declares: bool


class Places:
    """The part of the workspace that answers questions about a place."""

    def __init__(self):
        self.facts_cache: dict[str, dict] = {}
        self.last: tuple[dict | None, Types | None] = None, None

    def checked(self, tree: list, start) -> tuple[list[CheckError], object]:
        """Checks what has no error in a declaration: each error, and what `start` gives without those statements. What
        is only wrong because one of them is left out is no error: a name that it declares, or a missing result."""
        errors, gone, language = [], [], self.prog.language
        for _ in range(TRIES):
            self.prog.engine.pause()
            try:
                return errors, start(tree)
            except CheckError as error:
                name = json.dumps(error.word.text)
                out = None if error.word.text == SOUGHT else left_out(language, tree, located(error)[0])
                if not gone or error.word.text == SOUGHT or out and (
                        error.named or not any(name in each for each in gone)):
                    errors.append(error)
                if out is None:
                    break
                gone.append(json.dumps(out))
        return errors, None

    def table(self, job: dict, kind: type[SymbolTable] = SymbolTable) -> SymbolTable:
        """What a check knows of the program. The functions of a type mostly reach the same types, so those of the last
        check are taken again if they're the same: they are much of what a check costs."""
        types = self.last[1] if self.last[0] == job["types"] else Types(self.prog.language, job["types"])
        types.facts, types.deriving, self.last = None, set(), (job["types"], types)
        return kind(self.prog.language, job, types)

    def decl_facts(self, real: str, declared: dict) -> dict:
        """What the check of a declaration says about its tokens, and the errors in its statements."""
        if (job := self.prog.check_of(real, declared)) is None:
            return {"names": [], "captures": [], "errors": []}
        if (known := self.facts_cache.pop(job.key, None)) is None:
            def start(tree: list) -> dict:
                checker = Checker(self.prog.language, self.table(job.input), self.prog.target)
                checked = checker.declaration(tree)
                rules.check(checker, checked)
                ownership.check(checker, checked)
                bounds.check(checker, checked)
                return collect_facts(self.prog.language, checker, checked, self.labels)

            errors, found = self.checked(json.loads(job.input["tree"]), start)
            known = {**(found or {"names": [], "captures": []}), "errors": [*map(located, errors)]}
            known["names"] += self.types_in(real, json.loads(job.input["tree"]))
            if len(self.facts_cache) >= KEPT:
                del self.facts_cache[next(iter(self.facts_cache))]
        self.facts_cache[job.key] = known  # as the last one
        return known

    def types_in(self, path: str, tree: list) -> Iterator[tuple]:
        """The types that a declaration names, also inside of other types. The checker only knows the whole of those."""
        visible, patterns, nodes = self.query(("types", path)) or {}, self.prog.language.grammar.patterns, [tree]
        for node in nodes:  # which grows
            inner = node[-1] if node[0] in (NODE, MANY) else ()
            nodes += inner
            for each in inner if node[0] == NODE and patterns[node[1]][0].kind == TYPE else ():
                if each[0] == LEAF and each[2] in visible:
                    yield each[1], each[2], each[2], ("global", visible[each[2]][1], each[2]), "TypeName"

    def names(self, path: str, declared: dict, facts: dict | None = None) -> Iterator[Name]:
        """What is known about a declaration's tokens, by `decl_facts`. Its own name comes first, without a check."""
        made, tokens, label = declared["declares"], self.prog.tokens(path), declared["label"]
        if made.get("derived") or declared.get("implicit"):
            return
        own, kind, at = [], made.get("kind"), made.get("token") if made["name"] else None
        if at is not None:
            said = described(self.prog.language, made, label, made["labels"]) if kind == "Function" else ""
            own = [(at, said, said, ("global", self.query(("module", path)), label), kind)]
        for found in (lambda: own, lambda: (facts or self.decl_facts(path, declared))["names"]):
            for token, type, detail, place, kind in found():
                if (span := tok_span(declared, tokens, token)) is None:
                    continue
                scope, of, name = place or ("", None, "")
                first = tok_span(declared, tokens, of) if scope == "local" else span  # a loop's own variable has none
                written = first and tokens.source[slice(*span)] == tokens.source[slice(*first)] == last_of(name)
                yield Name(*span, type, detail, place, kind, bool(written), token in (of, at) or (
                    made.get("kind") == "TypeName" and name.rpartition(".")[0] == label))

    def declaration(self, module: str | None, label: str, n: int = 0) -> tuple[str, dict] | None:
        """A file and its declaration with a label, or that of the type with a member of this name."""
        path = self.query(("table",))["names"].get(module)
        found = path and self.query(("parse", path))
        known = {(each["label"], each["n"]): each for each in found["declarations"]} if found else {}
        each = known.get((label, n)) or known.get((label.rpartition(".")[0], 0))
        return each and (path, each)

    def labels(self, function: dict) -> Iterable[str]:
        """The names of a function's parameters. A checked declaration knows them only where it uses them."""
        if (found := self.declaration(function.get("module"), function["name"], function.get("n", 0))) is None:
            return function.get("labels", ())
        made = found[1]["declares"]
        return next((each["labels"] for each in made.get("variant_functions", ())
                     if each["name"] == last_of(function["name"])), made["labels"])

    @staticmethod
    def around(reading: Reading, offset: int) -> dict | None:
        """The smallest declaration around a place, or else the last one that starts before it."""
        starts, ends, found = reading.tokens.starts, reading.tokens.ends, []
        for number, each in enumerate(reading.declarations):
            if not each.get("implicit") and (start := starts[each["first"]]) <= offset:
                end = ends[max(each["first"], each["end"] - 1)]
                found.append((end < offset, end - start if end >= offset else -number, number))
        return reading.declarations[min(found)[2]] if found else None

    def here(self, path: str, line: int, column: int) -> tuple[str, Reading, dict, list[Name]] | None:
        """The file, its reading and the declaration at a place, and what is known there, the smallest first."""
        real = self.norm(path)
        if not (self.query(("module", real)) and self.query(("parse", real))):  # no module: a file for another system
            return None
        reading = self.prog.reading(real)
        offset = offset_of(reading.source, line, column)
        declared = self.around(reading, offset)
        return declared and (real, reading, declared, sorted(
            (each for each in self.names(real, declared) if each.start <= offset <= each.end),
            key=lambda each: (offset == each.end, each.end - each.start, not each.place)))

    def hover(self, path: str, line: int, column: int) -> dict | None:
        real, reading, _, names = self.here(path, line, column) or (None, None, None, ())
        if (name := next((each for each in names if each.detail), None)) is None:
            return None
        place = self.definition(path, line, column)
        return {"type": name.type, "symbol": last_of(name.place[2]) if name.place else "", "detail": name.detail,
                "doc": extract_doc(self.prog.read(self.norm(place["path"])), place["line"]) if place else "",
                "range": [*location(reading.source, name.start), *location(reading.source, name.end)]}

    def place(self, path: str, offset: int, symbol: str) -> dict:
        line, column = location(self.prog.read(path), offset)
        return {"path": self.prog.display(path), "line": line, "column": column, "symbol": symbol}

    def definition(self, path: str, line: int, column: int) -> dict | None:
        real, reading, declared, names = self.here(path, line, column) or (None, None, None, ())
        if (name := next((each for each in names if each.place), None)) is None:
            return None
        scope, of, label = name.place
        if scope == "local":
            span = tok_span(declared, reading.tokens, of)
            return span and self.place(real, span[0], label)
        if (found := self.declaration(of, label)) is None:
            return None
        found = found[0], next((each for each in self.query(("parse", found[0]))["declarations"] if (  # an operator's
            each["label"] == label and described(self.prog.language, each["declares"], label,
                                                 each["declares"]["labels"]) == name.detail)), found[1])
        start = next((each.start for each in self.names(*found) if each.declares and each.place == name.place),
                     self.prog.starts(found[0])[found[1]["first"]])
        return self.place(found[0], start, last_of(label))

    def doc(self, module: str, name: str, n: int = 0) -> str:
        """The doc comment of a declaration."""
        if (found := self.declaration(module, name, n)) is None:
            return ""
        source = self.prog.read(found[0])
        return extract_doc(source, location(source, self.prog.starts(found[0])[found[1]["first"]])[0])

    # What a debugger shows

    def variables(self, path: str, line: int) -> dict | None:
        """The variables that the function around a line declares, each with its type and line and whether the caller
        gives it, and the names of those that each function value in it takes along."""
        if (found := self.here(path, line + 1, 0)) is None:
            return None
        real, reading, declared, _ = found
        return {"captures": self.decl_facts(real, declared)["captures"], "variables": [
            {"name": each.place[2], "type": each.type, "given": each.kind == "Argument",
             "line": location(reading.source, each.start)[0]}
            for each in self.names(real, declared) if each.declares and each.place[0] == "local"]}

    def cases(self, module: str, name: str) -> list[dict]:
        """The values of an enum, each with its number and the names of what it carries."""
        path = self.query(("table",))["names"].get(module)
        found = path and self.query(("signatures", path))["types"].get(name) or {}
        return [{"name": case, "number": number, "labels": [
            label for made in found["functions"].get(case, ()) for label in made["labels"]]}
            for case, number in (found.get("variants") or {}).items()]

    # What can stand at the cursor

    def sought(self, real: str, start: int, end: int) -> tuple[Reading, Reached | CheckError | None] | None:
        """What the checker knows where a text has a name, which can be empty: it ends there, or with an error about
        that name, or doesn't come to it. In a comment or a string there is nothing."""
        last, language = self.prog.reading(real), self.prog.language
        before, after = last.source[:start], last.source[end:]
        # A word alone on its line starts a statement. With the next line it could be the type of a variable.
        alone = not after.partition("\n")[0].strip() and before.rstrip(" \t").endswith("\n") and (
            before.rstrip().endswith((";", "{", "}")))
        reading = Reading(language, before + SOUGHT + ";" * alone + after, last)
        if reading.tokens.text(reading.token_at(start)) != SOUGHT:
            return None
        declared = self.around(reading, start)
        if not (job := declared and self.prog.check_of(real, declared)):
            return reading, None
        try:
            errors, _ = self.checked(json.loads(declared["tree"]), lambda tree: Seeker(
                language, self.table(job.input, Seeking), self.prog.target).declaration(tree))
        except Reached as found:
            return reading, found
        return reading, next((each for each in errors if each.word.text == SOUGHT), None)

    def completions(self, path: str, line: int, column: int) -> list[dict]:
        real, items = self.norm(path), {}
        if self.query(("module", real)) is None:
            return []
        source, spell = self.prog.read(real), self.prog.language.spell
        at = offset_of(source, line, column)
        first = source.rfind("\n", 0, at) + 1
        start, end = first + re.search(r"\w*$", source[first:at]).start(), re.compile(r"\w*").match(source, at).end()
        for name, kind, detail in self.offered(real, source, start, end):
            if name in items or not name.startswith(source[start:at]) or not name.isidentifier():
                continue
            items[name] = {"label": name, "kind": kind, "detail": detail}
            if kind == "Function":
                one, *more = detail
                items[name] |= {"of": [one["module"], one["name"], one["n"]]} | (
                    {"kind": "Property", "detail": spell(one["result"])} if one.get("accessor") else
                    {"detail": fmt_sig(self.prog.language, name, one["parameters"], one["result"], self.labels(one))
                     + f" (+{len(more)})" * bool(more)})
        return [*items.values()]

    def offered(self, real: str, source: str, start: int, end: int) -> Iterator[tuple[str, str, str | list[dict]]]:
        """What a name can be, the nearest first: each with its kind, and what the editor shows beside it or the
        functions of that name."""
        table, scope = self.query(("table",)), self.query(("scope", real)) or {"visible": []}
        if source[:start].endswith("@"):
            for path in [real, *scope["visible"]]:
                yield from ((word, "Annotation", f"@{word}") for word in self.query(("annotations", path)) or ())
        elif sought := self.sought(real, start, end):
            reading, found = sought
            known, *member = found.args if isinstance(found, Reached) else ([],)
            if words := self.written(source[:start]):
                yield from ((word, "keyword", "") for word in words)
            elif named := next((each for each, *_ in reading.parsed["imports"] if SOUGHT in each), None):
                before = named.partition(SOUGHT)[0]
                yield from ((each[len(before):].partition(".")[0], "Module", each) for each in sorted(table["names"])
                            if each.startswith(before))
            elif member:
                yield from self.members(known, *member)
            else:
                if isinstance(found, Reached):
                    yield from ((label, "Argument", f"{label} =") for function in self.callee(real, start)[0]
                                for label in self.labels(function))
                if not isinstance(found, CheckError):  # which says that only a type can be there
                    yield from self.values(real, known, [real, *scope["visible"]], table)
                yield from ((name, "TypeName", name) for name in sorted(self.query(("types", real)) or ()))
                yield from ((word, "keyword", "") for word in sorted(self.prog.language.keywords))

    def written(self, before: str) -> list[str]:
        """The words that the language itself has after the word and the symbol at the end of a text."""
        last = re.search(r"(\w+)\s*(\W)\s*$", before[-200:])
        parts = [each.parts for each, *_ in self.prog.language.grammar.patterns] if last else ()
        return sorted({third[1] for each in parts for first, second, third in zip(each, each[1:], each[2:])
                       if (first, second, third[0]) == ((LITERAL, last[1]), (LITERAL, last[2]), LITERAL)})

    def members(self, table: SymbolTable, type: Type | None, itself: bool) -> Iterator[tuple]:
        """The members of a type that can be used here: of the type itself, or of a value of it."""
        for each in [type, *table.types.inherited(type.name)] if isinstance(type, UserType) else ():
            def usable(name: str, access: str) -> bool:
                return table.hidden(None, name, access, each.shape["package"], each.name) is None

            cases = each.shape.get("variants") or ()
            for name, (field, access, *_) in sorted({**each.static_fields, **each.fields}.items()):
                if itself == (name in cases or name in each.static_fields) and usable(name, access):
                    yield name, "Field", self.prog.language.spell(field)
            for name, overloads in sorted(each.functions.items()):
                if own := [one for one in overloads if one["object"] != itself and usable(name, one["access"])]:
                    yield name, "Function", own

    def values(self, real: str, known: list[Local], visible: list[str], table: dict) -> Iterator[tuple]:
        """The variables around a place, and the variables and functions of the modules that its file can name."""
        spell = self.prog.language.spell
        yield from ((each.text, "Variable", spell(each.type)) for each in known)
        yield from ((name, "Variable", spell(each["type"])) for name, each in sorted(
            (self.query(("variables", real)) or {}).items()))
        for path in visible:
            found = (self.query(("signatures", path)) or {"functions": {}})["functions"]
            yield from ((name, "Function", [{**each, "module": table["modules"][path]} for each in overloads])
                        for name, overloads in sorted(found.items()) if usable(table, real, path, overloads[0]))

    # Calls

    def callee(self, real: str, offset: int) -> tuple[list[dict], int, str]:
        """The functions that the call around a place can mean, which of its arguments the place is in, and the name of
        that argument if it's written."""
        reading, depth, commas = self.prog.reading(real), 0, []
        tokens = reading.tokens
        at = reading.token_at(offset - 1)
        while at > 0 and (depth or tokens.text(at) not in ("(", "{", "}", ";", "[")):
            text = tokens.text(at)
            depth += (text in (")", "]", "}")) - (text in ("(", "[", "{"))
            commas += [at] if text == "," and not depth else []
            at -= 1
        called = re.search(r"(\w+)\s*(<[\w\s<>,.?]*>)?\s*$", tokens.source[:tokens.starts[at]][-200:])
        if tokens.text(at) != "(" or called is None:
            return [], 0, ""
        named = re.match(r"\s*(\w+)\s*=(?!=)", tokens.source[tokens.ends[[*commas, at][0]]:])
        first = max(0, tokens.starts[at] - 200)
        _, found = self.sought(real, first + called.start(1), first + called.end(1)) or (None, None)
        functions = next((each for name, _, each in self.members(*found.args) if name == called[1]), []) if (
            isinstance(found, Reached) and len(found.args) > 1) else self.query(("names", real, called[1])) or []
        return functions, len(commas), named[1] if named else ""

    def arguments(self, path: str, line: int, column: int) -> dict | None:
        """The signatures of the function that is called around a place, the one that fits the arguments so far, and
        which of its parameters the place is for."""
        real, spell, found = self.norm(path), self.prog.language.spell, []
        if self.query(("module", real)) is None:
            return None
        functions, number, named = self.callee(real, offset_of(self.prog.read(real), line, column))
        for each in functions:
            labels = [*self.labels(each)] or [""] * len(each["parameters"])
            parameters = [f"{spell(type)} {label}".rstrip() for type, label in zip(each["parameters"], labels)]
            found.append({"label": f"{last_of(each['name'])}({', '.join(parameters)})", "result": spell(each["result"]),
                          "parameters": parameters, "names": labels})
        fits = [at for at, each in enumerate(found) if (
            named in each["names"] if named else number < max(1, len(each["parameters"])))]
        active = fits[0] if fits else 0
        return {"signatures": found, "active": active,
                "argument": found[active]["names"].index(named) if named and fits else number} if found else None


def last_of(label: str) -> str:
    """The name in the label of a declaration."""
    return label.rpartition(".")[2]
