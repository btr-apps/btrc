"""Incremental IDE query engine and stdio language server.

Reuses the build's query engine with in-memory buffer overlays and `recovery.parse_recovering`,
caching position-independent per-declaration type, definition, and scope facts under declaration
cache keys.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from . import bounds, ownership, rules, symbol_table
from .build import LANGUAGE, Inputs
from .lexer import Tokens, location
from .loader import split
from .program import Program
from .queries import Engine
from .recovery import (
    collect_facts, extract_doc, fmt_sig, offset_of, parse_recovering, read_utf8, tok_span, write_frame,
)
from .scheduler import Pool
from .store import digest, key
from .types import Checker


class OverlayProgram(Program):
    """In-memory incremental Program using open buffer overlays and error-recovering parsing."""

    def __init__(self, package: str, store: str, inputs: Inputs, overlays: dict[str, str]):
        super().__init__(package, store, 1, inputs, 30 * 86400, None)
        self.overlays = overlays
        self.tokens_by_path: dict[str, Tokens | None] = {}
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


class IdeWorkspace:
    """Incremental IDE query engine backed by in-memory buffer overlays and cached check facts."""

    def __init__(self, package: str | Path, store: str | Path, language: str | Path = LANGUAGE, target: str = ""):
        self.package = os.path.realpath(package)
        self.store_path = os.path.realpath(store)
        self.overlays: dict[str, str] = {}
        self.facts_cache: dict[str, dict] = {}
        self.in_edit = False
        inputs = Inputs(self.package, os.path.realpath(language), target)
        self.prog = OverlayProgram(self.package, self.store_path, inputs, self.overlays)

    def norm(self, path: str | Path) -> str:
        p = str(path)
        return os.path.realpath(p if os.path.isabs(p) else os.path.join(self.package, p))

    def set_buffer(self, path: str | Path, text: str | None) -> str:
        real, eng = self.norm(path), self.prog.engine
        if not self.in_edit:
            eng.maybe = set(eng.stale())
            for col in (eng.done, eng.forced, eng.ran, eng.touched, eng.waits, eng.ready, eng.used):
                col.clear()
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
                    and real.endswith(f".{self.prog.language.name}") and real not in listing):
                listing = sorted([*listing, real])
                self.prog.listing[self.package] = listing
                eng.change(("files", self.package), listing)
        self.prog.digests[real] = d
        eng.change(("file", real), d)
        return real

    def open(self, path: str | Path, text: str) -> None:
        self.set_buffer(path, text)

    def change(self, path: str | Path, text: str) -> None:
        self.set_buffer(path, text)

    def close(self, path: str | Path) -> None:
        self.set_buffer(path, None)

    def shutdown(self) -> None:
        self.prog.pool.stop()
        self.prog.store.flush()

    def query(self, node: tuple):
        self.in_edit = False
        return self.prog.engine.run(node)

    def diagnostics(self, path: str | Path) -> list[dict]:
        real = self.norm(path)
        parsed = self.query(("parse", real))
        if parsed is None:
            return []
        raw = list(self.query(("diagnostics", real)))
        if parsed["diagnostics"]:
            source = self.prog.read(real)
            tokens = self.prog.tokens_by_path.get(real)
            starts = tokens.starts if tokens else []
            for d in parsed["declarations"]:
                checked = self.query(("check", real, d["label"], d["n"]))
                first, table = d["first"], d["tokens"]
                for tok, code, msg in (checked or {}).get("diagnostics", ()):
                    if code and starts:
                        idx = min(first + (table[tok] if table and tok < len(table) else tok), len(starts) - 1)
                        ln, col = location(source, starts[idx])
                        item = [self.prog.display(real), ln, col, code, msg]
                        if item not in raw:
                            raw.append(item)
        return [{"path": f, "line": ln, "column": col, "code": code, "message": msg} for f, ln, col, code, msg in raw]

    def symbols(self, path: str | Path) -> list[dict]:
        real = self.norm(path)
        parsed = self.query(("parse", real))
        tokens = self.prog.tokens_by_path.get(real)
        if not parsed or tokens is None:
            return []
        source, out, lim = self.prog.read(real), [], len(tokens.starts) - 1
        for d in parsed["declarations"]:
            iface = d["declares"]
            if d.get("implicit") or not iface.get("name"):
                continue
            tok = d["first"] + (d["tokens"][iface["token"]] if d["tokens"] else iface["token"])
            ln, col = location(source, tokens.starts[min(tok, lim)])
            doc_ln = location(source, tokens.starts[min(d["first"], lim)])[0]
            kind = iface.get("kind", "declaration")
            detail = (fmt_sig(self.prog.language, d["label"], iface["parameters"], iface.get("result"))
                      if kind == "Function" else kind if kind == "TypeName" else iface.get("result") or kind)
            out.append({"name": d["label"], "kind": kind, "line": ln, "column": col,
                        "detail": detail, "doc": extract_doc(source, doc_ln)})
        return out

    def decl_facts(self, real: str, decl: dict) -> dict:
        """Type-checks one declaration with caching and returns its relative-token IDE facts."""
        lbl, n = decl["label"], decl["n"]
        module = self.query(("module", real))
        if module is None:
            return {"hovers": [], "defs": [], "locals": [], "table": None}
        self.query(("check", real, lbl, n))
        entry = self.prog.engine.graph.get(("check", real, lbl, n))
        ck = entry[3][0] if entry and entry[3] else None
        if ck is not None and ck in self.facts_cache:
            return self.facts_cache[ck]
        tree_s = self.prog.trees.get(real, {}).get((lbl, n))
        info = self.query(("declaration", real, lbl, n))
        if tree_s is None or info is None:
            return {"hovers": [], "defs": [], "locals": [], "table": None}
        mentions, iface = info["mentions"], info["declares"]
        named_arg = (True,) if mentions.get("Arguments") else ()
        visible, table, all_vars = self.query(("types", real)), self.query(("table",)), self.query(("variables", real))
        fns = {m: f for m in mentions["Function"] if (f := self.query(("names", real, m, *named_arg)))}
        vrs = {w: all_vars[w] for w in mentions["TypeName"] if w in all_vars}
        own_w = split(info["owner"] or "")[0] or (iface["name"] if iface.get("kind") == "TypeName" else "")
        own_t = f"{module}.{own_w}" if own_w else ""
        ment = {*mentions["TypeName"], split(info["owner"] or "")[0],
                iface["name"] if iface.get("kind") == "TypeName" else None}
        tnames = {w: symbol_table.full(visible, w) for w in sorted(filter(None, ment)) if w in visible}
        shapes, seen = {}, set()
        wanted = symbol_table.named([*tnames.values(), *(e for fl in fns.values() for o in fl
                                                         for e in [*o["parameters"], o["result"]])])
        if "Prelude" in mentions:
            wanted |= set(mentions["Prelude"])
        while wanted:
            seen |= wanted
            for each in sorted(e for e in wanted if e.rpartition(".")[0] in table["names"]):
                sh = self.query(("shape", table["names"][each.rpartition(".")[0]], each.rpartition(".")[2],
                                 bool(named_arg), each == own_t))
                if sh:
                    shapes[each] = sh
            wanted = {e for sh in shapes.values() for e in symbol_table.members(sh)} - seen
        own = {**iface, "module": module, "package": table["packages"][table["owner"][real]], "name": lbl, "n": n,
               "labels": iface.get("labels", []), "defaults": iface.get("defaults", []),
               "inline": bool(iface.get("inline")), "accessor": iface.get("accessor", ""), "types": [],
               "constructor": bool(iface.get("constructor")), "closes": bool(iface.get("closes")),
               "closes_params": iface.get("closes_params", []), "constraints": iface.get("constraints", []),
               "param_ranges": iface.get("param_ranges", []), "result_range": iface.get("result_range"),
               "proven": iface.get("proven", []), "effects": iface.get("effects", []),
               "forbids": iface.get("forbids", [])}
        job = {**self.prog.base, "module": module, "tree": tree_s, "own": own,
               "owner": info["owner"] and symbol_table.full(visible, info["owner"]),
               "functions": fns, "types": shapes, "type_names": tnames, "variables": vrs,
               "native": table["native"][table["owner"][real]]}
        st = symbol_table.SymbolTable(self.prog.language, job)
        checker = Checker(self.prog.language, st, self.prog.target)
        try:
            checked = checker.declaration(json.loads(tree_s))
            rules.check(checker, checked)
            ownership.check(checker, checked)
            bounds.check(checker, checked)
            facts = collect_facts(self.prog.language, checker, checked)
        except symbol_table.CheckError:
            facts = {"hovers": [], "defs": [], "locals": []}
        facts["table"] = st
        if ck is not None:
            self.facts_cache[ck] = facts
        return facts

    def enclosing_decl(self, real: str, off: int) -> tuple[dict | None, Tokens | None]:
        parsed = self.query(("parse", real))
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

    def hover(self, path: str | Path, line: int, col: int) -> dict | None:
        real = self.norm(path)
        source = self.prog.read(real)
        off = offset_of(source, line, col)
        decl, tokens = self.enclosing_decl(real, off)
        if decl is None or tokens is None:
            return None
        facts = self.decl_facts(real, decl)
        hits = [(sp[0], sp[1], ty, sym, detail) for tok, ty, sym, detail in facts["hovers"]
                if (sp := tok_span(decl, tokens, tok)) is not None and sp[0] <= off <= sp[1]]
        if not hits:
            return None
        hits.sort(key=lambda h: (h[1] - h[0], 0 if h[3] else 1))
        s, e, ty, sym, detail = hits[0]
        sl, sc = location(source, s)
        el, ec = location(source, e)
        df = self.definition(real, line, col)
        doc = extract_doc(self.prog.read(self.norm(df["path"])), df["line"]) if df is not None else ""
        return {"type": ty, "symbol": sym, "detail": detail or ty, "doc": doc, "range": [sl, sc, el, ec]}

    def definition(self, path: str | Path, line: int, col: int) -> dict | None:
        real = self.norm(path)
        source = self.prog.read(real)
        off = offset_of(source, line, col)
        decl, tokens = self.enclosing_decl(real, off)
        if decl is None or tokens is None:
            return None
        facts = self.decl_facts(real, decl)
        hits = [(sp[0], sp[1], tgt) for tok, tgt in facts["defs"]
                if (sp := tok_span(decl, tokens, tok)) is not None and sp[0] <= off <= sp[1]]
        if not hits:
            return None
        hits.sort(key=lambda d: d[1] - d[0])
        target = hits[0][2]
        if target[0] == "local":
            dsp = tok_span(decl, tokens, target[1])
            if dsp is None:
                return None
            ln, c = location(source, dsp[0])
            return {"path": self.prog.display(real), "line": ln, "column": c, "symbol": target[2]}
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
        for d in decls:
            if sym and d["label"] == sym:
                iface = d["declares"]
                tok = d["first"] + (d["tokens"][iface["token"]] if d["tokens"] else iface["token"])
                ln, c = location(tsrc, ttokens.starts[min(tok, lim)])
                return {"path": self.prog.display(tpath), "line": ln, "column": c, "symbol": sym}
        for d in decls:
            iface = d["declares"]
            if d["label"] in (sym, owner) or iface.get("name") in (sym, owner):
                if sym and sym != owner and iface.get("kind") == "TypeName":
                    for fname, *_ in iface.get("fields", ()):
                        if fname == sym:
                            ln, c = location(tsrc, ttokens.starts[min(d["first"], lim)])
                            return {"path": self.prog.display(tpath), "line": ln, "column": c, "symbol": sym}
                tok = d["first"] + (d["tokens"][iface["token"]] if d["tokens"] else iface["token"])
                ln, c = location(tsrc, ttokens.starts[min(tok, lim)])
                return {"path": self.prog.display(tpath), "line": ln, "column": c, "symbol": sym or owner}
        return None

    def completions(self, path: str | Path, line: int, col: int) -> list[dict]:
        real = self.norm(path)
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
                items, seen = [], set()
                for each in [ut, *st.types.inherited(ut.name)]:
                    for fn, (ft, *_) in sorted(each.fields.items()):
                        if "." not in fn and fn.startswith(typed) and fn not in seen:
                            seen.add(fn)
                            items.append({"label": fn, "kind": "Field", "detail": self.prog.language.spell(ft)})
                    for mn, mlist in sorted(each.functions.items()):
                        if mn.startswith(typed) and mn not in seen:
                            seen.add(mn)
                            f0 = mlist[0]
                            detail = fmt_sig(self.prog.language, mn, f0["parameters"], f0["result"])
                            items.append({"label": mn, "kind": "Function", "detail": detail})
                return items
        items, seen = [], set()
        for lo, ln, ty, _ in loc_list:
            if lo <= off and ln.startswith(typed) and ln not in seen:
                seen.add(ln)
                items.append({"label": ln, "kind": "Variable", "detail": ty})
        for vn, vi in sorted((self.query(("variables", real)) or {}).items()):
            if vn.startswith(typed) and vn not in seen:
                seen.add(vn)
                items.append({"label": vn, "kind": "Variable", "detail": self.prog.language.spell(vi["type"])})
        scope = self.query(("scope", real)) or {"visible": []}
        for mod_p in [real, *scope["visible"]]:
            for fn, flist in sorted((self.query(("signatures", mod_p)) or {"functions": {}})["functions"].items()):
                if fn.startswith(typed) and fn not in seen:
                    seen.add(fn)
                    f0 = flist[0]
                    detail = fmt_sig(self.prog.language, fn, f0["parameters"], f0["result"])
                    items.append({"label": fn, "kind": "Function", "detail": detail})
        for tn in sorted(self.query(("types", real)) or ()):
            if tn.startswith(typed) and tn not in seen:
                seen.add(tn)
                items.append({"label": tn, "kind": "TypeName", "detail": tn})
        for kw in sorted(self.prog.language.keywords):
            if kw.startswith(typed) and kw not in seen:
                seen.add(kw)
                items.append({"label": kw, "kind": "keyword", "detail": ""})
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
        if q == "close":
            ws.close(params["path"])
            return {"id": req_id, "result": True}, False
        if q in ("diagnostics", "symbols"):
            fn = ws.diagnostics if q == "diagnostics" else ws.symbols
            return {"id": req_id, "result": fn(params["path"])}, False
        if q in ("hover", "definition", "completions"):
            fn = ws.hover if q == "hover" else (ws.definition if q == "definition" else ws.completions)
            return {"id": req_id, "result": fn(params["path"], params["line"], params["column"])}, False
        return {"id": req_id, "error": f"unknown query '{q}'"}, False
    except Exception as err:
        return {"id": req_id, "error": str(err)}, False


def serve(ws: IdeWorkspace, stdin=None, stdout=None) -> int:
    """Runs the stdio language server supporting both Content-Length framing and NDJSON."""
    inp = sys.stdin.buffer if stdin is None else stdin
    out = sys.stdout.buffer if stdout is None else stdout
    out_bytes = stdout is None
    while True:
        raw_line = inp.readline()
        if not raw_line:
            return 0
        is_bytes = isinstance(raw_line, bytes)
        if stdin is not None and stdout is not None:
            out_bytes = is_bytes
        line = raw_line.decode("utf-8", errors="replace") if is_bytes else raw_line
        stripped = line.strip()
        if not stripped:
            continue
        framed = stripped.lower().startswith("content-length:")
        try:
            if framed:
                size = int(stripped.split(":", 1)[1].strip())
                while (hdr := inp.readline()):
                    if not (hdr.decode("utf-8", errors="replace") if is_bytes else hdr).strip():
                        break
                raw = read_utf8(inp, size, is_bytes)
            else:
                raw = stripped
            resp, stop = dispatch(ws, json.loads(raw))
        except (ValueError, json.JSONDecodeError) as err:
            resp, stop = {"id": None, "error": f"invalid request: {err}"}, False
        write_frame(out, json.dumps(resp, separators=(",", ":"), ensure_ascii=False), framed, out_bytes)
        if stop:
            return 0
