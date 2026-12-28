"""The two jobs that run the language phases: parse one file, and check one declaration.

Each takes a dict of plain data and returns bytes, so it can run in another process, and its result can be cached under
the hash of its input.
"""

import json
import sys
from pathlib import Path

from . import (bounds, changes, closure_emit, code_generator, conventions, derived, effects, flow_analysis,
               interface as declarations, intervals, layout, loader, lowering, ownership, parts, rules, symbol_table,
               synthesized, templates)
from .fields import is_literal
from .inference import Core
from .interface import renumber, unfit
from .languages import language, target_of
from .lexer import NAMED, LexError, lex, location, unescape
from .parser import LEAF, MANY, NODE, ParseError, Parser
from .store import Store, digest
from .types import Checker
from .workers import work as serve

# Each item of a list, operator and `else if` of a program is inside the one before it.
sys.setrecursionlimit(100_000)
NOTHING = {"definition": "", "includes": [], "uses": [], "needs": {},  # what a check has without code
           "forward": {"sections": {}, "includes": [], "uses": [], "needs": {}}}


def check_names(loaded: loader.Language, tree: list, target: templates.Target) -> list[list]:
    """Reports identifier leaves that contain or end with the selected target's separator."""
    ends = "".join(f" or end with `{each}`" for each in target.endings)
    bad, found = f"a name can't contain `{target.separator}`{ends}", []

    def walk(node: list, literal: bool = False) -> None:
        if node[0] == LEAF:
            if not literal and NAMED.fullmatch(node[2]) and target.unwritable.search(node[2]):
                found.append([node[1], "E0001", bad])
        elif node[0] == MANY:
            for each in node[1]:
                walk(each, literal)
        elif node[0] == NODE:
            for param, child in declarations.children(loaded, node):
                if child is not None:
                    walk(child, param.takes in ("String", "Character", "Number"))

    walk(tree)
    return found


def bind(job: dict) -> bytes:
    from .bind_gen import run_bind_job  # only a package with bindings loads the binder
    return run_bind_job(job)


def parse(job: dict) -> bytes:
    """Parses one file into its declarations, and never reads another file. For each declaration
    the result has the tree, as one string so that the build's saved graph loads fast, the tree's
    hash, the declaration's interface, the names it uses from other declarations, and the token it
    starts at. Comments and whitespace aren't tokens, so they change no tree."""
    source, loaded = job["source"], language(job)
    try:
        tokens = lex(source, loaded.symbols)
    except LexError as error:
        return encode({"diagnostics": [[*location(source, error.offset), "E0001", str(error)]]})
    parser = Parser(tokens, loaded.grammar)
    try:
        found = parser.declarations(loaded.top)
    except ParseError:
        offset = tokens.starts[parser.furthest.token]
        return encode({"diagnostics": [[*location(source, offset), "E0001", parser.furthest.message(tokens)]]})
    return encode(Declarations(loaded, source, tokens, []).read(found))


class Declarations:
    """The declarations of one file, as its parse finds them."""

    def __init__(self, loaded: loader.Language, source: str, tokens, diagnostics: list):
        self.loaded, self.source, self.tokens, self.diagnostics = loaded, source, tokens, diagnostics
        self.declarations: list[dict] = []
        self.imports: list[list] = []
        self.counts: dict[str, int] = {}  # how many times each name is declared so far
        self.fields: list[list] = []  # those of the last declaration, as its interface has them with their trees

    def read(self, found: list[tuple]) -> dict:
        """Adds what each tree of a file declares, and returns what the parse of the file gives.
        `found` has the token that each tree starts at, the tree, and from the editor's parser the
        token after it, which its declarations then have as their `end`."""
        loaded = self.loaded
        for base, raw, *end in found:
            for whole in lowering.expand_structural(loaded, raw):
                members: list = []
                declarations.members(loaded, whole, None, members)
                # A type's declaration without its members has its tokens numbered as if the members
                # weren't there, so its tree stays the same when a member's body changes.
                own = sorted(numbers(whole, set())) if members else None
                type, has = self.add(None, renumber(whole, own.index) if members else whole, base, own), []
                type.update({"end": end[0]} if end else {})
                plain, declared, fields = loaded.default_constructor, type["declares"], self.fields
                stored = {synthesized.called(name): name for name, *_ in fields if "." in name}  # with no code
                for each, stub in members:  # where a member was, the type's tree names the declaration that it became
                    first = each[3]
                    last = {"end": base + max(numbers(each, set()), default=first) + 1} if end else {}
                    added = self.add(type, renumber(each, lambda token: token - first), base + first, None)
                    added.update(last)
                    if (known := added["declares"]).get("accessor") and known["name"] in stored:
                        added["tree"] = [NODE, loaded.inline_member, *added["tree"][2:4], [added["tree"]]]
                        known.update(inline=True, stored=known.pop("virtual", False), backing=stored[known["name"]])
                    stub += [added["label"], added["n"]]
                    has.append(added["declares"])
                first = base + (own[declared["token"]] if own else declared.get("token") or 0)
                if not any(each.get("closes") or not each["name"] and each.get("body") for each in has):
                    for each in declared.get("closing", ()):
                        self.report(first, "E0141", f"'{declared['name']}' has nothing that closes '{each}'")
                if declared.get("kind") == "TypeName" and declared["constructed"] and not any(
                        each.get("constructor") for each in has):
                    fields = [[*each, value and synthesized.unplaced(value, lambda token: base - first + (
                        own[token] if own else token))] for *each, value in fields]  # from the constructor's token
                    tree, access = (synthesized.memberwise_constructor(loaded, declared, fields)  # it gets this one
                                    if declared["reference_counted"] is None and loaded.from_fields is not None else
                                    ([*plain[:4], [n or [LEAF, 0, declared["name"]] for n in plain[4]]], "public"))
                    added = self.add(type, *lowering.expand_item(loaded, tree, None), first, None, access)
                    added["declares"]["memberwise"] = declared["reference_counted"] is None
                    if added["declares"]["memberwise"]:
                        said = declared.get("consts", {})  # the range that a value for a const field has to be in
                        added["declares"].update(
                            param_ranges=[[at, *said[each[0]]] for at, each in enumerate(fields) if said.get(each[0])],
                            placed={str(at): [value[1], *(each[2] for each in value[4])]
                                    for at, (*_, value) in enumerate(fields)
                                    if at in added["declares"]["defaults"] and is_literal(loaded, value)})
                    added.update({"implicit": True, "end": added["first"]} if end else {})
                names = [each["name"] for each in has]
                for each, known in synthesized.derived_members(loaded, declared, fields, names):
                    added = self.add(type, *lowering.expand_item(loaded, each, None), first, None)
                    added["declares"].update(known, derived=True)
                    added.update({"implicit": True, "end": added["first"]} if end else {})
        for each in self.declarations:  # each tree as one string, now that it is whole
            each["tree"] = written(each["tree"])
            each["hash"] = digest(each["tree"].encode())
        return {"declarations": self.declarations, "imports": self.imports, "diagnostics": self.diagnostics,
                "has_forbids": has_forbids(self.declarations)}

    def add(self, outer: dict | None, tree: list, first: int, table: list | None, implicit: str = "") -> dict:
        """Adds one declaration and returns it: its tree, the declaration of the type it is a member
        of, the token it starts at and, for a type's declaration, the file token of each of its own
        tokens. A member of a generic type has the type's type parameters before its own, and
        `owner` is the type as its members write it: `Box<T>`."""
        loaded, starts = self.loaded, self.tokens.starts
        word, generics = (outer["declares"]["name"], [*outer["declares"]["generics"]]) if outer else (None, [])
        owner = f"{word}<{','.join(each for each, _ in generics)}>" if generics else word
        empty = {"name": None, "label": "", "entry": False, "parameters": [], "labels": [], "defaults": [],
                 "fields": [], "object": False, "access": "", "generics": [], "errors": [],
                 "variants": [], "variant_functions": []}
        interface = declarations.interface(loaded, tree, empty, implicit)

        def at(token: int) -> int:  # where a token of the declaration is in the file
            return first + (table[token] if table else token)

        for token, message in interface.pop("errors"):
            self.report(at(token), "E0122", message)
        names, modules, fields = {"Function": set(), "TypeName": set()}, [], []
        declarations.mentions(loaded, tree, names, modules)
        self.imports += [[module, *location(self.source, starts[first + token])] for module, token in modules]
        label = ".".join(filter(None, [word, interface["name"] or interface["label"]
                                       or loaded.grammar.patterns[tree[1]][0].label]))
        if interface.get("constructor"):
            interface["result"] = owner
        synthesized.finish_variants(loaded, interface, self.counts,
                                    lambda name, inside, token: self.again(name, inside, at(token)))
        vnames = set(interface.get("variants") or ())
        for name, type, access, uninitialized, token, weak, *_ in interface["fields"]:
            if name in vnames:
                if all(f[0] != name for f in fields):
                    fields.append([name, type, access, uninitialized, weak])
                continue
            member = f"{interface['name']}.{name}"
            self.counts[member] = self.counts.get(member, 0) + 1
            if self.counts[member] == 1:
                fields.append([name, type, access, uninitialized, weak])
            elif "." not in name:  # a field's second declaration is an error; dotted backing fields duplicate on getter
                self.again(name, interface["name"], at(token))
        for name, category, token in interface["generics"]:  # and so is a type parameter's
            if all(name != known for known, _ in generics):
                generics.append([name, category])
            else:
                self.again(name, label, at(token))
        constraints, kept = interface.pop("constraints", None) or (), []
        for name, category, token in constraints:
            if outer and any(name == known for known, _ in outer["declares"]["generics"]):
                kept.append([name, category])
            else:
                self.report(at(token), "E0122", f"'{name}' isn't a type parameter of '{word or label}'")
        if kept:
            interface["constraints"] = kept
        layout.finish_member(interface, outer, self.counts, self.again, first, table, loaded)
        self.fields, interface["fields"], interface["generics"] = interface["fields"], fields, generics
        contracts = {str(token): self.tokens.bracketed(at(token)) for token in interface.pop("contracts", ())}
        self.counts[label] = self.counts.get(label, 0) + 1
        self.declarations.append({"label": label, "n": self.counts[label] - 1, "tree": tree, "declares": interface,
                                  "mentions": {kind: sorted(found) for kind, found in names.items()},
                                  "access": interface["access"], "entry": interface["entry"], "first": first,
                                  "owner": owner, "tokens": table, "contracts": contracts})
        return self.declarations[-1]

    def report(self, token: int, code: str, message: str) -> None:
        item = [*location(self.source, self.tokens.starts[token]), code, message]
        if item not in self.diagnostics:
            self.diagnostics.append(item)

    def again(self, name: str, inside: str, token: int) -> None:
        self.report(token, "E0111", f"'{name}' is already declared in '{inside}'")


def has_forbids(declared: list[dict]) -> bool:
    """Whether some declarations have a rule about what other code does."""
    return any(each["declares"].get("forbids") or each["declares"].get("overrides") or
               {"Forbids", "Annotation"} & {*each["mentions"]} for each in declared)


def numbers(node: list, found: set[int]) -> set[int]:
    """Every token number in a tree."""
    renumber(node, lambda token: found.add(token) or token)
    return found


def app_file_uses(checker, declaration) -> list:
    """Literal paths passed to app-file calls declared in `surface host`."""
    names = set(conventions.load_surface(checker.language).part("host", "appFiles").split(","))
    found = []
    for node in flow_analysis.every(declaration):
        if (found_call := changes.call_parts(node)) is None:
            continue
        _, fn, _, args = found_call
        if f"{fn.get('module', '')}.{fn.get('name', '')}" not in names or not args or not isinstance(args[0], Core):
            continue
        arg = intervals.unwrap_expr(args[0])
        if arg.values and arg.feature.parameters[0].takes == "String":
            item = [fn["name"], unescape(arg.values[0].text)]
            if checker.table.tokens:
                item.append(arg.word.token)
            found.append(item)
    return found


def check(job: dict, mutated: frozenset[int] = frozenset()) -> bytes:
    """Type-checks one declaration and generates its code for the target. It sees the functions
    that the build resolved for the names it uses, and nothing else. An error points at a token of
    the declaration, not at a line, so the result stays valid when the declaration moves in its
    file. `mutated` are variables that a first check found to be assigned by a closure."""
    loaded, target = language(job), target_of(job)
    tree = json.loads(job["tree"])
    if target.unwritable.search(job["tree"]) and (bad := check_names(loaded, tree, target)):
        return encode({"diagnostics": bad})
    rules_named = [(frozenset(forbids), label) for forbids, label in job.get("rules", ())]
    if rules_named != loaded.rules:
        loaded.rules, loaded.spellings = rules_named, {}
    checker = Checker(loaded, symbol_table.SymbolTable(loaded, job), target)
    checker.mutated |= mutated
    own = job["own"]
    if tree[1] == loaded.inline_member and not own["inline"]:
        tree = tree[4][0]  # the program replaces a property of this name
    if own.get("derived"):
        own = checker.table.own = derived.resolved(checker.types[checker.table.owner], own)
        if own is None:
            return encode({**NOTHING, "diagnostics": [], **checker.table.asked()})  # its type can't have it
    enclosing = target.symbol(job["module"], own["name"], own["types"], own["n"])
    writer = code_generator.Writer(target, checker.types, enclosing, emit_lines=bool(job.get("lines")),
                                   profile_tpl=job.get("profile_tpl", ""), own=own)
    try:
        checked = checker.declaration(tree)
        if own.get("test"):
            parts.confirm(checker)
        rules.check(checker, checked)
        if "exported" in own and (why := unfit(loaded, target, own, job["type_names"])):
            raise symbol_table.CheckError(checker.declared, "E0122", why)
        if checker.relied.keys() & checker.mutated - mutated:
            return check(job, frozenset(checker.mutated))
        ownership.check(checker, checked)
        bounds.check(checker, checked)
        eff = effects.summarize(checker, checked)
        changes.confirm(checker, checked)
        app_files = app_file_uses(checker, checked)
        extra = {"effects": eff} if eff else {}
        extra |= {"app_files": app_files} if app_files else {}
        extra |= {"lasting": [[*lowering.located(e), f] for e, f in checker.lasting]} if checker.lasting else {}
        if job["own"]["generics"] and not job["own"]["types"]:  # a generic function: code is generated per instance
            return encode({**NOTHING, "diagnostics": [], **extra, **checker.table.asked()})
        writer.owned, writer.taken = checker.owned, checker.taken
        ownership.read_fields(checker, checked)
        writer.borrowed_locals = ownership.borrowed_locals(checker, checked, writer.taken)
        if not job.get("profile_tpl"):  # another version of the function can come while the program runs
            writer.only_called, writer.reached = closure_emit.only_called(checker, checked), checker.reached
        definition, forward, needs, runs = writer.declaration(checked)
        # What only a type has is left out of every other result, which keeps the saved graph small.
        if checker.owner is not None:
            owner_type = checker.types[checker.owner]
            forward["layout"] = [writer.symbol(owner_type), writer.type_deps(owner_type)]
        if job["own"].get("inline"):
            forward["inline"] = True
        extra.update({key: found for key, found in (
            ("entries", runs), ("fails", sorted(writer.fails)), ("asks", sorted(writer.asks))) if found})
    except symbol_table.CheckError as error:
        found = {max((token for token, name in checker.relied.items() if name == each and token < start), default=None)
                 for each, start in (checker.in_closures(tree) if checker.relied else ())}
        if found := found - mutated - {None}:
            return check(job, mutated | found)
        return encode({"diagnostics": [lowering.located(error)], **checker.table.asked()})
    return encode({"definition": definition, "forward": forward, "includes": sorted(writer.includes),
                   "uses": sorted(writer.uses), "needs": needs, "diagnostics": [], **extra, **checker.table.asked()})


def written(data: dict | list) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def encode(data: dict | list) -> bytes:
    return written(data).encode()


RUNS = [bind, parse, check]  # what workers do


def work(store: str, base: dict) -> None:
    """What a worker does that isn't a copy of the build's process: it loads the language first."""
    target_of(base)
    serve(Store(Path(store)), RUNS, sys.stdin.buffer, sys.stdout.buffer)
