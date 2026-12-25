"""The two jobs that run the language phases: parse one file, and check one declaration.

Each takes a dict of plain data and returns bytes, so it can run on any thread or in a
subinterpreter, and its result can be cached under the hash of its input.
"""

import json
import os
import sys
import threading
from pathlib import Path

from . import (bounds, changes, closure_emit, code_generator, derived, effects, interface as declarations, layout,
               loader, lowering, meta, ownership, parts, reader, rules, sharing, symbol_table, synthesized,
               templates)
from .build import packed
from .interface import renumber, unfit
from .lexer import NAMED, LexError, lex, location
from .parser import LEAF, MANY, NODE, Grammar, ParseError, Parser, below
from .store import digest, places, saved
from .types import Checker

# Each item of a list, operator and `else if` of a program is inside the one before it.
sys.setrecursionlimit(100_000)
_languages: dict[tuple[str, str, str], loader.Language] = {}


def _write_cache(cache: Path, tables: tuple) -> None:
    cache.parent.mkdir(parents=True, exist_ok=True)
    tmp = cache.parent / f".{cache.name}.{os.getpid()}.{threading.get_ident()}"
    tmp.write_bytes(packed(tables))
    os.replace(tmp, cache)


NOTHING = {"definition": "", "includes": [], "uses": [], "needs": {},  # what a check has without code
           "forward": {"sections": {}, "includes": [], "uses": [], "needs": {}}}


def language(job: dict) -> loader.Language:
    """The language, with everything that is built from it once: its grammar, its shorthands'
    parsed bodies and its target. Loaded once per interpreter, using cached parsed btrd tables
    for the requested target when the store has them."""
    raw_id, req = job.get("raw", job["identity"]), job.get("target", "")
    known = job["language"], raw_id, req
    store_dir = Path(job["store"]) / "lang" if job.get("store") and raw_id else None
    if known in _languages:
        loaded = _languages[known]
        if store_dir is not None and loaded._tables and loaded._cache_target:
            cache = store_dir / f"{raw_id}-{loaded._cache_target}"
            if not any(map(os.path.exists, places(job["store"], "lang", cache.name))):
                _write_cache(cache, loaded._tables)
        return loaded
    directory = Path(job["language"])
    chosen, selected = req, None
    cache = store_dir / f"{raw_id}-{req}" if store_dir is not None and req else None
    tables = saved(job["store"], "lang", cache.name) if cache is not None else None
    if tables is None:
        picked = meta.select_btrd_files(directory, req)
        if picked is not None:
            chosen, selected = picked
            cache = store_dir / f"{raw_id}-{chosen}" if store_dir is not None else None
            tables = saved(job["store"], "lang", cache.name) if cache is not None else None
    if there := tables is not None:
        meta_raw, files_raw, prepared = tables
        loaded = loader.load(directory, meta.Meta(reader.unpack(meta_raw), True),
                             [(rel, reader.unpack(each)) for rel, each in files_raw])
    else:
        meta_decls = meta.schema()
        files = [(rel := str(p.relative_to(directory)), reader.read(p, rel))
                 for p in selected or meta.files_of(directory)]
        packs = reader.pack(meta_decls), [(rel, reader.pack(each)) for rel, each in files]
        loaded = loader.load(directory, meta.Meta(meta_decls), files)
    loaded.grammar = Grammar(loaded)
    if there:
        prepare(loaded, *prepared)
    else:
        lowering.prepare(loaded)
    loaded.compiled_targets = {}
    # A type that declares no constructor gets one with no parameters and an empty body, if its
    # declaration takes the kind of code that a constructor is.
    constructors = declarations.blank(loaded, "constructor", 1)
    loaded.constructed, loaded.default_constructor = next(iter(constructors.items()), (None, None))
    loaded.inline_member = next((pattern for pattern, (each, *_) in enumerate(loaded.grammar.patterns)
                                 if each.annotation("inline") and each.kind == loaded.constructed), None)
    loaded.defaults = declarations.blank(loaded, "default")  # by kind of code: what a program can leave out
    for feature in loaded.features:
        feature.defaulted = [index for index, parameter in enumerate(feature.parameters)
                             if parameter.kind in loaded.defaults]
    loaded.mentioned = declarations.mentioned(loaded)
    bind_overloads(loaded)
    loaded.pattern_heads = overload_heads(loaded)
    if not there:
        loaded.pattern_prelude = prelude_uses(loaded)
        tables = *packs, ((loaded.pattern_prelude, loaded.pattern_members, loaded.pattern_named, loaded.pattern_library), [
            (each.tree, each.trees, each.steps, each.repeated, each.loops, each.literal_fields, each.prelude,
             each.sig_prelude) for each in loaded.features])
        if cache is not None:
            _write_cache(cache, tables)
    loaded._tables, loaded._cache_target = tables, chosen
    _languages[known] = loaded
    if chosen and chosen != req:
        _languages[job["language"], raw_id, chosen] = loaded
    return loaded


def prepare(loaded: loader.Language, patterns: tuple, features: list[tuple]) -> None:
    """Gives a language what `lowering.prepare` and `prelude_uses` worked out when its tables went into the store."""
    loaded.pattern_prelude, loaded.pattern_members, loaded.pattern_named, loaded.pattern_library = patterns
    for each, known in zip(loaded.features, features):
        (each.tree, each.trees, each.steps, each.repeated, each.loops, each.literal_fields, each.prelude,
         each.sig_prelude) = known


def overload_heads(loaded: loader.Language) -> list[tuple]:
    """Per-pattern generic-head guards for sound overload pre-filtering on concrete argument types."""
    excluded = ({loader.split(f.result)[0] for f in loaded.implicit}
                | {loader.split(f.parameters[0].kind)[0] for f in loaded.narrowed}
                | {loader.split(f.result)[0] for f in loaded.features if f.callable})
    open_coercion = any(f.result in f.generics and not (f.annotation("coercion").words() & {"lossless", "subtype"})
                        for f in loaded.implicit)
    out = []
    for overloads, orders in zip(loaded.grammar.patterns, loaded.grammar.orders):
        if open_coercion or len(overloads) <= 2:
            out.append(())
            continue
        guards = tuple(tuple(
            (pos, head + "<", loaded.generic[head].categories) for pos, idx in enumerate(order[0])
            if idx is not None and feat.parameters[idx].takes == "value"
            and (head := loader.split(feat.parameters[idx].kind)[0]) in loaded.generic and head not in excluded)
            for feat, order in zip(overloads, orders))
        out.append(guards if any(guards) else ())
    return out


def target_of(job: dict, lazy: bool = False, identifiers: list[str] | None = None) -> templates.Target:
    """Returns the compiled target requested by `job`, caching each target once per language."""
    loaded, name = language(job), job.get("target", "")
    if name not in loaded.compiled_targets:
        compiled = (templates.load(loaded, name, True, set(identifiers or ())) if lazy
                    else templates.load(loaded, name))
        loaded.compiled_targets[name] = loaded.compiled_targets.setdefault(compiled.name, compiled)
    return loaded.compiled_targets[name]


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


def bind_overloads(language: loader.Language) -> None:
    """Connects each @overload operator feature to the expression patterns and @assignTarget features it
    overloads, and records the valid parameter counts (arities) of each operator."""
    by_syntax: dict[str, tuple[int, int]] = {}
    for pattern, overloads in enumerate(language.grammar.patterns):
        feature = overloads[0]
        syntax = feature.annotation("irreducible") or feature.annotation("reducible")
        if syntax and feature.kind == loader.VALUE:
            operands = sum(1 for index in feature.order if feature.parameters[index].takes == "value")
            by_syntax.setdefault(syntax.text(), (pattern, operands - 1))
    by_setter = {feature.name: sum(1 for p in feature.parameters if p.takes == "value") - 1
                 for feature in language.setters.values()}
    for name, feature in language.operators.items():
        fixed = None if feature.of is None or feature.of in feature.generics else feature.of
        arities = set()
        for target in feature.overloads:
            if target in by_syntax:
                pattern, arity = by_syntax[target]
                if arity < 0:
                    raise reader.LanguageError(f"{feature.where}: '{feature.name}': '{target}' has no receiver operand")
                language.pattern_operators[pattern] = (name, arity, feature.overload_category, fixed)
                arities.add(arity)
            elif target in by_setter:
                arity = by_setter[target]
                language.setter_operators[target] = (name, arity, fixed)
                arities.add(arity)
            else:
                raise reader.LanguageError(f"{feature.where}: '{feature.name}': @overload names unknown pattern or "
                                           f"@assignTarget '{target}'")
        feature.arities = frozenset(arities)
    language.op_feats = frozenset(f.name for p in language.pattern_operators for f in language.grammar.patterns[p])


def prelude_uses(language: loader.Language) -> list[tuple[str, ...]]:
    """For each feature: the @prelude types it requires. For each pattern: the @prelude types and
    operator member names any of its overloads or their shorthand bodies may use."""
    known = set(language.prelude.values())
    required, possible, ops, refs, maybe = {}, {}, {}, {}, {}
    named = sharing.ways((overloads[0].name, i) for i, overloads in enumerate(language.grammar.patterns))
    for feature in language.features:
        specs = [feature.result, *(p.kind for p in feature.parameters), *(p.of for p in feature.parameters if p.of),
                 *(p.subtype for p in feature.parameters if p.subtype)]
        sig_direct = {name for each in specs if each for name in loader.TYPE_NAME.findall(each) if name in known}
        feature.sig_prelude = tuple(sorted(sig_direct))
        direct, patterns = set(sig_direct), set()
        for node in [node for tree in lowering.body_nodes(feature) for node in below(tree)]:
            if node[0] == NODE:
                patterns.add(node[1])
            elif node[0] == LEAF and node[2] in language.prelude:
                direct.add(language.prelude[node[2]])
        setter = language.setters.get(feature.name)
        maybe[feature.name] = {feature.otherwise, *((setter.part, setter.part_call) if setter else ())} - {None}
        patterns.update(i for name in maybe[feature.name] for i in named(name))
        direct_ops = ({language.setter_operators[setter.name][0]}
                      if setter is not None and setter.name in language.setter_operators else set())
        direct_ops |= {language.pattern_operators[p][0] for p in patterns if p in language.pattern_operators}
        required[feature.name], possible[feature.name], ops[feature.name], refs[feature.name] = (
            set(direct), set(direct), direct_ops, patterns)
    named_feat = {feature.name for feature in language.features if feature.named_argument}
    changed = True
    while changed:
        changed = False
        for feature in language.features:
            for pattern in refs[feature.name]:
                overloads = language.grammar.patterns[pattern]
                must = (set() if pattern in language.pattern_operators or overloads[0].name in maybe[feature.name]
                        else set.intersection(*(required[each.name] for each in overloads)))
                may = set().union(*(possible[each.name] for each in overloads))
                op_may = set().union(*(ops[each.name] for each in overloads))
                for names, more in ((required, must), (possible, may), (ops, op_may)):
                    if not more <= names[feature.name]:
                        names[feature.name] |= more
                        changed = True
                if feature.name not in named_feat and any(each.name in named_feat for each in overloads):
                    named_feat.add(feature.name)
                    changed = True
    for feature in language.features:
        feature.prelude = tuple(sorted(required[feature.name]))
    language.pattern_named = {i for i, overloads in enumerate(language.grammar.patterns)
                              if any(each.name in named_feat for each in overloads)}
    foreign = {*language.generic, *known}  # code that names only numbers has none of these, unless a pattern makes one
    names = lambda *types: not foreign.isdisjoint(loader.TYPE_NAME.findall(" ".join(filter(None, types))))
    numbers = {each for type in language.types.values() if not (
        type.reference_counted or type.heap or type.native or type.abstract) for each in type.categories}

    def takes(each: loader.Feature) -> bool:
        """Whether code of numbers can use a feature: it takes nothing that a number can't be, and names no function or
        member, since fields.mark looks at those by their names."""
        return not any(
            p.takes == "Function" or p.has("memberOf")
            or names(p.kind, p.of if p.takes in ("Variable", "TypeName") else None)
            or not numbers >= {category for one in (p.kind, p.of) if (category := each.generics.get(one))}
            for p in each.parameters)

    language.pattern_library = {i for i, overloads in enumerate(language.grammar.patterns) if any(
        (possible[each.name] or names(each.result)) and takes(each) for each in overloads)}
    language.pattern_members = [
        tuple(sorted({*(language.pattern_operators[i][:1] if i in language.pattern_operators else ()),
                      *(op for feature in overloads for op in ops[feature.name])}))
        for i, overloads in enumerate(language.grammar.patterns)]
    return [tuple(sorted({name for feature in overloads for name in possible[feature.name]}))
            for overloads in language.grammar.patterns]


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
                plain, declared = loaded.default_constructor, type["declares"]
                stored = {name.split(".")[1]: name for name, *_ in declared["fields"] if "." in name}  # with no code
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
                    tree, acc = (synthesized.memberwise_constructor(loaded, whole, declared)  # it gets the default one
                                 if declared["reference_counted"] is None
                                 else ([*plain[:4], [n or [LEAF, 0, declared["name"]] for n in plain[4]]], "public"))
                    added = self.add(type, tree, first, None, acc)
                    added["declares"]["memberwise"] = declared["reference_counted"] is None
                    said = declared.get("consts", {})  # the range that each value given for a const field has to be in
                    added["declares"]["param_ranges"] = [
                        [at, *said[name]] for at, (_, _, name, *_) in enumerate(synthesized.stored(
                            loaded, whole, declared["name"])) if said.get(name)] * added["declares"]["memberwise"]
                    added.update({"implicit": True, "end": added["first"]} if end else {})
                for each, known in synthesized.derived_members(loaded, declared, whole, [each["name"] for each in has]):
                    added = self.add(type, *lowering.expand_item(loaded, each, None), first, None)
                    added["declares"].update(known, derived=True)
                    added.update({"implicit": True, "end": added["first"]} if end else {})
        for each in self.declarations:  # each tree as one string, now that it is whole
            each["tree"] = written(each["tree"])
            each["hash"] = digest(each["tree"].encode())
        return {"declarations": self.declarations, "imports": self.imports, "diagnostics": self.diagnostics,
                "has_forbids": any(d["declares"].get("forbids") or d["declares"].get("overrides") or
                                   {"Forbids", "Annotation"} & {*d["mentions"]} for d in self.declarations)}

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
        for name, type, access, uninitialized, token, weak in interface["fields"]:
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
        interface["fields"], interface["generics"] = fields, generics
        contracts = {str(token): self.tokens.bracketed(at(token)) for token in interface.pop("contracts", ())}
        self.counts[label] = self.counts.get(label, 0) + 1
        self.declarations.append({"label": label, "n": self.counts[label] - 1, "tree": tree, "declares": interface,
                                  "mentions": {kind: sorted(found) for kind, found in names.items()},
                                  "access": interface["access"], "entry": interface["entry"], "first": first,
                                  "owner": owner, "tokens": table, **({"contracts": contracts} if contracts else {})})
        return self.declarations[-1]

    def report(self, token: int, code: str, message: str) -> None:
        item = [*location(self.source, self.tokens.starts[token]), code, message]
        if item not in self.diagnostics:
            self.diagnostics.append(item)

    def again(self, name: str, inside: str, token: int) -> None:
        self.report(token, "E0111", f"'{name}' is already declared in '{inside}'")


def numbers(node: list, found: set[int]) -> set[int]:
    """Every token number in a tree."""
    renumber(node, lambda token: found.add(token) or token)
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
    loaded.rules = [(frozenset(forbids), label) for forbids, label in job.get("rules", ())]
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
        extra = {"effects": eff} if eff else {}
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
