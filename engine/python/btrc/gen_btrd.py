"""General compile-time `.btrd` schema, table, join, completeness (`E0146`), and renderer generator.

Reads `[[generate]]` entries from `btrc.toml`, validates typed `.btrd` schemas and rows (including
parent/child nesting, N-way joins, `complete` 1-to-1 parity checks, cross-package `@Pkg:rel.btrd`
references, and `from-targets` metadata), renders safe `.btrc` source via `@render` rules, and
caches every entry in `Store` under the `"generate"` stage. Emitted modules enter `table()["modules"]`
only (never `table()["generated"]`), so generated modules cannot use `@extern`.
"""

from __future__ import annotations

import json
import os
import re
import tomllib
from pathlib import Path

from . import bind_gen, conventions, jobs, reader
from .run import BuildError
from .scheduler import Job
from .store import digest, key

GEN_KEYS = frozenset({"module", "os", "schema", "data", "template", "from-targets"})
SCHEMA_KEYS = frozenset({"fields", "required", "types", "parent", "join", "complete"})
RENDER_KEYS = frozenset({"body", "each", "when", "unless", "sep", "empty", "sort", "filter", "unique"})
COL_TYPES = frozenset({"text", "num", "flag", "ident", "list"})
AUTO_COLS = frozenset({"name", "short", "parent", "index", "count"})
PLACEHOLDER = re.compile(r"\{\{|\}\}|\{([^{}]+)\}")
SNAKE_RE = re.compile(r"([a-z0-9])([A-Z])")
MAX_DEPTH = 32


class GenError(BuildError):
    pass


def _csv(raw) -> list[str]:
    return [p.strip() for p in ("" if raw is None else str(raw)).split(",") if p.strip()]


def _s(val) -> str:
    return "" if val is None else str(val)


def _truthy(val: str, falsy: frozenset[str]) -> bool:
    return bool(val) and val.lower() not in falsy


def _transform(val: str, op: str) -> str:
    if op == "upper":
        return val.upper()
    if op == "lower":
        return val.lower()
    if op == "pascal":
        return "".join(p[:1].upper() + p[1:] for p in re.split(r"[^A-Za-z0-9]+", val) if p)
    if op == "camel":
        return (p[:1].lower() + p[1:]) if (p := _transform(val, "pascal")) else ""
    if op == "snake":
        return SNAKE_RE.sub(r"\1_\2", re.sub(r"[^A-Za-z0-9]+", "_", val)).strip("_").lower()
    if op == "escape":
        return json.dumps(val, ensure_ascii=False)[1:-1]
    if op == "num":
        try:
            return str(int(val, 0))
        except ValueError:
            raise GenError("E0144", f"cannot convert '{val}' with :num") from None
    raise GenError("E0144", f"unknown render transform ':{op}'")


def _check_val(col: str, val: str, ctype: str, flags: frozenset[str], where: str) -> None:
    if ctype == "num":
        try:
            int(val, 0)
        except ValueError:
            raise GenError("E0144", f"{where}: column '{col}' expects num, got '{val}'") from None
    elif ctype == "flag" and val not in flags:
        raise GenError("E0144", f"{where}: column '{col}' expects flag, got '{val}'")
    elif ctype == "ident" and not (val.isascii() and val.isidentifier()):
        raise GenError("E0144", f"{where}: column '{col}' expects ident, got '{val}'")


def _parse_schema(decl: reader.Declaration, true_s: str) -> dict:
    anns = decl.all("schema")
    if len(anns) != 1:
        raise GenError("E0144", f"{decl.where}: schema '{decl.name}' requires one @schema")
    ann = anns[0]
    if extra := sorted(set(ann.named) - SCHEMA_KEYS):
        raise GenError("E0144", f"{ann.where}: unknown @schema key '{extra[0]}'")
    fields = tuple(_csv(ann.named.get("fields", "")))
    if bad := [f for f in fields if f in AUTO_COLS]:
        raise GenError("E0144", f"{ann.where}: column '{bad[0]}' is reserved")
    req = tuple(_csv(ann.named.get("required", "")))
    if miss := [r for r in req if r not in fields]:
        raise GenError("E0144", f"{ann.where}: required column '{miss[0]}' not in fields")
    ctypes: dict[str, str] = {}
    for spec in _csv(ann.named.get("types", "")):
        col, sep, ct = spec.partition(":")
        col, ct = col.strip(), ct.strip()
        if not sep or col not in fields or ct not in COL_TYPES:
            raise GenError("E0144", f"{ann.where}: invalid column type '{spec}'")
        ctypes[col] = ct
    comp = ("complete" in ann.words()) or _s(ann.named.get("complete", "")).lower() in (true_s, "yes", "1")
    joins = tuple(_csv(ann.named.get("join", "")))
    if comp and not joins:
        raise GenError("E0144", f"{ann.where}: schema '{decl.name}' sets complete without join")
    return {"fields": fields, "required": req, "types": ctypes, "parent": _s(ann.named.get("parent", "")),
            "joins": joins, "complete": comp, "where": decl.where}


def _load_tables(schema_files: list[tuple[str, str]], data_files: list[tuple[str, str]],
                 target_rows: list[dict], true_s: str, false_s: str) -> tuple[dict, dict[str, list[dict]], dict]:
    """Parses and validates `@schema` and `@row` declarations, joins, and `complete` parity."""
    schemas: dict[str, dict] = {}
    rows: dict[str, list[dict]] = {}
    if target_rows:
        schemas["target"] = {"fields": ("extension", "format", "extends", "is_default"), "required": (),
                             "types": {}, "parent": "", "joins": (), "complete": False, "where": "<targets>"}
        rows["target"] = target_rows
    flags, raw_rows = frozenset({true_s, false_s, "yes", "no", "1", "0"}), []
    for label, text in (*schema_files, *data_files):
        for decl in reader.Reader(text, label).declarations():
            if not isinstance(decl, reader.Declaration) or decl.keyword not in ("schema", "row"):
                raise GenError("E0144", f"{decl.where}: table files allow `schema` and `row` declarations only")
            if decl.keyword == "schema":
                if decl.name in schemas:
                    raise GenError("E0144", f"{decl.where}: duplicate schema '{decl.name}'")
                schemas[decl.name], rows[decl.name] = _parse_schema(decl, true_s), []
            else:
                anns = decl.all("row")
                if len(anns) != 1:
                    raise GenError("E0144", f"{decl.where}: row '{decl.name}' requires one @row")
                raw_rows.append((anns[0].text(), decl.name, dict(anns[0].named), decl.where))
    for sname, sc in schemas.items():
        if sc["parent"] and (sc["parent"] not in schemas or sc["parent"] == sname):
            raise GenError("E0144", f"{sc['where']}: schema '{sname}' references invalid parent '{sc['parent']}'")
        for j in sc["joins"]:
            if j not in schemas or j == sname:
                raise GenError("E0144", f"{sc['where']}: schema '{sname}' references invalid join '{j}'")
    by_key: dict[str, dict[tuple[str, str], dict]] = {s: {} for s in schemas}
    for sname, rname, vals, where in raw_rows:
        if sname not in schemas:
            raise GenError("E0144", f"{where}: row '{rname}' references unknown schema '{sname}'")
        sc = schemas[sname]
        allowed = set(sc["fields"]) | ({"parent"} if sc["parent"] else set())
        if extra := sorted(set(vals) - allowed):
            raise GenError("E0144", f"{where}: row '{rname}' has unknown column '{extra[0]}'")
        pval = _s(vals.get("parent", ""))
        if sc["parent"] and not pval:
            raise GenError("E0144", f"{where}: row '{rname}' requires 'parent' for schema '{sname}'")
        rkey = (pval, rname)
        if rkey in by_key[sname]:
            raise GenError("E0144", f"{where}: duplicate row '{rname}' in schema '{sname}'")
        rec = {f: "" for f in sc["fields"]}
        for col, raw_v in vals.items():
            if col != "parent":
                sv = _s(raw_v)
                _check_val(col, sv, sc["types"].get(col, "text"), flags, where)
                rec[col] = sv
        if miss := [c for c in sc["required"] if c not in vals]:
            raise GenError("E0144", f"{where}: row '{rname}' missing required column '{miss[0]}'")
        rec["name"], rec["short"], rec["parent"] = rname, rname.rsplit(".", 1)[-1], pval
        by_key[sname][rkey] = rec
        rows[sname].append(rec)
    by_name = {s: {r["name"]: r for r in rs} for s, rs in rows.items()}
    for sname, sc in schemas.items():
        if p := sc["parent"]:
            for r in rows[sname]:
                if r["parent"] not in by_name[p]:
                    raise GenError("E0144", f"row '{r['name']}' in '{sname}' has unknown parent '{r['parent']}'")
        for j in sc["joins"]:
            keyed = bool(sc["parent"] and schemas[j]["parent"] == sc["parent"])
            bset = by_key[j] if keyed else by_name[j]
            cset = by_key[sname] if keyed else by_name[sname]
            if sc["complete"]:
                if miss := [k for k in bset if k not in cset]:
                    raise GenError("E0146", f"schema '{sname}' missing row '{miss[0]}' required by complete join '{j}'")
                if extra := [k for k in cset if k not in bset]:
                    raise GenError("E0146", f"schema '{sname}' has extra row '{extra[0]}' absent from join '{j}'")
            elif extra := [k for k in cset if k not in bset]:
                raise GenError("E0144", f"row '{extra[0]}' in '{sname}' not found in joined schema '{j}'")
    return schemas, rows, {"key": by_key, "name": by_name}


def _load_rules(label: str, text: str) -> dict[str, list[dict]]:
    rules: dict[str, list[dict]] = {}
    for decl in reader.Reader(text, label).declarations():
        if not isinstance(decl, reader.Declaration) or decl.keyword != "render":
            raise GenError("E0144", f"{decl.where}: template files allow `render` declarations only")
        anns = decl.all("render")
        if len(anns) != 1:
            raise GenError("E0144", f"{decl.where}: render '{decl.name}' requires one @render")
        ann = anns[0]
        if extra := sorted(set(ann.named) - RENDER_KEYS):
            raise GenError("E0144", f"{ann.where}: unknown @render key '{extra[0]}'")
        rules.setdefault(ann.text(), []).append({k: _s(ann.named.get(k, "")) for k in RENDER_KEYS})
    if "file" not in rules:
        raise GenError("E0144", f"{label}: render template requires a `@render(\"file\", ...)` rule")
    return rules


def _resolve_col(expr: str, ctx: dict, idx: dict) -> str | None:
    if expr in ctx:
        return ctx[expr]
    if "." in expr:
        sch, col = expr.split(".", 1)
        if sch in idx["key"]:
            rec = idx["key"][sch].get((ctx.get("parent", ""), ctx.get("name", "")))
            if rec is None:
                rec = idx["name"][sch].get(ctx.get("name", ""))
            return rec.get(col) if rec is not None else None
    return None


def _matches(cond: str, ctx: dict, idx: dict, falsy: frozenset[str]) -> bool:
    for clause in _csv(cond):
        if "!=" in clause:
            k, want = (s.strip() for s in clause.split("!=", 1))
            if (_resolve_col(k, ctx, idx) or "") == want:
                return False
        elif "=" in clause:
            k, want = (s.strip() for s in clause.split("=", 1))
            if (_resolve_col(k, ctx, idx) or "") != want:
                return False
        elif not _truthy(_resolve_col(clause, ctx, idx) or "", falsy):
            return False
    return True


def _col_type(expr: str, cur_schema: str, schemas: dict) -> str:
    if "." in expr:
        sch, col = expr.split(".", 1)
        return schemas.get(sch, {}).get("types", {}).get(col, "text")
    return schemas.get(cur_schema, {}).get("types", {}).get(expr, "text")


def _render(rule_name: str, rules: dict, schemas: dict, rows: dict, idx: dict,
            ctx: dict, falsy: frozenset[str], depth: int = 0) -> str:
    if depth > MAX_DEPTH:
        raise GenError("E0144", f"render recursion exceeded depth {MAX_DEPTH} at '{rule_name}'")
    if rule_name not in rules:
        raise GenError("E0144", f"unknown render rule '{rule_name}'")
    chosen = next((r for r in rules[rule_name]
                   if _matches(r["when"], ctx, idx, falsy)
                   and (not r["unless"] or not _matches(r["unless"], ctx, idx, falsy))), None)
    if chosen is None:
        return ""
    if each := chosen["each"]:
        cur_s = ""
        if each.startswith("."):
            cur_s = each[1:]
            if cur_s not in rows:
                raise GenError("E0144", f"render '{rule_name}' iterates unknown child schema '{cur_s}'")
            items = [dict(r) for r in rows[cur_s] if r["parent"] == ctx.get("name", "")]
        elif each.startswith("#"):
            raw = _resolve_col(each[1:], ctx, idx)
            if raw is None:
                raise GenError("E0144", f"render '{rule_name}' iterates unknown list '{each}'")
            items = [{**ctx, "item": it} for it in _csv(raw)]
        else:
            cur_s = each
            if cur_s not in rows:
                raise GenError("E0144", f"render '{rule_name}' iterates unknown schema '{cur_s}'")
            items = [dict(r) for r in rows[cur_s]]
        if flt := chosen["filter"]:
            items = [it for it in items if _matches(flt, it, idx, falsy)]
        if uniq := chosen["unique"]:
            seen: set[str] = set()
            items = [it for it in items if not ((v := _resolve_col(uniq, it, idx) or "") in seen or seen.add(v))]
        if srt := chosen["sort"]:
            rev, col = (True, srt[1:]) if srt.startswith("-") else (False, srt)
            is_num = _col_type(col, cur_s, schemas) == "num"
            items.sort(key=lambda it: (int(_resolve_col(col, it, idx) or "0", 0) if is_num
                                       else (_resolve_col(col, it, idx) or "")), reverse=rev)
        if not items:
            return chosen["empty"]
        total = str(len(items))
        parts = []
        for i, it in enumerate(items):
            it["index"], it["count"] = str(i), total
            parts.append(_fill(chosen["body"], rules, schemas, rows, idx, it, falsy, depth + 1))
        return chosen["sep"].join(parts)
    return _fill(chosen["body"], rules, schemas, rows, idx, ctx, falsy, depth + 1)


def _fill(body: str, rules: dict, schemas: dict, rows: dict, idx: dict,
          ctx: dict, falsy: frozenset[str], depth: int) -> str:
    def repl(m: re.Match) -> str:
        tok = m.group(0)
        if tok in ("{{", "}}"):
            return tok[0]
        inner = m.group(1)
        if inner.startswith("@"):
            return _render(inner[1:], rules, schemas, rows, idx, ctx, falsy, depth)
        expr, fb = (inner.split("|", 1) if "|" in inner else (inner, None))
        col, op = (expr.rsplit(":", 1) if ":" in expr else (expr, ""))
        val = _resolve_col(col, ctx, idx)
        if val is None or (val == "" and fb is not None):
            if fb is None:
                raise GenError("E0144", f"unknown placeholder '{col}' in render body")
            val = fb
        return _transform(val, op) if op else val
    return PLACEHOLDER.sub(repl, body)


def run_gen_job(job: dict) -> bytes:
    """Worker entry point: validates schemas/rows and renders safe module source text."""
    try:
        surf = conventions.load_surface(jobs.language(job))
        true_s, false_s = surf.part("wrapper", "trueBool"), surf.part("wrapper", "zeroBool")
        falsy = frozenset({false_s.lower(), "no", "0", ""})
        schemas, rows, idx = _load_tables(job["schemas"], job["data"], job["target_rows"], true_s, false_s)
        rules = _load_rules(job["template"][0], job["template"][1])
        text = _render("file", rules, schemas, rows, idx, {}, falsy)
        return json.dumps({"source": text, "diagnostics": []}, sort_keys=True).encode()
    except (GenError, reader.LanguageError, ValueError, KeyError) as err:
        code = err.code if isinstance(err, GenError) else "E0144"
        return json.dumps({"diagnostics": [["btrc.toml", 0, 0, code, str(err)]]}).encode()


def _resolve_ref(root: str, pkg_roots: dict[str, str], spec: str) -> tuple[str, str]:
    """Resolves a local or `@Pkg:rel/path.btrd` reference with strict root confinement."""
    if spec.startswith("@"):
        pname, sep, rel = spec[1:].partition(":")
        if not sep or not rel:
            raise GenError("E0144", f"invalid cross-package reference '{spec}'")
        if (base := pkg_roots.get(pname)) is None:
            raise GenError("E0144", f"cross-package reference '{spec}' names undeclared dependency '{pname}'")
    else:
        base, rel = root, spec
    base_res = os.path.realpath(base)
    full = os.path.realpath(os.path.join(base_res, rel))
    if full != base_res and not full.startswith(base_res + os.sep):
        raise GenError("E0144", f"generate path '{spec}' escapes package root")
    return spec, full


def _target_rows(run, names: list[str]) -> list[dict]:
    out = []
    for tname in names:
        try:
            tgt = jobs.target_of({**run.base, "target": tname})
        except reader.LanguageError:
            raise GenError("E0144", f"from-targets references unknown target '{tname}'") from None
        out.append({"name": tgt.name, "short": tgt.name, "parent": "", "extension": tgt.extension,
                    "format": tgt.format, "extends": tgt.extends, "is_default": "yes" if tgt.default else "no"})
    return out


def gen_entry(run, root: str, host: str, entry_json: str):
    """Query rule for one `[[generate]]` entry: tracks inputs, runs cached Job, writes safe source."""
    entry = json.loads(entry_json)
    out = {"path": "", "module": entry["module"], "digest": "", "deps": [], "absent": [], "diagnostics": []}
    [pkg_info] = yield [("package", root)]
    pkg_roots = {name: dep_root for name, dep_root, _ in pkg_info.get("uses", ())}
    pkg_roots[pkg_info["name"]] = root
    try:
        s_refs = [_resolve_ref(root, pkg_roots, s) for s in entry["schema"]]
        d_refs = [_resolve_ref(root, pkg_roots, s) for s in entry.get("data", ())]
        t_ref = _resolve_ref(root, pkg_roots, entry["template"])
        t_rows = _target_rows(run, entry.get("from-targets", ()))
    except GenError as err:
        out["diagnostics"].append([run.display(os.path.join(root, "btrc.toml")), 0, 0, err.code, str(err)])
        return out
    all_paths = [p for _, p in (*s_refs, *d_refs, t_ref)]
    present, absent = [p for p in all_paths if os.path.isfile(p)], [p for p in all_paths if not os.path.isfile(p)]
    if present:
        run.stamp(present)
    yield [("file", p) for p in all_paths]
    out["deps"], out["absent"] = present, absent
    if absent:
        out["diagnostics"].append([run.display(os.path.join(root, "btrc.toml")), 0, 0, "E0144",
                                   f"{entry['module']}: missing generate input '{run.display(absent[0])}'"])
        return out
    job = {**run.base, "module": entry["module"], "schemas": [(lbl, run.read(p)) for lbl, p in s_refs],
           "data": [(lbl, run.read(p)) for lbl, p in d_refs], "template": (t_ref[0], run.read(t_ref[1])),
           "target_rows": t_rows}
    res = json.loads((yield Job("generate", entry["module"], run_gen_job, job,
                                key("generate", run.identity, entry["module"], host,
                                    [run.digests[p] for p in present], t_rows))))
    if res["diagnostics"]:
        out["diagnostics"] = [[run.display(os.path.join(root, d[0])) if d[0] else "", *d[1:]]
                              for d in res["diagnostics"]]
        return out
    gpath = str(Path(run.scoped_dir("generated", root)) / f"{entry['module']}{run.suffix}")
    src_bytes = res["source"].encode()
    run.write(gpath, src_bytes)
    run.loaded[gpath] = src_bytes
    out["path"], out["digest"] = gpath, digest(src_bytes)
    return out


def _valid_entry(run, entry) -> str | None:
    if not isinstance(entry, dict):
        return "generate entry must be a table"
    if extra := sorted(set(entry) - GEN_KEYS):
        return f"unknown generate field '{extra[0]}'"
    for k in ("os", "schema", "data", "from-targets"):
        if k in entry and (not isinstance(entry[k], list) or not all(isinstance(x, str) for x in entry[k])):
            return f"generate `{k}` must be a list of strings"
    mod = entry.get("module", "")
    if not isinstance(mod, str) or not mod or run.unnamed(mod.split(".")) is not None:
        return f"invalid generate module name '{mod}'"
    if not isinstance(entry.get("schema"), list) or not isinstance(entry.get("template"), str) or not entry["template"]:
        return f"invalid generate entry '{mod}'"
    return None


def gen_file(run, owner: str, path: str):
    """Returns digest for a generated module, evaluating dependency entries lazily on first import."""
    [ginfo] = yield [("generated", owner)]
    if path in ginfo["digests"]:
        return ginfo["digests"][path]
    if path in ginfo.get("lazy", ()):
        [res] = yield [("gen entry", owner, *ginfo["lazy"][path])]
        if res["diagnostics"]:
            d = res["diagnostics"][0]
            raise GenError(d[3], f"{d[0]}: {d[4]}" if d[0] else d[4])
        return res["digest"] or None
    return None


def generated(run, root: str, toml_path: str):
    """Evaluates active `[[generate]]` entries (eagerly for root package, lazily for dependencies)."""
    out = {"modules": [], "digests": {}, "lazy": {}, "deps": [], "absent": [], "diagnostics": []}
    try:
        entries = tomllib.loads(run.read(toml_path)).get("generate", [])
    except (OSError, tomllib.TOMLDecodeError):
        return out
    if not entries:
        return out
    disp = run.display(toml_path)
    if not isinstance(entries, list):
        return {**out, "diagnostics": [[disp, 0, 0, "E0144", "`generate` must be an array of tables"]]}
    host, active, seen = bind_gen.active_os(conventions.load_surface(run.language), run.target_name), [], set()
    for entry in entries:
        if (err := _valid_entry(run, entry)) is not None:
            return {**out, "diagnostics": [[disp, 0, 0, "E0144", err]]}
        if entry.get("os") is not None and host not in entry["os"]:
            continue
        mod = entry["module"]
        if mod in seen:
            return {**out, "diagnostics": [[disp, 0, 0, "E0144", f"duplicate generate module '{mod}'"]]}
        seen.add(mod)
        active.append((mod, json.dumps(entry, sort_keys=True)))
    if not active:
        return out
    if root != run.package:
        gdir = Path(run.scoped_dir("generated", root))
        out["modules"] = [[str(gdir / f"{m}{run.suffix}"), m] for m, _ in active]
        out["lazy"] = {str(gdir / f"{m}{run.suffix}"): [m, host, ej] for m, ej in active}
        return out
    results = yield [("gen entry", root, mod, host, ej) for mod, ej in active]
    out["deps"] = sorted({p for r in results for p in r["deps"]})
    out["absent"] = sorted({p for r in results for p in r["absent"]})
    out["diagnostics"] = [d for r in results for d in r["diagnostics"]]
    out["modules"] = [[r["path"], r["module"]] for r in results if r["path"]]
    out["digests"] = {r["path"]: r["digest"] for r in results if r["path"]}
    return out
