"""Grammar-driven error-recovering parser for IDE and tooling queries.

Derives bracket pairs, per-kind trailing terminators, and top-level starter literals solely from
the loaded `.btrd` grammar. Tries exact `Parser.node` first on each declaration so backtracking
constructs behave identically to batch builds; only on a syntax error does it re-parse that
declaration with statement/item recovery or skip to the next top-level synchronization token.
"""

from __future__ import annotations

from . import effects, interface as declarations, jobs, lowering, symbol_table
from .inference import Core
from .lexer import END, LexError, Tokens, lex, location
from .loader import LITERAL, REPEAT, split
from .parser import CODE, LEAF, MANY, Grammar, ParseError, Parser
from .store import key
from .types import Checker


def sync_tables(grammar: Grammar) -> tuple[dict[str, str], dict[str, set[str]], set[str]]:
    """Derives bracket pairs, per-kind trailing terminators, and top-level starter literals."""
    pairs: dict[str, str] = {}
    terms: dict[str, set[str]] = {}
    for feat in grammar.language.features:
        if feat.parts and feat.parts[-1][0] == LITERAL:
            terms.setdefault(feat.kind, set()).add(feat.parts[-1][1])
        for i, part in enumerate(feat.parts):
            if part[0] == REPEAT and i > 0 and i + 1 < len(feat.parts):
                prev, nxt = feat.parts[i - 1], feat.parts[i + 1]
                if prev[0] == LITERAL and nxt[0] == LITERAL and prev[1] != nxt[1]:
                    pairs[prev[1]] = nxt[1]
    return pairs, terms, set(grammar.prefix[grammar.language.top].literals)


class RecoveringParser(Parser):
    """Two-stage error-recovering parser driven entirely by the language grammar."""

    def __init__(self, tokens: Tokens, grammar: Grammar, source: str):
        super().__init__(tokens, grammar)
        self.source = source
        self.pairs, self.terms, self.top_starts = sync_tables(grammar)
        self.errors: list[list] = []
        self.recover_items = False

    def record_error(self, err: ParseError) -> None:
        chosen = self.furthest or err
        off = self.tokens.starts[min(chosen.token, len(self.tokens.starts) - 1)]
        item = [*location(self.source, off), "E0001", chosen.message(self.tokens)]
        if item not in self.errors:
            self.errors.append(item)
        self.furthest = None

    def skip_to(self, stops: dict | set, terms: set[str], floor: int) -> None:
        """Advances past broken tokens while respecting grammar-derived bracket nesting."""
        kinds = self.tokens.kinds
        closes = set(self.pairs.values())
        self.taken = 0
        if self.position <= floor and kinds[self.position] != END:
            self.position += 1
        depth = 0
        while kinds[self.position] != END:
            w = self.word()
            if depth == 0 and w in stops:
                return
            if w in self.pairs:
                depth += 1
                self.position += 1
                continue
            if w in closes:
                if depth > 0:
                    depth -= 1
                    self.position += 1
                    continue
                if w in terms:
                    self.position += 1
                return
            self.position += 1
            if depth == 0 and w in terms:
                return

    def declarations(self, kind: str) -> list[tuple]:
        found: list[tuple] = []
        top_terms = self.terms.get(kind, set())
        while self.tokens.kinds[self.position] != END:
            self.base = self.position
            self.furthest = None
            try:
                found.append((self.base, self.node(kind)))
                continue
            except ParseError as err:
                first_err = self.furthest or err
            self.position, self.taken, self.furthest = self.base, 0, None
            self.recover_items = True
            saved = len(self.errors)
            try:
                node = self.node(kind)
                if len(self.errors) == saved:
                    self.record_error(first_err)
                found.append((self.base, node))
                continue
            except ParseError:
                del self.errors[saved:]
                self.record_error(first_err)
                self.position = max(self.base, min(first_err.token, len(self.tokens.kinds) - 1))
                self.skip_to(self.top_starts, top_terms, self.base)
            finally:
                self.recover_items = False
        return found

    def each_group(self, steps: tuple, separator: str | None, after) -> list:
        if (not self.recover_items or separator is not None or len(steps) != 1
                or steps[0][0] == LITERAL or steps[0][1][0] != CODE):
            return super().each_group(steps, separator, after)
        item_terms = self.terms.get(steps[0][1][1], set())
        start_lits = self.grammar.prefix[after.start_kind].literals if after.start_kind is not None else None
        literals = (after.literals if after.literals or after.stop_kind is None
                    else {**(self.stops[-1] if self.stops else {}), **self.grammar.prefix[after.stop_kind].literals})
        group, kinds = [], self.tokens.kinds
        self.stops.append(literals)
        try:
            while (self.word() in start_lits if start_lits is not None
                   else (not self.ends(literals) and kinds[self.position] != END)):
                here = self.position
                self.furthest = None
                try:
                    group.append(self.parameter(steps[0][1], after))
                except ParseError as err:
                    self.record_error(err)
                    self.skip_to(literals, item_terms, here)
        finally:
            self.stops.pop()
        return [[MANY, group]]


def parse_recovering(loaded, source: str) -> tuple[dict, Tokens | None]:
    """Parses one source buffer with error recovery, returning parsed declarations and tokens."""
    try:
        tokens = lex(source, loaded.symbols)
    except LexError as error:
        return {"declarations": [], "imports": [],
                "diagnostics": [[*location(source, error.offset), "E0001", str(error)]], "has_forbids": False}, None
    parser = RecoveringParser(tokens, loaded.grammar, source)
    found = parser.declarations(loaded.top)
    diagnostics = list(parser.errors)
    file = jobs.Declarations(loaded, source, tokens, diagnostics)
    for base, raw in found:
        for whole in lowering.expand_structural(loaded, raw):
            members: list = []
            declarations.members(loaded, whole, None, members)
            own = sorted(jobs.numbers(whole, set())) if members else None
            tdecl = file.add(None, declarations.renumber(whole, own.index) if members else whole, base, own)
            ctor = False
            for each, stub in members:
                first = each[3]
                added = file.add(tdecl, declarations.renumber(each, lambda t: t - first), base + first, None)
                stub += [added["label"], added["n"]]
                ctor = ctor or added["declares"].get("constructor")
            default, declared = loaded.default_constructor, tdecl["declares"]
            if declared.get("kind") == "TypeName" and declared["constructed"] and not ctor:
                name, token = declared["name"], declared["token"]
                tree = [*default[:4], [child or [LEAF, 0, name] for child in default[4]]]
                file.add(tdecl, tree, base + (own[token] if own else token), None, True)
    for each in file.declarations:
        each["tree"] = jobs.written(each["tree"])
        each["hash"] = key(each["tree"])
    return {"declarations": file.declarations, "imports": file.imports, "diagnostics": diagnostics,
            "has_forbids": any(d["declares"].get("forbids") or "Forbids" in d["mentions"]
                               for d in file.declarations)}, tokens


def offset_of(source: str, line: int, col: int) -> int:
    """Converts 1-based `(line, col)` into a 0-based character offset in `source`."""
    cur, pos = 1, 0
    while cur < line and pos < len(source):
        nl = source.find("\n", pos)
        if nl < 0:
            return len(source)
        pos, cur = nl + 1, cur + 1
    return min(len(source), pos + max(0, col - 1))


def extract_doc(source: str, line: int) -> str:
    """Collects contiguous leading `///` doc comment lines immediately above 1-based `line`."""
    lines = source.splitlines()
    idx, acc = min(line - 2, len(lines) - 1), []
    while idx >= 0:
        stripped = lines[idx].strip()
        if stripped.startswith("///"):
            acc.append(stripped[3:].lstrip())
            idx -= 1
        elif stripped.startswith("@") and not acc:
            idx -= 1
        else:
            break
    return "\n".join(reversed(acc))


def fmt_sig(language, name: str, params: list[str], res: str | None) -> str:
    p = ", ".join(language.spell(t) for t in params)
    return f"{language.spell(res)} {name}({p})" if res else f"{name}({p})"


def collect_facts(loaded, checker: Checker, checked, first: int, table: list | None, tokens: Tokens) -> dict:
    """Extracts hover spans, definition targets, and local bindings from a checked `Core` tree."""
    starts, ends = tokens.starts, tokens.ends
    hovers, defs, local_decls = [], [], []
    limit = len(starts) - 1

    def span_of(tok: int) -> tuple[int, int, int] | None:
        if tok < 0:
            return None
        ft = first + (table[tok] if table and tok < len(table) else tok)
        return (ft, starts[ft], ends[ft]) if 0 <= ft < limit else None

    def walk(node) -> None:
        if isinstance(node, list):
            for each in node:
                walk(each)
            return
        if not isinstance(node, Core) or node.values is None:
            return
        feat = node.feature
        if node.type and (sp := span_of(effects.origin(node.word))) is not None:
            hovers.append((sp[1], sp[2], loaded.spell(node.type), "", ""))
        for param, val in zip(feat.parameters, node.values):
            if isinstance(val, symbol_table.Local):
                sp = span_of(val.token) if param.has("declares") and val.token >= 0 else span_of(
                    effects.origin(node.word))
                if sp is not None:
                    ty = loaded.spell(val.type)
                    hovers.append((sp[1], sp[2], ty, val.text, f"{ty} {val.text}"))
                    if val.module is not None:
                        defs.append((sp[1], sp[2], ("global", val.module, val.text, "")))
                    elif val.token >= 0 and (dsp := span_of(val.token)) is not None:
                        defs.append((sp[1], sp[2], ("local", dsp[1], dsp[2], val.text)))
                    if param.has("declares"):
                        local_decls.append((sp[1], val.text, ty, val.type))
            elif param.takes == "Function" and isinstance(val, dict):
                sp = span_of(effects.origin(node.word))
                if sp is not None:
                    sig = fmt_sig(loaded, val["name"], val["parameters"], val["result"])
                    hovers.append((sp[1], sp[2], sig, val["name"], sig))
                    defs.append((sp[1], sp[2], ("global", val["module"], val.get("declared_in", val["name"]),
                                                val["name"])))
            elif param.takes == "Field" and isinstance(val, symbol_table.Word):
                sp = span_of(effects.origin(val))
                if sp is not None:
                    recv = next((v for p, v in zip(feat.parameters, node.values)
                                 if p.takes == "value" and isinstance(v, Core) and v.type), None)
                    tname = recv.type if recv is not None else (checker.table.owner or checker.owner)
                    ut = checker.types.get(tname) if tname else None
                    if isinstance(ut, symbol_table.UserType) and val.text in ut.fields:
                        ft = loaded.spell(ut.fields[val.text][0])
                        hovers.append((sp[1], sp[2], ft, val.text, f"{ft} {ut.word}.{val.text}"))
                        defs.append((sp[1], sp[2], ("global", ut.module, ut.word, val.text)))
            elif param.takes in ("Type", "TypeName") and isinstance(val, symbol_table.Word):
                sp = span_of(effects.origin(val))
                if sp is not None:
                    tname = node.types.get(param.of, val.text) if param.of else val.text
                    ut = checker.types.get(split(tname)[0]) or checker.types.get(tname)
                    if isinstance(ut, symbol_table.UserType):
                        hovers.append((sp[1], sp[2], loaded.spell(ut.name), ut.word, loaded.spell(ut.name)))
                        defs.append((sp[1], sp[2], ("global", ut.module, ut.word, "")))
            elif isinstance(val, (list, Core)):
                walk(val)

    walk(checked)
    return {"hovers": hovers, "defs": defs, "locals": local_decls}
