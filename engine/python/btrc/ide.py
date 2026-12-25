"""What an editor asks the engine, each question and each answer a line of JSON. tools/btrc-editor is the server that asks.

Reuses the build's query engine with in-memory buffer overlays and `recovery.parse_recovering`,
caching position-independent per-declaration type, definition, and scope facts under declaration
cache keys.
"""

import json
import os
from collections.abc import Iterable
from functools import cached_property
from pathlib import Path

from . import bounds, jobs, live, outline, ownership, rules, symbol_table
from .build import LANGUAGE, Inputs, build
from .formatter import format_source
from .lexer import Tokens, location
from .lowering import located
from .program import Program
from .queries import Engine
from .recovery import (
    collect_facts, extract_doc, fmt_sig, incomplete, left_out, offset_of, parse_recovering, tok_span,
)
from .run import BuildError
from .scheduler import Job, Pool
from .store import digest, key
from .types import Checker


def library_profile(kind: str, language: str, target: str) -> str:
    """The profile that builds a library of the kind that `--as` names, or nothing if it names none."""
    if not kind:
        return ""
    chosen = jobs.target_of({"language": language, "identity": "library", "target": target}, lazy=True)
    if not chosen.flags_of("name", kind):
        kinds = " or ".join(profile for stage, profile in chosen.stages if stage == "name")
        raise BuildError("E0004", f"--as takes {kinds} for {chosen.name}, not '{kind}'")
    return kind


class OverlayProgram(Program):
    """In-memory incremental Program using open buffer overlays and error-recovering parsing."""

    def __init__(self, package: str, store: str, inputs: Inputs, overlays: dict[str, str]):
        super().__init__(package, store, 1, inputs, 30 * 86400, None)
        self.overlays = overlays
        self.tokens_by_path: dict[str, Tokens | None] = {}
        self.given: dict[tuple, dict | None] = {}  # what a declaration was checked with
        self.identify()
        self.setup()
        self.target_name = self.target.name
        self.base["target"] = self.target_name
        self.flags = self.target.flags_for("") or []
        self.compiles = False
        self.listing = dict(self.inputs.packages)
        self.stamp([p for _, paths in self.inputs.packages for p in paths])
        self.outputs = {}
        self.pool = Pool(self.store, 1, "")
        self.engine = Engine(self.rules(), {}, [], self.pool, self.store)
        self.start()

    def read(self, path: str) -> str:
        return self.overlays[path] if path in self.overlays else super().read(path)

    def parse(self, path: str):
        [file_digest] = yield [("file", path)]
        if file_digest is None:
            return None
        parsed, tokens = parse_recovering(self.language, self.read(path))
        self.tokens_by_path[path] = tokens
        self.trees[path] = {(e["label"], e["n"]): e.pop("tree") for e in parsed.get("declarations", [])}
        parsed["key"] = key("ide-parse", self.identity, file_digest)
        return parsed

    def healthy(self, path: str):
        [scope] = yield [("scope", path)]
        return not scope["unknown"]

    def check(self, path: str, label: str, n: int, *types: str):
        """The same, and keeps what a declaration is checked with, until its facts are collected from that."""
        rule, answer, self.given[path, label, n, *types] = super().check(path, label, n, *types), None, None
        while True:
            try:
                asked = rule.send(answer)
            except StopIteration as done:
                return done.value
            if isinstance(asked, Job):
                self.given[path, label, n, *types] = asked.input
            answer = yield asked


class IdeWorkspace:
    """Incremental IDE query engine backed by in-memory buffer overlays and cached check facts. It reads the package
    when a query first needs that: a build and the outline of one file don't."""

    def __init__(self, package: str | Path, store: str | Path, language: str | Path = LANGUAGE, target: str = "",
                 jobs: int = 1, keep_days: float = 30):
        self.package = os.path.realpath(package)
        self.store_path = os.path.realpath(store)
        self.language, self.target, self.jobs, self.keep_days = os.path.realpath(language), target, jobs, keep_days
        self.overlays: dict[str, str] = {}
        self.facts_cache: dict[tuple[str, ...], dict] = {}
        self.in_edit = False

    @cached_property
    def prog(self) -> OverlayProgram:
        inputs = Inputs(self.package, self.language, self.target)
        return OverlayProgram(self.package, self.store_path, inputs, self.overlays)

    def norm(self, path: str | Path) -> str:
        p = str(path)
        return os.path.realpath(p if os.path.isabs(p) else os.path.join(self.package, p))

    def set_buffer(self, path: str | Path, text: str | None) -> str:
        real, eng = self.norm(path), self.prog.engine
        if not self.in_edit:
            stale = set(eng.stale())
            forced = {n for n in eng.forced if n not in eng.done and n in eng.graph}
            forced |= {dep for x, ch in eng.done.items() if ch and x in eng.graph
                       for dep in eng.graph[x][2] if dep not in eng.done}
            eng.maybe = stale | forced
            for col in (eng.done, eng.ran, eng.touched, eng.waits, eng.ready, eng.used):
                col.clear()
            eng.forced = forced
            self.in_edit = True
        if text is None:
            self.overlays.pop(real, None)
            self.prog.loaded.pop(real, None)
            raw = Path(real).read_bytes() if os.path.exists(real) else None
            d = digest(raw) if raw is not None else None
        else:
            self.overlays[real] = text
            d = digest(text.encode())
        listing = self.prog.listing.get(self.package)
        if (listing is not None and real.startswith(self.package + os.sep)
                and real.endswith(f".{self.prog.language.name}") and (real in listing) == (d is None)):
            listing = sorted({*listing, real} - ({real} if d is None else set()))
            self.prog.listing[self.package] = listing
            eng.change(("files", self.package), listing)
        self.prog.digests[real] = d
        eng.change(("file", real), d)
        return real

    def close(self, path: str | Path) -> None:
        self.set_buffer(path, None)

    def shutdown(self) -> None:
        if "prog" in self.__dict__:
            self.prog.pool.stop()
            self.prog.store.flush()

    def build(self, package: str, profile: str = "", check: bool = False, processor: str = "",
              library: str = "") -> dict:
        made = build(package, self.store_path, self.jobs, self.language, self.keep_days, self.target,
                     library_profile(library, self.language, self.target) or profile, check, processor)
        return {"diagnostics": made.diagnostics, "executable": made.executable, "outputs": made.outputs,
                "ran": any(step.ran for step in made.steps), "target": self.target}

    @cached_property
    def edits(self) -> live.Edits:
        return live.Edits(self.package, self.language, self.target)

    def live(self) -> dict | None:
        """Builds the package, and says what that changes for the program that runs: see live.py."""
        return self.edits.next(self.build(self.package, "debug")["diagnostics"])

    def patch(self, source: str, output: str, program: str) -> str | None:
        return self.edits.patch(source, output, program)

    def dependencies(self) -> dict:
        """The package's name, and the folder of each package that it depends on."""
        table = self.query(("table",))
        return {"name": table["packages"][-1],
                "uses": {table["packages"][number]: self.prog.roots[number] for number in table["uses"][-1]}}

    def query(self, node: tuple):
        self.in_edit = False
        return self.prog.engine.run(node)

    def diagnostics(self, path: str | Path) -> list[dict]:
        real = self.norm(path)
        parsed = self.query(("parse", real))
        if parsed is None:
            return []
        raw = list(self.query(("diagnostics", real)))
        used = self.query(("module", real)) is not None  # a file for another system isn't
        if used and not raw:  # what a GPU can't do in the file's shaders
            raw += self.query(("compiled errors", real))
        if used and parsed["diagnostics"]:
            source = self.prog.read(real)
            tokens = self.prog.tokens_by_path.get(real)
            starts = tokens.starts if tokens else []
            # What else is wrong on a broken line, or in a declaration that something was left out of comes from that.
            broken, partial = {line for line, *_ in parsed["diagnostics"]}, incomplete(parsed["declarations"], tokens)
            for number, d in enumerate(parsed["declarations"]):
                checked = self.query(("check", real, d["label"], d["n"])) if number not in partial else None
                first, table = d["first"], d["tokens"]
                for tok, code, msg in (checked or {}).get("diagnostics", ()):
                    if code and starts:
                        idx = min(first + (table[tok] if table and tok < len(table) else tok), len(starts) - 1)
                        ln, col = location(source, starts[idx])
                        item = [self.prog.display(real), ln, col, code, msg]
                        if item not in raw and ln not in broken:
                            raw.append(item)
        return [{"path": f, "line": ln, "column": col, "code": code, "message": msg} for f, ln, col, code, msg in raw]

    def symbols(self, path: str | Path) -> list[dict]:
        real = self.norm(path)
        parsed = self.query(("parse", real))
        tokens = self.prog.tokens_by_path.get(real)
        if not parsed or tokens is None:
            return []
        return outline.symbols(self.prog.language, self.prog.read(real), parsed, tokens)

    def decl_facts(self, real: str, decl: dict) -> dict:
        """Type-checks one declaration with caching and returns its relative-token IDE facts."""
        checked = real, decl["label"], decl["n"]
        self.query(("check", *checked))
        entry = self.prog.engine.graph.get(("check", *checked))
        ck = tuple(entry[3]) if entry and entry[3] else None
        if ck is not None and ck in self.facts_cache:
            return self.facts_cache[ck]
        job = self.prog.given.pop(checked, None)
        if job is None:
            return {"hovers": [], "defs": [], "locals": [], "table": None}
        tree, facts, tries = json.loads(job["tree"]), None, 9
        while facts is None:
            st = symbol_table.SymbolTable(self.prog.language, job)
            checker = Checker(self.prog.language, st, self.prog.target)
            try:
                checked = checker.declaration(tree)
                rules.check(checker, checked)
                ownership.check(checker, checked)
                bounds.check(checker, checked)
                facts = collect_facts(self.prog.language, checker, checked, self.labels)
            except symbol_table.CheckError as error:  # the facts are those of what has no error
                tries -= 1
                if not tries or not left_out(self.prog.language, tree, located(error)[0]):
                    facts = {"hovers": [], "defs": [], "locals": []}
        facts["table"] = st
        if ck is not None:
            self.facts_cache[ck] = facts
        return facts

    def labels(self, function: dict) -> Iterable[str]:
        """The names of a function's parameters. A checked declaration knows them only where it uses them."""
        path = self.query(("table",))["names"].get(function.get("module"))
        found = self.query(("signatures", path)) if path else None
        named = [one["functions"].get(function["name"].rpartition(".")[2], ())
                 for one in (found, *found["types"].values())] if found else []
        return next((each.get("labels", ()) for row in named for each in row if all(
            each.get(part) == function.get(part) for part in ("name", "n"))), function.get("labels", ()))

    def enclosing_decl(self, real: str, off: int) -> tuple[dict | None, Tokens | None]:
        parsed = self.query(("module", real)) and self.query(("parse", real))  # no module: a file for another system
        tokens = self.prog.tokens_by_path.get(real)
        if not parsed or tokens is None:
            return None, tokens
        lim, best, best_span, fallback = len(tokens.starts) - 1, None, None, None
        for d in parsed["declarations"]:
            if d.get("implicit"):
                continue
            s_off = tokens.starts[min(d["first"], lim)]
            if s_off <= off:
                fallback = d
            end_tok = d.get("end", d["first"] + 1)
            e_off = tokens.ends[min(max(d["first"], end_tok - 1), max(0, lim - 1))] if lim > 0 else s_off
            if s_off <= off <= e_off and (best_span is None or (e_off - s_off) <= best_span):
                best, best_span = d, e_off - s_off
        return best or fallback, tokens

    def spot(self, path: str | Path, line: int, col: int, facts: str) -> tuple | None:
        """The smallest of a declaration's `facts` at a place in a file: the file's path and text, the
        declaration, the file's tokens, and where the fact starts and ends with the rest of it."""
        real = self.norm(path)
        source = self.prog.read(real)
        off = offset_of(source, line, col)
        decl, tokens = self.enclosing_decl(real, off)
        if decl is None or tokens is None:
            return None
        hits = [(sp[0], sp[1], *rest) for tok, *rest in self.decl_facts(real, decl)[facts]
                if (sp := tok_span(decl, tokens, tok)) is not None and sp[0] <= off <= sp[1]]
        hits.sort(key=lambda h: (not h[0] <= off < h[1], h[1] - h[0], not any(h[3:4])))
        return (real, source, decl, tokens, hits[0]) if hits else None

    def hover(self, path: str | Path, line: int, col: int) -> dict | None:
        if (found := self.spot(path, line, col, "hovers")) is None:
            return None
        real, source, _, _, (s, e, ty, sym, detail) = found
        sl, sc = location(source, s)
        el, ec = location(source, e)
        df = self.definition(real, line, col)
        doc = extract_doc(self.prog.read(self.norm(df["path"])), df["line"]) if df is not None else ""
        return {"type": ty, "symbol": sym, "detail": detail or ty, "doc": doc, "range": [sl, sc, el, ec]}

    def place(self, path: str, source: str, offset: int, symbol: str) -> dict:
        line, column = location(source, offset)
        return {"path": self.prog.display(path), "line": line, "column": column, "symbol": symbol}

    def definition(self, path: str | Path, line: int, col: int) -> dict | None:
        if (found := self.spot(path, line, col, "defs")) is None:
            return None
        real, source, decl, tokens, (_, _, target) = found
        if target[0] == "local":
            span = tok_span(decl, tokens, target[1])
            return self.place(real, source, span[0], target[2]) if span is not None else None
        _, mod, owner, sym = target
        tpath = self.query(("table",))["names"].get(mod)
        if not tpath:
            return None
        tparsed = self.query(("parse", tpath))
        ttokens = self.prog.tokens_by_path.get(tpath)
        if not tparsed or ttokens is None:
            return None
        tsrc, lim = self.prog.read(tpath), len(ttokens.starts) - 1
        decls = [d for d in tparsed["declarations"] if not d.get("implicit")]
        want_label = sym if (sym and owner == sym) else owner
        for d in decls:
            iface = d["declares"]
            if d["label"] != want_label:
                continue
            if sym and owner != sym and iface.get("kind") == "TypeName":
                if any(fname == sym for fname, *_ in iface.get("fields", ())):
                    return self.place(tpath, tsrc, ttokens.starts[min(d["first"], lim)], sym)
            tok = d["first"] + (d["tokens"][iface["token"]] if d["tokens"] else iface["token"])
            return self.place(tpath, tsrc, ttokens.starts[min(tok, lim)], sym or owner)
        return None

    def completions(self, path: str | Path, line: int, col: int) -> list[dict]:
        real = self.norm(path)
        if self.query(("module", real)) is None:
            return []
        source = self.prog.read(real)
        off = offset_of(source, line, col)
        prefix_s = source[source.rfind("\n", 0, off) + 1:off]
        dot_pos, word_start = prefix_s.rfind("."), off
        while word_start > 0 and (source[word_start - 1].isalnum() or source[word_start - 1] == "_"):
            word_start -= 1
        typed = source[word_start:off]
        decl, tokens = self.enclosing_decl(real, off)
        facts = self.decl_facts(real, decl) if decl is not None else {"locals": [], "hovers": [], "table": None}
        loc_list = [(sp[0], ln, ty, rt) for tok, ln, ty, rt in facts["locals"]
                    if decl is not None and tokens is not None and (sp := tok_span(decl, tokens, tok)) is not None]
        items, seen = [], set()

        def add(label: str, kind: str, detail: str) -> None:
            if label.startswith(typed) and label not in seen:
                seen.add(label)
                items.append({"label": label, "kind": kind, "detail": detail})

        def add_function(label: str, function: dict) -> None:
            add(label, "Function", fmt_sig(self.prog.language, label, function["parameters"], function["result"],
                                           self.labels(function)))

        if dot_pos >= 0 and prefix_s[dot_pos + 1:] == typed:
            recv_s = prefix_s[:dot_pos].rstrip()
            r_start = len(recv_s)
            while r_start > 0 and (recv_s[r_start - 1].isalnum() or recv_s[r_start - 1] == "_"):
                r_start -= 1
            rname = recv_s[r_start:]
            tname = next((lt for lo, ln, _, lt in reversed(loc_list) if ln == rname and lo <= off), None)
            if tname is None and facts["table"] is not None:
                v = facts["table"].variables.get(rname)
                tname = v.type if v else facts["table"].type_names.get(rname)
            st = facts["table"]
            if tname and st is not None and isinstance(ut := st.types.get(tname), symbol_table.UserType):
                for each in [ut, *st.types.inherited(ut.name)]:
                    for fn, (ft, *_) in sorted(each.fields.items()):
                        if "." not in fn:
                            add(fn, "Field", self.prog.language.spell(ft))
                    for mn, mlist in sorted(each.functions.items()):
                        add_function(mn, mlist[0])
                return items
        for lo, ln, ty, _ in loc_list:
            if lo <= off:
                add(ln, "Variable", ty)
        for vn, vi in sorted((self.query(("variables", real)) or {}).items()):
            add(vn, "Variable", self.prog.language.spell(vi["type"]))
        scope = self.query(("scope", real)) or {"visible": []}
        for mod_p in [real, *scope["visible"]]:
            for fn, flist in sorted((self.query(("signatures", mod_p)) or {"functions": {}})["functions"].items()):
                add_function(fn, flist[0])
            for word in sorted(self.query(("annotations", mod_p)) or ()):
                add(word, "Annotation", f"@{word}")
        for tn in sorted(self.query(("types", real)) or ()):
            add(tn, "TypeName", tn)
        for kw in sorted(self.prog.language.keywords):
            add(kw, "keyword", "")
        return items


def dispatch(ws: IdeWorkspace, req: dict) -> tuple[dict, bool]:
    """Handles one IDE protocol request dict, returning `(response, should_stop)`."""
    req_id, q, params = req.get("id"), req.get("query", ""), req.get("params") or {}
    try:
        if q == "shutdown":
            ws.shutdown()
            return {"id": req_id, "result": True}, True
        if q in ("open", "change"):
            ws.set_buffer(params["path"], params["text"])
            return {"id": req_id, "result": ws.diagnostics(params["path"])}, False
        if q in ("text", "close"):  # a new text without a check, or the text on the disk again
            ws.set_buffer(params["path"], params.get("text"))
            return {"id": req_id, "result": True}, False
        if q == "files":
            ending = f".{ws.prog.language.name}"
            return {"id": req_id, "result": [p for p in ws.prog.listing[ws.package] if p.endswith(ending)]}, False
        if q == "words":  # for the colors of a text before it's checked
            return {"id": req_id, "result": {"keywords": sorted(ws.prog.language.keywords),
                                             "types": sorted(ws.prog.language.types)}}, False
        if q == "format":
            text = ws.prog.read(ws.norm(params["path"]))
            return {"id": req_id, "result": format_source(text, ws.prog.language)}, False
        if q in ("diagnostics", "symbols"):
            fn = ws.diagnostics if q == "diagnostics" else ws.symbols
            return {"id": req_id, "result": fn(params["path"])}, False
        if q in ("hover", "definition", "completions"):
            fn = ws.hover if q == "hover" else (ws.definition if q == "definition" else ws.completions)
            return {"id": req_id, "result": fn(params["path"], params["line"], params["column"])}, False
        if q in ("build", "dependencies", "live", "patch"):
            return {"id": req_id, "result": getattr(ws, q)(**params)}, False
        if q in ("language", "outline"):
            fn = outline.entry if q == "language" else outline.outline
            return {"id": req_id, "result": fn(ws.language, **params)}, False
        return {"id": req_id, "error": f"unknown query '{q}'"}, False
    except Exception as err:
        return {"id": req_id, "error": str(err)}, False


def serve(ws: IdeWorkspace, stdin=None, stdout=None) -> int:
    """Answers each question on the input, a line of JSON, with a line, until `shutdown` or the end of the input."""
    out = stdout or open(1, "w", encoding="utf-8", errors="replace", newline="\n", closefd=False)
    for line in stdin or open(0, encoding="utf-8", errors="replace", closefd=False):
        if not line.strip():
            continue
        try:
            if not isinstance(asked := json.loads(line), dict):
                raise ValueError("request must be a JSON object")
            answer, stop = dispatch(ws, asked)
        except ValueError as error:
            answer, stop = {"id": None, "error": f"invalid request: {error}"}, False
        out.write(json.dumps(answer, separators=(",", ":"), ensure_ascii=False) + "\n")
        out.flush()
        if stop:
            break
    return 0
