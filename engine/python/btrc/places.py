"""What an editor shows at a place in a text: the type of what is there and where it is declared, what else can stand
there, and the parameters of the call around it.

All of it comes from the check of the one declaration that the place is in. `facts` keeps what a check says about each
token under the check's key, so it stays right when the declaration moves. For what can stand at the cursor, the name
there is replaced by one that nothing has. The checker looks that up like any other, and ends when it does: it then
knows the variables around it, or the type that it's looked for in.
"""

import json
from collections.abc import Iterable

from . import bounds, ownership, rules
from .lexer import NAME, location
from .loader import Type, split
from .lowering import located
from .reading import Reading
from .recovery import collect_facts, extract_doc, fmt_sig, left_out, offset_of, tok_span
from .symbol_table import CheckError, Local, SymbolTable, UserType, Word
from .types import Checker

KEPT = 64  # the declarations of which it keeps the facts
SOUGHT = "sought__"  # the name at the cursor
TRIES = 9  # how many statements of a declaration are left out because of an error


class Reached(Exception):
    """The checker has come to the name at the cursor: the variables that it could be, or the type that it's a member
    of, with whether the type itself is named there or a value of it."""

    def __init__(self, variables: dict[str, Local], type: Type | None = None, itself: bool = False):
        super().__init__()
        self.variables, self.type, self.itself = variables, type, itself


class Seeking(SymbolTable):
    itself = False

    def local(self, word: Word) -> Local | None:
        if word.text == SOUGHT:
            raise Reached({text: each for scope in self.scopes for (text, number), each in scope.items()
                           if number == word.expansion.number})
        return super().local(word)

    def member(self, type: Type, word: Word, *rest, **named) -> tuple:
        if word.text == SOUGHT:
            raise Reached({}, type, self.itself)
        return super().member(type, word, *rest, **named)

    def component(self, core, type: Type, word: Word) -> str:
        if word.text == SOUGHT:
            raise Reached({}, type)
        return super().component(core, type, word)


class Seeker(Checker):
    def member(self, core, parameter, word: Word):
        if word.text == SOUGHT:
            of = str(parameter.annotation("memberOf").values[0])
            self.table.itself = any(each.name == of and each.takes == "TypeName" for each in core.feature.parameters)
        return super().member(core, parameter, word)


class Places:
    """The part of the workspace that answers questions about a place."""

    def __init__(self):
        self.facts_cache: dict[str, dict] = {}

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

    def decl_facts(self, real: str, declared: dict) -> dict:
        """What the check of a declaration says about each of its tokens, and the errors in its statements."""
        nothing = {"hovers": [], "defs": [], "locals": [], "captures": [], "errors": []}
        if (job := self.prog.check_of(real, declared)) is None:
            return nothing
        if (known := self.facts_cache.pop(job.key, None)) is None:
            def start(tree: list) -> dict:
                checker = Checker(self.prog.language, SymbolTable(self.prog.language, job.input), self.prog.target)
                checked = checker.declaration(tree)
                rules.check(checker, checked)
                ownership.check(checker, checked)
                bounds.check(checker, checked)
                return collect_facts(self.prog.language, checker, checked, self.labels)

            errors, found = self.checked(json.loads(job.input["tree"]), start)
            known = {**(found or nothing), "errors": [*map(located, errors)]}
            if len(self.facts_cache) >= KEPT:
                del self.facts_cache[next(iter(self.facts_cache))]
        self.facts_cache[job.key] = known  # as the last one
        return known

    def labels(self, function: dict) -> Iterable[str]:
        """The names of a function's parameters. A checked declaration knows them only where it uses them."""
        found = self.declared(function)
        return found.get("labels", ()) if found else function.get("labels", ())

    def declared(self, function: dict) -> dict | None:
        """The signature of a function as its module has it."""
        path = self.query(("table",))["names"].get(function.get("module"))
        found = self.query(("signatures", path)) if path else None
        named = [one["functions"].get(function["name"].rpartition(".")[2], ())
                 for one in (found, *found["types"].values())] if found else []
        return next((each for row in named for each in row if all(
            each.get(part) == function.get(part) for part in ("name", "n"))), None)

    @staticmethod
    def around(reading: Reading, offset: int) -> dict | None:
        """The smallest declaration around a place, or else the last one that starts before it."""
        starts, ends, found = reading.tokens.starts, reading.tokens.ends, []
        for number, each in enumerate(reading.declarations):
            if not each.get("implicit") and (start := starts[each["first"]]) <= offset:
                end = ends[max(each["first"], each["end"] - 1)]
                found.append((end < offset, end - start if end >= offset else -number, number))
        return reading.declarations[min(found)[2]] if found else None

    def declared_at(self, path: str, line: int, column: int) -> tuple[str, Reading, int, dict] | None:
        """The file, its reading, the offset and the declaration at a place."""
        real = self.norm(path)
        if not (self.query(("module", real)) and self.query(("parse", real))):  # no module: a file for another system
            return None
        reading = self.prog.reading(real)
        offset = offset_of(reading.source, line, column)
        declared = self.around(reading, offset)
        return declared and (real, reading, offset, declared)

    def spot(self, path: str, line: int, column: int, facts: str) -> tuple | None:
        """The smallest of a declaration's `facts` at a place in a file: the file's path, its reading, the declaration,
        and where the fact starts and ends with the rest of it."""
        if (found := self.declared_at(path, line, column)) is None:
            return None
        real, reading, offset, declared = found
        hits = [(*span, *rest) for token, *rest in self.decl_facts(real, declared)[facts]
                if (span := tok_span(declared, reading.tokens, token)) and span[0] <= offset <= span[1]]
        hits.sort(key=lambda hit: (not hit[0] <= offset < hit[1], hit[1] - hit[0], not any(hit[3:4])))
        return (real, reading, declared, hits[0]) if hits else None

    def hover(self, path: str, line: int, column: int) -> dict | None:
        if (found := self.spot(path, line, column, "hovers")) is None:
            return None
        _, reading, _, (start, end, type, symbol, detail) = found
        place = self.definition(path, line, column)
        return {"type": type, "symbol": symbol, "detail": detail or type,
                "doc": extract_doc(self.prog.read(self.norm(place["path"])), place["line"]) if place else "",
                "range": [*location(reading.source, start), *location(reading.source, end)]}

    def place(self, path: str, source: str, offset: int, symbol: str) -> dict:
        line, column = location(source, offset)
        return {"path": self.prog.display(path), "line": line, "column": column, "symbol": symbol}

    def definition(self, path: str, line: int, column: int) -> dict | None:
        if (found := self.spot(path, line, column, "defs")) is None:
            return None
        real, reading, declared, (_, _, (scope, *named), _) = found
        if scope == "local":
            span = tok_span(declared, reading.tokens, named[0])
            return span and self.place(real, reading.source, span[0], named[1])
        return self.declaration_of(*named)

    def declaration_of(self, module: str, owner: str, name: str) -> dict | None:
        """Where a module declares something: `owner` is the label of its declaration, or that of the type with a field
        `name`."""
        path = self.query(("table",))["names"].get(module)
        if not path or not (parsed := self.query(("parse", path))):
            return None
        source, starts = self.prog.read(path), self.prog.starts(path)
        for each in parsed["declarations"]:
            made = each["declares"]
            if each["label"] != (name if owner == name else owner) or made.get("derived") or "memberwise" in made:
                continue
            field = name and owner != name and made.get("kind") == "TypeName" and any(
                known == name for known, *_ in made["fields"])
            token = 0 if field else each["tokens"][made["token"]] if each["tokens"] else made["token"]
            return self.place(path, source, starts[min(each["first"] + token, len(starts) - 1)], name or owner)
        return None

    # What a debugger shows

    def variables(self, path: str, line: int) -> dict | None:
        """The variables that the function around a line declares, each with its type and line and whether the caller
        gives it, and the names of those that each function value in it takes along."""
        if (found := self.declared_at(path, line + 1, 0)) is None:
            return None
        real, reading, _, declared = found
        facts = self.decl_facts(real, declared)
        return {"captures": facts["captures"], "variables": [
            {"name": name, "type": type, "given": given, "line": location(reading.source, span[0])[0]}
            for token, name, type, given in facts["locals"] if (span := tok_span(declared, reading.tokens, token))]}

    def cases(self, module: str, name: str) -> list[dict]:
        """The values of an enum, each with its number and the names of what it carries."""
        path = self.query(("table",))["names"].get(module)
        found = path and self.query(("signatures", path))["types"].get(name) or {}
        return [{"name": case, "number": number, "labels": [
            label for made in found["functions"].get(case, ()) for label in made["labels"]]}
            for case, number in (found.get("variants") or {}).items()]

    # What can stand at the cursor

    def sought(self, real: str, start: int, end: int) -> (
            tuple[Reading, Reached | CheckError | None, SymbolTable] | None):
        """What the checker knows where a text has a name, which can be empty: it ends there, or with an error about
        that name, or doesn't come to it. In a comment or a string there is nothing."""
        last = self.prog.reading(real)
        before, after = last.source[:start], last.source[end:]
        # A word alone on its line starts a statement. With the next line it could be the type of a variable.
        alone = not after.partition("\n")[0].strip() and before.rstrip(" \t").endswith("\n") and (
            before.rstrip().endswith((";", "{", "}")))
        reading = Reading(self.prog.language, before + SOUGHT + ";" * alone + after, last)
        token = reading.token_at(start)
        if reading.tokens.text(token) != SOUGHT:
            return None
        declared = self.around(reading, start)
        job = declared and self.prog.check_of(real, declared)
        if not job:
            return reading, None, None
        table = None

        def begin(tree: list):
            nonlocal table
            table = Seeking(self.prog.language, job.input)
            Seeker(self.prog.language, table, self.prog.target).declaration(tree)

        try:
            errors, _ = self.checked(json.loads(declared["tree"]), begin)
        except Reached as found:
            return reading, found, table
        return reading, next((each for each in errors if each.word.text == SOUGHT), None), table

    def completions(self, path: str, line: int, column: int) -> list[dict]:
        real = self.norm(path)
        if self.query(("module", real)) is None:
            return []
        source, items = self.prog.read(real), {}
        end = start = offset_of(source, line, column)
        while start and (source[start - 1].isalnum() or source[start - 1] == "_"):
            start -= 1
        typed = source[start:end]
        while end < len(source) and (source[end].isalnum() or source[end] == "_"):
            end += 1

        def add(name: str, kind: str, detail: str, of: dict | None = None) -> None:
            if name.startswith(typed) and name.isidentifier() and name not in items:
                items[name] = {"label": name, "kind": kind, "detail": detail} | (
                    {"of": [of["module"], of["name"], of["n"]]} if of else {})

        def add_function(name: str, overloads: list[dict]) -> None:
            if not name.startswith(typed) or name in items:
                return None
            first = overloads[0]
            if first.get("accessor"):
                return add(name, "Property", self.prog.language.spell(first["result"]), first)
            more = f" (+{len(overloads) - 1})" * (len(overloads) > 1)
            return add(name, "Function", fmt_sig(self.prog.language, name, first["parameters"], first["result"],
                                                 self.labels(first)) + more, first)

        if source[:start].endswith("@"):
            self.add_annotations(real, add)
            return [*items.values()]
        if (sought := self.sought(real, start, end)) is None:
            return []
        reading, found, table = sought
        if named := next((each for each, *_ in reading.parsed["imports"] if SOUGHT in each), None):
            before = named.partition(SOUGHT)[0]
            for each in sorted(self.query(("table",))["names"]):
                if each.startswith(before):
                    add(each[len(before):].partition(".")[0], "Module", each)
        elif isinstance(found, Reached) and found.type is not None:
            self.add_members(found, table, add, add_function)
        else:
            self.add_names(real, found, start, add, add_function)
        return [*items.values()]

    def add_annotations(self, real: str, add) -> None:
        scope = self.query(("scope", real)) or {"visible": []}
        for path in [real, *scope["visible"]]:
            for word in sorted(self.query(("annotations", path)) or ()):
                add(word, "Annotation", f"@{word}")

    def add_members(self, found: Reached, table: SymbolTable, add, add_function) -> None:
        """The members of a type that can be used here: of the type itself, or of a value of it."""
        type = found.type
        for each in [type, *table.types.inherited(type.name)] if isinstance(type, UserType) else ():
            def usable(name: str, access: str) -> bool:
                return table.hidden(None, name, access, each.shape["package"], each.name) is None

            for name, (field, access, *_) in sorted((each.static_fields if found.itself else each.fields).items()):
                if usable(name, access):
                    add(name, "Field", self.prog.language.spell(field))
            for name, overloads in sorted(each.functions.items()):
                own = [one for one in overloads if one["object"] != found.itself and usable(name, one["access"])]
                if own:
                    add_function(name, own)

    def add_names(self, real: str, found: Reached | CheckError | None, start: int, add, add_function) -> None:
        """What a name that stands alone can be: a parameter of the call around it, a variable, a function, a type or a
        word of the language. An error says that only a type can be there."""
        language, anything = self.prog.language, not isinstance(found, CheckError)
        if anything:
            for function in self.callee(real, start)[0] if isinstance(found, Reached) else ():
                for label in self.labels(function):
                    add(label, "Argument", f"{label} =")
            for name, each in reversed((found.variables if found else {}).items()):
                add(name, "Variable", language.spell(each.type))
            for name, each in sorted((self.query(("variables", real)) or {}).items()):
                add(name, "Variable", language.spell(each["type"]))
            scope = self.query(("scope", real)) or {"visible": []}
            for path in [real, *scope["visible"]]:
                found = self.query(("signatures", path)) or {"functions": {}}
                module = self.query(("module", path))
                for name, overloads in sorted(found["functions"].items()):
                    if path == real or overloads[0]["access"] == "public" or self.is_own(path):
                        add_function(name, [{**each, "module": module} for each in overloads])
        for name in sorted(self.query(("types", real)) or ()):
            add(name, "TypeName", name)
        for word in sorted(language.keywords):
            add(word, "keyword", "")

    def is_own(self, path: str) -> bool:
        """Whether a file is one of the package itself."""
        table = self.query(("table",))
        return table["owner"][path] == len(table["packages"]) - 1

    # Calls

    def callee(self, real: str, offset: int) -> tuple[list[dict], int, str]:
        """The functions that the call around a place can mean, which of its arguments the place is in, and the name of
        that argument if it's written."""
        reading, depth, number = self.prog.reading(real), 0, 0
        tokens = reading.tokens
        at = last = reading.token_at(offset - 1)
        while at >= 0 and (depth or tokens.text(at) not in ("(", "{", "}", ";", "[")):
            text = tokens.text(at)
            depth += (text in (")", "]", "}")) - (text in ("(", "[", "{"))
            if text == "," and not depth:
                number, last = number + 1, at if not number else last
            at -= 1
        if at < 1 or tokens.text(at) != "(":
            return [], 0, ""
        first = last + 1 if number else at + 1
        named = tokens.text(first) if first + 1 < len(tokens.kinds) and tokens.text(first + 1) == "=" else ""
        at -= 1
        if tokens.text(at) == ">":  # the type arguments of the call
            depth = 1
            while at and depth:
                at -= 1
                depth += (tokens.text(at) == ">") - (tokens.text(at) == "<")
            at -= 1
        if at < 0 or tokens.kinds[at] != NAME:
            return [], 0, ""
        name, sought = tokens.text(at), self.sought(real, tokens.starts[at], tokens.ends[at])
        found = sought and sought[1]
        if isinstance(found, Reached) and found.type is not None:
            table, type = sought[2], found.type
            chain = [type, *table.types.inherited(type.name)] if isinstance(type, UserType) else []
            return next((each.functions[name] for each in chain if name in each.functions), []), number, named
        return self.query(("names", real, name)) or [], number, named

    def arguments(self, path: str, line: int, column: int) -> dict | None:
        """The signatures of the function that is called around a place, the one that fits the arguments so far, and
        which of its parameters the place is for."""
        real = self.norm(path)
        if self.query(("module", real)) is None:
            return None
        functions, number, named = self.callee(real, offset_of(self.prog.read(real), line, column))
        if not functions:
            return None
        language, found = self.prog.language, []
        for each in functions:
            labels = [*self.labels(each)] or [""] * len(each["parameters"])
            parameters = [f"{language.spell(type)} {label}".rstrip() for type, label in zip(each["parameters"], labels)]
            name = split(each["name"])[0].rpartition(".")[2]
            found.append({"label": f"{name}({', '.join(parameters)})", "result": language.spell(each["result"]),
                          "parameters": parameters, "names": labels,
                          "of": [each["module"], each["name"], each["n"]]})
        fits = [at for at, each in enumerate(found) if (
            named in each["names"] if named else number < max(1, len(each["parameters"])))]
        active = fits[0] if fits else 0
        return {"signatures": found, "active": active,
                "argument": found[active]["names"].index(named) if named and fits else number}

    def doc(self, module: str, name: str, n: int = 0) -> str:
        """The doc comment of a declaration."""
        path = self.query(("table",))["names"].get(module)
        parsed = path and self.query(("parse", path))
        each = next((each for each in (parsed or {}).get("declarations", ()) if (
            each["label"], each["n"]) == (name, n)), None)
        if each is None:
            return ""
        source = self.prog.read(path)
        return extract_doc(source, location(source, self.prog.starts(path)[each["first"]])[0])
